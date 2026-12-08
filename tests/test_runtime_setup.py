from __future__ import annotations

import hashlib
import json
from pathlib import Path
import tempfile
import os
import subprocess
import unittest
import zipfile
from unittest.mock import patch

from toolbox.runtime_setup import (
    RuntimeSetupConflict,
    RuntimeSetupError,
    RuntimeSetupGameRunning,
    RuntimeSetupManager,
    console_is_enabled,
    disable_console,
)


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest().upper()


def runtime_fixture(root: Path, *, include_config: bool = True) -> tuple[Path, Path, dict[str, bytes]]:
    bundle = root / "bundle"
    bundle.mkdir()
    files = {
        ".doorstop_version": b"4.5.0",
        "doorstop_config.ini": b"[General]\nenabled = true\n",
        "BepInEx/config/BepInEx.cfg": (
            b"[Logging.Console]\nEnabled = false\n\n"
            b"[Logging.Disk]\nEnabled = true\n"
        ),
        "BepInEx/core/BepInEx.Core.dll": b"core",
        "BepInEx/core/BepInEx.Unity.IL2CPP.dll": b"il2cpp",
        "BepInEx/unity-libs/6000.3.16.zip": b"unity libs",
        "BepInEx/unity-libs/UnityEngine.CoreModule.dll": b"unity library seed",
        "dotnet/coreclr.dll": b"core clr",
        "winhttp.dll": b"doorstop",
    }
    archive = bundle / "bepinex-runtime.zip"
    if not include_config:
        files.pop("BepInEx/config/BepInEx.cfg")
    with zipfile.ZipFile(archive, "w") as output:
        for relative, content in files.items():
            output.writestr(relative, content)
    bridge = b"read-only bridge"
    (bundle / "LC2CombatBridge.dll").write_bytes(bridge)
    manifest = {
        "schema_version": 1,
        "runtime_archive": {
            "filename": archive.name,
            "size_bytes": archive.stat().st_size,
            "sha256": hashlib.sha256(archive.read_bytes()).hexdigest().upper(),
        },
        "runtime_files": [
            {"path": path, "size_bytes": len(content), "sha256": sha256(content)}
            for path, content in files.items()
        ],
        "required_paths": list(files),
        "bridge": {
            "filename": "LC2CombatBridge.dll",
            "target": "BepInEx/plugins/LC2CombatBridge/LC2CombatBridge.dll",
            "size_bytes": len(bridge),
            "sha256": sha256(bridge),
        },
    }
    manifest_path = root / "manifest.json"
    if not include_config:
        manifest["configuration"] = {
            "path": "BepInEx/config/BepInEx.cfg",
            "fresh_console_enabled": False,
            "fresh_unity_base_libraries_source": "https://unity.bepinex.dev/libraries/{VERSION}.zip",
        }
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    return manifest_path, bundle, files


