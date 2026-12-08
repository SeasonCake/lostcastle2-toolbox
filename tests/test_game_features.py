from pathlib import Path
import json
import tempfile
import time
import unittest

from toolbox.game_features import (
    FEATURE_DIRECTORY,
    MAX_SNAPSHOT_BYTES,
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
            (directory / "snapshot.json").write_bytes(b" " * (MAX_SNAPSHOT_BYTES + 1))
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

    def test_parse_rich_v201_gems_and_skills_remains_backwards_compatible_with_v200(self):
        # Legacy v2.0.0 snapshot with minimal gem fields still parses cleanly with defaults
        legacy = payload(10000)
        legacy["loadout"]["gems"] = [
            {"id": 7, "name": "三角灵魂石", "main": "攻击力提升", "sub": "", "kind": "Triangle"}
        ]
        parsed_legacy = parse_feature_snapshot(legacy, 42, 10000)
        self.assertEqual(parsed_legacy.state, "ready")
        assert parsed_legacy.loadout is not None
        self.assertEqual(parsed_legacy.loadout["gems_total_count"], 1)
        self.assertFalse(parsed_legacy.loadout["gems_truncated"])
        self.assertEqual(parsed_legacy.loadout["gem_skills"], [])
        gem0 = parsed_legacy.loadout["gems"][0]
        self.assertEqual(gem0["slot_type"], 1)
        self.assertFalse(gem0["is_favorite"])
        self.assertFalse(gem0["is_equipped"])

        # Rich v2.0.1 snapshot parses all metadata fields & deduplicates gem_skills by power_type
        rich = payload(10000)
        rich["loadout"]["gems_total_count"] = 2500
        rich["loadout"]["gems_truncated"] = True
        rich["loadout"]["gems"] = [
            {
                "id": 101,
                "name": "方形灵魂石",
                "main": "暴击伤害精通",
                "sub": "暴击率提升",
                "kind": "Square",
                "slot_type": 2,
                "main_type": "Gem_CritDmg",
                "main_level": 5,
                "sub_type": "Gem_CritRate",
                "sub_level": 4,
                "gem_level": 5,
                "rare": 3,
                "is_favorite": True,
                "is_equipped": False,
            }
        ]
        rich["loadout"]["gem_skills"] = [
            {
                "power_type": "Gem_CritDmg",
                "name": "暴击伤害精通",
                "intro": "第一行\r\n第二行\x00",
                "slot_type": 2,
                "slot_label": "方形",
                "rare": 3,
                "rare_label": "S",
                "max_level": 5,
                "weapon_type": 0,
                "weapon_label": "全武器",
                "is_ancient": False,
            },
            # Duplicate power_type should be deduplicated
            {"power_type": "Gem_CritDmg", "name": "重复项", "slot_type": 2, "rare": 3, "max_level": 5},
            {"power_type": "Gem_X_Echo", "name": "远古回响", "slot_type": 50, "rare": 10, "max_level": 1},
        ]
        parsed_rich = parse_feature_snapshot(rich, 42, 10000)
        self.assertEqual(parsed_rich.state, "ready")
        assert parsed_rich.loadout is not None
        self.assertEqual(parsed_rich.loadout["gems_total_count"], 2500)
        self.assertTrue(parsed_rich.loadout["gems_truncated"])
        self.assertTrue(parsed_rich.loadout["gems"][0]["is_favorite"])
        self.assertEqual(len(parsed_rich.loadout["gem_skills"]), 2)
        self.assertEqual(parsed_rich.loadout["gem_skills"][0]["intro"], "第一行\n第二行")
        self.assertTrue(parsed_rich.loadout["gem_skills"][1]["is_ancient"])
        self.assertEqual(parsed_rich.loadout["gem_skills"][1]["slot_label"], "远古")
        self.assertEqual(parsed_rich.loadout["gem_skills"][1]["rare_label"], "X")

    def test_soulstone_workshop_requests_auto_backup_protection_and_result_ok_compat(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game = make_game_fixture(tmp)
            save_root = root / "DataFile"
            (save_root / "GameData").mkdir(parents=True)
            (save_root / "GameData" / "profile.sav").write_bytes(b"save-bytes-v1")
            backup_root = root / "config" / "save_backups"
            service = GameFeatureService(
                lambda: game,
                presets_path=root / "config" / "loadout_presets.json",
                save_root=save_root,
                game_running_provider=lambda: False,
            )
            self.assertEqual(service.save_backup_dir().resolve(), backup_root.resolve())

            directory = game.parent / FEATURE_DIRECTORY
            directory.mkdir(parents=True, exist_ok=True)
            raw = payload(round(time.time() * 1000))
            raw["loadout"]["gem_skills"] = [
                {"power_type": "Gem_AtkUp", "name": "攻击力提升", "slot_type": 1, "rare": 0, "max_level": 5, "is_ancient": False},
                {"power_type": "Gem_CritRate", "name": "暴击率提升", "slot_type": 2, "rare": 1, "max_level": 5, "is_ancient": False},
                {"power_type": "Gem_X_Echo", "name": "远古回响", "slot_type": 50, "rare": 10, "max_level": 1, "is_ancient": True},
            ]
            raw["loadout"]["gems"] = [
                {"id": 1, "name": "三角", "main": "攻击力提升", "sub": "", "kind": "Triangle", "is_equipped": True, "is_favorite": False},
                {"id": 2, "name": "方形", "main": "暴击率提升", "sub": "", "kind": "Square", "is_equipped": False, "is_favorite": True},
                {"id": 3, "name": "圆形", "main": "生命上限", "sub": "", "kind": "Circle", "is_equipped": False, "is_favorite": False},
            ]
            (directory / "snapshot.json").write_text(json.dumps(raw), encoding="utf-8")
            snap = service.snapshot(42)
            self.assertEqual(snap.state, "ready")

            # Validation rejects empty main, out-of-range count/level, ancient with sub
            with self.assertRaises(ValueError):
                service.request_create_gem("", 1)
            with self.assertRaises(ValueError):
                service.request_create_gem("Gem_AtkUp", 6)
            with self.assertRaises(ValueError):
                service.request_create_gem("Gem_AtkUp", 3, count=11)
            with self.assertRaises(ValueError):
                service.request_create_gem("Gem_X_Echo", 1, sub_power_type="Gem_CritRate", sub_level=1)
            self.assertEqual(service.list_save_backups(), [])

            # First create_gem triggers session auto-backup BEFORE writing request.json (uses cached pid=42!)
            req1 = service.request_create_gem("Gem_AtkUp", 5, sub_power_type="Gem_CritRate", sub_level=3, count=2)
            self.assertEqual(len(service.list_save_backups()), 1)
            written1 = json.loads((directory / "request.json").read_text(encoding="utf-8"))
            self.assertEqual(written1["request_id"], req1)
            self.assertEqual(written1["action"], "create_gem")
            self.assertEqual(written1["main_power_type"], "Gem_AtkUp")
            self.assertEqual(written1["main_level"], 5)
            self.assertEqual(written1["sub_power_type"], "Gem_CritRate")
            self.assertEqual(written1["sub_level"], 3)
            self.assertEqual(written1["count"], 2)

            # Complete req1 using ok=True (without explicit state) to confirm compatibility
            (directory / "result.json").write_text(
                json.dumps({"request_id": req1, "game_pid": 42, "ok": True, "created_ids": [10, 11], "created_count": 2, "message": "已生成 2 颗"}),
                encoding="utf-8",
            )
            res1 = service.result(42)
            self.assertIsNotNone(res1)
            assert res1 is not None
            self.assertEqual(res1["state"], "complete")
            self.assertEqual(res1["created_count"], 2)

            # delete_gems refuses when all selected are equipped/favorite
            with self.assertRaises(ValueError):
                service.request_delete_gems([1, 2], snapshot=snap)
            # delete_gems strips protected [1, 2] and writes only idle [3], reusing existing session backup!
            req2 = service.request_delete_gems([1, 2, 3, 3], snapshot=snap)
            self.assertEqual(len(service.list_save_backups()), 1)
            written2 = json.loads((directory / "request.json").read_text(encoding="utf-8"))
            self.assertEqual(written2["action"], "delete_gems")
            self.assertEqual(written2["gem_ids"], [3])
            (directory / "result.json").write_text(
                json.dumps({"request_id": req2, "game_pid": 42, "state": "complete", "ok": True, "deleted_count": 1, "message": "ok"}),
                encoding="utf-8",
            )

            # set_gem_favorite writes exact payload
            req3 = service.request_set_gem_favorite(3, True)
            written3 = json.loads((directory / "request.json").read_text(encoding="utf-8"))
            self.assertEqual(written3["request_id"], req3)
            self.assertEqual(written3["action"], "set_gem_favorite")
            self.assertEqual(written3["gem_id"], 3)
            self.assertTrue(written3["favorite"])

            # Manual backup always creates a new ZIP
            manual = service.create_manual_save_backup()
            self.assertTrue(manual.path.is_file())
            self.assertEqual(len(service.list_save_backups()), 2)

    def test_demo_service_soulstone_workshop_in_memory_roundtrip(self):
        demo = DemoGameFeatureService()
        snap = demo.snapshot(demo.demo_pid)
        assert snap.loadout is not None
        self.assertGreaterEqual(len(snap.loadout["gem_skills"]), 12)
        self.assertEqual(len(snap.loadout["gems"]), 8)

        demo.request_create_gem("Gem_AtkUp", 5, sub_power_type="Gem_CritRate", sub_level=2, count=2)
        res = demo.result(demo.demo_pid)
        assert res is not None
        self.assertEqual(res["created_count"], 2)
        self.assertEqual(len(demo.list_save_backups()), 1)
        new_ids = res["created_ids"]
        self.assertEqual(len(demo.snapshot(demo.demo_pid).loadout["gems"]), 10)

        # Favorite first new gem -> only second new gem should be deleted
        demo.request_set_gem_favorite(new_ids[0], True)
        with self.assertRaises(ValueError):
            demo.request_delete_gems([new_ids[0], 1])  # favorite + equipped
        demo.request_delete_gems([new_ids[0], new_ids[1]])
        del_res = demo.result(demo.demo_pid)
        assert del_res is not None
        self.assertEqual(del_res["deleted_ids"], [new_ids[1]])
        self.assertEqual(del_res["skipped_protected_ids"], [new_ids[0]])

    def test_v201_pending_result_stays_nonterminal_missing_save_fails_closed_pid_gate_and_2000_skills(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game = make_game_fixture(tmp)
            directory = game.parent / FEATURE_DIRECTORY
            directory.mkdir(parents=True, exist_ok=True)
            missing_save = root / "MissingDataFile"
            service = GameFeatureService(
                lambda: game,
                presets_path=root / "config" / "loadout_presets.json",
                save_root=missing_save,
                game_running_provider=lambda: False,
            )

            # 1500 gem_skills accepted (aligned MAX_LOADOUT_GEM_SKILLS = 2000)
            raw = payload(round(time.time() * 1000))
            raw["loadout"]["gem_skills"] = [
                {"power_type": f"Gem_S_{i}", "name": f"词条{i}", "slot_type": 1, "rare": 0, "max_level": 5}
                for i in range(1500)
            ]
            raw["loadout"]["gems"] = [
                {"id": 9, "name": "三角", "main": "词条0", "sub": "", "kind": "Triangle", "is_equipped": False, "is_favorite": False}
            ]
            (directory / "snapshot.json").write_text(json.dumps(raw), encoding="utf-8")
            snap = service.snapshot(42)
            self.assertEqual(snap.state, "ready")
            assert snap.loadout is not None
            self.assertEqual(len(snap.loadout["gem_skills"]), 1500)

            # Missing DataFile fails CLOSED on create/delete/favorite when auto_backup=True
            with self.assertRaises(GameFeatureError):
                service.request_create_gem("Gem_S_0", 3, count=4)
            with self.assertRaises(GameFeatureError):
                service.request_delete_gems([9])
            with self.assertRaises(GameFeatureError):
                service.request_set_gem_favorite(9, True)
            self.assertFalse((directory / "request.json").exists())

            # Create real save dir -> set_gem_favorite triggers first-write auto-backup!
            (missing_save / "GameData").mkdir(parents=True)
            (missing_save / "GameData" / "slot.sav").write_bytes(b"real-save-data")
            fav_req = service.request_set_gem_favorite(9, True)
            self.assertEqual(len(service.list_save_backups()), 1)

            # C# intermediate state="pending" WITH ok=True MUST stay nonterminal (result() -> None)!
            (directory / "result.json").write_text(
                json.dumps({"request_id": fav_req, "game_pid": 42, "state": "pending", "ok": True, "message": "处理中 2/4"}),
                encoding="utf-8",
            )
            self.assertIsNone(service.result(42))
            # Single-request gate stays locked for same PID while pending
            with self.assertRaises(GameFeatureError):
                service.request_create_gem("Gem_S_0", 1, game_pid=42)

            # Game restart (new PID 99) is NOT blocked for 30s by stale PID 42 pending request!
            raw["game_pid"] = 99
            raw["captured_at"] = round(time.time() * 1000)
            (directory / "snapshot.json").write_text(json.dumps(raw), encoding="utf-8")
            req_new_pid = service.request_create_gem("Gem_S_0", 2, count=4, game_pid=99)
            self.assertNotEqual(req_new_pid, fav_req)

            # Final terminal complete arrives and is returned cleanly
            (directory / "result.json").write_text(
                json.dumps({"request_id": req_new_pid, "game_pid": 99, "state": "complete", "ok": True, "created_count": 4, "message": "完成"}),
                encoding="utf-8",
            )
            final = service.result(99)
            self.assertIsNotNone(final)
            assert final is not None
            self.assertEqual(final["state"], "complete")
            self.assertEqual(final["created_count"], 4)


if __name__ == "__main__":
    unittest.main()
