from pathlib import Path
import json
import tempfile
import time
import unittest

from toolbox.game_features import (
    FEATURE_DIRECTORY,
    REQUEST_TIMEOUT_MS,
    RUNTIME_CORE_MARKER,
    SETTINGS_SCHEMA_VERSION,
    DemoGameFeatureService,
    GameFeatureError,
    GameFeatureService,
    delete_loadout_preset,
    export_loadout_preset,
    feature_value,
    import_loadout_preset,
    list_loadout_presets,
    parse_feature_snapshot,
    save_loadout_preset,
)


def make_game_fixture(tmp: str, *, with_runtime: bool = True) -> Path:
    game = Path(tmp) / "LostCastle2.exe"
    game.write_bytes(b"fixture")
    if with_runtime:
        marker = game.parent / RUNTIME_CORE_MARKER
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_bytes(b"il2cpp-core")
    return game


def payload(now: int, *, pid: int = 42) -> dict:
    return {
        "schema_version": 1, "game_pid": pid, "captured_at": now,
        "state": "ready", "team": [{
            "slot": 1, "name": "队友", "is_local": False, "resources_state": "not_synced",
            "resources": {"gold": 0}, "equipment": {"weapon": "雷霆双刀", "armor": "祈雨服"},
            "items": [], "inscriptions": [],
        }],
        "loadout": {"in_camp": True, "equipment": [{"id": "Sword_001", "name": "测试武器", "kind": "Weapon"}], "inscriptions": [], "gems": [], "enchantments": []},
    }


