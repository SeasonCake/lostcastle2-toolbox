from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import tempfile
import time
import tkinter as tk
from typing import Any
import unittest
from unittest import mock

from toolbox.game_features import DemoGameFeatureService, default_builtin_modules
from toolbox.mod_center_ui import (
    ModCenterView,
    clamped_library_column_widths,
    classify_mod_origin,
    compat_badge_info,
    detail_action_plan,
    file_picker_filetypes,
    is_retired_soulstone_trainer,
    normalize_display_author,
    sort_library_entries_grouped,
)
from toolbox.mod_manager import (
    ModCatalog,
    ModDescriptor,
    ModDisplay,
    ModIntegrityPolicy,
    ModManager,
    ModOperation,
    ModStatus,
)
from toolbox.runtime_doctor import (
    DiagnosticFinding,
    EnvironmentDiagnosis,
    RepairPlan,
    RepairResult,
)
from toolbox.ui_theme import UNKNOWN_AUTHOR_LABEL, configure_ttk_styles


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _make_descriptor(
    mod_id: str,
    name: str,
    *,
    version: str = "1.0.0",
    author: str | None = "TestAuthor",
    summary: str = "测试用途说明",
    usage_hint: str = "进游戏后按说明启用。",
    kind: str = "bepinex_plugin",
    hotkeys: tuple[str, ...] = (),
    panel_hotkey: str | None = None,
    compat_status: str = "static_ok",
    compat_reason: str = "",
    requires: tuple[str, ...] = (),
    suite_id: str | None = None,
    suite_role: str | None = None,
    optional_addon_pack: bool = False,
    redistribution_status: str = "curated_community",
    expected_filename: str | None = None,
    bundled: bool = False,
    sha256: str = "A" * 64,
    size_bytes: int = 128,
) -> ModDescriptor:
    fname = expected_filename or f"{mod_id}.dll"
    return ModDescriptor(
        mod_id=mod_id,
        display=ModDisplay(
            name=name,
            version=version,
            author=author or "",
            summary=summary,
            usage_hint=usage_hint,
        ),
        operation=ModOperation(
            kind=kind,
            expected_filename=fname,
            bundled=bundled,
            hotkeys=hotkeys,
            panel_hotkey=panel_hotkey,
            optional_addon_pack=optional_addon_pack,
            requires=requires,
            suite_id=suite_id,
            suite_role=suite_role,
            compat_status=compat_status,
            compat_reason=compat_reason,
        ),
        integrity_policy=ModIntegrityPolicy(
            version_note="test",
            author_source="test",
            author_channel="test",
            sha256=sha256,
            size_bytes=size_bytes,
            signature_status="unsigned",
            risk_level="low",
            capabilities=(),
            redistribution_status=redistribution_status,
        ),
    )


class _FakeRuntimeDoctor:
    def __init__(
        self,
        diagnosis: EnvironmentDiagnosis,
        *,
        will_replace_existing: bool = False,
        plan_actions: tuple[str, ...] = ("install_runtime", "clear_interop"),
    ) -> None:
        self.diagnosis = diagnosis
        self.will_replace_existing = will_replace_existing
        self.plan_actions = plan_actions
        self.build_plan_calls: list[tuple[str, ...]] = []
        self.repair_calls: list[dict[str, Any]] = []
        self.restore_calls: int = 0
        self.diagnose_calls: int = 0

    def diagnose(self, game_exe: Path | None = None) -> EnvironmentDiagnosis:
        self.diagnose_calls += 1
        return self.diagnosis

    def build_repair_plan(
        self,
        diagnosis: EnvironmentDiagnosis | None = None,
        *,
        quarantine_plugins: tuple[str, ...] = (),
    ) -> RepairPlan:
        self.build_plan_calls.append(tuple(quarantine_plugins))
        diag = diagnosis or self.diagnosis
        descriptions = tuple(f"执行步骤 {a}" for a in self.plan_actions) + tuple(
            f"隔离插件 {p}" for p in quarantine_plugins
        )
        return RepairPlan(
            game_exe=diag.game_exe or Path("C:/FakeGame/LostCastle2.exe"),
            actions=self.plan_actions,
            descriptions=descriptions,
            will_replace_existing_bepinex=self.will_replace_existing,
            quarantine_plugins=tuple(quarantine_plugins),
        )

    def repair(
        self,
        plan: RepairPlan | None = None,
        *,
        confirm_replace_existing: bool = False,
        quarantine_plugins: tuple[str, ...] = (),
    ) -> RepairResult:
        self.repair_calls.append(
            {
                "plan": plan,
                "confirm_replace_existing": confirm_replace_existing,
                "quarantine_plugins": tuple(quarantine_plugins),
            }
        )
        ready_diag = EnvironmentDiagnosis(
            status="ready",
            summary="运行环境正常",
            game_exe=self.diagnosis.game_exe,
            unity_version="6000.3.23",
            bepinex_version="6.0.0-be.791",
            findings=(
                DiagnosticFinding(
                    code="bepinex_core",
                    severity="ok",
                    title="BepInEx 核心文件",
                    detail="核心版本匹配 be.791",
                ),
            ),
            repairable_actions=(),
            latest_backup=Path("C:/FakeGame/backup-001"),
        )
        self.diagnosis = ready_diag
        return RepairResult(
            ok=True,
            rolled_back=False,
            summary="自动修复完成并已备份原文件",
            backup_path=Path("C:/FakeGame/backup-001"),
            diagnosis_after=ready_diag,
            actions_applied=self.plan_actions,
        )

    def restore_last_backup(
        self,
        game_exe: Path | None = None,
        *,
        backup_path: Path | None = None,
    ) -> RepairResult:
        self.restore_calls += 1
        return RepairResult(
            ok=True,
            rolled_back=False,
            summary="已从最近备份还原运行环境",
            backup_path=self.diagnosis.latest_backup,
            diagnosis_after=self.diagnosis,
        )


class _NonDemoFeatureService:
    """Fake non-demo GameFeatureService for H-14 runtime gate tests."""

    is_demo = False

    def __init__(self, *, runtime_ready: bool = False) -> None:
        self._runtime_ready = runtime_ready
        self._modules = default_builtin_modules()
        self.saved_calls: list[tuple[str, dict[str, Any]]] = []

    def runtime_installed(self) -> bool:
        return self._runtime_ready

    def settings(self) -> dict[str, Any]:
        return {
            "team_enabled": False,
            "loadout_enabled": True,
            "builtin_modules": self.builtin_modules(),
        }

    def builtin_modules(self) -> dict[str, dict[str, Any]]:
        return {k: dict(v) for k, v in self._modules.items()}

    def set_builtin_module(self, module_id: str, **updates: Any) -> dict[str, Any]:
        self._modules.setdefault(module_id, {}).update(updates)
        self.saved_calls.append((module_id, dict(updates)))
        return dict(self._modules[module_id])


@dataclass
class _FakeUserModRegistry:
    last_load_warnings: tuple[str, ...] = ()
    last_quarantined_path: Path | None = None