class RuntimeSetupTests(unittest.TestCase):
    def test_startup_unstripped_unity_dlls_are_preserved_without_framework_update_loop(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest, bundle, _ = runtime_fixture(root)
            game = root / "game/LostCastle2.exe"
            game.parent.mkdir(); game.write_bytes(b"game")
            manager = RuntimeSetupManager(manifest, bundle, lambda: game)
            self.assertTrue(manager.install().ready)
            generated = game.parent / "BepInEx/unity-libs/UnityEngine.CoreModule.dll"
            generated.write_bytes(b"BepInEx startup unstripped library")
            self.assertTrue(manager.status().ready)
            self.assertFalse(manager.needs_framework_update())
            self.assertTrue(manager.install().ready)
            self.assertEqual(generated.read_bytes(), b"BepInEx startup unstripped library")
            core = game.parent / "BepInEx/core/BepInEx.Core.dll"
            core.write_bytes(b"different framework core")
            self.assertTrue(manager.needs_framework_update())
            with self.assertRaises(RuntimeSetupConflict):
                manager.install()
            self.assertEqual(generated.read_bytes(), b"BepInEx startup unstripped library")
    def test_feature_component_is_prevalidated_and_installed_independently(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest, bundle, _ = runtime_fixture(root)
            data = b"project-owned feature fixture"
            payload = json.loads(manifest.read_text(encoding="utf-8"))
            payload["features"] = {"filename": "LC2ToolboxFeatures.dll", "target": "BepInEx/plugins/LC2ToolboxFeatures/LC2ToolboxFeatures.dll", "size_bytes": len(data), "sha256": sha256(data)}
            manifest.write_text(json.dumps(payload), encoding="utf-8")
            game = root / "game/LostCastle2.exe"
            game.parent.mkdir(); game.write_bytes(b"game")
            manager = RuntimeSetupManager(manifest, bundle, lambda: game)
            for source in (None, b"wrong feature bytes"):
                if source is not None:
                    (bundle / "LC2ToolboxFeatures.dll").write_bytes(source)
                with self.assertRaises(RuntimeSetupError):
                    manager.install()
                self.assertEqual(list(game.parent.iterdir()), [game])
            (bundle / "LC2ToolboxFeatures.dll").write_bytes(data)
            self.assertTrue(manager.install().ready)
            target = game.parent / payload["features"]["target"]
            self.assertEqual(target.read_bytes(), data)
            target.write_bytes(b"old component")
            self.assertEqual(manager.status().state, "features_update")
            self.assertFalse(manager.needs_framework_update())
            self.assertTrue(manager.install().ready)
            self.assertEqual(target.read_bytes(), data)

    def test_selected_runtime_update_preserves_plugins_and_custom_configuration(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest, bundle, files = runtime_fixture(root)
            game = root / "game/LostCastle2.exe"
            game.parent.mkdir(); game.write_bytes(b"game")
            originals = {
                "BepInEx/core/BepInEx.Core.dll": b"other core",
                "BepInEx/core/old-loader.dll": b"obsolete loader",
                "BepInEx/interop/old-game.dll": b"generated old interop",
                "BepInEx/cache/old.cache": b"generated old cache",
                "dotnet/old-runtime.dll": b"old clr",
                "BepInEx/config/BepInEx.cfg": b"[Logging.Console]\nEnabled = true\n\n[IL2CPP]\nCustom = keep\n",
                "BepInEx/plugins/own/keep.dll": b"user plugin",
                "BepInEx/config/own.cfg": b"user configuration",
                "BepInEx/patchers/custom.dll": b"user patcher",
            }
            for relative, content in originals.items():
                target = game.parent / relative
                target.parent.mkdir(parents=True, exist_ok=True); target.write_bytes(content)
            manager = RuntimeSetupManager(manifest, bundle, lambda: game, backup_root=root / "backups")
            self.assertTrue(manager.install(replace_existing=True).ready)
            for relative, content in files.items():
                if relative != "BepInEx/config/BepInEx.cfg":
                    self.assertEqual((game.parent / relative).read_bytes(), content)
            for relative in ("BepInEx/core/old-loader.dll", "BepInEx/interop/old-game.dll", "BepInEx/cache/old.cache", "dotnet/old-runtime.dll"):
                self.assertFalse((game.parent / relative).exists())
                self.assertEqual((manager.last_backup_path / "original" / relative).read_bytes(), originals[relative])
            for relative in ("BepInEx/plugins/own/keep.dll", "BepInEx/config/own.cfg", "BepInEx/patchers/custom.dll"):
                self.assertEqual((game.parent / relative).read_bytes(), originals[relative])
            config = (game.parent / "BepInEx/config/BepInEx.cfg").read_text(encoding="utf-8")
            self.assertIn("Custom = keep", config)
            self.assertFalse(console_is_enabled(config))
            receipt = json.loads((manager.last_backup_path / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(receipt["state"], "complete")

    def test_runtime_update_write_failure_restores_exact_originals(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest, bundle, _ = runtime_fixture(root)
            game = root / "game/LostCastle2.exe"
            game.parent.mkdir(); game.write_bytes(b"game")
            old = game.parent / "BepInEx/core/BepInEx.Core.dll"
            old.parent.mkdir(parents=True); old.write_bytes(b"other core")
            stale = old.parent / "obsolete.dll"; stale.write_bytes(b"old loader")
            manager = RuntimeSetupManager(manifest, bundle, lambda: game, backup_root=root / "backups")
            writer = manager._write_atomic
            failed = False
            def fail_once(target: Path, content: bytes) -> None:
                nonlocal failed
                if target.name == "winhttp.dll" and not failed:
                    failed = True
                    raise OSError("simulated permission failure")
                writer(target, content)
            with patch.object(manager, "_write_atomic", side_effect=fail_once):
                with self.assertRaisesRegex(RuntimeSetupError, "已恢复原文件"):
                    manager.install(replace_existing=True)
            self.assertEqual(old.read_bytes(), b"other core")
            self.assertEqual(stale.read_bytes(), b"old loader")
            self.assertFalse((game.parent / "winhttp.dll").exists())
            self.assertFalse((game.parent / ".doorstop_version").exists())
            receipt = json.loads((manager.last_backup_path / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(receipt["state"], "rolled_back")

    def test_runtime_update_requires_two_stopped_observations(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest, bundle, _ = runtime_fixture(root)
            game = root / "game/LostCastle2.exe"
            game.parent.mkdir(); game.write_bytes(b"game")
            observations = iter((False, True))
            manager = RuntimeSetupManager(manifest, bundle, lambda: game, game_running_provider=lambda _path: next(observations))
            with self.assertRaises(RuntimeSetupGameRunning):
                manager.install(replace_existing=True)
            self.assertEqual(list(game.parent.iterdir()), [game])

    def test_runtime_update_rejects_linked_core_without_mutation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest, bundle, _ = runtime_fixture(root)
            game = root / "game/LostCastle2.exe"
            game.parent.mkdir(); game.write_bytes(b"game")
            outside = root / "outside"; outside.mkdir()
            untouched = outside / "keep.dll"; untouched.write_bytes(b"keep")
            bepinex = game.parent / "BepInEx"; bepinex.mkdir()
            try:
                (bepinex / "core").symlink_to(outside, target_is_directory=True)
            except OSError:
                if os.name != "nt":
                    self.skipTest("Directory links unavailable in this host")
                link_path = str(bepinex / "core").replace("'", "''")
                target_path = str(outside).replace("'", "''")
                result = subprocess.run([
                    "C:/Program Files/PowerShell/7/pwsh.exe", "-NoProfile", "-NonInteractive", "-Command",
                    f"New-Item -ItemType Junction -Path '{link_path}' -Target '{target_path}' | Out-Null",
                ], capture_output=True, timeout=10)
                self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
            manager = RuntimeSetupManager(manifest, bundle, lambda: game)
            with self.assertRaises(RuntimeSetupConflict):
                manager.install(replace_existing=True)
            self.assertEqual(untouched.read_bytes(), b"keep")
            self.assertFalse((game.parent / "winhttp.dll").exists())

    def test_invalid_generated_configuration_is_rejected_without_writes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest, bundle, _ = runtime_fixture(root, include_config=False)
            original = json.loads(manifest.read_text(encoding="utf-8"))
            for key, value in (("path", "../outside.cfg"), ("fresh_console_enabled", True), ("fresh_unity_base_libraries_source", "https://example.test/library.zip\nEnabled = true")):
                with self.subTest(key=key):
                    payload = json.loads(json.dumps(original))
                    payload["configuration"][key] = value
                    manifest.write_text(json.dumps(payload), encoding="utf-8")
                    with self.assertRaises(RuntimeSetupError):
                        RuntimeSetupManager(manifest, bundle, lambda: None)
            self.assertFalse((root / "outside.cfg").exists())

    def test_public_runtime_creates_declared_config_and_requires_it_for_ready(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest, bundle, _ = runtime_fixture(root, include_config=False)
            game = root / "game/LostCastle2.exe"
            game.parent.mkdir(); game.write_bytes(b"game")
            manager = RuntimeSetupManager(manifest, bundle, lambda: game)
            self.assertTrue(manager.install().ready)
            config = game.parent / "BepInEx/config/BepInEx.cfg"
            self.assertTrue(config.is_file())
            text = config.read_text(encoding="utf-8")
            self.assertFalse(console_is_enabled(text))
            self.assertIn("[IL2CPP]\nUnityBaseLibrariesSource = https://unity.bepinex.dev/libraries/{VERSION}.zip", text)
            self.assertTrue(manager.install().ready)
            self.assertEqual(config.read_text(encoding="utf-8"), text)
            config.unlink()
            self.assertEqual(manager.status().state, "needs_configuration")

    def test_public_runtime_preserves_existing_settings_and_backs_up_console_change(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest, bundle, _ = runtime_fixture(root, include_config=False)
            game = root / "game/LostCastle2.exe"
            game.parent.mkdir(); game.write_bytes(b"game")
            config = game.parent / "BepInEx/config/BepInEx.cfg"
            config.parent.mkdir(parents=True)
            original = "[Logging.Console]\nEnabled = true\n\n[IL2CPP]\nUnityBaseLibrariesSource = custom.zip\n\n[Logging.Disk]\nEnabled = true\nCustom = keep\n"
            config.write_text(original, encoding="utf-8")
            manager = RuntimeSetupManager(manifest, bundle, lambda: game, backup_root=root / "backups")
            self.assertTrue(manager.install().ready)
            text = config.read_text(encoding="utf-8")
            self.assertEqual(text, original.replace("Enabled = true", "Enabled = false", 1))
            backups = list((root / "backups").glob("BepInEx.cfg.*.bak"))
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0].read_text(encoding="utf-8"), original)

    def test_public_unreadable_configuration_blocks_before_runtime_writes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest, bundle, _ = runtime_fixture(root, include_config=False)
            game = root / "game/LostCastle2.exe"
            game.parent.mkdir(); game.write_bytes(b"game")
            config = game.parent / "BepInEx/config/BepInEx.cfg"
            config.parent.mkdir(parents=True); config.write_bytes(b"\xff")
            manager = RuntimeSetupManager(manifest, bundle, lambda: game)
            with self.assertRaises(RuntimeSetupConflict):
                manager.install()
            self.assertFalse((game.parent / "winhttp.dll").exists())
            self.assertEqual(config.read_bytes(), b"\xff")

    def test_console_missing_key_is_inserted_in_its_own_section(self) -> None:
        text = disable_console("[Logging.Console]\n# keep\n[Logging.Disk]\nEnabled = true\n")
        self.assertFalse(console_is_enabled(text))
        self.assertIn("[Logging.Disk]\nEnabled = true", text)

    def test_fresh_game_gets_only_runtime_and_read_only_bridge(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            manifest, bundle, _files = runtime_fixture(root)
            game = root / "game"
            game.mkdir()
            game_exe = game / "LostCastle2.exe"
            game_exe.write_bytes(b"game")
            unrelated = game / "BepInEx" / "plugins" / "existing" / "keep.dll"
            unrelated.parent.mkdir(parents=True)
            unrelated.write_bytes(b"keep")
            manager = RuntimeSetupManager(
                manifest,
                bundle,
                lambda: game_exe,
                backup_root=root / "backups",
            )

            self.assertEqual(manager.status().state, "missing")
            manager.verify_bundle()
            self.assertTrue(manager.install().ready)
            self.assertTrue(manager.status().ready)
            self.assertTrue(unrelated.is_file())
            self.assertTrue(
                (game / "BepInEx/plugins/LC2CombatBridge/LC2CombatBridge.dll").is_file()
            )
            self.assertFalse(
                console_is_enabled(
                    (game / "BepInEx/config/BepInEx.cfg").read_text(encoding="utf-8")
                )
            )
            plugin_files = {
                path.relative_to(game / "BepInEx/plugins").as_posix()
                for path in (game / "BepInEx/plugins").rglob("*")
                if path.is_file()
            }
            self.assertEqual(
                plugin_files,
                {"existing/keep.dll", "LC2CombatBridge/LC2CombatBridge.dll"},
            )
            self.assertTrue(manager.install().ready)

    def test_existing_config_is_backed_up_and_only_console_is_disabled(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            manifest, bundle, _files = runtime_fixture(root)
            game = root / "game"
            game.mkdir()
            game_exe = game / "LostCastle2.exe"
            game_exe.write_bytes(b"game")
            config = game / "BepInEx/config/BepInEx.cfg"
            config.parent.mkdir(parents=True)
            config.write_text(
                "[Logging.Console]\nEnabled = true\n\n"
                "[Logging.Disk]\nEnabled = true\nCustom = keep\n",
                encoding="utf-8",
            )
            backups = root / "backups"
            manager = RuntimeSetupManager(
                manifest, bundle, lambda: game_exe, backup_root=backups
            )

            manager.install()

            updated = config.read_text(encoding="utf-8")
            self.assertFalse(console_is_enabled(updated))
            self.assertIn("[Logging.Disk]\nEnabled = true\nCustom = keep", updated)
            self.assertEqual(len(list(backups.glob("BepInEx.cfg.*.bak"))), 1)

    def test_conflicting_core_fails_before_writing_any_runtime_file(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            manifest, bundle, _files = runtime_fixture(root)
            game = root / "game"
            game.mkdir()
            game_exe = game / "LostCastle2.exe"
            game_exe.write_bytes(b"game")
            conflict = game / "BepInEx/core/BepInEx.Core.dll"
            conflict.parent.mkdir(parents=True)
            conflict.write_bytes(b"different")
            manager = RuntimeSetupManager(manifest, bundle, lambda: game_exe)

            with self.assertRaises(RuntimeSetupConflict):
                manager.install()

            self.assertEqual(conflict.read_bytes(), b"different")
            self.assertFalse((game / "winhttp.dll").exists())
            self.assertFalse(
                (game / "BepInEx/plugins/LC2CombatBridge/LC2CombatBridge.dll").exists()
            )

    def test_running_game_blocks_setup_without_writes(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            manifest, bundle, _files = runtime_fixture(root)
            game = root / "game"
            game.mkdir()
            game_exe = game / "LostCastle2.exe"
            game_exe.write_bytes(b"game")
            manager = RuntimeSetupManager(
                manifest,
                bundle,
                lambda: game_exe,
                game_running_provider=lambda path: path == game_exe.resolve(),
            )

            with self.assertRaises(RuntimeSetupGameRunning):
                manager.install()
            self.assertEqual(list(game.iterdir()), [game_exe])

    def test_console_edit_does_not_change_disk_logging_section(self) -> None:
        original = (
            "[Logging.Console]\nEnabled = true\n\n"
            "[Logging.Disk]\nEnabled = true\n"
        )
        updated = disable_console(original)
        self.assertFalse(console_is_enabled(updated))
        self.assertIn("[Logging.Disk]\nEnabled = true", updated)

    def test_real_bundle_contains_no_plugins_cache_or_debug_probe(self) -> None:
        manifest = json.loads(
            (PROJECT_ROOT / "assets/lc2_runtime_manifest.json").read_text(
                encoding="utf-8"
            )
        )
        paths = [entry["path"] for entry in manifest["runtime_files"]]
        folded = [path.casefold() for path in paths]
        self.assertFalse(any(path.startswith("bepinex/plugins/") for path in folded))
        self.assertFalse(any(path.startswith("bepinex/cache/") for path in folded))
        self.assertFalse(any("damageprobe" in path or "maxplayers" in path for path in folded))
        self.assertEqual(
            manifest["bridge"]["sha256"],
            "CD36897B2FA5EC7518AAD602B7BF5EDB9A406E7C4230FFC7381B9EA4FE5D6083",
        )
        self.assertEqual(manifest["bridge"]["size_bytes"], 104448)
        self.assertIn("BepInEx 6.0.0-be.791", manifest["runtime_version"])
        self.assertIn("LC2CombatBridge 2.0.0", manifest["runtime_version"])
        self.assertIn("LC2ToolboxFeatures 2.0.1", manifest["runtime_version"])
        self.assertEqual(
            manifest["features"]["sha256"],
            "883B776D55FBD4FB5D8E2BEE0717115899932A57A88F73D09095FBCACAB9D3D3",
        )
        self.assertEqual(manifest["features"]["size_bytes"], 118784)
        self.assertEqual(manifest["features"]["version"], "2.0.1")
        self.assertEqual(manifest["unity_version"], "6000.3.23")

    def test_utf8_bom_manifest_and_missing_non_required_file_and_status_conflict_handling(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest, bundle, _ = runtime_fixture(root)
            # Add UTF-8 BOM + add an extra non-required runtime file
            raw = json.loads(manifest.read_text(encoding="utf-8"))
            raw["required_paths"] = [p for p in raw["required_paths"] if p != "dotnet/coreclr.dll"]
            manifest.write_bytes(b"\xef\xbb\xbf" + json.dumps(raw).encode("utf-8"))
            game = root / "game/LostCastle2.exe"
            game.parent.mkdir(); game.write_bytes(b"game")
            manager = RuntimeSetupManager(manifest, bundle, lambda: game)
            self.assertTrue(manager.install().ready)
            # Removing a non-required runtime file must NOT stay "ready" (H-04)
            (game.parent / "dotnet/coreclr.dll").unlink()
            status = manager.status()
            self.assertEqual(status.state, "missing")
            self.assertIn("dotnet/coreclr.dll", status.detail)

            # Child symlink inside BepInEx returns conflict status instead of raising (H-03)
            outside = root / "outside"; outside.mkdir()
            core_dir = game.parent / "BepInEx/core"
            import shutil as _shutil
            _shutil.rmtree(core_dir)
            try:
                core_dir.symlink_to(outside, target_is_directory=True)
            except OSError:
                if os.name == "nt":
                    subprocess.run([
                        "C:/Program Files/PowerShell/7/pwsh.exe", "-NoProfile", "-NonInteractive", "-Command",
                        f"New-Item -ItemType Junction -Path '{str(core_dir).replace(chr(39), chr(39)*2)}' -Target '{str(outside).replace(chr(39), chr(39)*2)}' | Out-Null",
                    ], capture_output=True, timeout=10, check=True)
                else:
                    self.skipTest("Symlinks unavailable")
            conflict_status = manager.status()
            self.assertEqual(conflict_status.state, "conflict")

    def test_junctioned_steam_library_parent_is_allowed_while_child_links_stay_blocked(self) -> None:
        if os.name != "nt":
            self.skipTest("Windows junction test")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest, bundle, _ = runtime_fixture(root)
            real_lib = root / "real_steam_lib" / "Lost Castle 2"
            real_lib.mkdir(parents=True)
            (real_lib / "LostCastle2.exe").write_bytes(b"game")
            linked_lib = root / "linked_steam_lib"
            result = subprocess.run([
                "C:/Program Files/PowerShell/7/pwsh.exe", "-NoProfile", "-NonInteractive", "-Command",
                f"New-Item -ItemType Junction -Path '{str(linked_lib).replace(chr(39), chr(39)*2)}' -Target '{str(root / 'real_steam_lib').replace(chr(39), chr(39)*2)}' | Out-Null",
            ], capture_output=True, timeout=10)
            if result.returncode != 0:
                self.skipTest("Junction creation unavailable")
            game = linked_lib / "Lost Castle 2" / "LostCastle2.exe"
            manager = RuntimeSetupManager(manifest, bundle, lambda: game)
            self.assertTrue(manager.install().ready)
            self.assertTrue(manager.status().ready)


if __name__ == "__main__":
    unittest.main()
