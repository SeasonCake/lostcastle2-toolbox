from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import tempfile
import tkinter as tk
from types import SimpleNamespace
from typing import Any
import unittest
from unittest import mock

from toolbox.feature_ui import (
    FeaturePages,
    clamp_gem_skill_level,
    gem_status_info,
    normalize_gem_skill_row,
    partition_deletable_gems,
    resolve_result_state,
)
from toolbox.ui_theme import BG, BORDER, SURFACE, configure_ttk_styles
from toolbox.ui_widgets import RoundedPanel


SAMPLE_SKILLS: list[dict[str, Any]] = [
    {
        "power_type": "CritRateUp",
        "name": "暴击率强化",
        "intro": "提升角色 <b>基础暴击率</b>。",
        "slot_type": 1,
        "slot_label": "三角",
        "rare": 3,
        "rare_label": "S",
        "max_level": 5,
        "weapon_type": "",
        "weapon_label": "",
        "is_ancient": False,
    },
    {
        "power_type": "AtkPowerUp",
        "name": "攻击力强化",
        "intro": "提高武器物理攻击力。",
        "slot_type": 1,
        "slot_label": "三角",
        "rare": 2,
        "rare_label": "A",
        "max_level": 3,
        "weapon_type": "GreatSword",
        "weapon_label": "大剑",
        "is_ancient": False,
    },
    {
        "power_type": "ShieldRegen",
        "name": "护盾回复",
        "intro": "脱战后缓慢恢复护盾。",
        "slot_type": 2,
        "slot_label": "方形",
        "rare": 1,
        "rare_label": "B",
        "max_level": 4,
        "weapon_type": "",
        "weapon_label": "",
        "is_ancient": False,
    },
    {
        "power_type": "MoveSpeed",
        "name": "迅捷步伐",
        "intro": "小幅提升移动速度。",
        "slot_type": 3,
        "slot_label": "圆形",
        "rare": 0,
        "rare_label": "C",
        "max_level": 5,
        "weapon_type": "",
        "weapon_label": "",
        "is_ancient": False,
    },
    {
        "power_type": "UniversalDrop",
        "name": "寻宝直觉",
        "intro": "提升宝箱掉落品质。",
        "slot_type": 10,
        "slot_label": "通用",
        "rare": 2,
        "rare_label": "A",
        "max_level": 2,
        "weapon_type": "",
        "weapon_label": "",
        "is_ancient": False,
    },
    {
        "power_type": "AncientDragonHeart",
        "name": "远古龙心",
        "intro": "释放技能时唤醒远古龙息。",
        "slot_type": 50,
        "slot_label": "远古",
        "rare": 10,
        "rare_label": "X",
        "max_level": 1,
        "weapon_type": "",
        "weapon_label": "",
        "is_ancient": True,
    },
]


SAMPLE_GEMS: list[dict[str, Any]] = [
    {
        "id": 101,
        "name": "三角灵魂石",
        "kind": "Triangle",
        "slot_type": 1,
        "main": "暴击率强化",
        "main_type": "CritRateUp",
        "main_level": 5,
        "sub": "攻击力强化",
        "sub_type": "AtkPowerUp",
        "sub_level": 3,
        "rare": 3,
        "is_equipped": True,
        "is_favorite": False,
    },
    {
        "id": 102,
        "name": "远古灵魂石",
        "kind": "Ancient",
        "slot_type": 50,
        "main": "远古龙心",
        "main_type": "AncientDragonHeart",
        "main_level": 1,
        "sub": "",
        "sub_type": "",
        "sub_level": 0,
        "rare": 10,
        "is_equipped": False,
        "is_favorite": True,
    },
    {
        "id": 103,
        "name": "方形灵魂石",
        "kind": "Square",
        "slot_type": 2,
        "main": "护盾回复",
        "main_type": "ShieldRegen",
        "main_level": 2,
        "sub": "迅捷步伐",
        "sub_type": "MoveSpeed",
        "sub_level": 1,
        "rare": 1,
        "is_equipped": True,
        "is_favorite": True,
    },
    {
        "id": 104,
        "name": "圆形灵魂石",
        "kind": "Circle",
        "slot_type": 3,
        "main": "迅捷步伐",
        "main_type": "MoveSpeed",
        "main_level": 1,
        "sub": "",
        "sub_type": "",
        "sub_level": 0,
        "rare": 0,
        "is_equipped": False,
        "is_favorite": False,
    },
    {
        "id": 105,
        "name": "三角灵魂石",
        "kind": "Triangle",
        "slot_type": 1,
        "main": "攻击力强化",
        "main_type": "AtkPowerUp",
        "main_level": 1,
        "sub": "护盾回复",
        "sub_type": "ShieldRegen",
        "sub_level": 1,
        "rare": 2,
        "is_equipped": False,
        "is_favorite": False,
    },
]