class GameFeatureTests(unittest.TestCase):
    def test_unsynced_zero_is_presented_as_unknown_while_known_zero_remains_zero(self):
        raw = payload(10000)
        parsed = parse_feature_snapshot(raw, 42, 10001)
        self.assertEqual(parsed.state, "ready")
        self.assertEqual(feature_value(parsed.team[0]["resources"]["gold"]), "未同步")
        self.assertEqual(parsed.team[0]["equipment"], {"weapon": "雷霆双刀", "armor": "祈雨服"})
        raw["team"][0]["resources_state"] = "ready"
        self.assertEqual(feature_value(parse_feature_snapshot(raw, 42, 10001).team[0]["resources"]["gold"]), "0")
        self.assertEqual(feature_value(float("nan")), "未同步")

    def test_old_process_stale_future_clock_skew_and_colliding_roster(self):
        # Small clock skew up to 2000ms future is tolerated (H-09)
        for captured_at in (10000, 10015, 12000):
            raw = payload(captured_at)
            self.assertEqual(parse_feature_snapshot(raw, 42, 10000).state, "ready")
        # Beyond 2000ms future or >5000ms old or wrong PID is rejected
        for patch, expected in (
            ({"game_pid": 43}, "waiting"),
            ({"captured_at": 0}, "stale"),
            ({"captured_at": 12001}, "stale"),
        ):
            raw = payload(10000); raw.update(patch)
            self.assertEqual(parse_feature_snapshot(raw, 42, 10000).state, expected)
        raw = payload(10000); raw["team"] *= 2
        self.assertEqual(parse_feature_snapshot(raw, 42, 10000).state, "invalid")

    def test_player_name_is_sanitized_and_missing_equipment_defaults_cleanly(self):
        raw = payload(10000)
        raw["team"][0]["name"] = "冒险者\r\n\t一号\x00"
        raw["team"][0].pop("equipment", None)
        parsed = parse_feature_snapshot(raw, 42, 10000)
        self.assertEqual(parsed.state, "ready")
        self.assertEqual(parsed.team[0]["name"], "冒险者 一号")
        self.assertEqual(parsed.team[0]["equipment"], {"weapon": "", "armor": ""})

    def test_partial_and_bad_loadout_do_not_become_ready(self):
        for key in ("equipment", "inscriptions", "gems", "enchantments"):
            raw = payload(10000); raw["loadout"][key] = "invalid"
            self.assertEqual(parse_feature_snapshot(raw, 42, 10000).state, "invalid")

    def test_writes_are_blocked_without_bepinex_core_preventing_empty_bepinex_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            game = make_game_fixture(tmp, with_runtime=False)
            service = GameFeatureService(lambda: game)
            self.assertFalse(service.runtime_installed())
            with self.assertRaises(GameFeatureError):
                service.set_enabled("team_enabled", True)
            with self.assertRaises(GameFeatureError):
                service.set_builtin_module("enemy_hp_bars", enabled=False)
            self.assertFalse((game.parent / "BepInEx").exists())

    def test_team_defaults_off_loadout_viewing_on_and_switches_preserve_each_other_and_v2_modules(self):
        with tempfile.TemporaryDirectory() as tmp:
            game = make_game_fixture(tmp)
            service = GameFeatureService(lambda: game)
            self.assertEqual(service.settings(), {"team_enabled": False, "loadout_enabled": True})
            modules = service.builtin_modules()
            self.assertTrue(modules["enemy_hp_bars"]["enabled"])
            for optional_id in ("frame_boost", "summon_hp_overlay", "camera_zoom", "cinema_mode"):
                self.assertFalse(modules[optional_id]["enabled"])

            service.set_builtin_module("frame_boost", enabled=True, target_fps=165, quality_preset="balanced")
            service.set_enabled("team_enabled", True)
            service.set_enabled("loadout_enabled", True)
            service.set_enabled("team_enabled", False)
            self.assertEqual(service.settings(), {"team_enabled": False, "loadout_enabled": True})

            saved = json.loads((game.parent / FEATURE_DIRECTORY / "settings.json").read_text(encoding="utf-8-sig"))
            self.assertEqual(saved["schema_version"], SETTINGS_SCHEMA_VERSION)
            self.assertFalse(saved["team_reading_enabled"])
            self.assertTrue(saved["builtin_modules"]["frame_boost"]["enabled"])
            self.assertEqual(saved["builtin_modules"]["frame_boost"]["target_fps"], 165)
            self.assertEqual(saved["builtin_modules"]["frame_boost"]["quality_preset"], "balanced")

            with self.assertRaises(GameFeatureError):
                service.set_enabled("unknown", True)
            with self.assertRaises(GameFeatureError):
                service.set_builtin_module("frame_boost", target_fps=999)
            with self.assertRaises(GameFeatureError):
                service.set_builtin_module("nonexistent", enabled=True)

    def test_request_requires_enabled_feature_fresh_camp_and_preserves_selection(self):
        with tempfile.TemporaryDirectory() as tmp:
            game = make_game_fixture(tmp)
            service = GameFeatureService(lambda: game)
            service.set_enabled("loadout_enabled", False)
            with self.assertRaises(GameFeatureError):
                service.request("equipment", 42, item_id="Sword_001")
            service.set_enabled("loadout_enabled", True)
            directory = game.parent / FEATURE_DIRECTORY
            raw = payload(round(time.time() * 1000)); raw["loadout"]["in_camp"] = False
            (directory / "snapshot.json").write_text(json.dumps(raw), encoding="utf-8")
            with self.assertRaises(GameFeatureError):
                service.request("equipment", 42, item_id="Sword_001")
            raw["loadout"]["in_camp"] = True
            (directory / "snapshot.json").write_text(json.dumps(raw), encoding="utf-8")
            request = service.request("equipment", 42, item_id="Sword_001")
            written = json.loads((directory / "request.json").read_text(encoding="utf-8"))
            self.assertEqual(written["request_id"], request)
            self.assertEqual(written["item_id"], "Sword_001")
            self.assertEqual(written["game_pid"], 42)
            with self.assertRaises(GameFeatureError):
                service.request("equipment", 42, item_id="Sword_002")

    def test_old_result_is_not_confirmation_of_current_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            game = make_game_fixture(tmp)
            service = GameFeatureService(lambda: game)
            service.last_request_id = "a" * 32
            directory = game.parent / FEATURE_DIRECTORY; directory.mkdir(parents=True)
            path = directory / "result.json"
            path.write_text(json.dumps({"request_id": "b" * 32, "game_pid": 42, "state": "complete"}), encoding="utf-8")
            self.assertIsNone(service.result(42))
            path.write_text(json.dumps({"request_id": "a" * 32, "game_pid": 42, "state": "error", "message": "未就绪"}), encoding="utf-8")
            self.assertEqual(service.result(42)["state"], "error")

    def test_oversized_snapshot_is_not_parsed(self):
        with tempfile.TemporaryDirectory() as tmp:
            game = make_game_fixture(tmp)
            directory = game.parent / FEATURE_DIRECTORY; directory.mkdir(parents=True)
            (directory / "snapshot.json").write_bytes(b" " * (2 * 1024 * 1024 + 1))
            self.assertEqual(GameFeatureService(lambda: game).snapshot(42).state, "invalid")

    def test_malformed_nested_data_and_duplicate_choices_are_not_exposed(self):
        for patch in ({"equipment": [{"name": "缺失身份"}]}, {"equipment": [{"id": "s", "name": [], "kind": "Weapon"}]}, {"gems": [{"id": True, "name": "石头"}]}, {"inscriptions": [{"id": "i", "name": "刻印", "slots": [{"slot": 0}, {"slot": 0}]}]}, {"in_camp": "true"}):
            with self.subTest(patch=patch):
                raw = payload(10000); raw["loadout"].update(patch)
                self.assertEqual(parse_feature_snapshot(raw, 42, 10000).state, "invalid")
        raw = payload(10000); raw["loadout"]["equipment"] *= 2
        self.assertEqual(parse_feature_snapshot(raw, 42, 10000).state, "invalid")
        raw = payload(10000); raw["team"][0]["inscriptions"] = [{"name": "刻印", "gems": ["invalid"]}]
        self.assertEqual(parse_feature_snapshot(raw, 42, 10000).state, "invalid")

    def test_selection_must_still_exist_and_timeout_is_not_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            game = make_game_fixture(tmp)
            service = GameFeatureService(lambda: game)
            directory = game.parent / FEATURE_DIRECTORY; directory.mkdir(parents=True)
            (directory / "snapshot.json").write_text(json.dumps(payload(round(time.time() * 1000))), encoding="utf-8")
            with self.assertRaises(GameFeatureError):
                service.request("equipment", 42, item_id="Removed_Item")
            self.assertFalse((directory / "request.json").exists())
            service.request("equipment", 42, item_id="Sword_001")
            self.assertIsNone(service.result(42))
            # 20s is still within 30s timeout window
            service.last_request_time -= 20_000
            self.assertIsNone(service.result(42))
            # Past 30s timeout returns explicit non-retrying error
            service.last_request_time -= REQUEST_TIMEOUT_MS
            self.assertEqual(service.result(42)["state"], "error")
            self.assertIn("不会自动重复", service.result(42)["message"])

    def test_loadout_presets_crud_export_import_bom_and_corrupt_safety(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            presets_file = root / "config" / "loadout_presets.json"
            self.assertEqual(list_loadout_presets(presets_file), [])

            saved = save_loadout_preset(
                presets_file,
                "火龙大剑配装",
                {
                    "weapon_id": "Sword_001",
                    "weapon_name": "终极大剑",
                    "armor_id": "Armor_002",
                    "armor_name": "火龙甲",
                    "enchantment_id": 2,
                    "enchantment_name": "暴击率提升",
                    "inscription_id": "Insc_1",
                    "inscription_name": "力量刻印",
                    "gems": [{"slot": 0, "gem_id": 101, "name": "三角石", "main": "攻击", "sub": "暴击"}],
                },
                notes="联机爆发",
            )
            self.assertEqual(saved["name"], "火龙大剑配装")
            self.assertEqual(len(list_loadout_presets(presets_file)), 1)

            exported = export_loadout_preset(presets_file, saved["id"], root / "share.json")
            # Write UTF-8 BOM to exported file to verify utf-8-sig handling
            exported.write_bytes(b"\xef\xbb\xbf" + exported.read_bytes())
            imported = import_loadout_preset(presets_file, exported)
            self.assertNotEqual(imported["id"], saved["id"])
            self.assertEqual(len(list_loadout_presets(presets_file)), 2)

            self.assertTrue(delete_loadout_preset(presets_file, saved["id"]))
            self.assertFalse(delete_loadout_preset(presets_file, "missing-id"))
            self.assertEqual(len(list_loadout_presets(presets_file)), 1)

            # Corrupt JSON never crashes list_loadout_presets
            presets_file.write_text("{corrupt", encoding="utf-8")
            self.assertEqual(list_loadout_presets(presets_file), [])

            # Demo service supports builtin modules & presets in memory
            demo = DemoGameFeatureService()
            self.assertTrue(demo.set_builtin_module("camera_zoom", enabled=True)["enabled"])
            demo_p = demo.save_preset("演示配装", {"weapon_id": "demo-sword"})
            self.assertEqual(len(demo.list_presets()), 1)
            self.assertTrue(demo.delete_preset(demo_p["id"]))


if __name__ == "__main__":
    unittest.main()
