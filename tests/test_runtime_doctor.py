from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
import zipfile

from tests.test_runtime_setup import runtime_fixture
from toolbox.combat_aggregator import CombatAggregator
from toolbox.combat_transport import (
    CombatBridgeClient,
    CombatEventPump,
    CombatEventValidator,
    CombatInbox,
    TransportNotice,
)
from toolbox.macro_config import load_macro_config
from toolbox.runtime_doctor import (
    OPERATION_LOCK_FILENAME,
    RESTORE_MANIFEST_FILENAME,
    RuntimeDoctor,
    detect_unity_version,
)
from toolbox.runtime_setup import (
    RuntimeSetupConflict,
    RuntimeSetupError,
    RuntimeSetupGameRunning,
    RuntimeSetupManager,
    console_is_enabled,
    get_ini_value,
)
from toolbox.windows_input import (
    KEYEVENTF_EXTENDEDKEY,
    KEYEVENTF_KEYUP,
    WindowsSendInputBackend,
    parse_hotkey_chord,
)


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _make_fake_pe_with_unity_version(major: int, minor: int, patch_num: int, build: int = 0) -> bytes:
    ms = ((major & 0xFFFF) << 16) | (minor & 0xFFFF)
    ls = ((patch_num & 0xFFFF) << 16) | (build & 0xFFFF)
    return b"MZ" + b"\x00" * 64 + struct.pack("<4I", 0xFEEF04BD, 0x00010000, ms, ls) + b"\x00" * 32