@dataclass
class _FakeBackupRecord:
    path: Path
    file_count: int = 4


class _FakeWorkshopService:
    is_demo = False
    demo_pid = 4242

    def __init__(self, backup_dir: Path, *, enabled: bool = True, state: str = "ready", in_camp: bool = True) -> None:
        self._backup_dir = backup_dir
        self._settings = {"team_enabled": False, "loadout_enabled": enabled}
        self.snap_state = state
        self.snap_detail = "营地已同步" if state == "ready" else "等待游戏连接"
        self.in_camp = in_camp
        self.skills = [dict(s) for s in SAMPLE_SKILLS]
        self.gems = [dict(g) for g in SAMPLE_GEMS]
        self.gems_total_count: int | None = None
        self.gems_truncated = False
        self.backups: list[_FakeBackupRecord] = []
        self.create_calls: list[dict[str, Any]] = []
        self.delete_calls: list[dict[str, Any]] = []
        self.fav_calls: list[tuple[int, bool]] = []
        self._last_result: dict[str, Any] | None = None

    def settings(self) -> dict[str, Any]:
        return dict(self._settings)

    def set_enabled(self, key: str, value: bool) -> None:
        self._settings[key] = bool(value)

    def snapshot(self, _pid: int | None) -> Any:
        if self.snap_state != "ready":
            return SimpleNamespace(state=self.snap_state, detail=self.snap_detail, team=[], loadout=None)
        return SimpleNamespace(
            state="ready",
            detail=self.snap_detail,
            team=[{"slot": 0, "name": "Tester", "is_local": True, "equipment": {"weapon": "大剑", "armor": "铁甲"}}],
            loadout={
                "in_camp": self.in_camp,
                "equipment": [],
                "enchantments": [],
                "inscriptions": [],
                "gems": [dict(g) for g in self.gems],
                "gems_total_count": self.gems_total_count if self.gems_total_count is not None else len(self.gems),
                "gems_truncated": self.gems_truncated,
                "gem_skills": [dict(s) for s in self.skills],
            },
        )

    def result(self, _pid: int | None) -> dict[str, Any] | None:
        return self._last_result

    def save_backup_dir(self) -> Path:
        return self._backup_dir

    def list_save_backups(self) -> list[_FakeBackupRecord]:
        return list(self.backups)

    def create_manual_save_backup(self) -> _FakeBackupRecord:
        self._backup_dir.mkdir(parents=True, exist_ok=True)
        rec = _FakeBackupRecord(path=self._backup_dir / f"lc2_save_20261208_{len(self.backups)+1:02d}.zip")
        self.backups.append(rec)
        return rec

    def request_create_gem(
        self,
        main_power_type: str,
        main_level: int,
        *,
        sub_power_type: str = "",
        sub_level: int = 0,
        count: int = 1,
        auto_backup: bool = True,
        game_pid: int | None = None,
    ) -> str:
        self.create_calls.append(
            {
                "main_power_type": main_power_type,
                "main_level": main_level,
                "sub_power_type": sub_power_type,
                "sub_level": sub_level,
                "count": count,
                "auto_backup": auto_backup,
                "game_pid": game_pid,
            }
        )
        if auto_backup and not self.backups:
            self.create_manual_save_backup()
        return f"req-create-{len(self.create_calls)}"

    def request_delete_gems(
        self,
        gem_ids: list[int],
        *,
        snapshot: Any = None,
        auto_backup: bool = True,
        game_pid: int | None = None,
    ) -> str:
        self.delete_calls.append(
            {
                "gem_ids": list(gem_ids),
                "has_snapshot": snapshot is not None,
                "auto_backup": auto_backup,
                "game_pid": game_pid,
            }
        )
        if auto_backup and not self.backups:
            self.create_manual_save_backup()
        return f"req-del-{len(self.delete_calls)}"

    def request_set_gem_favorite(
        self,
        gem_id: int,
        favorite: bool,
        *,
        game_pid: int | None = None,
    ) -> str:
        self.fav_calls.append((gem_id, favorite))
        return f"req-fav-{len(self.fav_calls)}"


