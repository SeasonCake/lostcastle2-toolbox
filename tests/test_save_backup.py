from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from toolbox import save_backup
from toolbox.save_backup import (
    MANIFEST_FILENAME,
    SaveBackupError,
    SaveBackupGameRunning,
    create_save_backup,
    default_save_root,
    list_save_backups,
    restore_save_backup,
)


def _seed_save_tree(root: Path) -> Path:
    save_root = root / "DataFile"
    (save_root / "GameData" / "1564982118").mkdir(parents=True, exist_ok=True)
    (save_root / "GameData" / "profile.sav").write_bytes(b"profile-v1-bytes")
    (save_root / "GameData" / "1564982118" / "inscription.dat").write_bytes(b"gems-v1-payload-123456")
    (save_root / "GameData" / "History_1").mkdir(parents=True, exist_ok=True)
    (save_root / "GameData" / "History_1" / "slot0.dat").write_bytes(b"history-slot-0")
    return save_root


class SaveBackupTests(unittest.TestCase):
    def test_default_save_root_resolves_local_low_from_localappdata(self) -> None:
        with patch.dict(os.environ, {"LOCALAPPDATA": r"C:\Users\tester\AppData\Local"}):
            resolved = default_save_root()
        self.assertEqual(
            resolved,
            Path(r"C:\Users\tester\AppData\LocalLow\HunterStudio\LostCastle2\DataFile"),
        )

    def test_create_list_rotate_and_restore_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            save_root = _seed_save_tree(root)
            backup_root = root / "save_backups"

            rec1 = create_save_backup(backup_root, save_root=save_root, reason="soulstone_write", max_backups=2)
            self.assertTrue(rec1.path.is_file())
            self.assertEqual(rec1.file_count, 3)
            self.assertEqual(rec1.reason, "soulstone_write")
            self.assertEqual(len(rec1.zip_sha256), 64)

            with zipfile.ZipFile(rec1.path, "r") as zf:
                self.assertIsNone(zf.testzip())
                manifest_raw = zf.read(MANIFEST_FILENAME)
                self.assertFalse(manifest_raw.startswith(b"\xef\xbb\xbf"))
                manifest = json.loads(manifest_raw.decode("utf-8"))
                self.assertEqual(manifest["schema_version"], 1)
                self.assertEqual(manifest["file_count"], 3)

            # Mutate live save & create 2 more backups to exercise max_backups=2 rotation
            (save_root / "GameData" / "profile.sav").write_bytes(b"profile-v2")
            rec2 = create_save_backup(backup_root, save_root=save_root, reason="second", max_backups=2)
            (save_root / "GameData" / "profile.sav").write_bytes(b"profile-v3")
            extra_file = save_root / "GameData" / "extra_after_v2.dat"
            extra_file.write_bytes(b"should-be-removed-on-restore")
            rec3 = create_save_backup(backup_root, save_root=save_root, reason="third", max_backups=2)

            listed = list_save_backups(backup_root)
            self.assertEqual(len(listed), 2)
            self.assertEqual({item.path.resolve() for item in listed}, {rec2.path.resolve(), rec3.path.resolve()})
            self.assertFalse(rec1.path.exists())

            # Restore rec2 (with game stopped double-check) -> reverts v3 -> v2 & deletes extra_after_v2.dat
            restored = restore_save_backup(rec2.path, save_root=save_root, game_running_provider=lambda: False)
            self.assertEqual(restored.path.resolve(), rec2.path.resolve())
            self.assertEqual((save_root / "GameData" / "profile.sav").read_bytes(), b"profile-v2")
            self.assertFalse(extra_file.exists())

    def test_create_rejects_missing_empty_nested_or_symlinked_children(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            backup_root = root / "backups"
            with self.assertRaises(SaveBackupError):
                create_save_backup(backup_root, save_root=root / "missing")

            empty = root / "empty"
            empty.mkdir()
            with self.assertRaises(SaveBackupError):
                create_save_backup(backup_root, save_root=empty)

            save_root = _seed_save_tree(root)
            with self.assertRaises(SaveBackupError):
                create_save_backup(save_root / "nested_backups", save_root=save_root)

            target_child = (save_root / "GameData" / "profile.sav").resolve()
            real_is_reparse = save_backup._is_reparse_or_symlink

            def fake_reparse(path: Path) -> bool:
                try:
                    if path.resolve() == target_child:
                        return True
                except OSError:
                    pass
                return real_is_reparse(path)

            with patch.object(save_backup, "_is_reparse_or_symlink", side_effect=fake_reparse):
                with self.assertRaises(SaveBackupError):
                    create_save_backup(backup_root, save_root=save_root)

    def test_restore_blocks_running_or_unknown_game_and_corrupt_or_traversal_zip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            save_root = _seed_save_tree(root)
            backup_root = root / "backups"
            rec = create_save_backup(backup_root, save_root=save_root)
            (save_root / "GameData" / "profile.sav").write_bytes(b"live-v2")

            # Running game blocks restore
            with self.assertRaises(SaveBackupGameRunning):
                restore_save_backup(rec.path, save_root=save_root, game_running_provider=lambda: True)
            # Unknown game state blocks restore (fail-closed)
            with self.assertRaises(SaveBackupGameRunning):
                restore_save_backup(rec.path, save_root=save_root, game_running_provider=lambda: None)
            # Provider exception blocks restore (fail-closed)
            with self.assertRaises(SaveBackupGameRunning):
                restore_save_backup(
                    rec.path,
                    save_root=save_root,
                    game_running_provider=lambda: (_ for _ in ()).throw(OSError("probe failed")),
                )
            self.assertEqual((save_root / "GameData" / "profile.sav").read_bytes(), b"live-v2")

            # Tampered SHA-256 in manifest fails preflight BEFORE touching live save
            tampered_zip = root / "tampered.zip"
            with zipfile.ZipFile(tampered_zip, "w") as zf:
                payload = b"corrupted-save"
                zf.writestr("data/GameData/profile.sav", payload)
                zf.writestr(
                    MANIFEST_FILENAME,
                    json.dumps(
                        {
                            "schema_version": 1,
                            "created_at": "2026-12-08T00:00:00Z",
                            "reason": "test",
                            "save_root": str(save_root),
                            "file_count": 1,
                            "total_bytes": len(payload),
                            "files": [
                                {
                                    "path": "GameData/profile.sav",
                                    "size_bytes": len(payload),
                                    "sha256": "F" * 64,
                                }
                            ],
                        }
                    ),
                )
            with self.assertRaises(SaveBackupError):
                restore_save_backup(tampered_zip, save_root=save_root, game_running_provider=lambda: False)
            self.assertEqual((save_root / "GameData" / "profile.sav").read_bytes(), b"live-v2")

            # Traversal entry fails preflight BEFORE touching live save
            traversal_zip = root / "traversal.zip"
            with zipfile.ZipFile(traversal_zip, "w") as zf:
                data = b"evil"
                sha = hashlib.sha256(data).hexdigest().upper()
                zf.writestr("data/../escape.sav", data)
                zf.writestr(
                    MANIFEST_FILENAME,
                    json.dumps(
                        {
                            "schema_version": 1,
                            "created_at": "2026-12-08T00:00:00Z",
                            "reason": "test",
                            "save_root": str(save_root),
                            "file_count": 1,
                            "total_bytes": len(data),
                            "files": [{"path": "../escape.sav", "size_bytes": len(data), "sha256": sha}],
                        }
                    ),
                )
            with self.assertRaises(SaveBackupError):
                restore_save_backup(traversal_zip, save_root=save_root, game_running_provider=lambda: False)
            self.assertFalse((root / "escape.sav").exists())

            # Case-folded Windows duplicate destination fails preflight
            dup_zip = root / "dup.zip"
            with zipfile.ZipFile(dup_zip, "w") as zf:
                data = b"abc"
                sha = hashlib.sha256(data).hexdigest().upper()
                zf.writestr("data/GameData/Profile.sav", data)
                zf.writestr("data/GameData/profile.sav", data)
                zf.writestr(
                    MANIFEST_FILENAME,
                    json.dumps(
                        {
                            "schema_version": 1,
                            "created_at": "2026-12-08T00:00:00Z",
                            "reason": "test",
                            "save_root": str(save_root),
                            "file_count": 1,
                            "total_bytes": len(data),
                            "files": [{"path": "GameData/profile.sav", "size_bytes": len(data), "sha256": sha}],
                        }
                    ),
                )
            with self.assertRaises(SaveBackupError):
                restore_save_backup(dup_zip, save_root=save_root, game_running_provider=lambda: False)

    def test_restore_self_rolls_back_on_mid_restore_write_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            save_root = _seed_save_tree(root)
            backup_root = root / "backups"
            rec = create_save_backup(backup_root, save_root=save_root)

            # Change live files to v2 state
            (save_root / "GameData" / "profile.sav").write_bytes(b"live-profile-v2")
            (save_root / "GameData" / "1564982118" / "inscription.dat").write_bytes(b"live-gems-v2")
            (save_root / "GameData" / "History_1" / "slot0.dat").write_bytes(b"live-history-v2")

            real_write = save_backup._atomic_write_from_file
            calls = [0]

            def fail_on_second(source: Path, target: Path) -> None:
                calls[0] += 1
                if calls[0] == 2:
                    raise OSError("simulated disk write failure")
                real_write(source, target)

            with patch.object(save_backup, "_atomic_write_from_file", side_effect=fail_on_second):
                with self.assertRaises(SaveBackupError) as ctx:
                    restore_save_backup(rec.path, save_root=save_root, game_running_provider=lambda: False)
            self.assertIn("已自动回滚", str(ctx.exception))
            # Exact pre-restore v2 bytes restored!
            self.assertEqual((save_root / "GameData" / "profile.sav").read_bytes(), b"live-profile-v2")
            self.assertEqual((save_root / "GameData" / "1564982118" / "inscription.dat").read_bytes(), b"live-gems-v2")
            self.assertEqual((save_root / "GameData" / "History_1" / "slot0.dat").read_bytes(), b"live-history-v2")

    def test_p0_case_only_filename_diff_preserves_live_file_on_restore_and_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            save_root = root / "DataFile"
            (save_root / "GameData").mkdir(parents=True)
            (save_root / "GameData" / "profile.sav").write_bytes(b"backup-lower-v1")
            (save_root / "GameData" / "second.sav").write_bytes(b"backup-second-v1")
            backup_root = root / "backups"
            rec = create_save_backup(backup_root, save_root=save_root)

            # Rename live file to different casing (Profile.sav vs archived profile.sav)
            (save_root / "GameData" / "profile.sav").unlink()
            (save_root / "GameData" / "Profile.sav").write_bytes(b"live-upper-v2")
            (save_root / "GameData" / "second.sav").write_bytes(b"live-second-v2")

            # (A) Mid-restore failure on 2nd file rolls back WITHOUT deleting Profile.sav!
            real_write = save_backup._atomic_write_from_file
            calls = [0]

            def fail_second(source: Path, target: Path) -> None:
                calls[0] += 1
                if calls[0] == 2:
                    raise OSError("fail second write")
                real_write(source, target)

            with patch.object(save_backup, "_atomic_write_from_file", side_effect=fail_second):
                with self.assertRaises(SaveBackupError):
                    restore_save_backup(rec.path, save_root=save_root, game_running_provider=lambda: False)
            self.assertTrue((save_root / "GameData" / "Profile.sav").is_file())
            self.assertEqual((save_root / "GameData" / "Profile.sav").read_bytes(), b"live-upper-v2")

            # (B) Clean restore overwrites without treating Profile.sav as an extra to delete!
            restore_save_backup(rec.path, save_root=save_root, game_running_provider=lambda: False)
            self.assertTrue((save_root / "GameData" / "profile.sav").is_file())
            self.assertEqual((save_root / "GameData" / "profile.sav").read_bytes(), b"backup-lower-v1")

    def test_p0_failed_rollback_retains_recovery_snapshot_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            save_root = _seed_save_tree(root)
            backup_root = root / "backups"
            rec = create_save_backup(backup_root, save_root=save_root)
            (save_root / "GameData" / "profile.sav").write_bytes(b"precious-pre-restore-bytes")

            real_write = save_backup._atomic_write_from_file
            calls = [0]

            def fail_after_first(source: Path, target: Path) -> None:
                calls[0] += 1
                if calls[0] >= 2:
                    raise OSError("persistent write error during restore and rollback")
                real_write(source, target)

            with patch.object(save_backup, "_atomic_write_from_file", side_effect=fail_after_first):
                with self.assertRaises(SaveBackupError) as ctx:
                    restore_save_backup(rec.path, save_root=save_root, game_running_provider=lambda: False)
            recovery_dir = ctx.exception.recovery_dir
            self.assertIsNotNone(recovery_dir)
            assert recovery_dir is not None
            self.assertTrue(recovery_dir.is_dir())
            self.assertEqual(
                (recovery_dir / "GameData" / "profile.sav").read_bytes(),
                b"precious-pre-restore-bytes",
            )
            self.assertIn(str(recovery_dir), str(ctx.exception))

    def test_p0_rotation_never_deletes_unrecognized_or_corrupt_zip_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            save_root = _seed_save_tree(root)
            backup_root = root / "backups"
            backup_root.mkdir()
            unrelated = backup_root / "lc2_save_20200101_000000_user_archive.zip"
            with zipfile.ZipFile(unrelated, "w") as zf:
                zf.writestr("notes.txt", b"keep-my-personal-file")
            corrupt = backup_root / "lc2_save_20200102_000000_corrupt.zip"
            corrupt.write_bytes(b"not-a-zip")

            rec1 = create_save_backup(backup_root, save_root=save_root, reason="first", max_backups=1)
            rec2 = create_save_backup(backup_root, save_root=save_root, reason="second", max_backups=1)
            self.assertFalse(rec1.path.exists())
            self.assertTrue(rec2.path.is_file())
            self.assertTrue(unrelated.is_file())
            self.assertTrue(corrupt.is_file())

    def test_p1_missing_provider_walk_error_two_way_nesting_aliases_and_cached_listing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            save_root = _seed_save_tree(root)
            backup_root = root / "backups"

            # Two-way nesting: backup_root containing save_root rejected BEFORE mkdir
            with self.assertRaises(SaveBackupError):
                create_save_backup(root, save_root=save_root)
            new_nested = save_root / "not_created_dir"
            with self.assertRaises(SaveBackupError):
                create_save_backup(new_nested, save_root=save_root)
            self.assertFalse(new_nested.exists())

            # os.walk onerror propagates as SaveBackupError (never produces partial backup)
            def failing_walk(_top, followlinks=False, onerror=None):
                assert onerror is not None
                onerror(PermissionError("denied subdir"))
                return iter(())

            with patch.object(save_backup.os, "walk", side_effect=failing_walk):
                with self.assertRaises(SaveBackupError):
                    create_save_backup(backup_root, save_root=save_root)

            rec = create_save_backup(backup_root, save_root=save_root)

            # Missing game_running_provider MUST fail closed
            with self.assertRaises(SaveBackupGameRunning):
                restore_save_backup(rec.path, save_root=save_root)

            # Windows alias paths rejected before staging
            for bad_arc, bad_manifest_path in (
                ("data/./GameData/profile.sav", "./GameData/profile.sav"),
                ("data/GameData/NUL.sav", "GameData/NUL.sav"),
                ("data/GameData/profile.sav ", "GameData/profile.sav "),
                ("data/GameData/profile.sav.", "GameData/profile.sav."),
            ):
                alias_zip = root / f"alias_{abs(hash(bad_arc))}.zip"
                with zipfile.ZipFile(alias_zip, "w") as zf:
                    data = b"x"
                    sha = hashlib.sha256(data).hexdigest().upper()
                    zf.writestr(bad_arc, data)
                    zf.writestr(
                        MANIFEST_FILENAME,
                        json.dumps(
                            {
                                "schema_version": 1,
                                "created_at": "2026-12-08T00:00:00Z",
                                "reason": "test",
                                "save_root": str(save_root),
                                "file_count": 1,
                                "total_bytes": 1,
                                "files": [{"path": bad_manifest_path, "size_bytes": 1, "sha256": sha}],
                            }
                        ),
                    )
                with self.assertRaises(SaveBackupError):
                    restore_save_backup(alias_zip, save_root=save_root, game_running_provider=lambda: False)

            # Cached list_save_backups default verify_sha256=False never hashes ZIPs and hits cache on repeat
            with patch.object(save_backup, "_sha256_file", side_effect=AssertionError("must not hash")) as _no_hash:
                first = list_save_backups(backup_root)
                self.assertEqual(len(first), 1)
                self.assertEqual(first[0].zip_sha256, "")
            with patch.object(save_backup, "_record_from_zip", side_effect=AssertionError("must hit cache")):
                second = list_save_backups(backup_root)
                self.assertEqual(len(second), 1)
            # Explicit verify_sha256=True still computes full SHA-256
            verified = list_save_backups(backup_root, verify_sha256=True)
            self.assertEqual(verified[0].zip_sha256, rec.zip_sha256)

            # Oversized entry count rejected BEFORE decompression
            with patch.object(save_backup, "MAX_ZIP_ENTRIES", 1):
                with self.assertRaises(SaveBackupError):
                    restore_save_backup(rec.path, save_root=save_root, game_running_provider=lambda: False)


if __name__ == "__main__":
    unittest.main()
