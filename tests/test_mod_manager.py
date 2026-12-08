from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from pathlib import Path
import tempfile
import unittest

from toolbox.mod_manager import (
    ModCatalog,
    ModConflictError,
    ModDependencyError,
    ModGamePathRequired,
    ModIntegrityError,
    ModManager,
    ModManagerError,
    ModSourceRequired,
    detect_hotkey_conflicts,
)
from toolbox.mod_categories import filter_mods, matches_mod_query
from toolbox.mod_inspector import _bepin_plugin_metadata


PROJECT_ROOT = Path(__file__).resolve().parents[1]
LOCAL_COMMUNITY_PAYLOAD_ROOT = PROJECT_ROOT / "third_party" / "community_mods"
V190_FROZEN = json.loads((PROJECT_ROOT / "tests/fixtures/community_mod_1.9.0.json").read_text(encoding="utf-8"))


def catalog_payload(content: bytes) -> dict[str, object]:
    return {
        "schema_version": 2,
        "entries": [
            {
                "id": "fixture-tool",
                "display": {
                    "name": "Fixture Tool",
                    "version": "1.0",
                    "author": "Fixture Author",
                    "summary": "Fixture",
                },
                "operation": {
                    "kind": "external_trainer",
                    "expected_filename": "fixture.exe",
                    "bundled": False,
                },
                "integrity_policy": {
                    "version_note": "fixture version",
                    "author_source": "test fixture",
                    "author_channel": "local",
                    "sha256": hashlib.sha256(content).hexdigest().upper(),
                    "size_bytes": len(content),
                    "signature_status": "unsigned",
                    "risk_level": "high",
                    "capabilities": ["fixture mutation"],
                    "redistribution_status": "test_only",
                },
            }
        ],
    }


def plugin_catalog_payload(content: bytes, archive_content: bytes = b"archive") -> dict[str, object]:
    payload = catalog_payload(content)
    entry = payload["entries"][0]  # type: ignore[index]
    entry["id"] = "fixture-plugin"
    entry["operation"] = {
        "kind": "bepinex_plugin",
        "expected_filename": "fixture.dll",
        "bundled": False,
        "archive_source": {
            "expected_filename": "fixture.7z",
            "member": "fixture.dll",
            "sha256": hashlib.sha256(archive_content).hexdigest().upper(),
            "size_bytes": len(archive_content),
        },
    }
    return payload