class _FakeShell:
    def __init__(self, root: tk.Tk, service: _FakeWorkshopService, *, game_pid: int | None = 1234) -> None:
        self.root = root
        self.game_features = service
        self.current_page = "loadout"
        self._monitor_dpi = 96
        self.main_ui_scale = 1.0
        self._mod_busy = False
        self.keyboard = SimpleNamespace(game_process_id=game_pid)
        self.pages: dict[str, tk.Frame] = {}

    def _new_page(self, key: str) -> tk.Frame:
        frame = tk.Frame(self.root, bg=BG)
        self.pages[key] = frame
        return frame

    def _page_heading(self, page: tk.Frame, title: str, _subtitle: str) -> None:
        tk.Label(page, text=title, bg=BG).pack(anchor="w")

    def ensure_game_runtime(self) -> bool:
        return True


def _panel_factory(parent: tk.Misc, *, height: int | None = None, content_padx: int = 12, content_pady: int = 8) -> RoundedPanel:
    return RoundedPanel(
        parent,
        fill=SURFACE,
        outline=BORDER,
        radius=10,
        height=height,
        content_padx=content_padx,
        content_pady=content_pady,
    )


class SoulStoneWorkshopHelpersTests(unittest.TestCase):
    def test_normalize_and_clamp_gem_skill_level(self) -> None:
        raw_norm = normalize_gem_skill_row(SAMPLE_SKILLS[1])
        self.assertEqual(raw_norm["max_level"], 3)
        self.assertFalse(raw_norm["is_ancient"])
        self.assertEqual(clamp_gem_skill_level(raw_norm, 9), 3)
        self.assertEqual(clamp_gem_skill_level(raw_norm, 0), 1)
        self.assertEqual(clamp_gem_skill_level(raw_norm, "2"), 2)

        raw_ancient = normalize_gem_skill_row({"power_type": "AncX", "name": "远古", "slot_type": 50, "max_level": 5})
        self.assertTrue(raw_ancient["is_ancient"])
        self.assertEqual(raw_ancient["max_level"], 1)
        self.assertEqual(clamp_gem_skill_level(raw_ancient, 5), 1)

        rich = normalize_gem_skill_row(SAMPLE_SKILLS[0])
        self.assertEqual(rich["intro"], "提升角色 基础暴击率。")

    def test_gem_status_info_and_partition_protects_equipped_and_favorite(self) -> None:
        gems_by_id = {int(g["id"]): g for g in SAMPLE_GEMS}
        self.assertEqual(gem_status_info(gems_by_id[101])[1], "equipped")
        self.assertEqual(gem_status_info(gems_by_id[102])[1], "favorite")
        self.assertEqual(gem_status_info(gems_by_id[103])[1], "protected")
        self.assertEqual(gem_status_info(gems_by_id[104])[1], "idle")

        eligible, protected = partition_deletable_gems([101, 104, 102, 105, 103, 104, 999], gems_by_id)
        self.assertEqual(eligible, [104, 105])
        self.assertEqual(protected, [101, 102, 103])

    def test_resolve_result_state_keeps_pending_nonterminal(self) -> None:
        self.assertEqual(resolve_result_state({"request_id": "r1", "state": "pending", "ok": True}), "pending")
        self.assertEqual(resolve_result_state({"request_id": "r1", "state": "pending"}), "pending")
        self.assertEqual(resolve_result_state({"request_id": "r1", "state": "complete", "ok": True}), "complete")
        self.assertEqual(resolve_result_state({"request_id": "r1", "state": "complete", "ok": False}), "error")
        self.assertEqual(resolve_result_state({"request_id": "r1", "state": "error", "ok": True}), "error")
        self.assertEqual(resolve_result_state({"request_id": "r1", "ok": True}), "complete")
        self.assertEqual(resolve_result_state({"request_id": "r1", "ok": False}), "error")
        self.assertEqual(resolve_result_state({}), "")
        self.assertEqual(resolve_result_state(None), "")