def _pump_until(root: tk.Misc, predicate: Any, timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        root.update()
        if predicate():
            return True
        time.sleep(0.02)
    root.update()
    return bool(predicate())


class ModCenterHelpersTests(unittest.TestCase):
    def test_normalize_display_author_uses_unified_fallback(self) -> None:
        for blank in (None, "", "   ", "unknown", "Unknown", "N/A", "未知", "未知作者", "佚名"):
            with self.subTest(raw=blank):
                self.assertEqual(normalize_display_author(blank), UNKNOWN_AUTHOR_LABEL)
        self.assertEqual(normalize_display_author("Halley"), "Halley")

    def test_classify_mod_origin_distinguishes_user_and_library(self) -> None:
        lib_desc = _make_descriptor("a-lib", "库插件", redistribution_status="curated_community")
        user_desc = _make_descriptor("u-mod", "本地插件", redistribution_status="local_user_import")
        self.assertEqual(classify_mod_origin(lib_desc), "library")
        self.assertEqual(classify_mod_origin(user_desc), "user")
        self.assertEqual(classify_mod_origin(lib_desc, {"a-lib"}), "user")

    def test_compat_badge_info_covers_all_statuses(self) -> None:
        self.assertEqual(
            compat_badge_info(_make_descriptor("a", "A", compat_status="outdated_1201").operation),
            ("旧版不兼容", "error"),
        )
        self.assertEqual(
            compat_badge_info(_make_descriptor("b", "B", compat_status="needs_1201_live_test").operation),
            ("待实机验证", "warn"),
        )
        self.assertEqual(
            compat_badge_info(_make_descriptor("c", "C", compat_status="verified_1201").operation),
            ("已实机验证", "ok"),
        )
        self.assertEqual(
            compat_badge_info(_make_descriptor("d", "D", compat_status="static_ok").operation),
            ("静态兼容", "ok"),
        )

    def test_clamped_library_column_widths_never_overflow_or_clip_status(self) -> None:
        for avail in (320, 440, 580, 720, 960, 1200):
            for compact in (False, True):
                for dpi in (96, 144, 192):
                    for scale in (1.0, 1.15):
                        with self.subTest(avail=avail, compact=compact, dpi=dpi, scale=scale):
                            widths = clamped_library_column_widths(
                                avail, compact=compact, dpi=dpi, scale=scale
                            )
                            total = sum(widths.values())
                            self.assertLessEqual(total, max(260, avail))
                            self.assertGreaterEqual(widths["status"], 54)
                            if compact:
                                self.assertEqual(widths["compat"], 0)
                                self.assertEqual(widths["hotkey"], 0)

    def test_detail_action_plan_follows_halley_hierarchy(self) -> None:
        panel_mod = _make_descriptor("panel-mod", "面板插件", panel_hotkey="F5", hotkeys=("F5",))
        passive_mod = _make_descriptor("passive-mod", "被动插件")
        tool_mod = _make_descriptor("tool-mod", "外部工具", kind="external_trainer", optional_addon_pack=True)

        uninstalled = ModStatus(state="not_installed", source_bundled=False, integrity_ok=False)
        installed = ModStatus(state="installed", source_bundled=False, integrity_ok=True)

        p_un = detail_action_plan(panel_mod, uninstalled)
        self.assertEqual(p_un["primary_kind"], "install")
        self.assertEqual(p_un["primary_variant"], "primary")
        self.assertFalse(p_un["reinstall_visible"])
        self.assertFalse(p_un["remove_enabled"])

        p_in = detail_action_plan(panel_mod, installed)
        self.assertEqual(p_in["primary_kind"], "open_panel")
        self.assertIn("F5", p_in["primary_label"])
        self.assertTrue(p_in["reinstall_visible"])
        self.assertTrue(p_in["remove_enabled"])

        pass_in = detail_action_plan(passive_mod, installed)
        self.assertIsNone(pass_in["primary_kind"])
        self.assertTrue(pass_in["reinstall_visible"])
        self.assertTrue(pass_in["remove_enabled"])

        tool_un = detail_action_plan(tool_mod, uninstalled)
        self.assertEqual(tool_un["primary_kind"], "install")
        self.assertIn("扩展包", tool_un["primary_label"])

        # v2.0.1: NEVER show split-addon label when source IS bundled (even if optional_addon_pack=True)
        tool_bundled_status = ModStatus(state="not_installed", source_bundled=True, integrity_ok=False)
        tool_bundled = detail_action_plan(tool_mod, tool_bundled_status)
        self.assertEqual(tool_bundled["primary_label"], "一键配置")
        tool_bundled_override = detail_action_plan(tool_mod, uninstalled, source_bundled=True)
        self.assertEqual(tool_bundled_override["primary_label"], "一键配置")
        tool_busy = detail_action_plan(tool_mod, tool_bundled_status, busy=True)
        self.assertEqual(tool_busy["primary_label"], "正在配置…")
        self.assertFalse(tool_busy["primary_enabled"])

        # file_picker_filetypes includes *.zip for launchable external trainers
        trainer_types = file_picker_filetypes(tool_mod.operation)
        self.assertTrue(any("*.exe" in pat and "*.zip" in pat for _lbl, pat in trainer_types))
        plugin_types = file_picker_filetypes(panel_mod.operation)
        self.assertTrue(any("*.dll" in pat and "*.zip" in pat for _lbl, pat in plugin_types))

        tool_in = detail_action_plan(tool_mod, installed)
        self.assertEqual(tool_in["primary_kind"], "launch")
        self.assertEqual(tool_in["primary_label"], "启动工具")

        busy_plan = detail_action_plan(panel_mod, installed, busy=True)
        self.assertFalse(busy_plan["primary_enabled"])
        self.assertFalse(busy_plan["reinstall_enabled"])
        self.assertFalse(busy_plan["remove_enabled"])

    def test_sort_library_entries_grouped_places_core_before_addons(self) -> None:
        addon_b = _make_descriptor("hex-b", "海克斯-B扩展", suite_id="hex-body", suite_role="addon")
        solo = _make_descriptor("solo", "独立插件")
        core = _make_descriptor("hex-core", "海克斯核心", suite_id="hex-body", suite_role="core")
        addon_a = _make_descriptor("hex-a", "海克斯-A扩展", suite_id="hex-body", suite_role="addon")

        ordered = sort_library_entries_grouped([addon_b, solo, core, addon_a])
        ids = [d.mod_id for d in ordered]
        self.assertEqual(ids[:3], ["hex-core", "hex-a", "hex-b"])
        self.assertEqual(ids[3], "solo")


class ModCenterViewTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_root = Path(self._tmp.name)
        self.game_dir = self.tmp_root / "LostCastle2"
        self.plugins_dir = self.game_dir / "BepInEx" / "plugins"
        self.plugins_dir.mkdir(parents=True, exist_ok=True)
        self.game_exe = self.game_dir / "LostCastle2.exe"
        self.game_exe.write_bytes(b"MZ")

        self.root = tk.Tk()
        self.root.withdraw()
        self.root.geometry("980x720")
        configure_ttk_styles(self.root, dpi=96, scale=1.0)
        self.view: ModCenterView | None = None

    def tearDown(self) -> None:
        if self.view is not None:
            try:
                self.view.destroy()
            except tk.TclError:
                pass
            self.view = None
        try:
            self.root.update()
            self.root.destroy()
        except tk.TclError:
            pass
        self._tmp.cleanup()

    def _build_fixture_manager(self) -> tuple[ModManager, _FakeUserModRegistry]:
        entries = (
            _make_descriptor(
                "hex-body-core",
                "海克斯锻体核心",
                version="0.4.671",
                author="HexAuthor",
                summary="海克斯锻体核心框架",
                hotkeys=("F9",),
                panel_hotkey="F9",
                compat_status="verified_1201",
                suite_id="hex-body",
                suite_role="core",
            ),
            _make_descriptor(
                "hex-body-addon",
                "海克斯符文扩展",
                version="0.4.671",
                author="HexAuthor",
                summary="依赖海克斯锻体核心的符文扩展",
                requires=("hex-body-core",),
                suite_id="hex-body",
                suite_role="addon",
                compat_status="needs_1201_live_test",
            ),
            _make_descriptor(
                "black-market",
                "黑市商人",
                version="2.1.14",
                author="",
                summary="在营地开启黑市交易",
                hotkeys=("F9",),
                panel_hotkey="F9",
                compat_status="static_ok",
            ),
            _make_descriptor(
                "legacy-broken",
                "旧版伤害统计",
                version="0.9.0",
                author="OldDev",
                summary="旧版本统计插件",
                compat_status="outdated_1201",
                compat_reason="2026-12-01 更新移除了旧版 FloatingWord 入口。",
            ),
            _make_descriptor(
                "user-custom-1",
                "玩家自制测试插件",
                version="1.2.3",
                author=None,
                summary="本地导入测试",
                redistribution_status="local_user_import",
            ),
        )
        # Pre-stage two installed DLLs inside BepInEx/plugins/<mod_id>/ to simulate installed state + F9 conflict
        for mod_id in ("hex-body-core", "black-market"):
            mod_dir = self.plugins_dir / mod_id
            mod_dir.mkdir(parents=True, exist_ok=True)
            (mod_dir / f"{mod_id}.dll").write_bytes(b"X" * 128)
        # Re-hash integrity for installed files so status() reports installed
        import hashlib

        fixed_entries = []
        for desc in entries:
            p = self.plugins_dir / desc.mod_id / desc.operation.expected_filename
            if p.exists():
                digest = hashlib.sha256(p.read_bytes()).hexdigest().upper()
                desc = ModDescriptor(
                    mod_id=desc.mod_id,
                    display=desc.display,
                    operation=desc.operation,
                    integrity_policy=ModIntegrityPolicy(
                        version_note="test",
                        author_source="test",
                        author_channel="test",
                        sha256=digest,
                        size_bytes=p.stat().st_size,
                        signature_status="unsigned",
                        risk_level="low",
                        capabilities=(),
                        redistribution_status=desc.integrity_policy.redistribution_status,
                    ),
                )
            fixed_entries.append(desc)

        catalog = ModCatalog(entries=tuple(fixed_entries))
        manager = ModManager(
            catalog=catalog,
            managed_root=self.tmp_root / "managed",
            bundled_root=self.tmp_root / "bundles",
            game_exe_provider=lambda: self.game_exe,
            game_running_provider=lambda _exe: False,
        )
        registry = _FakeUserModRegistry(
            last_load_warnings=("检测到损坏的 user_mods.json，已隔离到 user_mods.corrupt.bak",),
            last_quarantined_path=self.tmp_root / "user_mods.corrupt.bak",
        )
        return manager, registry

    def _build_diagnosis(
        self,
        *,
        status: str = "needs_attention",
        latest_backup: Path | None = None,
        with_plugin_finding: bool = False,
    ) -> EnvironmentDiagnosis:
        findings = [
            DiagnosticFinding(
                code="bepinex_core",
                severity="warn" if status != "ready" else "ok",
                title="BepInEx 核心版本",
                detail="检测到旧版 be.785，可自动升级到 be.791",
                repairable=status != "ready",
                action_id="install_runtime",
            ),
            DiagnosticFinding(
                code="interop_cache",
                severity="warn" if status != "ready" else "ok",
                title="IL2CPP Interop 缓存",
                detail="游戏已更新，需要刷新 interop 缓存",
                repairable=status != "ready",
                action_id="clear_interop",
            ),
        ]
        if with_plugin_finding:
            findings.append(
                DiagnosticFinding(
                    code="plugin_conflict",
                    severity="error",
                    title="插件兼容性警告",
                    detail="检测到 Mono 插件 OldMono.dll",
                    repairable=False,
                    affected_paths=("BepInEx/plugins/OldMono.dll",),
                )
            )
        return EnvironmentDiagnosis(
            status=status,
            summary="建议执行一键修复" if status != "ready" else "运行环境正常",
            game_exe=self.game_exe,
            unity_version="6000.3.23",
            bepinex_version="6.0.0-be.785" if status != "ready" else "6.0.0-be.791",
            findings=tuple(findings),
            repairable_actions=("install_runtime", "clear_interop") if status != "ready" else (),
            latest_backup=latest_backup,
        )

    def _create_view(
        self,
        *,
        feature_service: Any = None,
        doctor: _FakeRuntimeDoctor | None = None,
        on_ensure_runtime: Any = None,
        on_open_mod_panel: Any = None,
        on_import_user_mod: Any = None,
        on_open_user_mod_dir: Any = None,
        on_show_format_help: Any = None,
        status_messages: list[str] | None = None,
    ) -> tuple[ModCenterView, ModManager, _FakeRuntimeDoctor]:
        manager, registry = self._build_fixture_manager()
        svc = feature_service if feature_service is not None else DemoGameFeatureService()
        doc = doctor or _FakeRuntimeDoctor(self._build_diagnosis())
        view = ModCenterView(
            self.root,
            mod_manager=manager,
            feature_service=svc,
            runtime_doctor=doc,
            runtime_manager=None,
            user_mod_registry=registry,
            on_open_mod_panel=on_open_mod_panel,
            on_import_user_mod=on_import_user_mod,
            on_open_user_mod_dir=on_open_user_mod_dir,
            on_show_format_help=on_show_format_help,
            on_ensure_runtime=on_ensure_runtime,
            on_status_message=(status_messages.append if status_messages is not None else None),
            dpi=96,
            scale=1.0,
        )
        view.pack(fill="both", expand=True)
        self.view = view
        _pump_until(self.root, lambda: view._diagnosis is not None)
        return view, manager, doc

    def test_three_tabs_switch_cleanly_and_render_without_errors(self) -> None:
        view, _mgr, _doc = self._create_view()
        for tab in ("builtin", "library", "user", "library"):
            view.focus_tab(tab)
            self.root.update()
            self.assertEqual(view.tier_tabs.get(), tab)
            self.assertEqual(view._tab_frames[tab].winfo_manager(), "pack")
            for other in ("builtin", "library", "user"):
                if other != tab:
                    self.assertEqual(view._tab_frames[other].winfo_manager(), "")

    def test_m06_count_badge_outdated_filtering_search_and_conflicts(self) -> None:
        view, _mgr, _doc = self._create_view()
        view.focus_tab("library")
        self.root.update()

        # Default: legacy-broken (outdated_1201) hidden -> 3 library MODs visible
        self.assertNotIn("legacy-broken", view._library_visible_ids)
        self.assertEqual(view._library_visible_ids, ["hex-body-core", "hex-body-addon", "black-market"])
        self.assertEqual(view.lib_count_label.cget("text"), "3 / 3 项")
        self.assertIn("2/3", view.tier_tabs.buttons["library"].cget("text"))

        # Unknown author uses unified fallback label in tree & detail
        bm_values = view.lib_tree.item("black-market", "values")
        self.assertEqual(bm_values[1], UNKNOWN_AUTHOR_LABEL)

        # Multi-keyword space-separated search
        view._search_var.set("海克斯 符文")
        view._populate_library_tree()
        self.assertEqual(view._library_visible_ids, ["hex-body-addon"])
        self.assertEqual(view.lib_count_label.cget("text"), "1 / 3 项")

        # Clear search and check hotkey conflicts quick filter (hex-body-core & black-market share F9)
        view._search_var.set("")
        view._set_quick_filter("conflicts")
        self.assertEqual(set(view._library_visible_ids), {"hex-body-core", "black-market"})
        self.assertEqual(view.lib_count_label.cget("text"), "2 / 3 项")
        self.assertIn("F9", view.lib_detail_hotkey_pill.cget("text"))

        # Reset filter and toggle "显示旧版"
        view._set_quick_filter("all")
        view._toggle_show_outdated()
        self.assertIn("legacy-broken", view._library_visible_ids)
        self.assertEqual(view.lib_count_label.cget("text"), "4 / 4 项")
        self.assertEqual(view.outdated_btn.cget("text"), "隐藏旧版")
        self.assertIn("2/4", view.tier_tabs.buttons["library"].cget("text"))

        # Select outdated entry -> shows error compat pill and reason
        view.lib_tree.selection_set("legacy-broken")
        view._on_library_selected()
        self.assertEqual(view.lib_detail_compat_pill.cget("text"), "旧版不兼容")
        self.assertIn("FloatingWord", view.lib_detail_warning.cget("text"))

    def test_compact_layout_clamping_and_category_chrome_switch(self) -> None:
        view, _mgr, _doc = self._create_view()
        view.focus_tab("library")
        self.root.geometry("980x720")
        self.root.update()

        self.assertEqual(view._cat_pills_frame.winfo_manager(), "pack")
        self.assertEqual(view._cat_combo_frame.winfo_manager(), "")
        self.assertEqual(
            tuple(view.lib_tree.cget("displaycolumns")),
            ("version", "author", "compat", "hotkey", "status"),
        )

        # Switch to compact mode and narrow width
        self.root.geometry("560x620")
        view.set_layout_mode(True)
        self.root.update()

        self.assertEqual(view._cat_pills_frame.winfo_manager(), "")
        self.assertEqual(view._cat_combo_frame.winfo_manager(), "pack")
        self.assertEqual(
            tuple(view.lib_tree.cget("displaycolumns")),
            ("version", "author", "status"),
        )
        # Ensure columns fit within actual lib_tree width and status is unclipped
        tree_w = max(300, view.lib_tree.winfo_width())
        visible_sum = sum(
            int(view.lib_tree.column(col, "width"))
            for col in ("#0", "version", "author", "status")
        )
        self.assertLessEqual(visible_sum, tree_w)
        self.assertGreaterEqual(int(view.lib_tree.column("status", "width")), 54)

    def test_builtin_module_toggle_wiring_and_reset_defaults(self) -> None:
        svc = DemoGameFeatureService()
        view, _mgr, _doc = self._create_view(feature_service=svc)
        view.focus_tab("builtin")
        self.root.update()

        # Default recommended ON: enemy_hp_bars; optional OFF: 4 others
        self.assertTrue(view._builtin_controls["enemy_hp_bars"]["switch"].get())
        for optional_id in ("frame_boost", "summon_hp_overlay", "camera_zoom", "cinema_mode"):
            self.assertFalse(view._builtin_controls[optional_id]["switch"].get())

        # Toggle optional frame_boost ON and tweak enemy_hp_bars options
        view._builtin_controls["frame_boost"]["switch"].set(True, notify=True)
        view._builtin_controls["enemy_hp_bars"]["size_preset"].set("large", notify=True)
        view._builtin_controls["enemy_hp_bars"]["color_preset"].set("emerald", notify=True)
        view._builtin_controls["enemy_hp_bars"]["show_boss"].set(False, notify=True)
        view._apply_y_offset("0.5")

        mods = svc.builtin_modules()
        self.assertTrue(mods["frame_boost"]["enabled"])
        self.assertEqual(mods["enemy_hp_bars"]["size_preset"], "large")
        self.assertEqual(mods["enemy_hp_bars"]["color_preset"], "emerald")
        self.assertFalse(mods["enemy_hp_bars"]["show_boss"])
        self.assertAlmostEqual(mods["enemy_hp_bars"]["y_offset"], 0.5)
        self.assertIn("2/5 开", view.tier_tabs.buttons["builtin"].cget("text"))

        # Reset recommended defaults
        view._reset_builtin_defaults()
        mods_after = svc.builtin_modules()
        self.assertTrue(mods_after["enemy_hp_bars"]["enabled"])
        self.assertFalse(mods_after["frame_boost"]["enabled"])
        self.assertEqual(mods_after["enemy_hp_bars"]["size_preset"], "standard")
        self.assertIn("1/5 开", view.tier_tabs.buttons["builtin"].cget("text"))

    def test_h14_runtime_gate_blocks_builtin_toggle_when_runtime_missing(self) -> None:
        svc = _NonDemoFeatureService(runtime_ready=False)
        ensure_calls: list[bool] = []
        status_msgs: list[str] = []
        allow_init = [False]

        def ensure_runtime() -> bool:
            ensure_calls.append(True)
            if allow_init[0]:
                svc._runtime_ready = True
                return True
            return False

        view, _mgr, _doc = self._create_view(
            feature_service=svc,
            on_ensure_runtime=ensure_runtime,
            status_messages=status_msgs,
        )
        view.focus_tab("builtin")
        self.root.update()

        # Attempt toggle when user declines runtime initialization -> blocked & reverted
        view._builtin_controls["camera_zoom"]["switch"].set(True, notify=True)
        self.assertEqual(len(ensure_calls), 1)
        self.assertEqual(svc.saved_calls, [])
        self.assertFalse(view._builtin_controls["camera_zoom"]["switch"].get())
        self.assertTrue(any("BepInEx" in m for m in status_msgs))

        # Now user allows runtime init -> succeeds and saves
        allow_init[0] = True
        view._builtin_controls["camera_zoom"]["switch"].set(True, notify=True)
        self.assertEqual(len(ensure_calls), 2)
        self.assertEqual(svc.saved_calls, [("camera_zoom", {"enabled": True})])
        self.assertTrue(view._builtin_controls["camera_zoom"]["switch"].get())

    def test_user_tab_quarantine_banner_author_fallback_and_callbacks(self) -> None:
        calls = {"import": 0, "dir": 0, "help": 0}
        view, _mgr, _doc = self._create_view(
            on_import_user_mod=lambda: calls.__setitem__("import", calls["import"] + 1),
            on_open_user_mod_dir=lambda: calls.__setitem__("dir", calls["dir"] + 1),
            on_show_format_help=lambda: calls.__setitem__("help", calls["help"] + 1),
        )
        view.focus_tab("user")
        self.root.update()

        # Quarantine banner visible and packed above tree
        self.assertEqual(view.user_warning_banner.winfo_manager(), "pack")
        self.assertIn("user_mods.json", view.user_warning_label.cget("text"))

        # User MOD visible with unified fallback author
        self.assertEqual(view._user_visible_ids, ["user-custom-1"])
        row_vals = view.user_tree.item("user-custom-1", "values")
        self.assertEqual(row_vals[1], UNKNOWN_AUTHOR_LABEL)
        self.assertIn(UNKNOWN_AUTHOR_LABEL, view.user_detail_meta.cget("text"))

        view._handle_import_user_mod()
        view._handle_open_user_dir()
        view._handle_format_help()
        self.assertEqual(calls, {"import": 1, "dir": 1, "help": 1})

    def test_runtime_doctor_dialog_replace_gate_quarantine_repair_and_restore(self) -> None:
        backup_path = self.tmp_root / "backup-prev"
        diag = self._build_diagnosis(
            status="needs_attention",
            latest_backup=backup_path,
            with_plugin_finding=True,
        )
        doc = _FakeRuntimeDoctor(diag, will_replace_existing=True)
        view, _mgr, _doc = self._create_view(doctor=doc)
        self.root.update()

        # Top health card reflects needs_attention and enables restore backup button
        self.assertIn("需更新", view.health_pill.cget("text"))
        self.assertEqual(str(view.restore_backup_btn.cget("state")), "normal")

        view.open_doctor_dialog()
        self.root.update()
        dlg = view._doctor_dialog
        self.assertIsNotNone(dlg)
        assert dlg is not None

        state = dlg._doctor_state  # type: ignore[attr-defined]
        self.assertIn("BepInEx/plugins/OldMono.dll", state["quarantine_vars"])

        # Attempting repair without toggling confirmation switch must be blocked
        with mock.patch("toolbox.mod_center_ui.messagebox.showwarning") as warn_mock:
            dlg._run_repair()  # type: ignore[attr-defined]
            warn_mock.assert_called_once()
        self.assertEqual(doc.repair_calls, [])

        # Opt-in quarantine + confirm replace -> repair runs with both parameters
        state["quarantine_vars"]["BepInEx/plugins/OldMono.dll"].set(True)
        dlg._rebuild_plan()  # type: ignore[attr-defined]
        state["replace_confirm_var"].set(True)
        dlg._run_repair()  # type: ignore[attr-defined]

        self.assertTrue(_pump_until(self.root, lambda: len(doc.repair_calls) == 1))
        self.assertTrue(_pump_until(self.root, lambda: view._diagnosis is not None and view._diagnosis.ready))
        self.assertTrue(doc.repair_calls[0]["confirm_replace_existing"])
        self.assertEqual(doc.repair_calls[0]["quarantine_plugins"], ("BepInEx/plugins/OldMono.dll",))
        self.assertIn("已就绪", view.health_pill.cget("text"))

        # Restore last backup when confirmed
        with mock.patch("toolbox.mod_center_ui.messagebox.askyesno", return_value=True):
            dlg._run_restore()  # type: ignore[attr-defined]
        self.assertTrue(_pump_until(self.root, lambda: doc.restore_calls == 1))

    def test_real_catalog_smoke_125_entries_dpi_and_compact(self) -> None:
        catalog_path = PROJECT_ROOT / "assets" / "mod_catalog.json"
        community_path = PROJECT_ROOT / "assets" / "community_mod_catalog.json"
        catalog = ModCatalog(
            ModCatalog.from_file(catalog_path).entries
            + ModCatalog.from_file(community_path).entries
        )
        manager = ModManager(
            catalog=catalog,
            managed_root=self.tmp_root / "real_managed",
            bundled_root=PROJECT_ROOT / "third_party",
            game_exe_provider=lambda: self.game_exe,
            game_running_provider=lambda _exe: False,
        )
        doc = _FakeRuntimeDoctor(self._build_diagnosis(status="ready"))
        view = ModCenterView(
            self.root,
            mod_manager=manager,
            feature_service=DemoGameFeatureService(),
            runtime_doctor=doc,
            runtime_manager=None,
            dpi=144,
            scale=1.0,
        )
        view.pack(fill="both", expand=True)
        self.view = view
        _pump_until(self.root, lambda: view._diagnosis is not None)

        outdated_count = sum(1 for e in catalog.entries if getattr(e.operation, "is_outdated", False))
        expected_default = len(catalog.entries) - outdated_count
        self.assertEqual(len(view._library_visible_ids), expected_default)
        self.assertEqual(view.lib_count_label.cget("text"), f"{expected_default} / {expected_default} 项")

        # Toggle outdated ON -> all entries visible
        view._toggle_show_outdated()
        self.assertEqual(len(view._library_visible_ids), len(catalog.entries))
        self.assertEqual(view.lib_count_label.cget("text"), f"{len(catalog.entries)} / {len(catalog.entries)} 项")

        # Exercise DPI change + compact switch + all 3 tabs
        view.set_dpi(144, 1.05)
        view.set_layout_mode(True)
        for tab in ("builtin", "user", "library"):
            view.focus_tab(tab)
            self.root.update()

    def _build_dependency_pair_manager(self, *, bundled: bool) -> tuple[ModManager, Path, Path]:
        import hashlib

        bundles_dir = self.tmp_root / ("dep_bundles" if bundled else "dep_user_files")
        bundles_dir.mkdir(parents=True, exist_ok=True)
        core_bytes = b"HEX_CORE_PAYLOAD_V200"
        addon_bytes = b"HEX_ADDON_PAYLOAD_V200"
        core_file = bundles_dir / "hex-body-core.dll"
        addon_file = bundles_dir / "hex-body-otherworld.dll"
        core_file.write_bytes(core_bytes)
        addon_file.write_bytes(addon_bytes)

        core_desc = _make_descriptor(
            "hex-body-core",
            "海克斯锻体核心",
            version="0.4.671",
            bundled=bundled,
            suite_id="hex-body",
            suite_role="core",
            sha256=hashlib.sha256(core_bytes).hexdigest().upper(),
            size_bytes=len(core_bytes),
        )
        addon_desc = _make_descriptor(
            "hex-body-otherworld",
            "海克斯异界扩展",
            version="0.4.671",
            bundled=bundled,
            requires=("hex-body-core",),
            suite_id="hex-body",
            suite_role="addon",
            sha256=hashlib.sha256(addon_bytes).hexdigest().upper(),
            size_bytes=len(addon_bytes),
        )
        overrides = (
            {"hex-body-core": core_file, "hex-body-otherworld": addon_file}
            if bundled
            else {}
        )
        manager = ModManager(
            catalog=ModCatalog(entries=(core_desc, addon_desc)),
            managed_root=self.tmp_root / "dep_managed",
            bundled_root=bundles_dir,
            game_exe_provider=lambda: self.game_exe,
            source_overrides=overrides,
            game_running_provider=lambda _exe: False,
        )
        return manager, core_file, addon_file

    def test_p1_addon_install_installs_missing_core_prerequisite_bundled(self) -> None:
        manager, _core_file, _addon_file = self._build_dependency_pair_manager(bundled=True)
        status_msgs: list[str] = []
        doc = _FakeRuntimeDoctor(self._build_diagnosis(status="ready"))
        view = ModCenterView(
            self.root,
            mod_manager=manager,
            feature_service=DemoGameFeatureService(),
            runtime_doctor=doc,
            runtime_manager=None,
            on_status_message=status_msgs.append,
            dpi=96,
            scale=1.0,
        )
        view.pack(fill="both", expand=True)
        self.view = view
        _pump_until(self.root, lambda: view._diagnosis is not None)

        self.assertFalse(manager.status("hex-body-core").installed)
        self.assertFalse(manager.status("hex-body-otherworld").installed)

        with (
            mock.patch("toolbox.mod_center_ui.messagebox.askyesno", return_value=True) as ask_mock,
            mock.patch("toolbox.mod_center_ui.messagebox.showerror") as err_mock,
        ):
            view._install_mod("hex-body-otherworld")
            self.assertTrue(_pump_until(self.root, lambda: not view._busy, timeout=3.0))
            ask_mock.assert_called_once()
            err_mock.assert_not_called()

        self.assertTrue(manager.status("hex-body-core").installed)
        self.assertTrue(manager.status("hex-body-otherworld").installed)
        self.assertEqual(manager.missing_dependencies("hex-body-otherworld"), ())
        self.assertTrue(any("前置核心" in msg for msg in status_msgs))

    def test_p1_addon_install_prompts_and_installs_unbundled_core_first(self) -> None:
        manager, core_file, addon_file = self._build_dependency_pair_manager(bundled=False)
        status_msgs: list[str] = []
        doc = _FakeRuntimeDoctor(self._build_diagnosis(status="ready"))
        view = ModCenterView(
            self.root,
            mod_manager=manager,
            feature_service=DemoGameFeatureService(),
            runtime_doctor=doc,
            runtime_manager=None,
            on_status_message=status_msgs.append,
            dpi=96,
            scale=1.0,
        )
        view.pack(fill="both", expand=True)
        self.view = view
        _pump_until(self.root, lambda: view._diagnosis is not None)

        with (
            mock.patch(
                "toolbox.mod_center_ui.filedialog.askopenfilename",
                side_effect=[str(addon_file), str(core_file)],
            ) as open_mock,
            mock.patch("toolbox.mod_center_ui.messagebox.askyesno", return_value=True),
            mock.patch("toolbox.mod_center_ui.messagebox.showerror") as err_mock,
        ):
            view._install_mod("hex-body-otherworld")
            self.assertTrue(_pump_until(self.root, lambda: not view._busy, timeout=3.0))
            self.assertEqual(open_mock.call_count, 2)
            err_mock.assert_not_called()

        self.assertTrue(manager.status("hex-body-core").installed)
        self.assertTrue(manager.status("hex-body-otherworld").installed)
        self.assertEqual(manager.missing_dependencies("hex-body-otherworld"), ())

    def test_p1_addon_install_fails_closed_if_prerequisite_still_missing(self) -> None:
        manager, _core_file, _addon_file = self._build_dependency_pair_manager(bundled=True)
        doc = _FakeRuntimeDoctor(self._build_diagnosis(status="ready"))
        view = ModCenterView(
            self.root,
            mod_manager=manager,
            feature_service=DemoGameFeatureService(),
            runtime_doctor=doc,
            runtime_manager=None,
            dpi=96,
            scale=1.0,
        )
        view.pack(fill="both", expand=True)
        self.view = view
        _pump_until(self.root, lambda: view._diagnosis is not None)

        # Simulate a buggy install that returns without actually installing prerequisites
        with (
            mock.patch.object(manager, "install", return_value=self.plugins_dir / "hex-body-otherworld"),
            mock.patch("toolbox.mod_center_ui.messagebox.askyesno", return_value=True),
            mock.patch("toolbox.mod_center_ui.messagebox.showerror") as err_mock,
        ):
            view._install_mod("hex-body-otherworld")
            self.assertTrue(_pump_until(self.root, lambda: not view._busy, timeout=3.0))
            err_mock.assert_called_once()
            self.assertIn("前置核心", err_mock.call_args.args[1])

    def test_p2_compact_mode_preserves_visible_table_rows_with_warning_banner(self) -> None:
        catalog_path = PROJECT_ROOT / "assets" / "mod_catalog.json"
        community_path = PROJECT_ROOT / "assets" / "community_mod_catalog.json"
        catalog = ModCatalog(
            ModCatalog.from_file(catalog_path).entries
            + ModCatalog.from_file(community_path).entries
        )
        manager = ModManager(
            catalog=catalog,
            managed_root=self.tmp_root / "compact_managed",
            bundled_root=PROJECT_ROOT / "third_party",
            game_exe_provider=lambda: self.game_exe,
            game_running_provider=lambda _exe: False,
        )
        doc = _FakeRuntimeDoctor(self._build_diagnosis(status="ready"))
        # Mirror ToolboxShell compact right-pane budget (~920x740 physical at 144 DPI)
        configure_ttk_styles(self.root, dpi=144, scale=1.0)
        self.root.geometry("920x740+40+40")
        self.root.deiconify()
        try:
            view = ModCenterView(
                self.root,
                mod_manager=manager,
                feature_service=DemoGameFeatureService(),
                runtime_doctor=doc,
                runtime_manager=None,
                dpi=144,
                scale=1.0,
            )
            view.pack(fill="both", expand=True)
            self.view = view
            _pump_until(self.root, lambda: view._diagnosis is not None)
            view.set_layout_mode(True)
            view.focus_tab("library")
            self.root.update_idletasks()
            self.root.update()

            # Verify warning banner sits above summary+actions bar (not below buttons)
            if view.lib_detail_warning.winfo_manager() == "pack":
                self.assertLess(
                    view.lib_detail_warning.winfo_y(),
                    view._lib_summary_actions_row.winfo_y(),
                )
            # Tree height must accommodate header + at least 5 full rows at 144 DPI (>= 240px)
            self.assertGreaterEqual(view.lib_tree.winfo_height(), 240)
        finally:
            self.root.withdraw()

    def _build_trainer_manager(
        self,
        *,
        bundled: bool,
        optional_addon_pack: bool = False,
    ) -> tuple[ModManager, Path, bytes]:
        import hashlib

        payload = b"MZ_FAKE_SOUL_STONE_TRAINER_V12" * 64
        bundles_dir = self.tmp_root / f"trainer_{bundled}_{optional_addon_pack}"
        bundles_dir.mkdir(parents=True, exist_ok=True)
        exe_file = bundles_dir / "LostCastle2SoulStoneTrainer v1.2.exe"
        exe_file.write_bytes(payload)

        desc = _make_descriptor(
            "soul-stone-trainer",
            "灵魂石修改器",
            version="1.2",
            author="恨你不见",
            summary="生成和管理灵魂石",
            kind="external_trainer",
            expected_filename="LostCastle2SoulStoneTrainer v1.2.exe",
            bundled=bundled,
            optional_addon_pack=optional_addon_pack,
            sha256=hashlib.sha256(payload).hexdigest().upper(),
            size_bytes=len(payload),
        )
        overrides = {"soul-stone-trainer": exe_file} if bundled else {}
        manager = ModManager(
            catalog=ModCatalog(entries=(desc,)),
            managed_root=self.tmp_root / f"trainer_managed_{bundled}_{optional_addon_pack}",
            bundled_root=bundles_dir,
            game_exe_provider=lambda: self.game_exe,
            source_overrides=overrides,
            game_running_provider=lambda _exe: False,
        )
        return manager, exe_file, payload

    def test_v201_bundled_trainer_hides_split_banner_configures_without_picker_and_offers_launch(
        self,
    ) -> None:
        # Even if optional_addon_pack=True, bundled presence must suppress all split-pack warnings/labels
        manager, _exe_file, _payload = self._build_trainer_manager(
            bundled=True, optional_addon_pack=True
        )
        launched: list[str] = []
        doc = _FakeRuntimeDoctor(self._build_diagnosis(status="ready"))
        view = ModCenterView(
            self.root,
            mod_manager=manager,
            feature_service=DemoGameFeatureService(),
            runtime_doctor=doc,
            runtime_manager=None,
            on_open_mod_panel=launched.append,
            dpi=96,
            scale=1.0,
        )
        view.pack(fill="both", expand=True)
        self.view = view
        _pump_until(self.root, lambda: view._diagnosis is not None)
        view.focus_tab("library")
        self.root.update()

        self.assertEqual(view.lib_tree.item("soul-stone-trainer", "text"), "灵魂石修改器")
        self.assertEqual(view.lib_detail_suite_pill.winfo_manager(), "")
        self.assertEqual(view.lib_detail_warning.winfo_manager(), "")
        self.assertEqual(view.lib_btn_primary.cget("text"), "一键配置")
        self.assertEqual(str(view.lib_btn_primary.cget("state")), "normal")

        with (
            mock.patch("toolbox.mod_center_ui.filedialog.askopenfilename") as open_mock,
            mock.patch("toolbox.mod_center_ui.messagebox.askyesno", return_value=True) as ask_mock,
            mock.patch("toolbox.mod_center_ui.messagebox.showerror") as err_mock,
        ):
            view._run_primary_mod_action("soul-stone-trainer", "library")
            self.assertTrue(_pump_until(self.root, lambda: not view._busy, timeout=3.0))
            open_mock.assert_not_called()
            err_mock.assert_not_called()
            # Completion dialog asks whether to launch immediately
            ask_mock.assert_called_once()
            self.assertIn("配置完成", ask_mock.call_args.args[0])

        self.assertTrue(manager.status("soul-stone-trainer").installed)
        self.assertEqual(view.lib_btn_primary.cget("text"), "启动工具")
        self.assertEqual(view.lib_detail_status_pill.cget("text"), "已配置")
        self.assertIn("已配置就绪", view.lib_detail_feedback.cget("text"))
        self.assertEqual(launched, ["soul-stone-trainer"])

    def test_v201_unbundled_trainer_explains_before_picker_supports_zip_and_cancels_cleanly(
        self,
    ) -> None:
        import zipfile

        manager, _exe_file, payload = self._build_trainer_manager(
            bundled=False, optional_addon_pack=False
        )
        zip_path = self.tmp_root / "失落城堡2工具箱2.0.0-可选灵魂石修改器扩展包.zip"
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_STORED) as zf:
            zf.writestr("_internal/third_party/LostCastle2SoulStoneTrainer v1.2.exe", payload)

        doc = _FakeRuntimeDoctor(self._build_diagnosis(status="ready"))
        view = ModCenterView(
            self.root,
            mod_manager=manager,
            feature_service=DemoGameFeatureService(),
            runtime_doctor=doc,
            runtime_manager=None,
            dpi=96,
            scale=1.0,
        )
        view.pack(fill="both", expand=True)
        self.view = view
        _pump_until(self.root, lambda: view._diagnosis is not None)
        view.focus_tab("library")
        self.root.update()

        # 1. Declining the explanation prompt must NOT open file picker
        with (
            mock.patch("toolbox.mod_center_ui.messagebox.askyesno", return_value=False) as ask_mock,
            mock.patch("toolbox.mod_center_ui.filedialog.askopenfilename") as open_mock,
        ):
            view._run_primary_mod_action("soul-stone-trainer", "library")
            ask_mock.assert_called_once()
            self.assertIn("未内置", ask_mock.call_args.args[0])
            self.assertIn(".zip", ask_mock.call_args.args[1])
            open_mock.assert_not_called()
        self.assertIn("已取消", view.lib_detail_feedback.cget("text"))

        # 2. Accepting explanation opens picker with *.exe *.zip filter and installs companion .zip cleanly
        with (
            mock.patch(
                "toolbox.mod_center_ui.messagebox.askyesno",
                side_effect=[True, False],  # True: pick file; False: don't launch after install
            ),
            mock.patch(
                "toolbox.mod_center_ui.filedialog.askopenfilename",
                return_value=str(zip_path),
            ) as open_mock,
            mock.patch("toolbox.mod_center_ui.messagebox.showerror") as err_mock,
        ):
            view._run_primary_mod_action("soul-stone-trainer", "library")
            self.assertTrue(_pump_until(self.root, lambda: not view._busy, timeout=3.0))
            open_mock.assert_called_once()
            ftypes = open_mock.call_args.kwargs.get("filetypes", ())
            self.assertTrue(any("*.exe" in pat and "*.zip" in pat for _lbl, pat in ftypes))
            err_mock.assert_not_called()

        self.assertTrue(manager.status("soul-stone-trainer").installed)
        self.assertEqual(view.lib_btn_primary.cget("text"), "启动工具")

    def test_v201_primary_button_responsive_during_startup_diagnose_and_double_click(
        self,
    ) -> None:
        import threading
        from types import SimpleNamespace

        gate = threading.Event()
        base_diag = self._build_diagnosis(status="ready")

        class _SlowDoctor(_FakeRuntimeDoctor):
            def diagnose(self, game_exe: Path | None = None) -> EnvironmentDiagnosis:
                gate.wait(timeout=3.0)
                return super().diagnose(game_exe)

        manager, _exe_file, _payload = self._build_trainer_manager(bundled=True)
        doc = _SlowDoctor(base_diag)
        try:
            view = ModCenterView(
                self.root,
                mod_manager=manager,
                feature_service=DemoGameFeatureService(),
                runtime_doctor=doc,
                runtime_manager=None,
                on_open_mod_panel=lambda _mid: (_ for _ in ()).throw(OSError("模拟启动失败")),
                dpi=96,
                scale=1.0,
            )
            view.pack(fill="both", expand=True)
            self.view = view
            self.root.update()

            # Background diagnose is still running, yet primary button MUST stay unlocked & clickable
            self.assertTrue(view._diag_inflight)
            self.assertFalse(view._busy)
            self.assertEqual(str(view.lib_btn_primary.cget("state")), "normal")

            # Header double-click does nothing; row double-click triggers install
            with (
                mock.patch.object(view.lib_tree, "identify_region", return_value="heading"),
                mock.patch.object(view, "_run_primary_mod_action") as run_mock,
            ):
                view._on_library_double_click(SimpleNamespace(x=10, y=5))
                run_mock.assert_not_called()

            with (
                mock.patch.object(view.lib_tree, "identify_region", return_value="cell"),
                mock.patch.object(view.lib_tree, "identify_row", return_value="soul-stone-trainer"),
                mock.patch("toolbox.mod_center_ui.messagebox.askyesno", return_value=False),
                mock.patch("toolbox.mod_center_ui.messagebox.showerror") as err_mock,
            ):
                view._on_library_double_click(SimpleNamespace(x=20, y=40))
                self.assertTrue(_pump_until(self.root, lambda: not view._busy, timeout=3.0))
                err_mock.assert_not_called()
            self.assertTrue(manager.status("soul-stone-trainer").installed)

            # Launch callback errors must surface visibly instead of disappearing silently
            with mock.patch("toolbox.mod_center_ui.messagebox.showerror") as err_mock:
                view._run_primary_mod_action("soul-stone-trainer", "library")
                err_mock.assert_called_once()
                self.assertIn("模拟启动失败", err_mock.call_args.args[1])
            self.assertIn("模拟启动失败", view.lib_detail_feedback.cget("text"))
        finally:
            gate.set()

    def test_v201_retired_soulstone_trainer_redirects_to_workshop_and_keeps_delete(
        self,
    ) -> None:
        import hashlib

        payload = b"OLD_TRAINER_COPY_V12" * 16
        retired = _make_descriptor(
            "soul-stone-trainer",
            "灵魂石修改器",
            version="1.2",
            author="恨你不见",
            summary="生成和管理灵魂石",
            kind="external_trainer",
            expected_filename="LostCastle2SoulStoneTrainer v1.2.exe",
            bundled=False,
            compat_status="outdated_1201",
            compat_reason="旧版第三方外部工具存在闪退缺陷；请改用内置「灵魂石工坊」。",
            sha256=hashlib.sha256(payload).hexdigest().upper(),
            size_bytes=len(payload),
        )
        other = _make_descriptor("gold-editor-f5", "金币编辑器", version="1.0")
        managed_root = self.tmp_root / "retired_managed"
        old_dir = managed_root / "soul-stone-trainer"
        old_dir.mkdir(parents=True, exist_ok=True)
        (old_dir / "LostCastle2SoulStoneTrainer v1.2.exe").write_bytes(payload)

        self.assertTrue(is_retired_soulstone_trainer(retired))
        self.assertFalse(is_retired_soulstone_trainer(other))

        installed_st = ModStatus(state="installed", source_bundled=False, integrity_ok=True)
        plan_with_cb = detail_action_plan(retired, installed_st, has_workshop_redirect=True)
        self.assertEqual(plan_with_cb["primary_kind"], "open_workshop")
        self.assertEqual(plan_with_cb["primary_label"], "前往内置「灵魂石工坊」")
        self.assertTrue(plan_with_cb["primary_enabled"])
        self.assertFalse(plan_with_cb["reinstall_visible"])
        self.assertTrue(plan_with_cb["remove_enabled"])
        self.assertEqual(plan_with_cb["remove_label"], "删除副本")

        plan_no_cb = detail_action_plan(retired, installed_st, has_workshop_redirect=False)
        self.assertIsNone(plan_no_cb["primary_kind"])
        self.assertTrue(plan_no_cb["remove_enabled"])

        manager = ModManager(
            catalog=ModCatalog(entries=(retired, other)),
            managed_root=managed_root,
            bundled_root=self.tmp_root / "retired_bundles",
            game_exe_provider=lambda: self.game_exe,
            game_running_provider=lambda _exe: False,
        )
        jumps: list[str] = []
        doc = _FakeRuntimeDoctor(self._build_diagnosis(status="ready"))
        view = ModCenterView(
            self.root,
            mod_manager=manager,
            feature_service=DemoGameFeatureService(),
            runtime_doctor=doc,
            runtime_manager=None,
            on_open_soulstone_workshop=lambda: jumps.append("workshop"),
            dpi=96,
            scale=1.0,
        )
        view.pack(fill="both", expand=True)
        self.view = view
        _pump_until(self.root, lambda: view._diagnosis is not None)
        view.focus_tab("library")
        self.root.update()

        # Hidden by default since compat_status == outdated_1201
        self.assertNotIn("soul-stone-trainer", view._library_visible_ids)

        # Reveal via "显示旧版" and select retired trainer
        view._toggle_show_outdated()
        self.assertIn("soul-stone-trainer", view._library_visible_ids)
        view.lib_tree.selection_set("soul-stone-trainer")
        view._on_library_selected()
        self.root.update()

        self.assertEqual(view.lib_detail_compat_pill.cget("text"), "旧版不兼容")
        self.assertIn("工坊", view.lib_detail_suite_pill.cget("text"))
        self.assertIn("已停用提示", view.lib_detail_warning.cget("text"))
        self.assertEqual(view.lib_btn_primary.cget("text"), "前往内置「灵魂石工坊」")
        self.assertEqual(str(view.lib_btn_primary.cget("state")), "normal")
        self.assertEqual(view.lib_btn_reinstall.winfo_manager(), "")
        # Pre-existing installed copy can still be cleanly removed!
        self.assertEqual(view.lib_btn_remove.cget("text"), "删除副本")
        self.assertEqual(str(view.lib_btn_remove.cget("state")), "normal")

        # Clicking primary jumps to Soul Stone Workshop
        view._run_primary_mod_action("soul-stone-trainer", "library")
        self.assertEqual(jumps, ["workshop"])

        # Removing pre-existing legacy copy succeeds cleanly
        with mock.patch("toolbox.mod_center_ui.messagebox.askyesno", return_value=True):
            view._uninstall_mod("soul-stone-trainer")
        self.assertFalse(manager.status("soul-stone-trainer").present)
        self.assertEqual(str(view.lib_btn_remove.cget("state")), "disabled")
        # Redirect button remains active even after uninstall
        self.assertEqual(str(view.lib_btn_primary.cget("state")), "normal")


if __name__ == "__main__":
    unittest.main()
