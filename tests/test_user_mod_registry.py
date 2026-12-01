from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from toolbox.mod_inspector import DEFAULT_UNKNOWN_AUTHOR, ModPackageInspector
from toolbox.user_mod_registry import UserModRegistry


class UserModRegistryTests(unittest.TestCase):
    def make_inspector(self) -> ModPackageInspector:
        # C-03: works even without 7z.exe for DLLs/folders/ZIPs
        return ModPackageInspector(None)

    def test_utf8_bom_catalog_loads_and_blank_author_defaults_to_unified_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            dll = root / "SampleUserMod.dll"
            dll.write_bytes(b"user-mod-bytes")
            inspector = self.make_inspector()
            draft = inspector.inspect(dll)
            registry = UserModRegistry(root / "registry", inspector)
            registered = registry.register(
                draft,
                {
                    "name": "测试自有模组",
                    "version": "1.0.0",
                    "author": "",
                    "summary": "测试统一默认作者署名",
                    "usage_hint": "重启游戏生效",
                },
                reserved_ids=set(),
            )
            self.assertEqual(registered.descriptor.display.author, DEFAULT_UNKNOWN_AUTHOR)

            # Re-write with UTF-8 BOM (C-01) and verify load succeeds cleanly
            raw = registry.catalog_path.read_bytes()
            registry.catalog_path.write_bytes(b"\xef\xbb\xbf" + raw)
            catalog, overrides = registry.load()
            self.assertIsNotNone(catalog)
            assert catalog is not None
            self.assertEqual(len(catalog.entries), 1)
            self.assertEqual(catalog.entries[0].display.author, DEFAULT_UNKNOWN_AUTHOR)
            self.assertIn(registered.descriptor.mod_id, overrides)

    def test_corrupt_catalog_is_quarantined_without_crashing_startup(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            registry = UserModRegistry(root / "registry", self.make_inspector())
            registry.catalog_path.write_text("{broken json!!!", encoding="utf-8")

            catalog, overrides = registry.load()
            self.assertIsNone(catalog)
            self.assertEqual(overrides, {})
            self.assertFalse(registry.catalog_path.exists())
            self.assertIsNotNone(registry.last_quarantined_path)
            assert registry.last_quarantined_path is not None
            self.assertTrue(registry.last_quarantined_path.is_file())
            self.assertIn(".corrupt.", registry.last_quarantined_path.name)
            self.assertTrue(registry.last_quarantined_path.name.endswith(".bak"))
            self.assertTrue(registry.last_load_warnings)

    def test_colliding_user_mod_id_is_auto_disambiguated_on_load(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            dll = root / "TeamStats.dll"
            dll.write_bytes(b"user-teamstats-bytes")
            inspector = self.make_inspector()
            draft = inspector.inspect(dll)
            registry = UserModRegistry(root / "registry", inspector)
            registered = registry.register(
                draft,
                {
                    "name": "用户版队友状态",
                    "version": "1.0",
                    "author": "未知",
                    "summary": "测试重名自动避让",
                    "usage_hint": "按 F6 打开",
                },
                reserved_ids=set(),
            )
            orig_id = registered.descriptor.mod_id
            self.assertEqual(registered.descriptor.display.author, DEFAULT_UNKNOWN_AUTHOR)

            # Simulate new curated catalog claiming orig_id -> startup must not crash
            catalog, overrides = registry.load(reserved_ids={orig_id})
            self.assertIsNotNone(catalog)
            assert catalog is not None
            new_id = catalog.entries[0].mod_id
            self.assertNotEqual(new_id, orig_id)
            self.assertTrue(new_id.startswith(f"{orig_id}-"))
            self.assertEqual(overrides[new_id], registered.payload_root)
            self.assertTrue(registry.last_load_warnings)
            # Original JSON payload folder remains intact
            self.assertTrue((overrides[new_id] / "TeamStats.dll").is_file())
            # Also verify schema-version mismatch is quarantined cleanly
            registry.catalog_path.write_text(json.dumps({"schema_version": 99, "entries": []}), encoding="utf-8")
            bad_cat, bad_ov = registry.load()
            self.assertIsNone(bad_cat)
            self.assertEqual(bad_ov, {})
            self.assertIsNotNone(registry.last_quarantined_path)


if __name__ == "__main__":
    unittest.main()