class SoulStoneWorkshopUITests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_root = Path(self._tmp.name)
        self.root = tk.Tk()
        self.root.withdraw()
        self.root.geometry("1040x760")
        configure_ttk_styles(self.root, dpi=96, scale=1.0)

    def tearDown(self) -> None:
        try:
            self.root.update()
            self.root.destroy()
        except tk.TclError:
            pass
        self._tmp.cleanup()

    def _make_pages(
        self,
        *,
        enabled: bool = True,
        state: str = "ready",
        in_camp: bool = True,
        game_pid: int | None = 1234,
    ) -> tuple[FeaturePages, _FakeWorkshopService, _FakeShell]:
        svc = _FakeWorkshopService(
            self.tmp_root / "save_backups", enabled=enabled, state=state, in_camp=in_camp
        )
        shell = _FakeShell(self.root, svc, game_pid=game_pid)
        pages = FeaturePages(shell, {}, _panel_factory)
        shell.pages["loadout"].pack(fill="both", expand=True)
        pages.refresh()
        self.root.update()
        return pages, svc, shell

    def test_focus_loadout_tab_hides_preset_bar_on_workshop_and_restores(self) -> None:
        pages, _svc, _shell = self._make_pages()
        self.assertEqual(pages._preset_panel.winfo_manager(), "pack")

        pages.focus_loadout_tab("workshop")
        self.root.update()
        self.assertEqual(pages.tabs.get(), "workshop")
        self.assertEqual(pages._preset_panel.winfo_manager(), "")
        self.assertEqual(pages._ws_gen_frame.winfo_manager(), "pack")

        pages.focus_loadout_tab("equipment")
        self.root.update()
        self.assertEqual(pages._preset_panel.winfo_manager(), "pack")

    def test_waiting_for_camp_and_disabled_empty_states(self) -> None:
        # 1. Disabled state shows enable button
        pages, svc, shell = self._make_pages(enabled=False, state="waiting", game_pid=None)
        pages.focus_loadout_tab("workshop")
        self.root.update()
        self.assertEqual(pages._ws_empty_frame.winfo_manager(), "pack")
        self.assertEqual(pages.ws_empty_enable_btn.winfo_manager(), "pack")
        self.assertEqual(pages._ws_gen_frame.winfo_manager(), "")

        # 2. Enabled but waiting for game shows friendly camp prompt (without enable button)
        svc.set_enabled("loadout_enabled", True)
        pages.refresh()
        self.root.update()
        self.assertEqual(pages._ws_empty_frame.winfo_manager(), "pack")
        self.assertEqual(pages.ws_empty_enable_btn.winfo_manager(), "")
        self.assertIn("进入营地", pages.ws_empty_detail.cget("text"))

        # 3. Backup strip remains clickable even while waiting for game!
        pages._ws_manual_backup()
        self.assertEqual(len(svc.backups), 1)
        self.assertIn("已备份 1 份", pages.ws_backup_pill.cget("text"))

        # 4. Connected in camp reveals generator immediately
        svc.snap_state = "ready"
        shell.keyboard.game_process_id = 1234
        pages.refresh()
        self.root.update()
        self.assertEqual(pages._ws_gen_frame.winfo_manager(), "pack")

    def test_generator_filtering_level_clamping_ancient_lock_and_create_request(self) -> None:
        pages, svc, _shell = self._make_pages()
        pages.focus_loadout_tab("workshop")
        self.root.update()

        # Filter by slot = 三角 and rarity = A -> only AtkPowerUp (max_level=3)
        pages.ws_slot_var.set("三角")
        pages.ws_rare_var.set("A")
        pages._ws_filter_main_skills()
        self.assertEqual(list(pages.ws_main_tree.get_children("")), ["AtkPowerUp"])
        self.assertEqual(tuple(pages.ws_main_level_combo.cget("values")), ("1", "2", "3"))

        # Select ancient skill -> locks level to 1 disabled, disables sub-skill, shows amber banner
        pages.ws_slot_var.set("全部")
        pages.ws_rare_var.set("全部")
        pages._ws_filter_main_skills()
        pages.ws_sub_tree.selection_set("ShieldRegen")
        pages._ws_on_sub_selected()
        self.assertTrue(pages.ws_sub_toggle.get())

        pages.ws_main_tree.selection_set("AncientDragonHeart")
        pages._ws_on_main_selected()
        self.assertEqual(pages.ws_main_level_var.get(), "1")
        self.assertEqual(str(pages.ws_main_level_combo.cget("state")), "disabled")
        self.assertFalse(pages.ws_sub_toggle.get())
        self.assertEqual(pages.ws_sub_toggle._state, "disabled")
        self.assertEqual(pages.ws_ancient_notice.winfo_manager(), "pack")
        self.assertNotIn("AncientDragonHeart", pages.ws_sub_tree.get_children(""))

        # Switch back to normal skill CritRateUp Lv.4 + sub ShieldRegen Lv.3, count=15 -> clamped to 10
        pages.ws_main_tree.selection_set("CritRateUp")
        pages._ws_on_main_selected()
        self.assertEqual(pages.ws_ancient_notice.winfo_manager(), "")
        self.assertEqual(pages.ws_sub_toggle._state, "normal")
        pages.ws_main_level_var.set("4")
        pages.ws_sub_tree.selection_set("ShieldRegen")
        pages._ws_on_sub_selected()
        pages.ws_sub_level_var.set("3")
        pages.ws_count_var.set("15")

        # Cancel confirmation -> zero calls
        with mock.patch("toolbox.feature_ui.messagebox.askyesno", return_value=False):
            pages._ws_create_gem()
        self.assertEqual(svc.create_calls, [])

        # Confirm -> calls request_create_gem with clamped count=10 and auto_backup=True
        with mock.patch("toolbox.feature_ui.messagebox.askyesno", return_value=True) as ask_mock:
            pages._ws_create_gem()
            ask_mock.assert_called_once()
            self.assertIn("自动备份", ask_mock.call_args.args[1])

        self.assertEqual(len(svc.create_calls), 1)
        call = svc.create_calls[0]
        self.assertEqual(call["main_power_type"], "CritRateUp")
        self.assertEqual(call["main_level"], 4)
        self.assertEqual(call["sub_power_type"], "ShieldRegen")
        self.assertEqual(call["sub_level"], 3)
        self.assertEqual(call["count"], 10)
        self.assertTrue(call["auto_backup"])
        self.assertEqual(len(svc.backups), 1)

    def test_bag_cleanup_filters_select_idle_protection_and_favorite_toggle(self) -> None:
        pages, svc, _shell = self._make_pages()
        svc.gems_total_count = 10500
        svc.gems_truncated = True
        pages._catalog_identity = ""
        pages.refresh()
        pages.focus_loadout_tab("workshop")
        pages.focus_workshop_mode("bag")
        self.root.update()

        self.assertIn("10500", pages.ws_bag_stats_lbl.cget("text"))
        self.assertIn("已截断", pages.ws_bag_stats_lbl.cget("text"))
        self.assertIn("空闲 2", pages.ws_bag_stats_lbl.cget("text"))

        # Filter idle only
        pages.ws_bag_filter_seg.set("idle", notify=True)
        self.assertEqual(set(pages.ws_bag_tree.get_children("")), {"104", "105"})

        # Filter favorite only
        pages.ws_bag_filter_seg.set("favorite", notify=True)
        self.assertEqual(set(pages.ws_bag_tree.get_children("")), {"102", "103"})

        # Back to all; "全选空闲项" checks ONLY idle gems (104, 105) and uses neutral [提示] pill
        pages.ws_bag_filter_seg.set("all", notify=True)
        pages._ws_select_all_idle()
        self.assertEqual(pages._ws_checked_gem_ids, {104, 105})
        self.assertEqual(pages.loadout_feedback_pill.cget("text"), "提示")

        # Clear selection, check ONLY protected gems (101 equipped, 102 favorite) -> intercepted!
        pages._ws_clear_bag_selection()
        self.assertEqual(pages._ws_checked_gem_ids, set())
        pages._ws_toggle_check_id(101)
        pages._ws_toggle_check_id(102)
        with mock.patch("toolbox.feature_ui.messagebox.showinfo") as info_mock:
            pages._ws_delete_selected_gems()
            info_mock.assert_called_once()
            self.assertIn("保护", info_mock.call_args.args[1])
        self.assertEqual(svc.delete_calls, [])

        # Add idle gem 104 alongside protected 101 & 102 -> prompt reports 1 deleted / 2 skipped; sends ONLY [104]!
        pages._ws_toggle_check_id(104)
        with mock.patch("toolbox.feature_ui.messagebox.askyesno", return_value=True) as ask_mock:
            pages._ws_delete_selected_gems()
            ask_mock.assert_called_once()
            body = ask_mock.call_args.args[1]
            self.assertIn("1 颗空闲", body)
            self.assertIn("2 颗", body)
        self.assertEqual(len(svc.delete_calls), 1)
        self.assertEqual(svc.delete_calls[0]["gem_ids"], [104])
        self.assertTrue(svc.delete_calls[0]["auto_backup"])
        self.assertEqual(str(pages.ws_delete_btn.cget("state")), "disabled")
        self.assertEqual(pages.ws_delete_btn.cget("text"), "清理中…")

        # Complete pending delete before next write request
        svc._last_result = {"request_id": "req-del-1", "state": "complete", "ok": True, "message": "已清理 1 颗灵魂石"}
        pages.refresh()
        self.assertEqual(str(pages.ws_delete_btn.cget("state")), "normal")
        self.assertEqual(pages.ws_delete_btn.cget("text"), "安全清理选中项")

        # Toggle favorite on 105 (currently False -> True)
        pages.ws_bag_tree.selection_set("105")
        pages._ws_toggle_favorite()
        self.assertEqual(svc.fav_calls, [(105, True)])

    def test_open_backup_dir_and_non_camp_preview_and_scale(self) -> None:
        pages, svc, shell = self._make_pages(in_camp=False)
        pages.focus_loadout_tab("workshop")
        self.root.update()

        # Generator visible for preview, but write blocked outside camp
        self.assertEqual(pages._ws_gen_frame.winfo_manager(), "pack")
        pages._ws_create_gem()
        self.assertEqual(svc.create_calls, [])
        self.assertIn("营地", pages.loadout_feedback.cget("text"))

        # Open backup directory invokes os.startfile on created folder
        with mock.patch("toolbox.feature_ui.os.startfile") as start_mock:
            pages._ws_open_backup_dir()
            start_mock.assert_called_once()
            opened = Path(start_mock.call_args.args[0]).resolve()
            self.assertEqual(opened, svc.save_backup_dir().resolve())
            self.assertTrue(svc.save_backup_dir().is_dir())

        # Scale + compact layout smoke
        shell._monitor_dpi = 144
        pages.set_ui_scale(1.5)
        self.root.geometry("680x660")
        self.root.update()

    def test_backup_status_not_polled_on_500ms_refresh_ticks(self) -> None:
        list_calls: list[bool] = []
        fav_auto_flags: list[bool] = []

        class _InstrumentedService(_FakeWorkshopService):
            def list_save_backups(self, *, verify_sha256: bool = True) -> list[_FakeBackupRecord]:
                list_calls.append(verify_sha256)
                return super().list_save_backups()

            def request_set_gem_favorite(
                self,
                gem_id: int,
                favorite: bool,
                *,
                auto_backup: bool = False,
                game_pid: int | None = None,
            ) -> str:
                fav_auto_flags.append(auto_backup)
                return super().request_set_gem_favorite(gem_id, favorite, game_pid=game_pid)

        backup_dir = (self.tmp_root / "instrumented_backups").resolve()
        svc = _InstrumentedService(backup_dir)
        shell = _FakeShell(self.root, svc, game_pid=1234)
        pages = FeaturePages(shell, {}, _panel_factory)
        shell.pages["loadout"].pack(fill="both", expand=True)
        pages.refresh()
        self.assertEqual(list_calls, [])

        # Enter workshop -> single lightweight call with verify_sha256=False
        pages.focus_loadout_tab("workshop")
        self.assertEqual(list_calls, [False])

        # 10 consecutive 500 ms refresh ticks must NOT invoke list_save_backups again
        for _ in range(10):
            pages.refresh()
        self.assertEqual(len(list_calls), 1)

        # Re-entering workshop with unchanged directory stat hits cache
        pages.focus_loadout_tab("equipment")
        pages.focus_loadout_tab("workshop")
        self.assertEqual(len(list_calls), 1)

        # Adding a ZIP externally invalidates dir signature on next tab enter
        backup_dir.mkdir(parents=True, exist_ok=True)
        ext_zip = backup_dir / "lc2_save_external.zip"
        ext_zip.write_bytes(b"PK\x05\x06" + b"\x00" * 18)
        svc.backups.append(_FakeBackupRecord(path=ext_zip))
        pages.focus_loadout_tab("equipment")
        pages.focus_loadout_tab("workshop")
        self.assertEqual(list_calls, [False, False])
        self.assertIn("已备份 1 份", pages.ws_backup_pill.cget("text"))

        # Manual backup forces immediate refresh
        pages._ws_manual_backup()
        self.assertEqual(len(list_calls), 3)
        self.assertIn("已备份 2 份", pages.ws_backup_pill.cget("text"))

        # Favorite toggle forwards auto_backup=True when supported and refreshes count
        pages.focus_workshop_mode("bag")
        pages.ws_bag_tree.selection_set("104")
        pages._ws_toggle_favorite()
        self.assertEqual(fav_auto_flags, [True])
        self.assertEqual(len(list_calls), 4)

        # Terminal completion refreshes count once more
        svc._last_result = {"request_id": "req-fav-1", "state": "complete", "message": "已收藏"}
        pages.refresh()
        self.assertEqual(len(list_calls), 5)
        self.assertTrue(all(flag is False for flag in list_calls))

    def test_pending_batch_result_stays_nonterminal_gates_writes_and_accepts_final_complete(self) -> None:
        pages, svc, shell = self._make_pages()
        pages.focus_loadout_tab("workshop")
        pages.ws_main_tree.selection_set("CritRateUp")
        pages._ws_on_main_selected()
        pages.ws_count_var.set("5")

        with mock.patch("toolbox.feature_ui.messagebox.askyesno", return_value=True):
            pages._ws_create_gem()
        self.assertEqual(len(svc.create_calls), 1)
        self.assertEqual(str(pages.ws_create_btn.cget("state")), "disabled")
        self.assertEqual(pages.ws_create_btn.cget("text"), "生成中…")
        self.assertEqual(str(pages.ws_delete_btn.cget("state")), "disabled")
        self.assertEqual(str(pages.ws_fav_btn.cget("state")), "disabled")

        # Intermediate frame-paced state="pending" (even with ok=True!) must NOT complete or unlock gate
        svc._last_result = {
            "request_id": "req-create-1",
            "state": "pending",
            "ok": True,
            "message": "正在生成灵魂石：2/5…",
        }
        pages.refresh()
        self.assertEqual(pages.loadout_feedback_pill.cget("text"), "进行中")
        self.assertIn("2/5", pages.loadout_feedback.cget("text"))
        self.assertEqual(str(pages.ws_create_btn.cget("state")), "disabled")
        self.assertEqual(pages.ws_create_btn.cget("text"), "生成中…")

        # Duplicate click while pending is rejected without prompting or dispatching
        with mock.patch("toolbox.feature_ui.messagebox.askyesno") as dup_ask:
            pages._ws_create_gem()
            dup_ask.assert_not_called()
        self.assertEqual(len(svc.create_calls), 1)

        # Next progress update advances message while remaining pending
        svc._last_result = {
            "request_id": "req-create-1",
            "state": "pending",
            "ok": True,
            "message": "正在生成灵魂石：4/5…",
        }
        pages.refresh()
        self.assertEqual(pages.loadout_feedback_pill.cget("text"), "进行中")
        self.assertIn("4/5", pages.loadout_feedback.cget("text"))

        # Final complete with the SAME request_id settles cleanly and unlocks buttons
        svc._last_result = {
            "request_id": "req-create-1",
            "state": "complete",
            "ok": True,
            "message": "已成功生成 5 颗灵魂石",
        }
        pages.refresh()
        self.assertEqual(pages.loadout_feedback_pill.cget("text"), "成功")
        self.assertIn("5 颗", pages.loadout_feedback.cget("text"))
        self.assertEqual(str(pages.ws_create_btn.cget("state")), "normal")
        self.assertEqual(pages.ws_create_btn.cget("text"), "生成灵魂石")
        self.assertEqual(str(pages.ws_delete_btn.cget("state")), "normal")
        self.assertEqual(str(pages.ws_fav_btn.cget("state")), "normal")

        # Game PID change clears stale pending gate immediately
        with mock.patch("toolbox.feature_ui.messagebox.askyesno", return_value=True):
            pages._ws_create_gem()
        self.assertEqual(str(pages.ws_create_btn.cget("state")), "disabled")
        shell.keyboard.game_process_id = 5678
        svc._last_result = None
        pages.refresh()
        self.assertEqual(str(pages.ws_create_btn.cget("state")), "normal")
        self.assertEqual(pages.ws_create_btn.cget("text"), "生成灵魂石")
        self.assertIn("进程变化", pages.loadout_feedback.cget("text"))

        # Stuck identical pending times out at 30s without flapping, yet still accepts late complete
        clock = [100.0]
        with mock.patch("toolbox.feature_ui.time.monotonic", side_effect=lambda: clock[0]):
            with mock.patch("toolbox.feature_ui.messagebox.askyesno", return_value=True):
                pages._ws_create_gem()
            svc._last_result = {
                "request_id": "req-create-3",
                "state": "pending",
                "message": "正在生成灵魂石：2/5…",
            }
            clock[0] = 101.0
            pages.refresh()
            self.assertEqual(str(pages.ws_create_btn.cget("state")), "disabled")
            clock[0] = 132.0
            pages.refresh()
            self.assertEqual(str(pages.ws_create_btn.cget("state")), "normal")
            self.assertIn("30 秒", pages.loadout_feedback.cget("text"))
            # Repeated tick with same stale pending stays released (no flapping back to disabled)
            clock[0] = 133.0
            pages.refresh()
            self.assertEqual(str(pages.ws_create_btn.cget("state")), "normal")
            # Late final complete with same request_id is still honored
            svc._last_result = {
                "request_id": "req-create-3",
                "state": "complete",
                "message": "延迟完成：已生成 5 颗灵魂石",
            }
            pages.refresh()
            self.assertEqual(pages.loadout_feedback_pill.cget("text"), "成功")
            self.assertIn("延迟完成", pages.loadout_feedback.cget("text"))

    def test_local_selection_neutral_pill_and_submode_switch_clears_stale_feedback(self) -> None:
        pages, _svc, _shell = self._make_pages()
        pages.focus_loadout_tab("workshop")
        pages.focus_workshop_mode("bag")
        pages._ws_select_all_idle()
        self.assertEqual(pages.loadout_feedback_pill.cget("text"), "提示")
        self.assertIn("已勾选", pages.loadout_feedback.cget("text"))

        # Switching submode clears stale bag selection feedback
        pages.focus_workshop_mode("generator")
        self.assertEqual(pages.loadout_feedback_pill.cget("text"), "提示")
        self.assertNotIn("已勾选", pages.loadout_feedback.cget("text"))

        # Active pending operation feedback is preserved across submode switches
        pages.ws_main_tree.selection_set("CritRateUp")
        pages._ws_on_main_selected()
        with mock.patch("toolbox.feature_ui.messagebox.askyesno", return_value=True):
            pages._ws_create_gem()
        self.assertEqual(pages.loadout_feedback_pill.cget("text"), "进行中")
        pending_text = pages.loadout_feedback.cget("text")
        pages.focus_workshop_mode("bag")
        self.assertEqual(pages.loadout_feedback_pill.cget("text"), "进行中")
        self.assertEqual(pages.loadout_feedback.cget("text"), pending_text)


if __name__ == "__main__":
    unittest.main()