def _make_valid_zip(path: Path, members: dict[str, bytes] | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        for name, content in (members or {"UnityEngine.CoreModule.dll": b"unity"}).items():
            zf.writestr(name, content)


class RuntimeDoctorTests(unittest.TestCase):
    def test_detect_unity_version_from_pe_fixed_file_info(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            game = Path(tmp) / "LostCastle2.exe"
            game.write_bytes(_make_fake_pe_with_unity_version(6000, 3, 23, 643820))
            self.assertEqual(detect_unity_version(game), "6000.3.23")

    def test_diagnose_catches_stale_interop_orphan_core_corrupt_zip_mono_and_stale_pdb(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest, bundle, _files = runtime_fixture(root, include_config=False)
            game = root / "game" / "LostCastle2.exe"
            game.parent.mkdir(parents=True)
            game.write_bytes(_make_fake_pe_with_unity_version(6000, 3, 23))
            manager = RuntimeSetupManager(manifest, bundle, lambda: game, backup_root=root / "backups")
            self.assertTrue(manager.install().ready)

            # Inject real-world failure modes
            # 1. Orphan root core/ from mis-extracted zip (#9)
            orphan = game.parent / "core" / "BepInEx.Core.dll"
            orphan.parent.mkdir(parents=True)
            orphan.write_bytes(b"misplaced core")
            # 2. BepInEx 5 Mono contamination
            mono = game.parent / "BepInEx" / "core" / "BepInEx.Unity.Mono.dll"
            mono.write_bytes(b"mono leftover")
            # 3. Broken BepInEx.cfg (console on + UpdateInteropAssemblies false + old unity zip)
            cfg = game.parent / "BepInEx" / "config" / "BepInEx.cfg"
            cfg.write_text(
                "[Logging.Console]\nEnabled = true\n\n"
                "[IL2CPP]\nUpdateInteropAssemblies = false\n"
                "UnityBaseLibrariesSource = 6000.3.16.zip\n",
                encoding="utf-8",
            )
            # 4. Corrupt unity-libs zip + stale old unity zip
            corrupt_zip = game.parent / "BepInEx" / "unity-libs" / "6000.3.23.zip"
            corrupt_zip.parent.mkdir(parents=True, exist_ok=True)
            corrupt_zip.write_bytes(b"truncated eocd")
            old_zip = game.parent / "BepInEx" / "unity-libs" / "6000.3.16.zip"
            _make_valid_zip(old_zip)
            # 5. Stale interop vs newer GameAssembly.dll
            interop_hash = game.parent / "BepInEx" / "interop" / "assembly-hash.txt"
            interop_hash.parent.mkdir(parents=True, exist_ok=True)
            interop_hash.write_text("old-hash", encoding="utf-8")
            old_time = time.time() - 3600
            os.utime(interop_hash, (old_time, old_time))
            ga = game.parent / "GameAssembly.dll"
            ga.write_bytes(b"patched game assembly")
            # 6. Stale .pdb next to LC2CombatBridge.dll
            pdb = game.parent / "BepInEx" / "plugins" / "LC2CombatBridge" / "LC2CombatBridge.pdb"
            pdb.write_bytes(b"stale pdb")
            os.utime(pdb, (old_time, old_time))
            # 7. User plugin & config that MUST be preserved
            user_mod = game.parent / "BepInEx" / "plugins" / "user_keep" / "custom.dll"
            user_mod.parent.mkdir(parents=True)
            user_mod.write_bytes(b"keep-my-mod")
            user_cfg = game.parent / "BepInEx" / "config" / "user_keep.cfg"
            user_cfg.write_text("[User]\nKeep = true\n", encoding="utf-8")

            seed_dir = root / "unity-seeds"
            _make_valid_zip(seed_dir / "6000.3.23.zip", {"UnityEngine.CoreModule.dll": b"fresh-6000-3-23"})

            doctor = RuntimeDoctor(
                manager,
                backup_root=root / "backups",
                game_running_provider=lambda _p: False,
                unity_libs_seed_dir=seed_dir,
            )
            diag = doctor.diagnose()
            codes = {f.code for f in diag.findings}
            self.assertEqual(diag.status, "error")
            self.assertEqual(diag.unity_version, "6000.3.23")
            for expected_code in (
                "orphan_root_core",
                "mono_contamination",
                "bepinex_cfg_unhealthy",
                "unity_libs_zip_corrupt",
                "unity_libs_stale_version",
                "interop_stale",
                "stale_plugin_pdb",
            ):
                self.assertIn(expected_code, codes)

            plan = doctor.build_repair_plan(diag)
            self.assertTrue(plan.will_replace_existing_bepinex)
            # Refuses silent overwrite without explicit user confirmation
            with self.assertRaises(RuntimeSetupConflict):
                doctor.repair(plan, confirm_replace_existing=False)

            result = doctor.repair(plan, confirm_replace_existing=True)
            self.assertTrue(result.ok, result.summary)
            self.assertFalse(result.rolled_back)
            self.assertIsNotNone(result.backup_path)
            self.assertTrue((result.backup_path / RESTORE_MANIFEST_FILENAME).is_file())
            self.assertFalse((game.parent / OPERATION_LOCK_FILENAME).exists())

            # Verify repairs applied cleanly
            self.assertFalse(orphan.exists())
            self.assertFalse(mono.exists())
            self.assertFalse(old_zip.exists())
            self.assertFalse(interop_hash.exists())
            self.assertFalse(pdb.exists())
            self.assertTrue(corrupt_zip.is_file())
            with zipfile.ZipFile(corrupt_zip) as zf:
                self.assertIsNone(zf.testzip())
            repaired_cfg = cfg.read_text(encoding="utf-8-sig")
            self.assertFalse(console_is_enabled(repaired_cfg))
            self.assertEqual(get_ini_value(repaired_cfg, "IL2CPP", "UpdateInteropAssemblies"), "true")
            self.assertIn("{VERSION}.zip", get_ini_value(repaired_cfg, "IL2CPP", "UnityBaseLibrariesSource") or "")

            # User plugins & configs preserved verbatim
            self.assertEqual(user_mod.read_bytes(), b"keep-my-mod")
            self.assertEqual(user_cfg.read_text(encoding="utf-8"), "[User]\nKeep = true\n")

            # Post-repair diagnosis is clean
            self.assertTrue(result.diagnosis_after is not None and result.diagnosis_after.ready)

            # One-click manual rollback restores pre-repair state
            restored = doctor.restore_last_backup()
            self.assertTrue(restored.ok, restored.summary)
            self.assertTrue(orphan.is_file())
            self.assertTrue(mono.is_file())
            self.assertTrue(old_zip.is_file())
            self.assertTrue(interop_hash.is_file())
            self.assertEqual(corrupt_zip.read_bytes(), b"truncated eocd")

    def test_repair_blocks_when_game_running_and_rolls_back_on_readback_av_deletion(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest, bundle, _ = runtime_fixture(root, include_config=False)
            game = root / "game" / "LostCastle2.exe"
            game.parent.mkdir(parents=True)
            game.write_bytes(_make_fake_pe_with_unity_version(6000, 3, 23))
            old_core = game.parent / "BepInEx" / "core" / "BepInEx.Core.dll"
            old_core.parent.mkdir(parents=True)
            old_core.write_bytes(b"original-player-core")
            manager = RuntimeSetupManager(manifest, bundle, lambda: game, backup_root=root / "backups")

            # Running game blocks repair
            busy_doctor = RuntimeDoctor(manager, backup_root=root / "backups", game_running_provider=lambda _p: True)
            with self.assertRaises(RuntimeSetupGameRunning):
                busy_doctor.repair(confirm_replace_existing=True)
            self.assertEqual(old_core.read_bytes(), b"original-player-core")

            # Simulated AV deleting winhttp.dll immediately on write -> automatic rollback!
            doctor = RuntimeDoctor(manager, backup_root=root / "backups", game_running_provider=lambda _p: False)
            real_write = doctor._write_atomic

            def av_eats_winhttp(target: Path, content: bytes) -> None:
                real_write(target, content)
                if target.name.casefold() == "winhttp.dll":
                    target.unlink()

            with patch.object(doctor, "_write_atomic", side_effect=av_eats_winhttp):
                res = doctor.repair(confirm_replace_existing=True)
            self.assertFalse(res.ok)
            self.assertTrue(res.rolled_back)
            self.assertIn("杀毒软件", res.summary)
            self.assertEqual(old_core.read_bytes(), b"original-player-core")
            self.assertFalse((game.parent / "winhttp.dll").exists())
            self.assertFalse((game.parent / OPERATION_LOCK_FILENAME).exists())

    def test_interrupted_transaction_detection_and_opt_in_plugin_quarantine_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest, bundle, _ = runtime_fixture(root, include_config=False)
            game = root / "game" / "LostCastle2.exe"
            game.parent.mkdir(parents=True)
            game.write_bytes(_make_fake_pe_with_unity_version(6000, 3, 23))
            manager = RuntimeSetupManager(manifest, bundle, lambda: game, backup_root=root / "backups")
            self.assertTrue(manager.install().ready)

            # Seed an interrupted transaction backup
            interrupted = root / "backups" / "bepinex_repair_20261201T000000Z-deadbeef"
            interrupted.mkdir(parents=True)
            (interrupted / RESTORE_MANIFEST_FILENAME).write_text(
                json.dumps({"schema_version": 2, "game_exe": str(game), "state": "applying", "originals": {}}),
                encoding="utf-8",
            )
            bad_mod = game.parent / "BepInEx" / "plugins" / "broken_mod" / "broken.dll"
            bad_mod.parent.mkdir(parents=True)
            bad_mod.write_bytes(b"not-a-valid-mod")

            doctor = RuntimeDoctor(manager, backup_root=root / "backups", game_running_provider=lambda _p: False)
            diag = doctor.diagnose()
            self.assertIsNotNone(diag.interrupted_transaction)
            assert diag.interrupted_transaction is not None
            self.assertEqual(diag.interrupted_transaction.resolve(), interrupted.resolve())
            self.assertIn("interrupted_transaction", {f.code for f in diag.findings})

            res = doctor.repair(
                quarantine_plugins=("BepInEx/plugins/broken_mod/broken.dll",),
                confirm_replace_existing=True,
            )
            self.assertTrue(res.ok, res.summary)
            self.assertFalse(bad_mod.exists())
            disabled = list((game.parent / "BepInEx" / "plugins_disabled").rglob("broken.dll"))
            self.assertEqual(len(disabled), 1)
            # Interrupted receipt marked recovered
            old_receipt = json.loads((interrupted / RESTORE_MANIFEST_FILENAME).read_text(encoding="utf-8-sig"))
            self.assertEqual(old_receipt["state"], "recovered")

            # Manual restore brings quarantined plugin back!
            restored = doctor.restore_last_backup()
            self.assertTrue(restored.ok)
            self.assertTrue(bad_mod.is_file())

    def test_p0_1_backup_lookup_and_restore_reject_cross_game_backup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest, bundle, _ = runtime_fixture(root, include_config=False)
            shared_backups = root / "shared_backups"
            game_a = root / "game_a" / "LostCastle2.exe"
            game_b = root / "game_b" / "LostCastle2.exe"
            for game in (game_a, game_b):
                game.parent.mkdir(parents=True)
                game.write_bytes(_make_fake_pe_with_unity_version(6000, 3, 23))
            (game_a.parent / "winhttp.dll").write_bytes(b"game-a-old-winhttp")
            (game_b.parent / "winhttp.dll").write_bytes(b"game-b-untouched-winhttp")

            active_game = [game_a]
            manager = RuntimeSetupManager(
                manifest, bundle, lambda: active_game[0], backup_root=shared_backups
            )
            doctor = RuntimeDoctor(
                manager, backup_root=shared_backups, game_running_provider=lambda _p: False
            )
            rep_a = doctor.repair(confirm_replace_existing=True)
            self.assertTrue(rep_a.ok, rep_a.summary)
            assert rep_a.backup_path is not None

            # Switch active path to Game B sharing the same backup_root
            active_game[0] = game_b
            diag_b = doctor.diagnose()
            self.assertIsNone(diag_b.latest_backup)
            self.assertIsNone(diag_b.interrupted_transaction)
            with self.assertRaises(RuntimeSetupError):
                doctor.restore_last_backup()
            with self.assertRaises(RuntimeSetupConflict):
                doctor.restore_last_backup(backup_path=rep_a.backup_path)
            # Game B remains completely untouched!
            self.assertEqual((game_b.parent / "winhttp.dll").read_bytes(), b"game-b-untouched-winhttp")

    def test_p0_2_restore_preflights_sha256_quarantine_and_self_rolls_back(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest, bundle, _ = runtime_fixture(root, include_config=False)
            game = root / "game" / "LostCastle2.exe"
            game.parent.mkdir(parents=True)
            game.write_bytes(_make_fake_pe_with_unity_version(6000, 3, 23))
            (game.parent / "winhttp.dll").write_bytes(b"original-winhttp-bytes")
            (game.parent / "doorstop_config.ini").write_bytes(b"original-doorstop-bytes")
            bad_mod = game.parent / "BepInEx" / "plugins" / "conflict.dll"
            bad_mod.parent.mkdir(parents=True)
            bad_mod.write_bytes(b"quarantined-mod-bytes")

            manager = RuntimeSetupManager(manifest, bundle, lambda: game, backup_root=root / "backups")
            doctor = RuntimeDoctor(manager, backup_root=root / "backups", game_running_provider=lambda _p: False)
            rep = doctor.repair(
                confirm_replace_existing=True,
                quarantine_plugins=("BepInEx/plugins/conflict.dll",),
            )
            self.assertTrue(rep.ok, rep.summary)
            assert rep.backup_path is not None
            live_winhttp_before = (game.parent / "winhttp.dll").read_bytes()
            live_doorstop_before = (game.parent / "doorstop_config.ini").read_bytes()

            # (A) Corrupt saved backup file -> fails preflight BEFORE overwriting live target!
            saved_winhttp = rep.backup_path / "original" / "winhttp.dll"
            good_saved_bytes = saved_winhttp.read_bytes()
            saved_winhttp.write_bytes(b"corrupted-backup-bytes!")
            bad_res = doctor.restore_last_backup()
            self.assertFalse(bad_res.ok)
            self.assertFalse(bad_res.rolled_back)
            self.assertEqual((game.parent / "winhttp.dll").read_bytes(), live_winhttp_before)
            saved_winhttp.write_bytes(good_saved_bytes)

            # (B) Missing quarantined DLL -> fails preflight BEFORE modifying any live file!
            quarantined = list((game.parent / "BepInEx" / "plugins_disabled").rglob("conflict.dll"))[0]
            quarantined_bytes = quarantined.read_bytes()
            quarantined.unlink()
            missing_q_res = doctor.restore_last_backup()
            self.assertFalse(missing_q_res.ok)
            self.assertEqual((game.parent / "winhttp.dll").read_bytes(), live_winhttp_before)
            self.assertEqual((game.parent / "doorstop_config.ini").read_bytes(), live_doorstop_before)
            quarantined.write_bytes(quarantined_bytes)

            # (C) Mid-restore write error stops immediately and self-rolls back to pre-restore state!
            real_write = RuntimeDoctor._write_atomic
            write_calls = [0]

            def fail_on_second_write(target: Path, content: bytes) -> None:
                write_calls[0] += 1
                if write_calls[0] == 2:
                    raise OSError("simulated mid-restore disk failure")
                real_write(target, content)

            with patch.object(RuntimeDoctor, "_write_atomic", side_effect=fail_on_second_write):
                mid_fail = doctor.restore_last_backup()
            self.assertFalse(mid_fail.ok)
            self.assertTrue(mid_fail.rolled_back)
            self.assertEqual((game.parent / "winhttp.dll").read_bytes(), live_winhttp_before)
            self.assertEqual((game.parent / "doorstop_config.ini").read_bytes(), live_doorstop_before)
            self.assertTrue(quarantined.is_file())
            self.assertFalse(bad_mod.exists())

            # Clean retry still succeeds completely!
            clean_restore = doctor.restore_last_backup()
            self.assertTrue(clean_restore.ok, clean_restore.summary)
            self.assertEqual((game.parent / "winhttp.dll").read_bytes(), b"original-winhttp-bytes")
            self.assertEqual((game.parent / "doorstop_config.ini").read_bytes(), b"original-doorstop-bytes")
            self.assertTrue(bad_mod.is_file())

    def test_p1_1_same_pid_lock_install_exclusion_and_stale_plan_consent(self) -> None:
        import threading
        from toolbox.runtime_setup import RuntimeOperationLock

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest, bundle, _ = runtime_fixture(root, include_config=False)
            game = root / "game" / "LostCastle2.exe"
            game.parent.mkdir(parents=True)
            game.write_bytes(_make_fake_pe_with_unity_version(6000, 3, 23))
            manager = RuntimeSetupManager(
                manifest,
                bundle,
                lambda: game,
                backup_root=root / "backups",
                game_running_provider=lambda _p: False,
            )
            doctor = RuntimeDoctor(manager, backup_root=root / "backups", game_running_provider=lambda _p: False)

            # (A) Same-PID worker thread cannot break or bypass active lock (neither Doctor nor SetupManager)
            lock_acquired = threading.Event()
            release_lock = threading.Event()
            holder_errors: list[Exception] = []

            def hold_lock() -> None:
                try:
                    with RuntimeOperationLock(game.parent):
                        lock_acquired.set()
                        release_lock.wait(timeout=5.0)
                except Exception as exc:
                    holder_errors.append(exc)

            worker = threading.Thread(target=hold_lock)
            worker.start()
            self.assertTrue(lock_acquired.wait(timeout=3.0))
            try:
                lock_file = game.parent / OPERATION_LOCK_FILENAME
                self.assertTrue(lock_file.is_file())
                with self.assertRaises(RuntimeSetupConflict):
                    doctor.repair(confirm_replace_existing=True)
                with self.assertRaises(RuntimeSetupConflict):
                    manager.install()
                # Live lock file must remain intact!
                self.assertTrue(lock_file.is_file())
            finally:
                release_lock.set()
                worker.join(timeout=3.0)
            self.assertEqual(holder_errors, [])
            self.assertFalse((game.parent / OPERATION_LOCK_FILENAME).exists())

            # (B) Stale pre-preview plan with will_replace_existing_bepinex=False must recheck under lock!
            stale_plan = doctor.build_repair_plan()
            self.assertFalse(stale_plan.will_replace_existing_bepinex)
            (game.parent / "winhttp.dll").write_bytes(b"suddenly-installed-bepinex")
            with self.assertRaises(RuntimeSetupConflict):
                doctor.repair(plan=stale_plan, confirm_replace_existing=False)
            self.assertEqual((game.parent / "winhttp.dll").read_bytes(), b"suddenly-installed-bepinex")

    def test_p1_2_retrying_interrupted_repair_preserves_true_pre_repair_originals(self) -> None:
        import hashlib

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest, bundle, _ = runtime_fixture(root, include_config=False)
            game = root / "game" / "LostCastle2.exe"
            game.parent.mkdir(parents=True)
            game.write_bytes(_make_fake_pe_with_unity_version(6000, 3, 23))

            true_original = b"TRUE-PRE-REPAIR-PLAYER-WINHTTP"
            halfway_broken = b"HALFWAY-MODIFIED-AFTER-CRASH"
            (game.parent / "winhttp.dll").write_bytes(halfway_broken)

            # Seed an interrupted 'applying' backup holding the true pre-repair original
            interrupted = root / "backups" / "bepinex_repair_20261201T000000Z-crashed1"
            (interrupted / "original").mkdir(parents=True)
            (interrupted / "original" / "winhttp.dll").write_bytes(true_original)
            (interrupted / RESTORE_MANIFEST_FILENAME).write_text(
                json.dumps(
                    {
                        "schema_version": 2,
                        "game_exe": str(game),
                        "state": "applying",
                        "originals": {
                            "winhttp.dll": {
                                "size_bytes": len(true_original),
                                "sha256": hashlib.sha256(true_original).hexdigest().upper(),
                            }
                        },
                        "quarantine_moves": [],
                    }
                ),
                encoding="utf-8",
            )

            manager = RuntimeSetupManager(manifest, bundle, lambda: game, backup_root=root / "backups")
            doctor = RuntimeDoctor(manager, backup_root=root / "backups", game_running_provider=lambda _p: False)
            res = doctor.repair(confirm_replace_existing=True)
            self.assertTrue(res.ok, res.summary)
            assert res.backup_path is not None
            # The new backup captured the TRUE pre-repair original, NOT the halfway-broken state!
            self.assertEqual((res.backup_path / "original" / "winhttp.dll").read_bytes(), true_original)

            # Restoring the new backup brings back the TRUE pre-repair original!
            restored = doctor.restore_last_backup()
            self.assertTrue(restored.ok, restored.summary)
            self.assertEqual((game.parent / "winhttp.dll").read_bytes(), true_original)

    def test_p1_3_non_utf8_bepinex_cfg_is_never_overwritten(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest, bundle, _ = runtime_fixture(root, include_config=False)
            game = root / "game" / "LostCastle2.exe"
            game.parent.mkdir(parents=True)
            game.write_bytes(_make_fake_pe_with_unity_version(6000, 3, 23))
            cfg_path = game.parent / "BepInEx" / "config" / "BepInEx.cfg"
            cfg_path.parent.mkdir(parents=True)
            raw_non_utf8 = b"[CustomSection]\nUserKey = \xff\xfe\x80\n[Logging.Console]\nEnabled = true\n"
            cfg_path.write_bytes(raw_non_utf8)

            manager = RuntimeSetupManager(manifest, bundle, lambda: game, backup_root=root / "backups")
            doctor = RuntimeDoctor(manager, backup_root=root / "backups", game_running_provider=lambda _p: False)
            diag = doctor.diagnose()
            self.assertIn("bepinex_cfg_unreadable", {f.code for f in diag.findings})
            with self.assertRaises(RuntimeSetupConflict):
                doctor.repair(confirm_replace_existing=True)
            self.assertEqual(cfg_path.read_bytes(), raw_non_utf8)

    def test_r2_startup_replace_marks_applying_and_doctor_recovers_prepared_or_applying(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest, bundle, _ = runtime_fixture(root, include_config=False)
            game = root / "game" / "LostCastle2.exe"
            game.parent.mkdir(parents=True)
            game.write_bytes(_make_fake_pe_with_unity_version(6000, 3, 23))
            true_original = b"STARTUP-TRUE-ORIGINAL-WINHTTP"
            (game.parent / "winhttp.dll").write_bytes(true_original)

            # Verify RuntimeSetupManager._replace_runtime writes state='applying' BEFORE mutating live files
            observed_states: list[str] = []
            manager = RuntimeSetupManager(
                manifest,
                bundle,
                lambda: game,
                backup_root=root / "backups",
                game_running_provider=lambda _p: False,
            )
            real_write = RuntimeSetupManager._write_atomic

            def spy_write(target: Path, content: bytes) -> None:
                if target.name == "winhttp.dll" and manager.last_backup_path is not None:
                    receipt_now = json.loads(
                        (manager.last_backup_path / "manifest.json").read_text(encoding="utf-8-sig")
                    )
                    observed_states.append(receipt_now["state"])
                real_write(target, content)

            with patch.object(RuntimeSetupManager, "_write_atomic", side_effect=spy_write):
                status = manager.install(replace_existing=True)
            self.assertTrue(status.ready)
            self.assertEqual(observed_states, ["applying"])

            # Simulate a legacy 'prepared' startup journal that already mutated winhttp.dll before crash
            assert manager.last_backup_path is not None
            receipt_path = manager.last_backup_path / "manifest.json"
            legacy_receipt = json.loads(receipt_path.read_text(encoding="utf-8-sig"))
            legacy_receipt["state"] = "prepared"
            receipt_path.write_text(json.dumps(legacy_receipt), encoding="utf-8")
            (game.parent / "winhttp.dll").write_bytes(b"HALFWAY-BROKEN-AFTER-PREPARED-CRASH")

            doctor = RuntimeDoctor(manager, backup_root=root / "backups", game_running_provider=lambda _p: False)
            rep = doctor.repair(confirm_replace_existing=True)
            self.assertTrue(rep.ok, rep.summary)
            assert rep.backup_path is not None
            # Doctor recovered the true original from the 'prepared' startup backup BEFORE taking new backup!
            self.assertEqual((rep.backup_path / "original" / "winhttp.dll").read_bytes(), true_original)
            restored = doctor.restore_last_backup()
            self.assertTrue(restored.ok, restored.summary)
            self.assertEqual((game.parent / "winhttp.dll").read_bytes(), true_original)

    def test_r2_p1b_restore_rolls_back_live_files_when_receipt_finalization_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest, bundle, _ = runtime_fixture(root, include_config=False)
            game = root / "game" / "LostCastle2.exe"
            game.parent.mkdir(parents=True)
            game.write_bytes(_make_fake_pe_with_unity_version(6000, 3, 23))
            (game.parent / "winhttp.dll").write_bytes(b"pre-repair-winhttp")

            manager = RuntimeSetupManager(manifest, bundle, lambda: game, backup_root=root / "backups")
            doctor = RuntimeDoctor(manager, backup_root=root / "backups", game_running_provider=lambda _p: False)
            rep = doctor.repair(confirm_replace_existing=True)
            self.assertTrue(rep.ok, rep.summary)
            assert rep.backup_path is not None
            live_after_repair = (game.parent / "winhttp.dll").read_bytes()
            receipt_path = rep.backup_path / RESTORE_MANIFEST_FILENAME

            # Fail specifically when writing restore_manifest.json (receipt finalization!)
            real_write = RuntimeDoctor._write_atomic

            def fail_receipt_commit(target: Path, content: bytes) -> None:
                if target.resolve() == receipt_path.resolve():
                    raise OSError("simulated receipt commit failure")
                real_write(target, content)

            with patch.object(RuntimeDoctor, "_write_atomic", side_effect=fail_receipt_commit):
                res = doctor.restore_last_backup()
            self.assertFalse(res.ok)
            self.assertTrue(res.rolled_back)
            # Live files must be rolled back to pre-restore state AND receipt remains 'complete'
            self.assertEqual((game.parent / "winhttp.dll").read_bytes(), live_after_repair)
            receipt_after = json.loads(receipt_path.read_text(encoding="utf-8-sig"))
            self.assertEqual(receipt_after["state"], "complete")


class TransportBackoffAndInputTests(unittest.TestCase):
    def test_combat_bridge_client_backoff_and_pipe_unavailable_dedup(self) -> None:
        inbox = CombatInbox()
        aggregator = CombatAggregator()
        validator = CombatEventValidator.from_file(PROJECT_ROOT / "contracts/combat_event.schema.json")
        game_running = True
        pump = CombatEventPump(
            inbox,
            validator,
            aggregator,
            game_running_provider=lambda: game_running,
        )
        # Seed an active session
        inbox.publish_event({
            "schema_version": 2,
            "event_id": "s1:0",
            "event_type": "status",
            "session_id": "s1",
            "sequence": 0,
            "monotonic_ms": 0,
            "room_id": None,
            "aggregate": False,
            "hook_path": "bridge.lifecycle",
            "status": "session_started",
        })
        pump.drain()

        # Consecutive pipe_unavailable notices only increment data_gap_count ONCE
        inbox.publish_notice("disconnected", "pipe_unavailable")
        inbox.publish_notice("disconnected", "pipe_unavailable")
        inbox.publish_notice("disconnected", "pipe_unavailable")
        pump.drain()
        self.assertEqual(aggregator.snapshot().data_gap_count, 1)

        # When game is stopped, disconnected notice does NOT increment data_gap_count
        game_running = False
        pump.fault_code = None
        inbox.publish_notice("disconnected", "game_not_running")
        pump.drain()
        self.assertEqual(aggregator.snapshot().data_gap_count, 1)

        # Backoff schedule is 1s -> 2s -> 5s by default
        client = CombatBridgeClient(inbox, connector=lambda: (_ for _ in ()).throw(OSError("no pipe")))
        self.assertEqual(client.next_reconnect_delay(1), 1.0)
        self.assertEqual(client.next_reconnect_delay(2), 2.0)
        self.assertEqual(client.next_reconnect_delay(3), 5.0)
        self.assertEqual(client.next_reconnect_delay(10), 5.0)

    def test_p1_9_combat_pump_handles_game_running_provider_oserror_without_dropping_batch(self) -> None:
        inbox = CombatInbox()
        aggregator = CombatAggregator()
        validator = CombatEventValidator.from_file(PROJECT_ROOT / "contracts/combat_event.schema.json")
        pump = CombatEventPump(
            inbox,
            validator,
            aggregator,
            game_running_provider=lambda: (_ for _ in ()).throw(OSError("process probe failed")),
        )
        inbox.publish_event({
            "schema_version": 2,
            "event_id": "s1:0",
            "event_type": "status",
            "session_id": "s1",
            "sequence": 0,
            "monotonic_ms": 0,
            "room_id": None,
            "aggregate": False,
            "hook_path": "bridge.lifecycle",
            "status": "session_started",
        })
        pump.drain()

        # Enqueue disconnect notice followed by session_ended in the SAME drain batch
        inbox.publish_notice("disconnected", "pipe_broken")
        inbox.publish_event({
            "schema_version": 2,
            "event_id": "s1:1",
            "event_type": "status",
            "session_id": "s1",
            "sequence": 1,
            "monotonic_ms": 500,
            "room_id": None,
            "aggregate": False,
            "hook_path": "bridge.lifecycle",
            "status": "session_ended",
        })
        report = pump.drain()
        self.assertEqual(report.notices, 1)
        self.assertEqual(report.processed_events, 1)
        self.assertEqual(aggregator.snapshot().connection_state, "ended")

    def test_windows_send_input_populates_scan_code_and_extended_flag(self) -> None:
        backend = WindowsSendInputBackend.__new__(WindowsSendInputBackend)
        captured: list[object] = []

        def fake_send_input(_count, ptr, _size):
            captured.append(ptr._obj.ki)
            return 1

        backend._user32 = Mock()
        backend._user32.MapVirtualKeyW.side_effect = lambda vk, _mode: 0x52 if vk == 0x2D else 0x24
        backend._user32.SendInput.side_effect = fake_send_input

        backend.key_down("INS")
        backend.key_up("INS")
        backend.key_down("J")
        backend.key_up("J")

        self.assertEqual(captured[0].wScan, 0x52)
        self.assertEqual(captured[0].dwFlags, KEYEVENTF_EXTENDEDKEY)
        self.assertEqual(captured[1].dwFlags, KEYEVENTF_EXTENDEDKEY | KEYEVENTF_KEYUP)
        self.assertEqual(captured[2].wScan, 0x24)
        self.assertEqual(captured[2].dwFlags, 0)
        self.assertEqual(captured[3].dwFlags, KEYEVENTF_KEYUP)
        self.assertEqual(parse_hotkey_chord("Ctrl+Delete"), ("CTRL", "DEL"))

    def test_macro_config_reads_utf8_bom_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "macros.json"
            payload = {
                "schema_version": 1,
                "emergency_stop": {"key": "F12", "modifiers": ["CTRL", "SHIFT"]},
                "profiles": [],
            }
            path.write_bytes(b"\xef\xbb\xbf" + json.dumps(payload).encode("utf-8"))
            profiles, errors = load_macro_config(path)
            self.assertEqual(profiles, ())
            self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