class ModManagerTests(unittest.TestCase):
    def require_local_community_payloads(self) -> None:
        if not LOCAL_COMMUNITY_PAYLOAD_ROOT.is_dir():
            self.skipTest("local third-party community payloads are not in source checkout")

    def make_manager(self, root: Path, content: bytes) -> ModManager:
        catalog_path = root / "catalog.json"
        catalog_path.write_text(json.dumps(catalog_payload(content)), encoding="utf-8")
        return ModManager(
            ModCatalog.from_file(catalog_path),
            root / "managed",
            root / "bundled",
        )

    def test_public_catalog_separates_display_operation_and_policy(self) -> None:
        catalog = ModCatalog.from_file(PROJECT_ROOT / "assets" / "mod_catalog.json")
        entry = catalog.get("soul-stone-trainer")
        self.assertEqual(entry.display.author, "恨你不见")
        self.assertEqual(entry.display.version, "1.2")
        self.assertEqual(entry.display.summary, "生成和管理灵魂石")
        self.assertFalse(entry.operation.bundled)
        self.assertFalse(entry.operation.optional_addon_pack)
        self.assertEqual(entry.operation.compat_status, "outdated_1201")
        self.assertTrue(entry.operation.is_outdated)
        self.assertIn("灵魂石工坊", entry.operation.compat_reason)
        self.assertNotIn(
            "soul-stone-trainer",
            [e.mod_id for e in filter_mods(catalog.entries, "", "all", include_outdated=False)],
        )
        self.assertIn(
            "soul-stone-trainer",
            [e.mod_id for e in filter_mods(catalog.entries, "", "all", include_outdated=True)],
        )
        self.assertIn("v5.0", entry.integrity_policy.version_note)
        self.assertIn(
            "author_approved", entry.integrity_policy.redistribution_status
        )
        self.assertEqual(len(entry.integrity_policy.sha256), 64)
        display_json = json.dumps(asdict(entry.display), ensure_ascii=False).casefold()
        self.assertNotIn("frida", display_json)
        self.assertNotIn("sha-256", display_json)
        self.assertNotIn("授权", display_json)
        self.assertNotIn("C:\\", json.dumps(asdict(entry), ensure_ascii=False))
        gold = catalog.get("gold-editor-f5")
        self.assertEqual(gold.display.author, "刺心")
        self.assertIn("按 F5", gold.display.usage_hint)
        self.assertEqual(gold.operation.kind, "bepinex_plugin")
        self.assertTrue(gold.operation.bundled)
        self.assertFalse(gold.operation.launchable)
        self.assertTrue(gold.operation.requires_game_launch)
        self.assertTrue(gold.operation.has_game_panel)
        self.assertEqual(gold.operation.panel_hotkey, "F5")
        self.assertEqual(gold.operation.archive_source.member, "LC2GoldFree.dll")

    def test_catalog_rejects_internal_details_in_display_copy(self) -> None:
        payload = catalog_payload(b"x")
        payload["entries"][0]["display"]["summary"] = "Uses Frida injection"  # type: ignore[index]
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "catalog.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaises(ModManagerError):
                ModCatalog.from_file(path)

    def test_catalog_rejects_internal_details_in_usage_hint(self) -> None:
        payload = catalog_payload(b"x")
        payload["entries"][0]["display"]["usage_hint"] = "Uses Frida injection"  # type: ignore[index]
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "catalog.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaises(ModManagerError):
                ModCatalog.from_file(path)

    def test_panel_hotkey_must_be_supported_and_declared_as_a_hotkey(self) -> None:
        payload = plugin_catalog_payload(b"fixture")
        operation = payload["entries"][0]["operation"]  # type: ignore[index]
        operation["hotkeys"] = ["INS"]
        operation["panel_hotkey"] = "Insert"
        parsed = ModCatalog.from_payload(payload).entries[0]
        self.assertEqual(parsed.operation.panel_hotkey, "INS")

        operation["panel_hotkey"] = "F13"
        with self.assertRaises(ModManagerError):
            ModCatalog.from_payload(payload)

        operation["panel_hotkey"] = "F6"
        with self.assertRaises(ModManagerError):
            ModCatalog.from_payload(payload)

        operation["hotkeys"] = ["CTRL+CTRL+F5"]
        operation["panel_hotkey"] = "CTRL+CTRL+F5"
        with self.assertRaises(ModManagerError):
            ModCatalog.from_payload(payload)

    def test_bundled_gold_editor_build_contract_matches_catalog(self) -> None:
        catalog = ModCatalog.from_file(PROJECT_ROOT / "assets" / "mod_catalog.json")
        gold = catalog.get("gold-editor-f5")
        build_source = (PROJECT_ROOT / "build.ps1").read_text(encoding="utf-8")

        self.assertTrue(gold.operation.bundled)
        self.assertIn("third_party\\LC2GoldFree.dll", build_source)
        self.assertIn(gold.integrity_policy.sha256, build_source)
        self.assertIn('$goldEditorPath;third_party', build_source)

    def test_regular_ui_copy_does_not_expose_internal_mod_metadata(self) -> None:
        visible_sources = (
            PROJECT_ROOT / "toolbox" / "app_shell.py",
            PROJECT_ROOT / "package_assets" / "使用说明.txt",
        )
        forbidden = (
            "frida",
            "注入",
            "未签名",
            "sha-256",
            "授权来源",
            "再分发",
            "无遥测",
            "无账号",
        )
        for source in visible_sources:
            text = source.read_text(encoding="utf-8").casefold()
            for term in forbidden:
                self.assertNotIn(term, text, f"{term!r} leaked into {source.name}")

    def test_user_supplied_file_is_verified_copied_and_removed_without_touching_original(self) -> None:
        content = b"fixture executable bytes"
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "download.exe"
            source.write_bytes(content)
            manager = self.make_manager(root, content)
            with self.assertRaises(ModSourceRequired):
                manager.install("fixture-tool")
            target = manager.install("fixture-tool", source)
            self.assertTrue(target.is_file())
            self.assertTrue(manager.status("fixture-tool").installed)
            self.assertTrue(manager.uninstall("fixture-tool"))
            self.assertTrue(source.is_file())
            self.assertFalse(target.exists())

    def test_wrong_source_fails_closed_but_exact_managed_leaf_remains_removable(self) -> None:
        content = b"known content"
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "download.exe"
            source.write_bytes(b"wrong content")
            manager = self.make_manager(root, content)
            with self.assertRaises(ModIntegrityError):
                manager.install("fixture-tool", source)
            source.write_bytes(content)
            target = manager.install("fixture-tool", source)
            target.write_bytes(b"tampered")
            self.assertEqual(manager.status("fixture-tool").state, "integrity_error")
            self.assertTrue(manager.uninstall("fixture-tool"))
            self.assertFalse(target.exists())

    def test_bundled_source_configures_without_a_file_picker(self) -> None:
        content = b"bundled fixture"
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            payload = catalog_payload(content)
            payload["entries"][0]["operation"]["bundled"] = True  # type: ignore[index]
            catalog_path = root / "catalog.json"
            catalog_path.write_text(json.dumps(payload), encoding="utf-8")
            bundled = root / "bundled"
            bundled.mkdir()
            (bundled / "fixture.exe").write_bytes(content)
            manager = ModManager(
                ModCatalog.from_file(catalog_path),
                root / "managed",
                bundled,
            )
            target = manager.install("fixture-tool")
            self.assertTrue(target.is_file())
            self.assertTrue(manager.status("fixture-tool").installed)

    def test_catalog_rejects_path_traversal(self) -> None:
        payload = catalog_payload(b"x")
        payload["entries"][0]["operation"]["expected_filename"] = "../outside.exe"  # type: ignore[index]
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "catalog.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaises(ModManagerError):
                ModCatalog.from_file(path)

    def test_catalog_rejects_archive_member_path_traversal(self) -> None:
        payload = plugin_catalog_payload(b"plugin")
        payload["entries"][0]["operation"]["archive_source"]["member"] = "../fixture.dll"  # type: ignore[index]
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "catalog.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaises(ModManagerError):
                ModCatalog.from_file(path)

    def test_catalog_accepts_only_safe_distinct_superseded_file_identities(self) -> None:
        current = b"current plugin"
        legacy = b"legacy plugin"
        payload = plugin_catalog_payload(current)
        operation = payload["entries"][0]["operation"]  # type: ignore[index]
        operation["superseded_files"] = [
            {
                "path": "legacy/fixture-v1.dll",
                "sha256": hashlib.sha256(legacy).hexdigest().upper(),
                "size_bytes": len(legacy),
            }
        ]
        descriptor = ModCatalog.from_payload(payload).entries[0]
        self.assertEqual(
            descriptor.operation.superseded_files[0].path,
            "legacy/fixture-v1.dll",
        )

        for unsafe in (
            "../fixture-v1.dll",
            "/fixture-v1.dll",
            "C:/fixture-v1.dll",
            r"\\server\fixture-v1.dll",
            "legacy//fixture-v1.dll",
        ):
            with self.subTest(unsafe=unsafe):
                invalid = json.loads(json.dumps(payload))
                invalid["entries"][0]["operation"]["superseded_files"][0][
                    "path"
                ] = unsafe
                with self.assertRaises(ModManagerError):
                    ModCatalog.from_payload(invalid)

        overlapping = json.loads(json.dumps(payload))
        overlapping["entries"][0]["operation"]["superseded_files"][0]["path"] = (
            "fixture.dll"
        )
        # A hash-bound previous version may keep its filename during an upgrade.
        self.assertEqual(ModCatalog.from_payload(overlapping).entries[0].operation.superseded_files[0].path, "fixture.dll")
        overlapping["entries"][0]["operation"]["superseded_files"][0]["sha256"] = hashlib.sha256(current).hexdigest().upper()
        with self.assertRaises(ModManagerError):
            ModCatalog.from_payload(overlapping)

        duplicate = json.loads(json.dumps(payload))
        duplicate_spec = duplicate["entries"][0]["operation"]["superseded_files"][0]
        duplicate["entries"][0]["operation"]["superseded_files"].append(
            dict(duplicate_spec)
        )
        with self.assertRaises(ModManagerError):
            ModCatalog.from_payload(duplicate)

    def test_bepinex_plugin_installs_and_uninstalls_only_owned_leaf(self) -> None:
        content = b"fixture plugin bytes"
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            game_root = root / "game"
            game_exe = game_root / "LostCastle2.exe"
            plugins_root = game_root / "BepInEx" / "plugins"
            plugins_root.mkdir(parents=True)
            game_exe.write_bytes(b"game")
            sibling = plugins_root / "another-mod" / "keep.dll"
            sibling.parent.mkdir()
            sibling.write_bytes(b"keep")
            source = root / "fixture.dll"
            source.write_bytes(content)
            catalog_path = root / "catalog.json"
            catalog_path.write_text(
                json.dumps(plugin_catalog_payload(content)), encoding="utf-8"
            )
            manager = ModManager(
                ModCatalog.from_file(catalog_path),
                root / "managed",
                root / "bundled",
                game_exe_provider=lambda: game_exe,
            )

            target = manager.install("fixture-plugin", source)
            self.assertTrue(target.samefile(plugins_root / "fixture-plugin" / "fixture.dll"))
            self.assertTrue(manager.status("fixture-plugin").installed)
            with self.assertRaises(ModManagerError):
                manager.launch("fixture-plugin")
            self.assertTrue(manager.uninstall("fixture-plugin"))
            self.assertTrue(sibling.is_file())

    def test_install_and_uninstall_remove_only_exact_superseded_files(self) -> None:
        current = b"current plugin bytes"
        legacy = b"legacy plugin bytes"
        payload = plugin_catalog_payload(current)
        operation = payload["entries"][0]["operation"]  # type: ignore[index]
        operation["superseded_files"] = [
            {
                "path": "legacy/fixture-v1.dll",
                "sha256": hashlib.sha256(legacy).hexdigest().upper(),
                "size_bytes": len(legacy),
            }
        ]
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            game = root / "game"
            plugins = game / "BepInEx" / "plugins"
            plugins.mkdir(parents=True)
            game_exe = game / "LostCastle2.exe"
            game_exe.write_bytes(b"game")
            source = root / "fixture.dll"
            source.write_bytes(current)
            target_dir = plugins / "fixture-plugin"
            legacy_path = target_dir / "legacy" / "fixture-v1.dll"
            legacy_path.parent.mkdir(parents=True)
            legacy_path.write_bytes(legacy)
            unknown = target_dir / "keep.user"
            unknown.write_bytes(b"keep")
            manager = ModManager(
                ModCatalog.from_payload(payload),
                root / "managed",
                root / "bundled",
                game_exe_provider=lambda: game_exe,
            )

            self.assertEqual(manager.status("fixture-plugin").state, "integrity_error")
            current_path = manager.install("fixture-plugin", source)
            self.assertTrue(current_path.is_file())
            self.assertFalse(legacy_path.exists())
            self.assertFalse(legacy_path.parent.exists())
            self.assertTrue(unknown.is_file())
            self.assertTrue(manager.status("fixture-plugin").installed)

            legacy_path.parent.mkdir(parents=True)
            legacy_path.write_bytes(legacy)
            self.assertEqual(manager.status("fixture-plugin").state, "integrity_error")
            self.assertTrue(manager.uninstall("fixture-plugin"))
            self.assertFalse(current_path.exists())
            self.assertFalse(legacy_path.exists())
            self.assertTrue(unknown.is_file())
            self.assertEqual(manager.status("fixture-plugin").state, "not_installed")

            legacy_path.parent.mkdir(parents=True)
            legacy_path.write_bytes(legacy)
            self.assertTrue(manager.uninstall("fixture-plugin"))
            self.assertFalse(legacy_path.exists())
            self.assertTrue(unknown.is_file())
            self.assertEqual(manager.status("fixture-plugin").state, "not_installed")

    def test_modified_or_non_file_superseded_targets_are_preserved(self) -> None:
        current = b"current plugin bytes"
        legacy = b"legacy plugin bytes"
        payload = plugin_catalog_payload(current)
        operation = payload["entries"][0]["operation"]  # type: ignore[index]
        operation["superseded_files"] = [
            {
                "path": "fixture-v1.dll",
                "sha256": hashlib.sha256(legacy).hexdigest().upper(),
                "size_bytes": len(legacy),
            },
            {
                "path": "legacy-folder",
                "sha256": hashlib.sha256(b"not a directory").hexdigest().upper(),
                "size_bytes": len(b"not a directory"),
            },
        ]
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            game = root / "game"
            plugins = game / "BepInEx" / "plugins"
            plugins.mkdir(parents=True)
            game_exe = game / "LostCastle2.exe"
            game_exe.write_bytes(b"game")
            source = root / "fixture.dll"
            source.write_bytes(current)
            target_dir = plugins / "fixture-plugin"
            target_dir.mkdir()
            modified = target_dir / "fixture-v1.dll"
            modified.write_bytes(b"changed plugin bytes")
            non_file = target_dir / "legacy-folder"
            non_file.mkdir()
            manager = ModManager(
                ModCatalog.from_payload(payload),
                root / "managed",
                root / "bundled",
                game_exe_provider=lambda: game_exe,
            )

            current_path = manager.install("fixture-plugin", source)
            self.assertTrue(current_path.is_file())
            self.assertEqual(modified.read_bytes(), b"changed plugin bytes")
            self.assertTrue(non_file.is_dir())
            self.assertEqual(manager.status("fixture-plugin").state, "integrity_error")
            self.assertTrue(manager.uninstall("fixture-plugin"))
            self.assertEqual(modified.read_bytes(), b"changed plugin bytes")
            self.assertTrue(non_file.is_dir())
            self.assertEqual(manager.status("fixture-plugin").state, "integrity_error")

    def test_bepinex_plugin_requires_game_and_bepinex(self) -> None:
        content = b"fixture plugin bytes"
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            catalog_path = root / "catalog.json"
            catalog_path.write_text(
                json.dumps(plugin_catalog_payload(content)), encoding="utf-8"
            )
            manager = ModManager(
                ModCatalog.from_file(catalog_path),
                root / "managed",
                root / "bundled",
            )
            self.assertEqual(
                manager.status("fixture-plugin").state,
                "game_not_configured",
            )
            with self.assertRaises(ModGamePathRequired):
                manager.install("fixture-plugin", root / "fixture.dll")

    def test_verified_archive_materializes_exact_plugin_dll(self) -> None:
        content = b"fixture plugin bytes"
        archive_content = b"known archive bytes"
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            game_root = root / "game"
            game_exe = game_root / "LostCastle2.exe"
            (game_root / "BepInEx" / "plugins").mkdir(parents=True)
            game_exe.write_bytes(b"game")
            archive = root / "renamed.7z"
            archive.write_bytes(archive_content)
            catalog_path = root / "catalog.json"
            catalog_path.write_text(
                json.dumps(plugin_catalog_payload(content, archive_content)),
                encoding="utf-8",
            )
            manager = ModManager(
                ModCatalog.from_file(catalog_path),
                root / "managed",
                root / "bundled",
                game_exe_provider=lambda: game_exe,
            )
            manager._extract_archive_member = lambda _path, _member: content  # type: ignore[method-assign]
            target = manager.install("fixture-plugin", archive)
            self.assertEqual(target.read_bytes(), content)

            archive.write_bytes(b"wrong archive")
            with self.assertRaises(ModIntegrityError):
                manager.install("fixture-plugin", archive)

    def test_community_catalog_payloads_are_complete_and_hash_bound(self) -> None:
        catalog = ModCatalog.from_file(
            PROJECT_ROOT / "assets" / "community_mod_catalog.json"
        )
        self.assertEqual(len(catalog.entries), 123)
        self.assertEqual(
            sum(len(descriptor.operation.files) for descriptor in catalog.entries),
            129,
        )
        self.assertEqual(
            sum(
                spec.size_bytes
                for descriptor in catalog.entries
                for spec in descriptor.operation.files
            ),
            19_915_725,
        )
        allowed_redist = {
            "maintainer_authorized_public_bundle_2026-09-02",
            "maintainer_selected_for_1.7.7_2026-09-08",
            "maintainer_selected_for_1.7.9_group_2026-09-13",
            "maintainer_selected_for_1.8.0_group_2026-09-15",
            "maintainer_selected_for_1.9.0_group_2026-10-11",
            "maintainer_selected_for_2.0.0_group_2026-12-01",
        }
        self.assertTrue(
            all(
                descriptor.integrity_policy.redistribution_status in allowed_redist
                for descriptor in catalog.entries
            )
        )
        outdated = {
            descriptor.mod_id
            for descriptor in catalog.entries
            if descriptor.operation.compat_status == "outdated_1201"
        }
        self.assertEqual(
            outdated,
            {"demon-invasion", "unified-tools", "monster-treasure", "fire-dragon-synthesis"},
        )
        for mod_id in outdated:
            self.assertTrue(catalog.get(mod_id).operation.compat_reason)
        verified_1201 = {
            descriptor.mod_id
            for descriptor in catalog.entries
            if descriptor.operation.compat_status == "verified_1201"
        }
        self.assertEqual(len(verified_1201), 22)
        for mod_id in (
            "enhancement-plan",
            "treasure-drop-weight",
            "rune-slash-bleed",
            "hex-body-core",
            "hex-body-otherworld",
            "ethereal-toolbox",
            "team-stats",
            "loot-combat-enhancement",
            "niya-summon",
        ):
            self.assertIn(mod_id, verified_1201)
            self.assertTrue(catalog.get(mod_id).operation.compat_reason)
        needs_live = {
            descriptor.mod_id
            for descriptor in catalog.entries
            if descriptor.operation.compat_status == "needs_1201_live_test"
        }
        self.assertEqual(needs_live, set())
        # Ensure all 9 upgraded entries retained their historical files in superseded_files
        for upgraded_id in (
            "enhancement-plan",
            "boss-hpbar-steady",
            "lightning-enhance-plate",
            "dual-blades-overhaul",
            "ice-system-enhancement",
            "damage-meter",
            "loot-combat-enhancement",
            "niya-summon",
            "room-prefix",
        ):
            self.assertTrue(
                catalog.get(upgraded_id).operation.superseded_files,
                f"{upgraded_id} must preserve superseded_files",
            )
        self.require_local_community_payloads()
        bundled_root = PROJECT_ROOT / "third_party"
        for descriptor in catalog.entries:
            self.assertTrue(descriptor.operation.files)
            source_root = bundled_root / str(descriptor.operation.bundle_dir)
            for spec in descriptor.operation.files:
                payload = source_root.joinpath(*Path(spec.path).parts)
                self.assertTrue(payload.is_file(), payload)
                self.assertEqual(payload.stat().st_size, spec.size_bytes)
                self.assertEqual(
                    hashlib.sha256(payload.read_bytes()).hexdigest().upper(),
                    spec.sha256,
                )

    def test_new_community_mod_entries_fail_closed_on_traversal_and_tampering(self) -> None:
        catalog_path = PROJECT_ROOT / "assets" / "community_mod_catalog.json"
        raw_catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
        monster_entry = next(
            entry for entry in raw_catalog["entries"] if entry["id"] == "monster-treasure"
        )
        traversal_entry = json.loads(json.dumps(monster_entry, ensure_ascii=False))
        traversal_entry["operation"]["bundle_dir"] = "../community_mods/monster-treasure"
        with self.assertRaises(ModManagerError):
            ModCatalog.from_payload(
                {"schema_version": 2, "entries": [traversal_entry]}
            )

        self.require_local_community_payloads()
        catalog = ModCatalog.from_file(catalog_path)
        for mod_id in (
            "enhancement-plan",
            "lightning-enhance-plate",
            "monster-treasure",
            "nightfall-bow-boost",
            "reinforce-hideyoshi",
            "coil-summon-bobo",
            "thunder-hammer-summon",
            "bobo-staff",
            "inventory-source-panel",
            "niya-summon",
            "hideyoshi-summon",
            "hand-color-white",
            "fire-dragon-enhancement",
            "tornado-greatsword",
            "fire-dragon-synthesis",
            "dual-blades-overhaul",
            "icebound-wand-tuner",
            "unified-tools",
            "master-craftsman-cannon",
            "weapon-picker",
            "dark-matter-black-hole",
            "goblin-cannon-dark-matter",
            "loot-combat-enhancement",
            *V190_FROZEN["new_ids"],
        ):
            with self.subTest(mod_id=mod_id), tempfile.TemporaryDirectory() as temp_dir:
                root = Path(temp_dir)
                game = root / "game"
                (game / "BepInEx" / "plugins").mkdir(parents=True)
                game_exe = game / "LostCastle2.exe"
                game_exe.write_bytes(b"game")
                descriptor = catalog.get(mod_id)
                assert descriptor.operation.bundle_dir is not None
                source_root = PROJECT_ROOT / "third_party" / descriptor.operation.bundle_dir
                bundled_root = root / "bundled"
                for spec in descriptor.operation.files:
                    source = source_root.joinpath(*Path(spec.path).parts)
                    target = bundled_root / descriptor.operation.bundle_dir / Path(spec.path)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(source.read_bytes())
                manager = ModManager(
                    catalog,
                    root / "managed",
                    bundled_root,
                    game_exe_provider=lambda: game_exe,
                )
                manager.install(mod_id)
                self.assertTrue(manager.status(mod_id).installed)
                self.assertTrue(manager.uninstall(mod_id))

                primary = descriptor.operation.files[0]
                tampered = bundled_root / descriptor.operation.bundle_dir / Path(primary.path)
                tampered.write_bytes(tampered.read_bytes() + b"tampered")
                with self.assertRaises(ModIntegrityError):
                    manager.install(mod_id)

    def test_community_plugin_guids_are_present_unique_and_refreshed(self) -> None:
        self.require_local_community_payloads()
        catalog = ModCatalog.from_file(
            PROJECT_ROOT / "assets" / "community_mod_catalog.json"
        )
        metadata_by_id: dict[str, tuple[str, str, str]] = {}
        ids_by_guid: dict[str, list[str]] = {}
        for descriptor in catalog.entries:
            filename = descriptor.operation.expected_filename
            self.assertTrue(filename.lower().endswith(".dll"), descriptor.mod_id)
            assert descriptor.operation.bundle_dir is not None
            payload = (
                PROJECT_ROOT
                / "third_party"
                / descriptor.operation.bundle_dir
                / filename
            )
            metadata = _bepin_plugin_metadata(payload.read_bytes())
            self.assertIsNotNone(metadata, descriptor.mod_id)
            assert metadata is not None
            metadata_by_id[descriptor.mod_id] = metadata
            ids_by_guid.setdefault(metadata[0].casefold(), []).append(descriptor.mod_id)

        self.assertEqual(len(metadata_by_id), 123)
        self.assertEqual(
            {guid: ids for guid, ids in ids_by_guid.items() if len(ids) > 1},
            {},
        )
        self.assertEqual(
            metadata_by_id["enhancement-plan"],
            ("local.lc2.enhancementplan", "LC2 增强计划", "5.8.0"),
        )
        self.assertEqual(
            metadata_by_id["lightning-enhance-plate"],
            (
                "local.lc2.flowersystemupgradev2.7.11",
                "LC2FlowerSystemUpgradeV2.7.11",
                "2.7.11",
            ),
        )
        self.assertEqual(
            metadata_by_id["hex-body-core"],
            ("local.lc2.gacha.npctest", "海克斯锻体", "0.4.671"),
        )
        self.assertEqual(
            metadata_by_id["monster-treasure"][0],
            "local.lc2.monsterplusmod",
        )
        self.assertEqual(
            metadata_by_id["reaper-summon"][0],
            "local.lc2.reaper",
        )
        self.assertEqual(
            metadata_by_id["thunder-hammer-summon"],
            (
                "local.lc2.phantomlantern028",
                "雷神之锤-愤怒雷精灵",
                "1.5.1",
            ),
        )
        self.assertEqual(
            metadata_by_id["bobo-staff"],
            ("local.lc2.summoncombo", "终始之视·召唤啵啵", "1.9.6"),
        )

    def test_latest_mod_family_versions_and_new_payload_identities_are_frozen(self) -> None:
        catalog = ModCatalog.from_file(
            PROJECT_ROOT / "assets" / "community_mod_catalog.json"
        )
        loot = catalog.get("loot-combat-enhancement")
        staff = catalog.get("staff-skin-swap")
        hide_fx = catalog.get("hide-weapon-fx")

        self.assertEqual(loot.display.version, "2.8.1")
        self.assertEqual(loot.display.author, "rlyons（修改版上传）")
        enhancement = catalog.get("enhancement-plan")
        self.assertEqual(enhancement.display.version, "5.8.0")
        self.assertEqual(enhancement.display.author, "茶橘柚、空容、刺心、木亦")
        self.assertEqual(
            enhancement.operation.expected_filename,
            "LC2EnhancementPlan_v5.8.0.dll",
        )
        self.assertEqual(enhancement.operation.hotkeys, ("F3", "Shift+Q"))
        self.assertEqual(enhancement.operation.panel_hotkey, "F3")
        self.assertIn("Shift+Q", enhancement.display.usage_hint)
        self.assertEqual(
            enhancement.integrity_policy.sha256,
            "EAF34314B7CC2BE01996A336CD0CA34DB024BBF56215D0C574F6FE947100C9C2",
        )
        self.assertEqual(enhancement.integrity_policy.size_bytes, 615_424)
        self.assertEqual(catalog.get("dynamic-hp").display.author, "刺心")
        self.assertEqual(catalog.get("demon-invasion").display.author, "墨河以轩")
        self.assertEqual(staff.display.version, "1.5")
        self.assertEqual(staff.display.author, "兔子王お")
        self.assertEqual(hide_fx.display.version, "1.0")
        self.assertEqual(hide_fx.display.author, "兔子王お")
        self.assertEqual(
            hide_fx.operation.expected_filename,
            "LC2.HideWeaponFX震击环绕球隐藏.dll",
        )
        self.assertEqual(
            hide_fx.integrity_policy.sha256,
            "7A0C082EFE54CFAF7977515A09668EFB01E3CE9C25E22845249FDF1C1291D3E5",
        )
        self.assertIn("自动生效", hide_fx.display.usage_hint)

        live_stats = catalog.get("player-live-stats")
        self.assertEqual(live_stats.display.version, "2.0")
        self.assertEqual(live_stats.display.author, "懒虫桑")
        self.assertEqual(live_stats.operation.expected_filename, "实时数值v2.0.dll")
        self.assertEqual(live_stats.operation.hotkeys, ("F6",))
        self.assertEqual(live_stats.operation.panel_hotkey, "F6")
        self.assertIn("点击玩家名字", live_stats.display.usage_hint)
        self.assertEqual(
            live_stats.integrity_policy.sha256,
            "ED2183DD3DF1A9C7ECB0320D32A766893642A46AE65167E1162A2EB602610194",
        )
        self.assertEqual(len(live_stats.operation.files), 1)

        curse_coin = catalog.get("curse-coin")
        self.assertEqual(curse_coin.display.version, "1.5.0")
        self.assertIn("首个诅咒房", curse_coin.display.summary)
        self.assertIn("每个诅咒房", curse_coin.display.usage_hint)

        damage_meter = catalog.get("damage-meter")
        self.assertEqual(damage_meter.display.version, "1.77")
        self.assertEqual(damage_meter.display.author, "水生凛凛")
        self.assertEqual(
            damage_meter.integrity_policy.sha256,
            "FFE69D14CD10E86AA39C23957847869F6295071E4717752F96EAD4CE6E68A348",
        )
        self.assertIn("联机玩家分列", damage_meter.display.usage_hint)

        duration = catalog.get("evilstone-power-duration")
        self.assertEqual(duration.display.version, "1.5.0")
        self.assertEqual(duration.display.author, "大萝卜鸡")
        self.assertEqual(duration.operation.expected_filename, "EvilStonePowerDuration.dll")
        self.assertEqual(
            duration.integrity_policy.sha256,
            "334A4C3B48E91E74AC6F25576B05CDC4798478DA1DE81A66569D570554B1A099",
        )

        ice_pillar = catalog.get("ice-pillar-enhancement")
        self.assertEqual(ice_pillar.display.version, "1.16.0")
        self.assertEqual(ice_pillar.display.author, "大萝卜鸡")
        self.assertEqual(ice_pillar.operation.expected_filename, "IcePillarCrash.dll")
        self.assertEqual(ice_pillar.operation.hotkeys, ())
        self.assertIsNone(ice_pillar.operation.panel_hotkey)
        self.assertIn("6 增至 12", ice_pillar.display.summary)
        self.assertIn("没有独立设置面板", ice_pillar.display.usage_hint)
        self.assertEqual(
            ice_pillar.integrity_policy.sha256,
            "F4C53E57A87F1F3484E8562B01F43FB72EE92C69BA8BA80C55C77617E7D6253D",
        )

        drug_god = catalog.get("not-drug-god")
        self.assertEqual(drug_god.display.name, "我不是药神（测试版）")
        self.assertEqual(drug_god.display.version, "1.0.0")
        self.assertEqual(drug_god.display.author, "木亦")
        self.assertEqual(drug_god.operation.expected_filename, "LC2NotDrugGod.dll")
        self.assertEqual(drug_god.operation.hotkeys, ("F1",))
        self.assertEqual(drug_god.operation.panel_hotkey, "F1")
        self.assertIn("DIY 药水池", drug_god.display.usage_hint)
        self.assertIn("建议不要同时启用", drug_god.display.usage_hint)
        self.assertEqual(
            drug_god.integrity_policy.sha256,
            "B4D6DF015CCED212B47CF281C74E6EDF416B24E3570C16C4BCA8468277AC8B37",
        )

        hex_augment = catalog.get("hex-augment")
        self.assertEqual(hex_augment.display.version, "2.7.6")
        self.assertEqual(hex_augment.display.author, "時間與你")
        self.assertEqual(hex_augment.operation.expected_filename, "LC2HexAugment.dll")
        self.assertEqual(hex_augment.operation.hotkeys, ("F1",))
        self.assertEqual(hex_augment.operation.panel_hotkey, "F1")
        self.assertIn("建议不要同时启用", hex_augment.display.usage_hint)
        self.assertEqual(
            hex_augment.integrity_policy.sha256,
            "50CEB677DE7AB88D8E4E4FD8059CEA5FBC440D709DAA7E4A215B059938E04ECC",
        )

        purple_damage = catalog.get("purple-critical-damage")
        self.assertEqual(purple_damage.display.version, "1.0.0")
        self.assertEqual(purple_damage.display.author, "兔子王お")
        self.assertEqual(
            purple_damage.operation.expected_filename,
            "LC2PurpleDamage暴击字体红色改紫色.dll",
        )
        self.assertEqual(purple_damage.operation.hotkeys, ())
        self.assertIsNone(purple_damage.operation.panel_hotkey)
        self.assertIn("物理暴击", purple_damage.display.summary)
        self.assertIn("无快捷键", purple_damage.display.usage_hint)
        self.assertEqual(
            purple_damage.integrity_policy.sha256,
            "5863D6A9346304C418C731F73AF0E0413AAAE1FEBD569065697B9CBDC035EECB",
        )

        max_players = catalog.get("max-players-16")
        self.assertEqual(max_players.display.version, "1.3.0")
        self.assertEqual(max_players.display.author, "梦羽")
        self.assertEqual(
            max_players.operation.expected_filename,
            "LostCastle2MaxPlayers16.dll",
        )
        self.assertEqual(max_players.operation.hotkeys, ())
        self.assertIsNone(max_players.operation.panel_hotkey)
        self.assertIn("加入别人创建的房间前请先卸载", max_players.display.usage_hint)
        self.assertIn("1–16", max_players.display.usage_hint)
        self.assertEqual(
            max_players.integrity_policy.sha256,
            "1247F19FC0C0447B18E38FABC0AE08EF13967282A116D58C2CFF9FBD3A630F25",
        )

        monster = catalog.get("monster-treasure")
        self.assertEqual(monster.display.name, "怪物宝藏")
        self.assertEqual(monster.display.version, "11.7")
        self.assertEqual(monster.display.author, "懒虫桑")
        self.assertEqual(monster.operation.expected_filename, "怪物v11.7.dll")
        self.assertEqual(monster.operation.hotkeys, ("Alt+F",))
        self.assertEqual(monster.operation.panel_hotkey, "ALT+F")
        self.assertIn("尚未实战验证", monster.display.usage_hint)
        self.assertEqual(
            monster.integrity_policy.sha256,
            "EBCA68273D10C3385C5B4EFE351CB94E1836F6B5465195FA176FC83D6D31F1D9",
        )
        self.assertEqual(monster.integrity_policy.size_bytes, 107_520)
        self.assertTrue(
            {
                "怪物v11.7.dll",
                "怪物宝藏v11.6.dll",
                "怪物宝藏v11.dll",
                "怪物宝藏v10.7.dll",
                "怪物宝藏v10.5.dll",
                "lostcastle2.monsterplusmod.dll",
            }.issubset({item.casefold() for item in monster.operation.provides})
        )

        nightfall = catalog.get("nightfall-bow-boost")
        self.assertEqual(nightfall.display.name, "噩梦降临强化")
        self.assertEqual(nightfall.display.version, "1.1.0")
        self.assertEqual(nightfall.display.author, "兔子王お")
        self.assertEqual(
            nightfall.operation.expected_filename,
            "LC2.NightfallBowBoost噩梦降临强化.dll",
        )
        self.assertEqual(nightfall.operation.hotkeys, ())
        self.assertIsNone(nightfall.operation.panel_hotkey)
        self.assertIn("没有独立面板或快捷键", nightfall.display.usage_hint)
        self.assertEqual(
            nightfall.integrity_policy.sha256,
            "0CE5AB7F2B07ECED9574610168D5524D07E212E39E8E2951AB794600480E5626",
        )
        self.assertEqual(nightfall.integrity_policy.size_bytes, 19_968)

        reinforce = catalog.get("reinforce-hideyoshi")
        self.assertEqual(reinforce.display.name, "增援发信仪召唤失落剑客幽影")
        self.assertEqual(reinforce.display.version, "1.0.0")
        self.assertEqual(reinforce.display.author, "兔子王お")
        self.assertEqual(
            reinforce.operation.expected_filename,
            "LC2.ReinforceHideyoshi真·雷神之锤.dll",
        )
        self.assertIn("建议二选一", reinforce.display.usage_hint)
        self.assertEqual(
            reinforce.integrity_policy.sha256,
            "25F1B761DFFBFB4DA48612B84626704E8AA134F60E705BF79683E91C51260A5D",
        )
        self.assertEqual(reinforce.integrity_policy.size_bytes, 23_552)

        reaper = catalog.get("reaper-summon")
        self.assertEqual(reaper.display.version, "2.6")
        self.assertIn("蓄力攻击红圈", reaper.display.summary)
        self.assertIn("修复行刑者导致游戏卡顿", reaper.display.usage_hint)
        self.assertEqual(
            reaper.integrity_policy.sha256,
            "E4E1A0A95EDB423B16D4E7B855658BF48CA11CC325C1D91287A91129B971DAB9",
        )
        self.assertEqual(reaper.integrity_policy.size_bytes, 32_768)

        coil = catalog.get("coil-summon-bobo")
        self.assertEqual(coil.display.version, "1.0.0")
        self.assertEqual(coil.display.author, "兔子王お")
        self.assertEqual(
            coil.integrity_policy.sha256,
            "E39B6ADA289999DE721B6AAE84BF4EF8BFC123758A959848810FAE2F89C70AC2",
        )
        self.assertEqual(coil.integrity_policy.size_bytes, 12_800)

        thunder = catalog.get("thunder-hammer-summon")
        self.assertEqual(thunder.display.version, "1.5.1")
        self.assertEqual(thunder.display.author, "兔子王お")
        self.assertEqual(
            thunder.operation.expected_filename,
            "LC2.ThunderHammer真·雷神之锤.dll",
        )
        self.assertEqual(
            thunder.integrity_policy.sha256,
            "9A4DA44DA2B97E96FD6662F8230934BE62C4AA3ED70181ED47613F57D335181A",
        )
        self.assertEqual(thunder.integrity_policy.size_bytes, 31_744)

        bobo_staff = catalog.get("bobo-staff")
        self.assertEqual(bobo_staff.display.version, "1.9.6")
        self.assertEqual(bobo_staff.display.author, "啊 这")
        self.assertEqual(bobo_staff.operation.expected_filename, "ComboContract.dll")
        self.assertEqual(
            bobo_staff.integrity_policy.sha256,
            "ACC96A4EF24C6B8E4FB56F51163CC07FD8DB736C957EF2DE6ED3502C6DDE9C85",
        )
        self.assertEqual(bobo_staff.integrity_policy.size_bytes, 31_744)

        lightning = catalog.get("lightning-enhance-plate")
        self.assertEqual(lightning.display.name, "雷击与电花流派增强")
        self.assertEqual(lightning.display.version, "2.8.0")
        self.assertEqual(lightning.display.author, "脆毛肚")
        self.assertEqual(
            lightning.operation.expected_filename,
            "LC2电花流派增强方案V2.8.0.dll",
        )
        self.assertEqual(lightning.operation.hotkeys, ())
        self.assertIsNone(lightning.operation.panel_hotkey)
        self.assertIn("实际联机组合尚未逐项核验", lightning.display.usage_hint)
        self.assertEqual(len(lightning.operation.files), 2)
        self.assertEqual(
            lightning.integrity_policy.sha256,
            "07C8DFB96CDD751D826869E9A0F6E07FE710576A8C6BC6C543AABEBC0F130C0A",
        )
        self.assertEqual(lightning.integrity_policy.size_bytes, 46_592)

        unchanged_summon_payloads = {
            "evil-fire-crusher-summon": (
                "2.0",
                "CADAEEA51269D395646342FF7F40FC85677103744D1AB527EB1CFE5814204B0A",
            ),
            "nightmare-doll-skin": (
                "2.0",
                "C1256E175D6C8F95E014A1BD39F1CD35639E281D065A05DBC25748398D8D345E",
            ),
            "coil-summon-bobo": (
                "1.0.0",
                "E39B6ADA289999DE721B6AAE84BF4EF8BFC123758A959848810FAE2F89C70AC2",
            ),
            "summon-model-swap": (
                "2.0",
                "5F4EB7890A3F14919DD0F5C1854D84594137F4DD6BE9586C4D118FD0C3E65D4E",
            ),
        }
        source_payload = json.loads(
            (PROJECT_ROOT / "assets" / "community_mod_sources.json").read_text(
                encoding="utf-8"
            )
        )
        source_entries = {entry["id"]: entry for entry in source_payload["entries"]}
        for mod_id, (version, sha256) in unchanged_summon_payloads.items():
            with self.subTest(mod_id=mod_id):
                descriptor = catalog.get(mod_id)
                self.assertEqual(descriptor.display.version, version)
                self.assertEqual(descriptor.integrity_policy.sha256, sha256)
                self.assertEqual(
                    source_entries[mod_id]["source"],
                    "召唤大师珀亚V2.6 非整合包.rar",
                )

    def test_community_catalog_prioritizes_practical_mods_over_cosmetics(self) -> None:
        catalog = ModCatalog.from_file(
            PROJECT_ROOT / "assets" / "community_mod_catalog.json"
        )
        ids = [descriptor.mod_id for descriptor in catalog.entries]

        self.assertEqual(
            ids[:4],
            ["player-live-stats", "enhancement-plan", "inventory-source-panel", "resource-transfer-f1"],
        )
        self.assertLess(ids.index("enhancement-plan"), ids.index("resource-transfer-f1"))
        self.assertLess(ids.index("multiplayer-room-fix"), ids.index("max-players-16"))
        self.assertLess(ids.index("max-players-16"), ids.index("dynamic-hp"))
        self.assertLess(ids.index("hex-augment"), ids.index("item-ban-freenix"))
        self.assertLess(ids.index("item-ban-freenix"), ids.index("armor-transmog"))
        self.assertLess(ids.index("dynamic-hp"), ids.index("staff-skin-swap"))
        self.assertLess(ids.index("evilstone-power-duration"), ids.index("damage-meter"))
        self.assertLess(ids.index("ice-pillar-enhancement"), ids.index("damage-meter"))
        self.assertLess(ids.index("damage-meter"), ids.index("welcome-message"))
        self.assertLess(ids.index("hide-weapon-fx"), ids.index("purple-critical-damage"))
        self.assertLess(ids.index("purple-critical-damage"), ids.index("armor-transmog"))

    def test_all_community_mods_install_and_uninstall_in_isolated_game(self) -> None:
        self.require_local_community_payloads()
        catalog = ModCatalog.from_file(
            PROJECT_ROOT / "assets" / "community_mod_catalog.json"
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            game = root / "game"
            plugins = game / "BepInEx" / "plugins"
            plugins.mkdir(parents=True)
            game_exe = game / "LostCastle2.exe"
            game_exe.write_bytes(b"game")
            sibling = plugins / "unrelated" / "keep.dll"
            sibling.parent.mkdir()
            sibling.write_bytes(b"keep")
            manager = ModManager(
                catalog,
                root / "managed",
                PROJECT_ROOT / "third_party",
                game_exe_provider=lambda: game_exe,
            )
            for descriptor in catalog.entries:
                manager.install(descriptor.mod_id)
                self.assertTrue(manager.status(descriptor.mod_id).installed)
                self.assertTrue(manager.uninstall(descriptor.mod_id))
                self.assertEqual(
                    manager.status(descriptor.mod_id).state, "not_installed"
                )
                self.assertTrue(sibling.is_file())

    def test_multi_file_package_install_status_and_uninstall_preserve_unknown_leaf(self) -> None:
        first = b"first dll"
        second = b"dependency dll"
        payload = plugin_catalog_payload(first)
        entry = payload["entries"][0]  # type: ignore[index]
        entry["operation"] = {
            "kind": "bepinex_plugin",
            "expected_filename": "fixture.dll",
            "bundled": True,
            "bundle_dir": "community_mods/fixture-plugin",
            "files": [
                {
                    "path": "fixture.dll",
                    "sha256": hashlib.sha256(first).hexdigest().upper(),
                    "size_bytes": len(first),
                },
                {
                    "path": "libs/dependency.dll",
                    "sha256": hashlib.sha256(second).hexdigest().upper(),
                    "size_bytes": len(second),
                },
            ],
            "provides": ["fixture.dll", "dependency.dll"],
            "hotkeys": [],
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            bundled = root / "bundled" / "community_mods" / "fixture-plugin"
            (bundled / "libs").mkdir(parents=True)
            (bundled / "fixture.dll").write_bytes(first)
            (bundled / "libs" / "dependency.dll").write_bytes(second)
            game = root / "game"
            (game / "BepInEx" / "plugins").mkdir(parents=True)
            game_exe = game / "LostCastle2.exe"
            game_exe.write_bytes(b"game")
            manager = ModManager(
                ModCatalog.from_payload(payload),
                root / "managed",
                root / "bundled",
                game_exe_provider=lambda: game_exe,
            )
            manager.install("fixture-plugin")
            target_dir = game / "BepInEx" / "plugins" / "fixture-plugin"
            unknown = target_dir / "keep.user"
            unknown.write_bytes(b"keep")
            self.assertTrue(manager.status("fixture-plugin").installed)
            self.assertTrue(manager.uninstall("fixture-plugin"))
            self.assertTrue(unknown.is_file())
            self.assertFalse((target_dir / "fixture.dll").exists())
            self.assertFalse((target_dir / "libs" / "dependency.dll").exists())

    def test_same_provided_dll_blocks_second_installed_mod(self) -> None:
        first = b"first"
        second = b"second"
        payload = plugin_catalog_payload(first)
        first_entry = payload["entries"][0]  # type: ignore[index]
        first_entry["operation"]["provides"] = ["shared.dll"]  # type: ignore[index]
        second_entry = json.loads(json.dumps(first_entry))
        second_entry["id"] = "second-plugin"
        second_entry["display"]["name"] = "Second Plugin"
        second_entry["operation"]["expected_filename"] = "second.dll"
        second_entry["operation"]["provides"] = ["shared.dll"]
        second_entry["integrity_policy"]["sha256"] = hashlib.sha256(second).hexdigest().upper()
        second_entry["integrity_policy"]["size_bytes"] = len(second)
        payload["entries"].append(second_entry)  # type: ignore[index]
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            game = root / "game"
            (game / "BepInEx" / "plugins").mkdir(parents=True)
            game_exe = game / "LostCastle2.exe"
            game_exe.write_bytes(b"game")
            first_source = root / "first.dll"
            second_source = root / "second.dll"
            first_source.write_bytes(first)
            second_source.write_bytes(second)
            manager = ModManager(
                ModCatalog.from_payload(payload),
                root / "managed",
                root / "bundled",
                game_exe_provider=lambda: game_exe,
            )
            manager.install("fixture-plugin", first_source)
            with self.assertRaises(ModConflictError) as context:
                manager.install("second-plugin", second_source)
            self.assertEqual(context.exception.conflicts, ("Fixture Tool",))

            manager.installed_path("fixture-plugin").write_bytes(b"tampered")
            self.assertEqual(manager.status("fixture-plugin").state, "integrity_error")
            with self.assertRaises(ModConflictError):
                manager.install("second-plugin", second_source)

    def test_v2_catalog_bom_dependencies_suite_hotkeys_lockfile_and_guid_scan(self) -> None:
        import os
        import zipfile

        core_bytes = b"core payload"
        addon_bytes = b"addon payload"
        payload = {
            "schema_version": 2,
            "entries": [
                {
                    "id": "suite-core",
                    "display": {
                        "name": "套件主模组",
                        "version": "1.0.0",
                        "author": "懒虫桑",
                        "summary": "核心功能",
                        "usage_hint": "按 Alt+4 打开面板",
                    },
                    "operation": {
                        "kind": "bepinex_plugin",
                        "expected_filename": "core.dll",
                        "bundled": True,
                        "bundle_dir": "community_mods/suite-core",
                        "files": [
                            {
                                "path": "core.dll",
                                "sha256": hashlib.sha256(core_bytes).hexdigest().upper(),
                                "size_bytes": len(core_bytes),
                            }
                        ],
                        "provides": ["core.dll"],
                        "hotkeys": ["Alt+4", "F8"],
                        "panel_hotkey": "Alt+4",
                        "suite_id": "demo-suite",
                        "suite_role": "core",
                        "compat_status": "static_ok",
                    },
                    "integrity_policy": {
                        "version_note": "v1",
                        "author_source": "fixture",
                        "author_channel": "local",
                        "sha256": hashlib.sha256(core_bytes).hexdigest().upper(),
                        "size_bytes": len(core_bytes),
                        "signature_status": "not_assessed",
                        "risk_level": "high",
                        "capabilities": ["fixture"],
                        "redistribution_status": "test_only",
                    },
                },
                {
                    "id": "suite-addon",
                    "display": {
                        "name": "套件附属",
                        "version": "1.0.0",
                        "author": "社区未署名",
                        "summary": "附属扩展",
                        "usage_hint": "依赖主模组，按 Alt+4 切换",
                    },
                    "operation": {
                        "kind": "bepinex_plugin",
                        "expected_filename": "addon.dll",
                        "bundled": True,
                        "bundle_dir": "community_mods/suite-addon",
                        "files": [
                            {
                                "path": "addon.dll",
                                "sha256": hashlib.sha256(addon_bytes).hexdigest().upper(),
                                "size_bytes": len(addon_bytes),
                            }
                        ],
                        "provides": ["addon.dll"],
                        "hotkeys": ["Alt+4"],
                        "panel_hotkey": "Alt+4",
                        "requires": ["suite-core"],
                        "suite_id": "demo-suite",
                        "suite_role": "addon",
                        "compat_status": "outdated_1201",
                        "compat_reason": "测试旧版标记",
                    },
                    "integrity_policy": {
                        "version_note": "v1",
                        "author_source": "fixture",
                        "author_channel": "local",
                        "sha256": hashlib.sha256(addon_bytes).hexdigest().upper(),
                        "size_bytes": len(addon_bytes),
                        "signature_status": "not_assessed",
                        "risk_level": "high",
                        "capabilities": ["fixture"],
                        "redistribution_status": "test_only",
                    },
                },
            ],
        }

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            # C-01 UTF-8 BOM catalog support
            cat_file = root / "bom_catalog.json"
            cat_file.write_bytes(b"\xef\xbb\xbf" + json.dumps(payload, ensure_ascii=False).encode("utf-8"))
            catalog = ModCatalog.from_file(cat_file)

            # Multi-keyword search + outdated toggle
            self.assertEqual([e.mod_id for e in filter_mods(catalog.entries, "懒虫桑 核心", "all")], ["suite-core"])
            self.assertEqual([e.mod_id for e in filter_mods(catalog.entries, "", "all", include_outdated=False)], ["suite-core"])
            self.assertTrue(matches_mod_query(catalog.get("suite-addon"), "社区未署名 Alt+4"))

            # Hotkey conflict detector (including extra KeyView F8)
            conflicts = detect_hotkey_conflicts(catalog.entries, extra_hotkeys={"F8": "按键显示器开关"})
            conflict_keys = {c.hotkey: c for c in conflicts}
            self.assertIn("ALT+4", conflict_keys)
            self.assertEqual(set(conflict_keys["ALT+4"].mod_ids), {"suite-core", "suite-addon"})
            self.assertIn("F8", conflict_keys)
            self.assertTrue(conflict_keys["F8"].includes_keyview)

            # Prepare bundled payloads & game dir
            for mid, name, data in (("suite-core", "core.dll", core_bytes), ("suite-addon", "addon.dll", addon_bytes)):
                p = root / "bundled" / "community_mods" / mid / name
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(data)
            game = root / "game"
            (game / "BepInEx" / "plugins").mkdir(parents=True)
            game_exe = game / "LostCastle2.exe"
            game_exe.write_bytes(b"game")
            manager = ModManager(catalog, root / "managed", root / "bundled", game_exe_provider=lambda: game_exe)

            # Core+Addon dependency enforcement & auto-install
            self.assertEqual([d.mod_id for d in manager.missing_dependencies("suite-addon")], ["suite-core"])
            self.assertEqual([d.mod_id for d in manager.install_plan("suite-addon")], ["suite-core", "suite-addon"])
            with self.assertRaises(ModDependencyError) as dep_err:
                manager.install("suite-addon", require_dependencies=True)
            self.assertEqual(dep_err.exception.missing, ("suite-core",))

            manager.install("suite-addon", install_dependencies=True)
            self.assertTrue(manager.status("suite-core").installed)
            self.assertTrue(manager.status("suite-addon").installed)
            self.assertEqual([d.mod_id for d in manager.installed_dependents("suite-core")], ["suite-addon"])
            self.assertTrue(manager.uninstall_warnings("suite-core"))
            self.assertEqual([d.mod_id for d in manager.suite_members("demo-suite")], ["suite-core", "suite-addon"])

            # Lockfile blocks concurrent mutation; stale lockfile clears automatically
            lockfile = game / "BepInEx" / ".lc2toolbox-mod.lock"
            lockfile.write_text("99999\n", encoding="ascii")
            with self.assertRaisesRegex(ModManagerError, "正在进行中"):
                manager.uninstall("suite-addon")
            old_ts = lockfile.stat().st_mtime - 300
            os.utime(lockfile, (old_ts, old_ts))
            self.assertTrue(manager.uninstall("suite-addon"))
            self.assertFalse(lockfile.exists())

            # _extract_archive_member works with stdlib zipfile (no system tar)
            zip_path = root / "member.zip"
            with zipfile.ZipFile(zip_path, "w") as zf:
                zf.writestr("nested/LC2GoldFree.dll", b"gold-bytes")
            self.assertEqual(manager._extract_archive_member(zip_path, "LC2GoldFree.dll"), b"gold-bytes")

            # Duplicate BepInPlugin GUID scan with real community DLL
            sample_dll = PROJECT_ROOT / "third_party" / "community_mods" / "welcome-message" / "LC2Welcome.dll"
            if sample_dll.is_file():
                (game / "BepInEx" / "plugins" / "copy-a").mkdir(parents=True)
                (game / "BepInEx" / "plugins" / "copy-b").mkdir(parents=True)
                (game / "BepInEx" / "plugins" / "copy-a" / "LC2Welcome.dll").write_bytes(sample_dll.read_bytes())
                (game / "BepInEx" / "plugins" / "copy-b" / "LC2Welcome_dup.dll").write_bytes(sample_dll.read_bytes())
                dups = manager.scan_duplicate_plugin_guids()
                self.assertIn("local.lc2.welcome", dups)
                self.assertEqual(len(dups["local.lc2.welcome"]), 2)

    def test_v2_schema_rejects_invalid_compat_suite_requires_and_forbidden_reason(self) -> None:
        base = plugin_catalog_payload(b"abc")
        for field, bad_value in (
            ("compat_status", "unknown_status"),
            ("suite_role", "invalid_role"),
            ("suite_id", "BAD_ID!"),
            ("optional_addon_pack", "yes"),
            ("requires", ["fixture-plugin"]),
            ("compat_reason", "包含 frida 敏感词"),
        ):
            with self.subTest(field=field, bad_value=bad_value):
                mutated = json.loads(json.dumps(base))
                mutated["entries"][0]["operation"][field] = bad_value
                with self.assertRaises(ModManagerError):
                    ModCatalog.from_payload(mutated)

    def test_wave3b_p0_unpredictable_staging_and_uninstall_link_containment(self) -> None:
        import os
        import subprocess
        from unittest import mock

        first = b"main plugin payload"
        second = b"nested sub payload"
        single = b"single plugin payload"
        payload = {
            "schema_version": 2,
            "entries": [
                {
                    "id": "single-mod",
                    "display": {
                        "name": "单文件测试",
                        "version": "1.0",
                        "author": "社区未署名",
                        "summary": "测试单文件安全暂存",
                        "usage_hint": "重启游戏生效",
                    },
                    "operation": {
                        "kind": "bepinex_plugin",
                        "expected_filename": "Single.dll",
                        "bundled": True,
                        "bundle_dir": "community_mods/single-mod",
                    },
                    "integrity_policy": {
                        "version_note": "v1",
                        "author_source": "fixture",
                        "author_channel": "local",
                        "sha256": hashlib.sha256(single).hexdigest().upper(),
                        "size_bytes": len(single),
                        "signature_status": "not_assessed",
                        "risk_level": "high",
                        "capabilities": ["fixture"],
                        "redistribution_status": "test_only",
                    },
                },
                {
                    "id": "nested-pkg",
                    "display": {
                        "name": "多文件测试",
                        "version": "1.0",
                        "author": "社区未署名",
                        "summary": "测试多文件暂存与卸载目录链接检查",
                        "usage_hint": "重启游戏生效",
                    },
                    "operation": {
                        "kind": "bepinex_plugin",
                        "expected_filename": "Main.dll",
                        "bundled": True,
                        "bundle_dir": "community_mods/nested-pkg",
                        "files": [
                            {
                                "path": "Main.dll",
                                "sha256": hashlib.sha256(first).hexdigest().upper(),
                                "size_bytes": len(first),
                            },
                            {
                                "path": "sub/Nested.dll",
                                "sha256": hashlib.sha256(second).hexdigest().upper(),
                                "size_bytes": len(second),
                            },
                        ],
                    },
                    "integrity_policy": {
                        "version_note": "v1",
                        "author_source": "fixture",
                        "author_channel": "local",
                        "sha256": hashlib.sha256(first).hexdigest().upper(),
                        "size_bytes": len(first),
                        "signature_status": "not_assessed",
                        "risk_level": "high",
                        "capabilities": ["fixture"],
                        "redistribution_status": "test_only",
                    },
                },
            ],
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "bundled" / "community_mods" / "single-mod").mkdir(parents=True)
            (root / "bundled" / "community_mods" / "single-mod" / "Single.dll").write_bytes(single)
            (root / "bundled" / "community_mods" / "nested-pkg" / "sub").mkdir(parents=True)
            (root / "bundled" / "community_mods" / "nested-pkg" / "Main.dll").write_bytes(first)
            (root / "bundled" / "community_mods" / "nested-pkg" / "sub" / "Nested.dll").write_bytes(second)
            game = root / "game"
            plugins = game / "BepInEx" / "plugins"
            plugins.mkdir(parents=True)
            game_exe = game / "LostCastle2.exe"
            game_exe.write_bytes(b"game")

            catalog = ModCatalog.from_payload(payload)
            single_src = root / "bundled" / "community_mods" / "single-mod" / "Single.dll"
            manager = ModManager(
                catalog,
                root / "managed",
                root / "bundled",
                game_exe_provider=lambda: game_exe,
                source_overrides={"single-mod": single_src},
            )

            # 1. Pre-existing predictable .installing sibling is never touched or followed
            single_dir = plugins / "single-mod"
            single_dir.mkdir(parents=True)
            decoy_single = single_dir / "Single.dll.installing"
            decoy_single.write_bytes(b"DECOY_KEEP_ME")
            installed_single = manager.install("single-mod")
            self.assertEqual(installed_single.read_bytes(), single)
            self.assertEqual(decoy_single.read_bytes(), b"DECOY_KEEP_ME")
            self.assertEqual([p for p in single_dir.glob("*.lc2tmp")], [])

            pkg_dir = plugins / "nested-pkg"
            (pkg_dir / "sub").mkdir(parents=True)
            decoy_pkg = pkg_dir / "sub" / "Nested.dll.installing"
            decoy_pkg.write_bytes(b"DECOY_PKG_KEEP")
            manager.install("nested-pkg")
            self.assertEqual((pkg_dir / "Main.dll").read_bytes(), first)
            self.assertEqual((pkg_dir / "sub" / "Nested.dll").read_bytes(), second)
            self.assertEqual(decoy_pkg.read_bytes(), b"DECOY_PKG_KEEP")
            self.assertEqual(list(pkg_dir.rglob("*.lc2tmp")), [])

            # 2. Uninstall must block intermediate-directory link (real junction + mocked symlink)
            outside = root / "outside_secret"
            outside.mkdir()
            outside_file = outside / "Nested.dll"
            outside_file.write_bytes(second)  # exact matching hash!
            (pkg_dir / "sub" / "Nested.dll").unlink()
            decoy_pkg.unlink()
            (pkg_dir / "sub").rmdir()

            junction_created = False
            if os.name == "nt":
                res = subprocess.run(
                    ["cmd", "/c", "mklink", "/J", str(pkg_dir / "sub"), str(outside)],
                    capture_output=True,
                    check=False,
                )
                junction_created = res.returncode == 0
            if junction_created:
                with self.assertRaises(ModIntegrityError):
                    manager.uninstall("nested-pkg")
                self.assertTrue(outside_file.exists())
                self.assertEqual(outside_file.read_bytes(), second)
                self.assertTrue((pkg_dir / "Main.dll").exists())
                subprocess.run(["cmd", "/c", "rmdir", str(pkg_dir / "sub")], capture_output=True, check=False)

            (pkg_dir / "sub").mkdir(exist_ok=True)
            (pkg_dir / "sub" / "Nested.dll").write_bytes(second)
            target_sub_norm = os.path.normcase(os.path.realpath(os.fspath(pkg_dir / "sub")))
            real_is_symlink = Path.is_symlink

            def fake_is_symlink(path_obj: Path) -> bool:
                try:
                    if os.path.normcase(os.path.realpath(os.fspath(path_obj))) == target_sub_norm:
                        return True
                except OSError:
                    pass
                return real_is_symlink(path_obj)

            with mock.patch.object(Path, "is_symlink", fake_is_symlink):
                with self.assertRaises(ModIntegrityError):
                    manager.uninstall("nested-pkg")
            self.assertTrue((pkg_dir / "sub" / "Nested.dll").exists())
            self.assertTrue((pkg_dir / "Main.dll").exists())

            # Clean real uninstall succeeds once link is gone
            self.assertTrue(manager.uninstall("nested-pkg"))
            self.assertFalse((pkg_dir / "Main.dll").exists())

    def test_wave3b_p1_install_dependencies_with_explicit_source_path(self) -> None:
        core_bytes = b"hex-core-v1"
        addon_bytes = b"hex-addon-v1"

        def make_catalog(core_bundled: bool) -> ModCatalog:
            return ModCatalog.from_payload(
                {
                    "schema_version": 2,
                    "entries": [
                        {
                            "id": "hex-core",
                            "display": {
                                "name": "海克斯主模组",
                                "version": "1.0",
                                "author": "懒虫桑",
                                "summary": "核心",
                                "usage_hint": "重启生效",
                            },
                            "operation": {
                                "kind": "bepinex_plugin",
                                "expected_filename": "HexCore.dll",
                                "bundled": core_bundled,
                                "bundle_dir": "community_mods/hex-core" if core_bundled else None,
                                "files": [
                                    {
                                        "path": "HexCore.dll",
                                        "sha256": hashlib.sha256(core_bytes).hexdigest().upper(),
                                        "size_bytes": len(core_bytes),
                                    }
                                ],
                                "suite_id": "hex-body",
                                "suite_role": "core",
                            },
                            "integrity_policy": {
                                "version_note": "v1",
                                "author_source": "fixture",
                                "author_channel": "local",
                                "sha256": hashlib.sha256(core_bytes).hexdigest().upper(),
                                "size_bytes": len(core_bytes),
                                "signature_status": "not_assessed",
                                "risk_level": "high",
                                "capabilities": ["fixture"],
                                "redistribution_status": "test_only",
                            },
                        },
                        {
                            "id": "hex-addon",
                            "display": {
                                "name": "海克斯附属",
                                "version": "1.0",
                                "author": "懒虫桑",
                                "summary": "附属",
                                "usage_hint": "需主模组",
                            },
                            "operation": {
                                "kind": "bepinex_plugin",
                                "expected_filename": "HexAddon.dll",
                                "bundled": True,
                                "bundle_dir": "community_mods/hex-addon",
                                "files": [
                                    {
                                        "path": "HexAddon.dll",
                                        "sha256": hashlib.sha256(addon_bytes).hexdigest().upper(),
                                        "size_bytes": len(addon_bytes),
                                    }
                                ],
                                "requires": ["hex-core"],
                                "suite_id": "hex-body",
                                "suite_role": "addon",
                            },
                            "integrity_policy": {
                                "version_note": "v1",
                                "author_source": "fixture",
                                "author_channel": "local",
                                "sha256": hashlib.sha256(addon_bytes).hexdigest().upper(),
                                "size_bytes": len(addon_bytes),
                                "signature_status": "not_assessed",
                                "risk_level": "high",
                                "capabilities": ["fixture"],
                                "redistribution_status": "test_only",
                            },
                        },
                    ],
                }
            )

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            core_dir = root / "bundled" / "community_mods" / "hex-core"
            addon_dir = root / "bundled" / "community_mods" / "hex-addon"
            core_dir.mkdir(parents=True)
            addon_dir.mkdir(parents=True)
            (core_dir / "HexCore.dll").write_bytes(core_bytes)
            (addon_dir / "HexAddon.dll").write_bytes(addon_bytes)
            game = root / "game"
            (game / "BepInEx" / "plugins").mkdir(parents=True)
            game_exe = game / "LostCastle2.exe"
            game_exe.write_bytes(b"game")

            # Case 1: UI passes explicit source_path for addon while core is bundled
            manager = ModManager(make_catalog(True), root / "managed", root / "bundled", game_exe_provider=lambda: game_exe)
            addon_source = manager.bundled_source("hex-addon")
            self.assertIsNotNone(addon_source)
            manager.install("hex-addon", addon_source, install_dependencies=True)
            self.assertTrue(manager.status("hex-core").installed)
            self.assertTrue(manager.status("hex-addon").installed)
            manager.uninstall("hex-addon")
            manager.uninstall("hex-core")

            # Case 2: Public-core (core not bundled) must fail closed before installing addon
            pub_manager = ModManager(make_catalog(False), root / "managed", root / "bundled", game_exe_provider=lambda: game_exe)
            with self.assertRaises(ModSourceRequired):
                pub_manager.install("hex-addon", addon_dir, install_dependencies=True)
            self.assertFalse(pub_manager.status("hex-core").installed)
            self.assertFalse(pub_manager.status("hex-addon").installed)

            # Case 3: Explicit dependency_sources resolves non-bundled core cleanly
            pub_manager.install(
                "hex-addon",
                addon_dir,
                install_dependencies=True,
                dependency_sources={"hex-core": core_dir},
            )
            self.assertTrue(pub_manager.status("hex-core").installed)
            self.assertTrue(pub_manager.status("hex-addon").installed)

    def test_wave3b_p1_lock_ownership_fail_closed_and_atomic_package_rollback(self) -> None:
        import os
        import threading
        from unittest import mock

        v1_a = b"pkg-v1-part-a"
        v1_b = b"pkg-v1-part-b"
        v2_a = b"pkg-v2-part-a-new"
        v2_b = b"pkg-v2-part-b-new"
        pkg_payload = {
            "schema_version": 2,
            "entries": [
                {
                    "id": "atomic-pkg",
                    "display": {
                        "name": "原子包测试",
                        "version": "2.0",
                        "author": "社区未署名",
                        "summary": "多文件原子提交与回滚测试",
                        "usage_hint": "重启生效",
                    },
                    "operation": {
                        "kind": "bepinex_plugin",
                        "expected_filename": "PartA.dll",
                        "bundled": True,
                        "bundle_dir": "community_mods/atomic-pkg",
                        "files": [
                            {
                                "path": "PartA.dll",
                                "sha256": hashlib.sha256(v2_a).hexdigest().upper(),
                                "size_bytes": len(v2_a),
                            },
                            {
                                "path": "libs/PartB.dll",
                                "sha256": hashlib.sha256(v2_b).hexdigest().upper(),
                                "size_bytes": len(v2_b),
                            },
                        ],
                        "superseded_files": [
                            {
                                "path": "PartA.dll",
                                "sha256": hashlib.sha256(v1_a).hexdigest().upper(),
                                "size_bytes": len(v1_a),
                            },
                            {
                                "path": "libs/PartB.dll",
                                "sha256": hashlib.sha256(v1_b).hexdigest().upper(),
                                "size_bytes": len(v1_b),
                            },
                        ],
                    },
                    "integrity_policy": {
                        "version_note": "v2",
                        "author_source": "fixture",
                        "author_channel": "local",
                        "sha256": hashlib.sha256(v2_a).hexdigest().upper(),
                        "size_bytes": len(v2_a),
                        "signature_status": "not_assessed",
                        "risk_level": "high",
                        "capabilities": ["fixture"],
                        "redistribution_status": "test_only",
                    },
                }
            ],
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            src = root / "bundled" / "community_mods" / "atomic-pkg"
            (src / "libs").mkdir(parents=True)
            (src / "PartA.dll").write_bytes(v2_a)
            (src / "libs" / "PartB.dll").write_bytes(v2_b)
            game = root / "game"
            plugins = game / "BepInEx" / "plugins"
            plugins.mkdir(parents=True)
            game_exe = game / "LostCastle2.exe"
            game_exe.write_bytes(b"game")

            catalog = ModCatalog.from_payload(pkg_payload)
            manager = ModManager(catalog, root / "managed", root / "bundled", game_exe_provider=lambda: game_exe)
            desc = manager.descriptor("atomic-pkg")

            # 1. Cross-thread lock rejection + same-thread re-entry allowed
            entered = threading.Event()
            release = threading.Event()
            thread_errors: list[BaseException] = []

            def holder() -> None:
                with manager._operation_lock(desc):
                    # Same-thread re-entry works
                    with manager._operation_lock(desc):
                        entered.set()
                        release.wait(timeout=5.0)

            t = threading.Thread(target=holder)
            t.start()
            self.assertTrue(entered.wait(timeout=5.0))
            try:
                with self.assertRaisesRegex(ModManagerError, "正在进行中"):
                    manager.install("atomic-pkg")
                # Even a second ModManager instance in the same process is blocked
                manager2 = ModManager(catalog, root / "managed", root / "bundled", game_exe_provider=lambda: game_exe)
                with self.assertRaisesRegex(ModManagerError, "正在进行中"):
                    manager2.install("atomic-pkg")
            finally:
                release.set()
                t.join(timeout=5.0)
            self.assertEqual(thread_errors, [])

            # 2. Live-PID lockfile is NEVER evicted by age alone
            lockfile = game / "BepInEx" / ".lc2toolbox-mod.lock"
            lockfile.write_text(json.dumps({"pid": os.getpid(), "token": "other-live"}), encoding="ascii")
            old_ts = lockfile.stat().st_mtime - 600
            os.utime(lockfile, (old_ts, old_ts))
            with self.assertRaisesRegex(ModManagerError, "正在进行中"):
                manager.install("atomic-pkg")
            self.assertTrue(lockfile.exists())
            lockfile.unlink()

            # 3. Lock creation OSError fails closed without mutating files
            real_open = os.open

            def fail_lock_open(path_arg, flags, *args, **kwargs):
                if str(path_arg).endswith(".lc2toolbox-mod.lock"):
                    raise PermissionError("read-only lock dir")
                return real_open(path_arg, flags, *args, **kwargs)

            with mock.patch("os.open", side_effect=fail_lock_open):
                with self.assertRaisesRegex(ModManagerError, "锁文件"):
                    manager.install("atomic-pkg")
            self.assertFalse((plugins / "atomic-pkg" / "PartA.dll").exists())

            # 4. Atomic multi-file rollback on fresh install when member 2 commit fails
            real_replace = os.replace
            replace_calls = 0

            def fail_second_replace(src_p, dst_p):
                nonlocal replace_calls
                replace_calls += 1
                if replace_calls == 2:
                    raise OSError("simulated commit failure on member 2")
                return real_replace(src_p, dst_p)

            with mock.patch("os.replace", side_effect=fail_second_replace):
                with self.assertRaises(OSError):
                    manager.install("atomic-pkg")
            self.assertFalse((plugins / "atomic-pkg" / "PartA.dll").exists())
            self.assertFalse((plugins / "atomic-pkg" / "libs" / "PartB.dll").exists())
            self.assertEqual(list(plugins.rglob("*.lc2tmp")), [])

            # 5. Atomic multi-file rollback on upgrade restores exact v1 bytes for member 1
            pkg_dir = plugins / "atomic-pkg"
            (pkg_dir / "libs").mkdir(parents=True, exist_ok=True)
            (pkg_dir / "PartA.dll").write_bytes(v1_a)
            (pkg_dir / "libs" / "PartB.dll").write_bytes(v1_b)
            replace_calls = 0
            with mock.patch("os.replace", side_effect=fail_second_replace):
                with self.assertRaises(OSError):
                    manager.install("atomic-pkg")
            self.assertEqual((pkg_dir / "PartA.dll").read_bytes(), v1_a)
            self.assertEqual((pkg_dir / "libs" / "PartB.dll").read_bytes(), v1_b)
            self.assertEqual(list(pkg_dir.rglob("*.lc2tmp")), [])

    def test_wave3b_r2_polish_backup_preservation_superseded_rollback_lock_cleanup_and_transitive_plan(
        self,
    ) -> None:
        import os
        from unittest import mock

        v1_a = b"r2-v1-part-a"
        v1_b = b"r2-v1-part-b"
        v2_a = b"r2-v2-part-a-new"
        v2_b = b"r2-v2-part-b-new"
        legacy1 = b"legacy-file-1"
        legacy2 = b"legacy-file-2"
        base_bytes = b"chain-base"
        core_bytes = b"chain-core"
        addon_bytes = b"chain-addon"

        payload = {
            "schema_version": 2,
            "entries": [
                {
                    "id": "r2-pkg",
                    "display": {
                        "name": "回滚保护测试",
                        "version": "2.0",
                        "author": "社区未署名",
                        "summary": "回滚失败保留备份与旧文件回滚测试",
                        "usage_hint": "重启生效",
                    },
                    "operation": {
                        "kind": "bepinex_plugin",
                        "expected_filename": "PartA.dll",
                        "bundled": True,
                        "bundle_dir": "community_mods/r2-pkg",
                        "files": [
                            {
                                "path": "PartA.dll",
                                "sha256": hashlib.sha256(v2_a).hexdigest().upper(),
                                "size_bytes": len(v2_a),
                            },
                            {
                                "path": "libs/PartB.dll",
                                "sha256": hashlib.sha256(v2_b).hexdigest().upper(),
                                "size_bytes": len(v2_b),
                            },
                        ],
                        "superseded_files": [
                            {
                                "path": "PartA.dll",
                                "sha256": hashlib.sha256(v1_a).hexdigest().upper(),
                                "size_bytes": len(v1_a),
                            },
                            {
                                "path": "libs/PartB.dll",
                                "sha256": hashlib.sha256(v1_b).hexdigest().upper(),
                                "size_bytes": len(v1_b),
                            },
                            {
                                "path": "Legacy1.dll",
                                "sha256": hashlib.sha256(legacy1).hexdigest().upper(),
                                "size_bytes": len(legacy1),
                            },
                            {
                                "path": "Legacy2.dll",
                                "sha256": hashlib.sha256(legacy2).hexdigest().upper(),
                                "size_bytes": len(legacy2),
                            },
                        ],
                    },
                    "integrity_policy": {
                        "version_note": "v2",
                        "author_source": "fixture",
                        "author_channel": "local",
                        "sha256": hashlib.sha256(v2_a).hexdigest().upper(),
                        "size_bytes": len(v2_a),
                        "signature_status": "not_assessed",
                        "risk_level": "high",
                        "capabilities": ["fixture"],
                        "redistribution_status": "test_only",
                    },
                },
                {
                    "id": "chain-base",
                    "display": {
                        "name": "底层基础",
                        "version": "1.0",
                        "author": "社区未署名",
                        "summary": "基础依赖",
                        "usage_hint": "重启生效",
                    },
                    "operation": {
                        "kind": "bepinex_plugin",
                        "expected_filename": "Base.dll",
                        "bundled": True,
                        "bundle_dir": "community_mods/chain-base",
                        "files": [
                            {
                                "path": "Base.dll",
                                "sha256": hashlib.sha256(base_bytes).hexdigest().upper(),
                                "size_bytes": len(base_bytes),
                            }
                        ],
                    },
                    "integrity_policy": {
                        "version_note": "v1",
                        "author_source": "fixture",
                        "author_channel": "local",
                        "sha256": hashlib.sha256(base_bytes).hexdigest().upper(),
                        "size_bytes": len(base_bytes),
                        "signature_status": "not_assessed",
                        "risk_level": "high",
                        "capabilities": ["fixture"],
                        "redistribution_status": "test_only",
                    },
                },
                {
                    "id": "chain-core",
                    "display": {
                        "name": "中间核心",
                        "version": "1.0",
                        "author": "社区未署名",
                        "summary": "依赖基础",
                        "usage_hint": "重启生效",
                    },
                    "operation": {
                        "kind": "bepinex_plugin",
                        "expected_filename": "Core.dll",
                        "bundled": True,
                        "bundle_dir": "community_mods/chain-core",
                        "files": [
                            {
                                "path": "Core.dll",
                                "sha256": hashlib.sha256(core_bytes).hexdigest().upper(),
                                "size_bytes": len(core_bytes),
                            }
                        ],
                        "requires": ["chain-base"],
                    },
                    "integrity_policy": {
                        "version_note": "v1",
                        "author_source": "fixture",
                        "author_channel": "local",
                        "sha256": hashlib.sha256(core_bytes).hexdigest().upper(),
                        "size_bytes": len(core_bytes),
                        "signature_status": "not_assessed",
                        "risk_level": "high",
                        "capabilities": ["fixture"],
                        "redistribution_status": "test_only",
                    },
                },
                {
                    "id": "chain-addon",
                    "display": {
                        "name": "上层附属",
                        "version": "1.0",
                        "author": "社区未署名",
                        "summary": "依赖核心",
                        "usage_hint": "重启生效",
                    },
                    "operation": {
                        "kind": "bepinex_plugin",
                        "expected_filename": "Addon.dll",
                        "bundled": True,
                        "bundle_dir": "community_mods/chain-addon",
                        "files": [
                            {
                                "path": "Addon.dll",
                                "sha256": hashlib.sha256(addon_bytes).hexdigest().upper(),
                                "size_bytes": len(addon_bytes),
                            }
                        ],
                        "requires": ["chain-core"],
                    },
                    "integrity_policy": {
                        "version_note": "v1",
                        "author_source": "fixture",
                        "author_channel": "local",
                        "sha256": hashlib.sha256(addon_bytes).hexdigest().upper(),
                        "size_bytes": len(addon_bytes),
                        "signature_status": "not_assessed",
                        "risk_level": "high",
                        "capabilities": ["fixture"],
                        "redistribution_status": "test_only",
                    },
                },
            ],
        }

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            src = root / "bundled" / "community_mods" / "r2-pkg"
            (src / "libs").mkdir(parents=True)
            (src / "PartA.dll").write_bytes(v2_a)
            (src / "libs" / "PartB.dll").write_bytes(v2_b)
            for mid, fname, data in (
                ("chain-base", "Base.dll", base_bytes),
                ("chain-core", "Core.dll", core_bytes),
                ("chain-addon", "Addon.dll", addon_bytes),
            ):
                p = root / "bundled" / "community_mods" / mid / fname
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(data)

            game = root / "game"
            plugins = game / "BepInEx" / "plugins"
            plugins.mkdir(parents=True)
            game_exe = game / "LostCastle2.exe"
            game_exe.write_bytes(b"game")

            catalog = ModCatalog.from_payload(payload)
            manager = ModManager(catalog, root / "managed", root / "bundled", game_exe_provider=lambda: game_exe)

            # 1. P1-5: When rollback os.replace fails, backup file MUST be preserved (never deleted)
            pkg_dir = plugins / "r2-pkg"
            (pkg_dir / "libs").mkdir(parents=True, exist_ok=True)
            (pkg_dir / "PartA.dll").write_bytes(v1_a)
            (pkg_dir / "libs" / "PartB.dll").write_bytes(v1_b)
            real_replace = os.replace
            calls = 0

            def fail_commit_and_rollback(src_p, dst_p):
                nonlocal calls
                calls += 1
                if calls == 2:
                    raise OSError("member 2 commit failed")
                if calls == 3:
                    raise OSError("member 1 reverse rollback failed")
                return real_replace(src_p, dst_p)

            with mock.patch("os.replace", side_effect=fail_commit_and_rollback):
                with self.assertRaises(OSError):
                    manager.install("r2-pkg")
            preserved = [p for p in pkg_dir.glob("*.bak.*.lc2tmp")]
            self.assertEqual(len(preserved), 1)
            self.assertEqual(preserved[0].read_bytes(), v1_a)
            preserved[0].unlink()

            # 2. P1-5: Superseded-file cleanup failure rolls back BOTH new targets AND already-removed superseded files
            (pkg_dir / "PartA.dll").write_bytes(v1_a)
            (pkg_dir / "libs" / "PartB.dll").write_bytes(v1_b)
            (pkg_dir / "Legacy1.dll").write_bytes(legacy1)
            (pkg_dir / "Legacy2.dll").write_bytes(legacy2)
            real_unlink = Path.unlink

            def fail_legacy2_unlink(path_obj: Path, *args, **kwargs):
                if path_obj.name == "Legacy2.dll":
                    raise PermissionError("locked legacy2")
                return real_unlink(path_obj, *args, **kwargs)

            with mock.patch.object(Path, "unlink", fail_legacy2_unlink):
                with self.assertRaises(PermissionError):
                    manager.install("r2-pkg")
            self.assertEqual((pkg_dir / "PartA.dll").read_bytes(), v1_a)
            self.assertEqual((pkg_dir / "libs" / "PartB.dll").read_bytes(), v1_b)
            self.assertEqual((pkg_dir / "Legacy1.dll").read_bytes(), legacy1)
            self.assertEqual((pkg_dir / "Legacy2.dll").read_bytes(), legacy2)
            self.assertEqual(list(pkg_dir.rglob("*.lc2tmp")), [])

            # 3. New P2: Lock metadata write failure cleans up the newly created orphan lockfile
            lockfile = game / "BepInEx" / ".lc2toolbox-mod.lock"
            with mock.patch("os.write", side_effect=OSError("disk full during lock write")):
                with self.assertRaisesRegex(ModManagerError, "锁文件"):
                    manager.install("chain-base")
            self.assertFalse(lockfile.exists())

            # 4. P1-4: Installed intermediate core with missing base still plans [base, addon]
            manager.install("chain-core")  # installed without base (require_dependencies=False)
            self.assertTrue(manager.status("chain-core").installed)
            self.assertFalse(manager.status("chain-base").installed)
            self.assertEqual([d.mod_id for d in manager.missing_dependencies("chain-addon")], ["chain-base"])
            self.assertEqual([d.mod_id for d in manager.install_plan("chain-addon")], ["chain-base", "chain-addon"])
            manager.install("chain-addon", manager.bundled_source("chain-addon"), install_dependencies=True)
            self.assertTrue(manager.status("chain-base").installed)
            self.assertTrue(manager.status("chain-addon").installed)

    def test_v201_external_trainer_bundled_unbundled_and_zip_install_flow(self) -> None:
        from unittest import mock
        import zipfile

        trainer_bytes = b"MZ" + b"soul-stone-trainer-v1.2-payload" * 64
        trainer_sha = hashlib.sha256(trainer_bytes).hexdigest().upper()
        expected_name = "LostCastle2SoulStoneTrainer v1.2.exe"

        def make_trainer_catalog(*, bundled: bool) -> ModCatalog:
            return ModCatalog.from_payload(
                {
                    "schema_version": 2,
                    "entries": [
                        {
                            "id": "soul-stone-trainer",
                            "display": {
                                "name": "灵魂石修改器",
                                "version": "1.2",
                                "author": "恨你不见",
                                "summary": "生成和管理灵魂石",
                            },
                            "operation": {
                                "kind": "external_trainer",
                                "expected_filename": expected_name,
                                "bundled": bundled,
                                "optional_addon_pack": False,
                            },
                            "integrity_policy": {
                                "version_note": "1.2",
                                "author_source": "fixture",
                                "author_channel": "local",
                                "sha256": trainer_sha,
                                "size_bytes": len(trainer_bytes),
                                "signature_status": "unsigned",
                                "risk_level": "high",
                                "capabilities": ["fixture"],
                                "redistribution_status": "test_only",
                            },
                        }
                    ],
                }
            )

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            bundled_dir = root / "bundled"
            bundled_dir.mkdir()
            managed_dir = root / "managed"

            # 1. Slim split case (bundled=True in catalog, payload missing on disk) -> bundled_source None
            slim_mgr = ModManager(
                make_trainer_catalog(bundled=True),
                managed_dir,
                bundled_dir,
                game_exe_provider=lambda: None,
                game_running_provider=lambda _p: True,
            )
            self.assertIsNone(slim_mgr.bundled_source("soul-stone-trainer"))
            self.assertEqual(slim_mgr.status("soul-stone-trainer").state, "not_installed")
            self.assertFalse(slim_mgr.status("soul-stone-trainer").source_bundled)
            with self.assertRaises(ModSourceRequired):
                slim_mgr.install("soul-stone-trainer")

            # 2. Merged bundled case: works with game closed, game running, OR game path unset
            raw_exe = bundled_dir / expected_name
            raw_exe.write_bytes(trainer_bytes)
            for running_state in (False, True):
                mgr = ModManager(
                    make_trainer_catalog(bundled=True),
                    managed_dir,
                    bundled_dir,
                    game_exe_provider=lambda: None,
                    game_running_provider=lambda _p, s=running_state: s,
                )
                self.assertEqual(mgr.bundled_source("soul-stone-trainer"), raw_exe.resolve())
                self.assertTrue(mgr.status("soul-stone-trainer").source_bundled)
                installed = mgr.install("soul-stone-trainer")
                self.assertEqual(installed.read_bytes(), trainer_bytes)
                self.assertTrue(mgr.status("soul-stone-trainer").installed)
                with mock.patch("toolbox.mod_manager.subprocess.Popen") as popen_mock:
                    mgr.launch("soul-stone-trainer")
                    popen_mock.assert_called_once_with(
                        [str(installed)],
                        cwd=str(installed.parent),
                        close_fds=True,
                    )
                self.assertTrue(mgr.uninstall("soul-stone-trainer"))
                self.assertFalse(mgr.status("soul-stone-trainer").installed)

            # 3. Unbundled (public-core) case: installs cleanly from raw .exe OR companion/flat/renamed .zip
            pub_mgr = ModManager(
                make_trainer_catalog(bundled=False),
                managed_dir,
                root / "empty-bundled",
                game_exe_provider=lambda: None,
                game_running_provider=lambda _p: True,
            )
            self.assertIsNone(pub_mgr.bundled_source("soul-stone-trainer"))

            companion_zip = root / "可选灵魂石修改器扩展包.zip"
            with zipfile.ZipFile(companion_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("可选灵魂石修改器扩展包-一步安装说明.txt", "readme".encode("utf-8"))
                zf.writestr(f"_internal/third_party/{expected_name}", trainer_bytes)
            installed = pub_mgr.install("soul-stone-trainer", companion_zip)
            self.assertEqual(installed.read_bytes(), trainer_bytes)
            self.assertTrue(pub_mgr.status("soul-stone-trainer").installed)
            self.assertEqual(list(managed_dir.rglob("*.lc2tmp")), [])
            self.assertTrue(pub_mgr.uninstall("soul-stone-trainer"))

            renamed_zip = root / "renamed_trainer.zip"
            with zipfile.ZipFile(renamed_zip, "w") as zf:
                zf.writestr("nested/SoulStoneTool.exe", trainer_bytes)
            installed = pub_mgr.install("soul-stone-trainer", renamed_zip)
            self.assertEqual(installed.read_bytes(), trainer_bytes)
            self.assertTrue(pub_mgr.uninstall("soul-stone-trainer"))

            # 4. Fail-closed checks on bad / tampered / unsafe .zip archives
            bad_hash_zip = root / "bad_hash.zip"
            tampered = bytearray(trainer_bytes)
            tampered[-1] ^= 0xFF
            with zipfile.ZipFile(bad_hash_zip, "w") as zf:
                zf.writestr(f"_internal/third_party/{expected_name}", bytes(tampered))
            with self.assertRaises(ModIntegrityError) as err:
                pub_mgr.install("soul-stone-trainer", bad_hash_zip)
            self.assertEqual(err.exception.code, "source_hash_mismatch")

            bad_size_zip = root / "bad_size.zip"
            with zipfile.ZipFile(bad_size_zip, "w") as zf:
                zf.writestr(expected_name, trainer_bytes[:-1])
            with self.assertRaises(ModIntegrityError) as err:
                pub_mgr.install("soul-stone-trainer", bad_size_zip)
            self.assertEqual(err.exception.code, "source_size_mismatch")

            missing_zip = root / "missing.zip"
            with zipfile.ZipFile(missing_zip, "w") as zf:
                zf.writestr("readme.txt", b"no trainer here")
            with self.assertRaises(ModIntegrityError) as err:
                pub_mgr.install("soul-stone-trainer", missing_zip)
            self.assertEqual(err.exception.code, "source_member_missing")

            traversal_zip = root / "traversal.zip"
            with zipfile.ZipFile(traversal_zip, "w") as zf:
                zf.writestr("../escape.txt", b"evil")
                zf.writestr(f"_internal/third_party/{expected_name}", trainer_bytes)
            with self.assertRaises(ModIntegrityError) as err:
                pub_mgr.install("soul-stone-trainer", traversal_zip)
            self.assertEqual(err.exception.code, "source_unreadable")

            dup_case_zip = root / "dup_case.zip"
            with zipfile.ZipFile(dup_case_zip, "w") as zf:
                zf.writestr("Note.txt", b"a")
                zf.writestr("note.txt", b"b")
                zf.writestr(expected_name, trainer_bytes)
            with self.assertRaises(ModIntegrityError) as err:
                pub_mgr.install("soul-stone-trainer", dup_case_zip)
            self.assertEqual(err.exception.code, "source_unreadable")

            symlink_zip = root / "symlink.zip"
            with zipfile.ZipFile(symlink_zip, "w") as zf:
                link_info = zipfile.ZipInfo("link.exe")
                link_info.external_attr = 0o120777 << 16
                zf.writestr(link_info, expected_name)
                zf.writestr(expected_name, trainer_bytes)
            with self.assertRaises(ModIntegrityError) as err:
                pub_mgr.install("soul-stone-trainer", symlink_zip)
            self.assertEqual(err.exception.code, "source_unreadable")

            encrypted_zip = root / "encrypted.zip"
            with zipfile.ZipFile(encrypted_zip, "w") as zf:
                enc_info = zipfile.ZipInfo(expected_name)
                zf.writestr(enc_info, trainer_bytes)
            raw_zip = bytearray(encrypted_zip.read_bytes())
            # Flip general purpose bit 0 (encrypted) in central directory entry
            cd_offset = raw_zip.rfind(b"PK\x01\x02")
            raw_zip[cd_offset + 8] |= 0x01
            encrypted_zip.write_bytes(bytes(raw_zip))
            with self.assertRaises(ModIntegrityError) as err:
                pub_mgr.install("soul-stone-trainer", encrypted_zip)
            self.assertEqual(err.exception.code, "source_unreadable")

            corrupt_zip = root / "corrupt.zip"
            corrupt_zip.write_bytes(b"not a valid zip file")
            with self.assertRaises(ModIntegrityError) as err:
                pub_mgr.install("soul-stone-trainer", corrupt_zip)
            self.assertEqual(err.exception.code, "source_unreadable")

            self.assertEqual(pub_mgr.status("soul-stone-trainer").state, "not_installed")
            self.assertEqual(list(managed_dir.rglob("*.lc2tmp")), [])

        # 5. Retired real catalog entry: bundled_source is None even if legacy EXE exists,
        #    and any pre-existing managed copy can still be detected and cleanly uninstalled.
        core_catalog = ModCatalog.from_file(PROJECT_ROOT / "assets" / "mod_catalog.json")
        trainer_desc = core_catalog.get("soul-stone-trainer")
        self.assertFalse(trainer_desc.operation.bundled)
        self.assertFalse(trainer_desc.operation.optional_addon_pack)
        self.assertEqual(trainer_desc.operation.compat_status, "outdated_1201")
        self.assertTrue(trainer_desc.operation.is_outdated)
        self.assertIn("灵魂石工坊", trainer_desc.operation.compat_reason)
        with tempfile.TemporaryDirectory() as retired_dir:
            rroot = Path(retired_dir)
            retired_mgr = ModManager(
                core_catalog,
                rroot / "managed",
                PROJECT_ROOT / "third_party",
            )
            self.assertIsNone(retired_mgr.bundled_source("soul-stone-trainer"))
            # Simulate a pre-existing legacy copy in managed_mods/soul-stone-trainer
            legacy_copy = rroot / "managed" / "soul-stone-trainer" / expected_name
            legacy_copy.parent.mkdir(parents=True)
            legacy_copy.write_bytes(b"legacy-trainer-copy")
            self.assertEqual(retired_mgr.status("soul-stone-trainer").state, "integrity_error")
            self.assertTrue(retired_mgr.uninstall("soul-stone-trainer"))
            self.assertFalse(legacy_copy.exists())
            self.assertEqual(retired_mgr.status("soul-stone-trainer").state, "not_installed")

        # 6. Historical local trainer archive (if present) stays untouched and matches integrity_policy
        real_trainer = PROJECT_ROOT / "third_party" / expected_name
        if real_trainer.is_file():
            self.assertEqual(real_trainer.stat().st_size, trainer_desc.integrity_policy.size_bytes)
            real_digest = hashlib.sha256(real_trainer.read_bytes()).hexdigest().upper()
            self.assertEqual(real_digest, trainer_desc.integrity_policy.sha256)

    def test_v201_zip_preflight_bounds_and_retired_trainer_backend_guard(self) -> None:
        import struct
        from unittest import mock
        import zipfile

        exe_bytes = b"MZtrainer-guard-fixture" * 16
        exe_sha = hashlib.sha256(exe_bytes).hexdigest().upper()
        expected_name = "LostCastle2SoulStoneTrainer v1.2.exe"

        def make_cat(compat_status: str, compat_reason: str = "") -> ModCatalog:
            op: dict[str, object] = {
                "kind": "external_trainer",
                "expected_filename": expected_name,
                "bundled": False,
                "optional_addon_pack": False,
                "compat_status": compat_status,
            }
            if compat_reason:
                op["compat_reason"] = compat_reason
            return ModCatalog.from_payload(
                {
                    "schema_version": 2,
                    "entries": [
                        {
                            "id": "soul-stone-trainer",
                            "display": {
                                "name": "灵魂石修改器",
                                "version": "1.2",
                                "author": "恨你不见",
                                "summary": "生成和管理灵魂石",
                            },
                            "operation": op,
                            "integrity_policy": {
                                "version_note": "1.2",
                                "author_source": "fixture",
                                "author_channel": "local",
                                "sha256": exe_sha,
                                "size_bytes": len(exe_bytes),
                                "signature_status": "unsigned",
                                "risk_level": "high",
                                "capabilities": ["fixture"],
                                "redistribution_status": "test_only",
                            },
                        }
                    ],
                }
            )

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir).resolve()
            active_mgr = ModManager(make_cat("static_ok"), root / "managed_active", root / "empty")

            # 1. P1: EOCD with >512 entries rejected BEFORE zipfile.ZipFile parses central directory
            too_many_eocd = root / "too_many.zip"
            too_many_eocd.write_bytes(
                b"PK\x05\x06" + struct.pack("<HHHHIIH", 0, 0, 600, 600, 1024, 0, 0)
            )
            with mock.patch("toolbox.mod_manager.zipfile.ZipFile") as zf_mock:
                with self.assertRaises(ModIntegrityError) as err:
                    active_mgr.install("soul-stone-trainer", too_many_eocd)
                self.assertEqual(err.exception.code, "source_unreadable")
                zf_mock.assert_not_called()

            # 2. P1: EOCD with >2 MiB central directory rejected BEFORE zipfile.ZipFile opens it
            huge_cd = root / "huge_cd.zip"
            huge_cd.write_bytes(
                b"PK\x05\x06" + struct.pack("<HHHHIIH", 0, 0, 1, 1, 5 * 1024 * 1024, 0, 0)
            )
            with mock.patch("toolbox.mod_manager.zipfile.ZipFile") as zf_mock:
                with self.assertRaises(ModIntegrityError) as err:
                    active_mgr.install("soul-stone-trainer", huge_cd)
                self.assertEqual(err.exception.code, "source_unreadable")
                zf_mock.assert_not_called()

            # 3. P1: ZIP64 EOCD claiming 10,000 entries rejected BEFORE zipfile.ZipFile opens it
            z64_zip = root / "z64_many.zip"
            z64_record = b"PK\x06\x06" + struct.pack(
                "<QHHIIQQQQ", 44, 45, 45, 0, 0, 10000, 10000, 1024, 0
            )
            z64_locator = b"PK\x06\x07" + struct.pack("<IQI", 0, 0, 1)
            z64_eocd = b"PK\x05\x06" + struct.pack("<HHHHIIH", 0, 0, 0xFFFF, 0xFFFF, 0xFFFFFFFF, 0xFFFFFFFF, 0)
            z64_zip.write_bytes(z64_record + z64_locator + z64_eocd)
            with mock.patch("toolbox.mod_manager.zipfile.ZipFile") as zf_mock:
                with self.assertRaises(ModIntegrityError) as err:
                    active_mgr.install("soul-stone-trainer", z64_zip)
                self.assertEqual(err.exception.code, "source_unreadable")
                zf_mock.assert_not_called()

            # 4. P1: Real 513-entry ZIP rejected BEFORE zipfile.ZipFile opens it
            real_513 = root / "real_513.zip"
            with zipfile.ZipFile(real_513, "w") as zf:
                for idx in range(513):
                    zf.writestr(f"f{idx}.txt", b"x")
            with mock.patch("toolbox.mod_manager.zipfile.ZipFile") as zf_mock:
                with self.assertRaises(ModIntegrityError) as err:
                    active_mgr.install("soul-stone-trainer", real_513)
                self.assertEqual(err.exception.code, "source_unreadable")
                zf_mock.assert_not_called()

            # 5. P2: Retired (outdated_1201) external trainer rejects install & launch even with valid bytes,
            #    while preserving status() and uninstall() for legacy cleanup.
            retired_managed = root / "managed_retired"
            retired_mgr = ModManager(
                make_cat("outdated_1201", "请改用内置「灵魂石工坊」。"),
                retired_managed,
                root / "empty",
            )
            valid_src = root / expected_name
            valid_src.write_bytes(exe_bytes)
            with self.assertRaisesRegex(ModManagerError, "已停用"):
                retired_mgr.install("soul-stone-trainer", valid_src)
            self.assertEqual(retired_mgr.status("soul-stone-trainer").state, "not_installed")

            existing_copy = retired_managed / "soul-stone-trainer" / expected_name
            existing_copy.parent.mkdir(parents=True)
            existing_copy.write_bytes(exe_bytes)
            self.assertTrue(retired_mgr.status("soul-stone-trainer").installed)
            with mock.patch("toolbox.mod_manager.subprocess.Popen") as popen_mock:
                with self.assertRaisesRegex(ModManagerError, "已停用"):
                    retired_mgr.launch("soul-stone-trainer")
                popen_mock.assert_not_called()
            self.assertTrue(retired_mgr.uninstall("soul-stone-trainer"))
            self.assertFalse(existing_copy.exists())
            self.assertEqual(retired_mgr.status("soul-stone-trainer").state, "not_installed")

            # Real tracked catalogs enforce backend retirement on install & launch
            for cat_name in ("mod_catalog.json", "mod_catalog.public.json"):
                real_cat = ModCatalog.from_file(PROJECT_ROOT / "assets" / cat_name)
                real_mgr = ModManager(real_cat, root / f"real_{cat_name}", PROJECT_ROOT / "third_party")
                with self.assertRaisesRegex(ModManagerError, "已停用"):
                    real_mgr.install("soul-stone-trainer", valid_src)
                with self.assertRaisesRegex(ModManagerError, "已停用"):
                    real_mgr.launch("soul-stone-trainer")


if __name__ == "__main__":
    unittest.main()
