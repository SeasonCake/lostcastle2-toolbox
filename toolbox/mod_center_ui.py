"""3-tier MOD Center & BepInEx Environment Health UI for Lost Castle 2 Toolbox v2.0.0.

Combines:
1. Top BepInEx Environment Health Card + structured RuntimeDoctor diagnose/repair/rollback modal.
2. Tab 1 (`builtin`): First-party built-in modules in LC2ToolboxFeatures (Recommended Default-On vs Optional Toggles).
3. Tab 2 (`library`): Curated Community MOD Library (multi-keyword search, categories, Core+Addon suite grouping,
   compat status pills, hotkey conflict badges, clamped compact columns, Halley button hierarchy).
4. Tab 3 (`user`): User-imported MODs (import/dir/help actions, corrupt-catalog quarantine notice, static precheck warnings).
"""

from __future__ import annotations

from pathlib import Path
import queue
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from typing import Any, Callable, Mapping

from .game_features import GameFeatureError, default_builtin_modules
from .mod_categories import MOD_CATEGORIES, filter_mods, mod_category
from .mod_inspector import DEFAULT_UNKNOWN_AUTHOR, normalize_author_name, static_precheck_dll
from .mod_manager import (
    HotkeyConflict,
    ModConflictError,
    ModDependencyError,
    ModDescriptor,
    ModGamePathRequired,
    ModGameRunning,
    ModIntegrityError,
    ModManagerError,
    ModSourceRequired,
    ModStatus,
)
from .runtime_doctor import EnvironmentDiagnosis, RepairPlan, RepairResult
from .ui_theme import (
    ACCENT,
    ACCENT_SOFT,
    ACCENT_SOFT_TEXT,
    AMBER,
    AMBER_BG,
    AMBER_BORDER,
    BG,
    BLUE,
    BORDER,
    BORDER_STRONG,
    FONT_FAMILY,
    GREEN,
    GREEN_BG,
    MUTED,
    RED,
    RED_BG,
    SELECTION,
    SURFACE,
    SURFACE_ALT,
    TEXT,
    TEXT_SECONDARY,
    UNKNOWN_AUTHOR_LABEL,
    font_spec,
    px,
)
from .ui_widgets import (
    ActionButton,
    CollapsibleGroup,
    RoundedPanel,
    ScrollablePage,
    SearchInput,
    SegmentedControl,
    StatusPill,
    ToggleSwitch,
    Tooltip,
    center_window_over,
    responsive_pair,
)
from .windows_windowing import window_dpi


# ---------------------------------------------------------------------------
# Pure testable helpers
# ---------------------------------------------------------------------------

def normalize_display_author(author: str | None) -> str:
    """Return a clean non-empty author string with unified fallback ``社区未署名``."""
    raw = str(author or "").strip()
    if not raw:
        return UNKNOWN_AUTHOR_LABEL
    normalized = normalize_author_name(raw)
    if not normalized or normalized.casefold() in {"unknown", "none", "n/a", "未知", "未知作者", "佚名"}:
        return DEFAULT_UNKNOWN_AUTHOR or UNKNOWN_AUTHOR_LABEL
    return normalized


def classify_mod_origin(descriptor: Any, user_mod_ids: set[str] | None = None) -> str:
    """Return ``'user'`` for local user-imported MODs, otherwise ``'library'``."""
    mod_id = getattr(descriptor, "mod_id", "")
    if user_mod_ids and mod_id in user_mod_ids:
        return "user"
    policy = getattr(descriptor, "integrity_policy", None)
    status = str(getattr(policy, "redistribution_status", "") or "").casefold()
    if status == "local_user_import":
        return "user"
    return "library"


def compat_badge_info(operation: Any) -> tuple[str, str]:
    """Map ModOperation.compat_status to ``(label, StatusPill kind)``."""
    status = str(getattr(operation, "compat_status", "static_ok") or "static_ok")
    if status == "outdated_1201":
        return ("旧版不兼容", "error")
    if status == "needs_1201_live_test":
        return ("待实机验证", "warn")
    if status == "verified_1201":
        return ("已实机验证", "ok")
    return ("静态兼容", "ok")


def clamped_library_column_widths(
    available_width: int,
    *,
    compact: bool = False,
    scale: float = 1.0,
    dpi: int = 96,
) -> dict[str, int]:
    """Compute single-DPI MOD table column widths strictly clamped <= available_width.

    Guarantees ``status`` is NEVER pushed out of the viewport at compact window sizes.
    """
    density = max(0.75, min(4.0, dpi / 96.0)) * max(0.85, float(scale))
    budget = max(260, int(available_width))

    status_w = min(round(80 * density), max(56, round(budget * 0.18)))
    version_w = min(round(68 * density), max(48, round(budget * 0.13)))
    author_w = min(round(146 * density), max(76, round(budget * 0.23)))

    if compact or budget < round(620 * density):
        compat_w = 0
        hotkey_w = 0
        fixed = status_w + version_w + author_w
        if fixed > budget - 96:
            # Shrink author & version proportionally before touching status
            excess = fixed - (budget - 96)
            shrink_a = min(author_w - 56, excess)
            author_w -= max(0, shrink_a)
            excess -= max(0, shrink_a)
            shrink_v = min(version_w - 42, excess)
            version_w -= max(0, shrink_v)
        name_w = max(80, budget - status_w - version_w - author_w)
        # Final clamp to budget
        overflow = (name_w + version_w + author_w + status_w) - budget
        if overflow > 0:
            name_w = max(60, name_w - overflow)
        return {
            "name": name_w,
            "version": version_w,
            "author": author_w,
            "compat": 0,
            "hotkey": 0,
            "status": status_w,
        }

    compat_w = min(round(94 * density), max(68, round(budget * 0.14)))
    hotkey_w = min(round(92 * density), max(60, round(budget * 0.13)))
    fixed = version_w + author_w + compat_w + hotkey_w + status_w
    name_w = max(120, budget - fixed)
    total = name_w + fixed
    if total > budget:
        overflow = total - budget
        name_w = max(80, name_w - overflow)
    return {
        "name": name_w,
        "version": version_w,
        "author": author_w,
        "compat": compat_w,
        "hotkey": hotkey_w,
        "status": status_w,
    }


def file_picker_filetypes(operation: Any) -> tuple[tuple[str, str], ...]:
    """Return Windows file-dialog filter tuples for an unbundled MOD or external tool."""
    if getattr(operation, "launchable", False):
        return (
            ("工具程序或扩展包", "*.exe *.zip"),
            ("可执行程序", "*.exe"),
            ("扩展包 ZIP", "*.zip"),
            ("所有文件", "*.*"),
        )
    return (
        ("MOD 文件", "*.dll *.zip *.7z *.rar"),
        ("所有文件", "*.*"),
    )


def is_retired_soulstone_trainer(descriptor: Any) -> bool:
    """Return True when descriptor is the deprecated external soul-stone-trainer."""
    if getattr(descriptor, "mod_id", "") != "soul-stone-trainer":
        return False
    op = getattr(descriptor, "operation", None)
    return bool(getattr(op, "is_outdated", False))


def detail_action_plan(
    descriptor: Any,
    status: Any,
    *,
    busy: bool = False,
    source_bundled: bool | None = None,
    has_workshop_redirect: bool = False,
) -> dict[str, Any]:
    """Compute Halley's button hierarchy for a selected MOD: What -> Status -> Action.

    - Retired soul-stone-trainer: redirect to native Soul Stone Workshop while keeping Delete enabled if installed.
    - Uninstalled: emphasize primary Install (NEVER label as split addon pack when bundled!).
    - Installed + panel/external: emphasize primary Open Panel / Launch, demote Reinstall to secondary, fixed Uninstall.
    - Installed + passive plugin: hide primary open, Reinstall as secondary, fixed Uninstall.
    """
    op = descriptor.operation
    is_plugin = bool(getattr(op, "is_game_plugin", True))
    launchable = bool(getattr(op, "launchable", False))
    has_panel = bool(getattr(op, "has_game_panel", False))
    panel_hotkey = getattr(op, "panel_hotkey", None)
    installed = bool(getattr(status, "installed", False)) if status is not None else False
    present = bool(getattr(status, "present", False)) if status is not None else False

    if is_retired_soulstone_trainer(descriptor):
        return {
            "primary_kind": "open_workshop" if has_workshop_redirect else None,
            "primary_label": "前往内置「灵魂石工坊」" if has_workshop_redirect else "",
            "primary_variant": "primary",
            "primary_enabled": bool(has_workshop_redirect) and not busy,
            "reinstall_visible": False,
            "reinstall_label": "重新配置",
            "reinstall_enabled": False,
            "remove_label": "删除副本",
            "remove_enabled": (installed or present) and not busy,
        }

    bundled_available = (
        bool(source_bundled)
        if source_bundled is not None
        else bool(getattr(status, "source_bundled", False))
    )

    if not installed and not present:
        if busy:
            install_label = "正在安装…" if is_plugin else "正在配置…"
        elif getattr(op, "optional_addon_pack", False) and not bundled_available:
            install_label = "配置 / 选择扩展包"
        else:
            install_label = "一键安装" if is_plugin else "一键配置"
        return {
            "primary_kind": "install",
            "primary_label": install_label,
            "primary_variant": "primary",
            "primary_enabled": not busy,
            "reinstall_visible": False,
            "reinstall_label": "重新安装",
            "reinstall_enabled": False,
            "remove_label": "卸载" if is_plugin else "删除副本",
            "remove_enabled": False,
        }

    # Installed or present (integrity_error)
    reinstall_label = "重新安装" if is_plugin else "重新配置"
    remove_label = "卸载" if is_plugin else "删除副本"
    if launchable:
        return {
            "primary_kind": "launch",
            "primary_label": "启动工具",
            "primary_variant": "primary",
            "primary_enabled": installed and not busy,
            "reinstall_visible": True,
            "reinstall_label": reinstall_label,
            "reinstall_enabled": not busy,
            "remove_label": remove_label,
            "remove_enabled": not busy,
        }
    if has_panel:
        panel_label = f"打开面板 ({panel_hotkey})" if panel_hotkey else "打开游戏面板"
        return {
            "primary_kind": "open_panel",
            "primary_label": panel_label,
            "primary_variant": "primary",
            "primary_enabled": installed and not busy,
            "reinstall_visible": True,
            "reinstall_label": reinstall_label,
            "reinstall_enabled": not busy,
            "remove_label": remove_label,
            "remove_enabled": not busy,
        }
    return {
        "primary_kind": None,
        "primary_label": "",
        "primary_variant": "secondary",
        "primary_enabled": False,
        "reinstall_visible": True,
        "reinstall_label": reinstall_label,
        "reinstall_enabled": not busy,
        "remove_label": remove_label,
        "remove_enabled": not busy,
    }


def sort_library_entries_grouped(entries: list[Any]) -> list[Any]:
    """Keep Core + Addon suites grouped adjacently (Core first, Addons indented underneath)."""
    by_suite: dict[str, list[Any]] = {}
    standalone: list[Any] = []
    suite_order: list[str] = []
    for desc in entries:
        suite_id = getattr(getattr(desc, "operation", None), "suite_id", None)
        if suite_id:
            if suite_id not in by_suite:
                by_suite[suite_id] = []
                suite_order.append(suite_id)
            by_suite[suite_id].append(desc)
        else:
            standalone.append(desc)

    result: list[Any] = []
    inserted_suites: set[str] = set()
    for desc in entries:
        suite_id = getattr(getattr(desc, "operation", None), "suite_id", None)
        if not suite_id:
            result.append(desc)
        elif suite_id not in inserted_suites:
            inserted_suites.add(suite_id)
            members = by_suite[suite_id]
            members.sort(
                key=lambda item: (
                    0 if getattr(item.operation, "suite_role", None) == "core" else 1,
                    item.display.name.casefold(),
                )
            )
            result.extend(members)
    return result


# ---------------------------------------------------------------------------
# ModCenterView
# ---------------------------------------------------------------------------

class ModCenterView(tk.Frame):
    """3-tier MOD Center + BepInEx Environment Health view."""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        mod_manager: Any,
        feature_service: Any,
        runtime_doctor: Any,
        runtime_manager: Any,
        user_mod_registry: Any = None,
        on_open_mod_panel: Callable[[str], Any] | None = None,
        on_open_soulstone_workshop: Callable[[], Any] | None = None,
        on_import_user_mod: Callable[[], Any] | None = None,
        on_open_user_mod_dir: Callable[[], Any] | None = None,
        on_show_format_help: Callable[[], Any] | None = None,
        on_ensure_runtime: Callable[[], bool] | None = None,
        on_status_message: Callable[[str], Any] | None = None,
        on_after_mod_change: Callable[[], Any] | None = None,
        extra_hotkeys_provider: Callable[[], Mapping[str, str]] | None = None,
        dpi: int = 96,
        scale: float = 1.0,
    ) -> None:
        super().__init__(parent, bg=BG)
        self.mod_manager = mod_manager
        self.feature_service = feature_service
        self.runtime_doctor = runtime_doctor
        self.runtime_manager = runtime_manager
        self.user_mod_registry = user_mod_registry
        self.on_open_mod_panel = on_open_mod_panel
        self.on_open_soulstone_workshop = on_open_soulstone_workshop
        self.on_import_user_mod = on_import_user_mod
        self.on_open_user_mod_dir = on_open_user_mod_dir
        self.on_show_format_help = on_show_format_help
        self.on_ensure_runtime = on_ensure_runtime
        self.on_status_message = on_status_message
        self.on_after_mod_change = on_after_mod_change
        self.extra_hotkeys_provider = extra_hotkeys_provider
        self._dpi = dpi or window_dpi(parent)
        self._scale = max(0.85, float(scale))
        self._compact = False
        self._active_tab = "library"
        self._busy = False
        self._destroying = False

        # Background queues
        self._diag_queue: queue.Queue[EnvironmentDiagnosis | Exception] = queue.Queue()
        self._diag_inflight = False
        self._diagnosis: EnvironmentDiagnosis | None = None
        self._health_full_text = "BepInEx 运行环境体检中…"
        self._health_compact_text = "运行环境体检中…"
        self._status_cache: dict[str, ModStatus] = {}
        self._mod_op_queue: queue.Queue[tuple[str, str, bool, str]] = queue.Queue()
        self._lib_feedback: tuple[str, str, str] | None = None
        self._poll_job: str | None = None

        # Library state
        self._search_var = tk.StringVar(value="")
        self._category_key = "all"
        self._category_combo_var = tk.StringVar(value=MOD_CATEGORIES["all"])
        self._quick_filter = "all"  # "all" | "installed" | "conflicts"
        self._show_outdated = False
        self._library_selected_id: str | None = None
        self._library_visible_ids: list[str] = []
        self._library_scope_count = 0
        self._conflict_map: dict[str, list[HotkeyConflict]] = {}

        # User MODs state
        self._user_selected_id: str | None = None
        self._user_visible_ids: list[str] = []
        self._user_precheck_cache: dict[str, tuple[str, ...]] = {}

        # Built-in module widget handles
        self._builtin_controls: dict[str, dict[str, Any]] = {}
        self._syncing_builtin = False

        # Doctor modal handle
        self._doctor_dialog: tk.Toplevel | None = None

        self._build_ui()
        self._schedule_poll()
        self.refresh(force=True)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def focus_tab(self, tab_key: str) -> None:
        if tab_key not in {"builtin", "library", "user"}:
            return
        self._active_tab = tab_key
        self.tier_tabs.set(tab_key, notify=False)
        for key, frame in self._tab_frames.items():
            if key == tab_key:
                frame.pack(fill="both", expand=True)
            else:
                frame.pack_forget()
        if tab_key == "builtin":
            self._refresh_builtin_tab()
        elif tab_key == "library":
            self._populate_library_tree()
        elif tab_key == "user":
            self._populate_user_tree()

    def set_layout_mode(self, compact: bool) -> None:
        next_compact = bool(compact)
        if next_compact == self._compact:
            return
        self._compact = next_compact
        self._sync_health_text()
        self._sync_category_chrome()
        self._resize_library_columns()
        self._resize_user_columns()

    def set_dpi(self, dpi: int, scale: float = 1.0) -> None:
        self._dpi = dpi
        self._scale = max(0.85, float(scale))
        self.tier_tabs.set_dpi(dpi, self._scale)
        self.lib_search.set_dpi(dpi, self._scale)
        self.lib_quick_seg.set_dpi(dpi, self._scale)
        for btn in (
            self.restore_backup_btn,
            self.doctor_button,
            self.outdated_btn,
            self.lib_btn_remove,
            self.lib_btn_reinstall,
            self.lib_btn_primary,
            self.user_import_btn,
            self.user_btn_remove,
            self.user_btn_reinstall,
            self.user_btn_primary,
        ):
            if isinstance(btn, ActionButton):
                btn.set_dpi(dpi, self._scale)
        for pill in (
            self.health_pill,
            self.lib_detail_compat_pill,
            self.lib_detail_suite_pill,
            self.lib_detail_hotkey_pill,
            self.lib_detail_status_pill,
            self.user_detail_status,
            self._core_combat_pill,
            self._core_team_pill,
            self._core_loadout_pill,
        ):
            if isinstance(pill, StatusPill):
                pill.configure(
                    font=font_spec("badge", dpi=dpi, scale=self._scale),
                    padx=px(8, dpi, self._scale),
                    pady=px(2, dpi, self._scale),
                )
        for cat_btn in self._cat_buttons.values():
            cat_btn.configure(
                font=font_spec("caption", dpi=dpi, scale=self._scale),
                padx=px(8, dpi, self._scale),
                pady=px(3, dpi, self._scale),
            )
        self._cat_combo.configure(font=font_spec("caption", dpi=dpi, scale=self._scale))
        for ctrl in self._builtin_controls.values():
            for val in ctrl.values():
                if isinstance(val, (ToggleSwitch, SegmentedControl)):
                    val.set_dpi(dpi, self._scale)
                elif isinstance(val, tuple):
                    for item in val:
                        if isinstance(item, (ToggleSwitch, SegmentedControl)):
                            item.set_dpi(dpi, self._scale)
        self._resize_library_columns()
        self._resize_user_columns()

    def refresh(self, *, force: bool = False) -> None:
        if self._destroying:
            return
        if force or not self._status_cache:
            self._refresh_mod_statuses_sync()
        if force or self._diagnosis is None:
            self._start_diagnose_async()
        self._refresh_tab_badges()
        if self._active_tab == "builtin":
            self._refresh_builtin_tab()
        elif self._active_tab == "library":
            self._populate_library_tree()
        elif self._active_tab == "user":
            self._populate_user_tree()

    def destroy(self) -> None:
        self._destroying = True
        if self._poll_job is not None:
            try:
                self.after_cancel(self._poll_job)
            except tk.TclError:
                pass
            self._poll_job = None
        if self._doctor_dialog is not None:
            try:
                self._doctor_dialog.destroy()
            except tk.TclError:
                pass
            self._doctor_dialog = None
        super().destroy()

    # ------------------------------------------------------------------
    # Top-level UI construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        dpi, scale = self._dpi, self._scale

        # 1. Always-visible BepInEx Environment Health Card (single crisp row; buttons stay right-pinned)
        self.health_card = RoundedPanel(
            self,
            fill=SURFACE,
            outline=BORDER,
            radius=px(10, dpi),
            height=None,
            content_padx=px(12, dpi, scale),
            content_pady=px(5, dpi, scale),
        )
        self.health_card.pack(fill="x", pady=(0, px(5, dpi, scale)))
        h_row = self.health_card.content

        h_right = tk.Frame(h_row, bg=SURFACE)
        h_right.pack(side="right", padx=(px(8, dpi, scale), 0))
        self.restore_backup_btn = ActionButton(
            h_right,
            "还原备份",
            self._confirm_restore_last_backup,
            variant="subtle",
            compact=True,
            dpi=dpi,
            scale=scale,
        )
        self.restore_backup_btn.configure(state="disabled")
        self.restore_backup_btn.pack(side="right", padx=(px(6, dpi, scale), 0))
        self.doctor_button = ActionButton(
            h_right,
            "体检 / 修复",
            self.open_doctor_dialog,
            variant="soft",
            compact=True,
            dpi=dpi,
            scale=scale,
        )
        self.doctor_button.pack(side="right")

        h_left = tk.Frame(h_row, bg=SURFACE)
        h_left.pack(side="left", fill="x", expand=True)
        self.health_pill = StatusPill(h_left, "正在检测环境…", kind="neutral", dpi=dpi, scale=scale)
        self.health_pill.pack(side="left", padx=(0, px(8, dpi, scale)))
        self.health_summary = tk.Label(
            h_left,
            text="BepInEx 运行环境体检中…",
            bg=SURFACE,
            fg=TEXT_SECONDARY,
            anchor="w",
            justify="left",
            font=font_spec("caption", dpi=dpi, scale=scale),
        )
        self.health_summary.pack(side="left", fill="x", expand=True)
        self.health_summary.bind(
            "<Configure>", lambda e: e.widget.configure(wraplength=max(120, e.width - 4))
        )

        # 2. 3-Tier SegmentedControl bar
        tier_row = tk.Frame(self, bg=BG)
        tier_row.pack(fill="x", pady=(0, px(5, dpi, scale)))
        self.tier_tabs = SegmentedControl(
            tier_row,
            options=(
                ("builtin", "内置模块"),
                ("library", "精选 MOD 库"),
                ("user", "自有 MOD"),
            ),
            value="library",
            command=self.focus_tab,
            dpi=dpi,
            scale=scale,
            uniform=True,
        )
        self.tier_tabs.pack(fill="x")

        # 3. Tab host
        self._tab_host = tk.Frame(self, bg=BG)
        self._tab_host.pack(fill="both", expand=True)
        self._tab_frames: dict[str, tk.Frame] = {
            "builtin": self._build_builtin_tab(self._tab_host),
            "library": self._build_library_tab(self._tab_host),
            "user": self._build_user_tab(self._tab_host),
        }
        self.focus_tab("library")

    # ------------------------------------------------------------------
    # Environment Health & RuntimeDoctor dialog
    # ------------------------------------------------------------------

    def _start_diagnose_async(self) -> None:
        if self._diag_inflight or self._destroying:
            return
        if self.runtime_doctor is None:
            self._apply_fallback_runtime_status()
            return
        self._diag_inflight = True

        def worker() -> None:
            try:
                result = self.runtime_doctor.diagnose()
            except Exception as error:
                self._diag_queue.put(error)
            else:
                self._diag_queue.put(result)

        threading.Thread(target=worker, name="LC2DoctorDiagnose", daemon=True).start()

    def _apply_fallback_runtime_status(self) -> None:
        if self.runtime_manager is None:
            self.health_pill.set_status("环境未配置", "neutral")
            self.health_summary.configure(text="未检测到运行环境管理器。")
            return
        try:
            st = self.runtime_manager.status()
        except Exception as error:
            self.health_pill.set_status("环境异常", "error")
            self.health_summary.configure(text=str(error))
            return
        if st.ready:
            self.health_pill.set_status("● 已就绪", "ok")
            self.health_card.set_colors(outline=BORDER, accent_bar=GREEN)
            self.doctor_button.set_variant("soft")
        elif st.state in {"missing", "bridge_update", "features_update", "needs_configuration"}:
            self.health_pill.set_status("▲ 需更新或初始化", "warn")
            self.health_card.set_colors(outline=AMBER_BORDER, accent_bar=AMBER)
            self.doctor_button.set_variant("primary")
        else:
            self.health_pill.set_status("● 环境异常", "error")
            self.health_card.set_colors(outline=RED, accent_bar=RED)
            self.doctor_button.set_variant("primary")
        self.health_summary.configure(text=st.detail)

    def _sync_health_text(self) -> None:
        if hasattr(self, "health_summary"):
            self.health_summary.configure(
                text=self._health_compact_text if self._compact else self._health_full_text
            )

    def _apply_diagnosis(self, diag: EnvironmentDiagnosis) -> None:
        self._diagnosis = diag
        bep = diag.bepinex_version or "未安装"
        unity = f"Unity {diag.unity_version}" if diag.unity_version else "未识别游戏版本"
        interop_finding = next(
            (f for f in diag.findings if "interop" in f.code),
            None,
        )
        interop_note = (
            "interop 就绪"
            if interop_finding is None or interop_finding.severity == "ok"
            else "interop 需刷新"
        )
        meta = f"BepInEx {bep} · {unity} · {interop_note}"
        self._health_compact_text = f"BepInEx {bep} · {interop_note}"

        if diag.ready:
            self.health_pill.set_status("● 已就绪", "ok")
            self.health_card.set_colors(outline=BORDER, accent_bar=GREEN)
            self.doctor_button.set_variant("soft")
            self._health_full_text = meta
            self.health_summary.configure(fg=TEXT_SECONDARY)
        elif diag.status == "needs_attention" or (diag.has_warnings and not diag.has_errors):
            self.health_pill.set_status("▲ 需更新", "warn")
            self.health_card.set_colors(outline=AMBER_BORDER, accent_bar=AMBER)
            self.doctor_button.set_variant("primary")
            self._health_full_text = f"{diag.summary} · {meta}"
            self.health_summary.configure(fg=AMBER)
        else:
            self.health_pill.set_status("● 环境异常", "error")
            self.health_card.set_colors(outline=RED, accent_bar=RED)
            self.doctor_button.set_variant("primary")
            self._health_full_text = f"{diag.summary} · {meta}"
            self.health_summary.configure(fg=RED)
        self._sync_health_text()

        has_backup = diag.latest_backup is not None
        self.restore_backup_btn.configure(state="normal" if has_backup else "disabled")

    def open_doctor_dialog(self) -> None:
        """Open the structured RuntimeDoctor diagnosis, auto-repair, and backup-restore modal."""
        if self._doctor_dialog is not None:
            try:
                self._doctor_dialog.deiconify()
                self._doctor_dialog.lift()
                self._doctor_dialog.focus_force()
                return
            except tk.TclError:
                self._doctor_dialog = None

        if self.runtime_doctor is None:
            if self.on_ensure_runtime is not None:
                self.on_ensure_runtime()
                self._apply_fallback_runtime_status()
            else:
                messagebox.showinfo("运行环境体检", "当前环境未启用 RuntimeDoctor。", parent=self.winfo_toplevel())
            return

        dpi, scale = self._dpi, self._scale
        root_win = self.winfo_toplevel()
        dialog = tk.Toplevel(root_win)
        self._doctor_dialog = dialog
        dialog.title("BepInEx 运行环境体检与自动修复")
        dialog.configure(bg=BG)
        dialog.transient(root_win)
        center_window_over(dialog, root_win, px(740, dpi, scale), px(620, dpi, scale))
        dialog.minsize(px(580, dpi, scale), px(480, dpi, scale))

        # Top header (pack right status pill FIRST so long game paths never push it off-screen!)
        head = tk.Frame(dialog, bg=SURFACE, padx=px(16, dpi, scale), pady=px(10, dpi, scale))
        head.pack(fill="x")
        d_pill = StatusPill(head, "体检中", kind="info", dpi=dpi, scale=scale)
        d_pill.pack(side="right", padx=(px(10, dpi, scale), 0))
        h_left = tk.Frame(head, bg=SURFACE)
        h_left.pack(side="left", fill="x", expand=True)
        tk.Label(
            h_left,
            text="BepInEx 运行环境体检",
            bg=SURFACE,
            fg=TEXT,
            anchor="w",
            font=font_spec("card_title", dpi=dpi, scale=scale),
        ).pack(fill="x")
        d_meta = tk.Label(
            h_left,
            text="正在读取 10 项运行环境检查…",
            bg=SURFACE,
            fg=MUTED,
            anchor="w",
            justify="left",
            font=font_spec("caption", dpi=dpi, scale=scale),
        )
        d_meta.pack(fill="x", pady=(2, 0))
        d_meta.bind("<Configure>", lambda e: e.widget.configure(wraplength=max(200, e.width - 4)))
        tk.Frame(dialog, bg=BORDER, height=1).pack(fill="x")

        # Footer actions (packed bottom first so always visible)
        tk.Frame(dialog, bg=BORDER, height=1).pack(side="bottom", fill="x")
        footer = tk.Frame(dialog, bg=SURFACE, padx=px(16, dpi, scale), pady=px(10, dpi, scale))
        footer.pack(side="bottom", fill="x")

        progress_row = tk.Frame(footer, bg=SURFACE)
        progress_row.pack(fill="x", pady=(0, px(8, dpi, scale)))
        status_lbl = tk.Label(
            progress_row,
            text="所有修复均在写入前自动备份并支持一键回滚。",
            bg=SURFACE,
            fg=MUTED,
            anchor="w",
            font=font_spec("caption", dpi=dpi, scale=scale),
        )
        status_lbl.pack(side="left", fill="x", expand=True)
        pbar = ttk.Progressbar(
            progress_row, mode="indeterminate", length=px(120, dpi, scale), style="Toolbox.Horizontal.TProgressbar"
        )

        btn_row = tk.Frame(footer, bg=SURFACE)
        btn_row.pack(fill="x")
        rescan_btn = ActionButton(btn_row, "重新体检", lambda: run_diag(), variant="subtle", dpi=dpi, scale=scale)
        rescan_btn.pack(side="left")
        restore_btn = ActionButton(
            btn_row, "还原上次备份", lambda: run_restore(), variant="secondary", dpi=dpi, scale=scale
        )
        restore_btn.pack(side="left", padx=(px(8, dpi, scale), 0))
        close_btn = ActionButton(btn_row, "关闭", lambda: close_modal(), variant="secondary", dpi=dpi, scale=scale)
        close_btn.pack(side="right")
        repair_btn = ActionButton(
            btn_row, "执行自动修复", lambda: run_repair(), variant="primary", dpi=dpi, scale=scale
        )
        repair_btn.pack(side="right", padx=(0, px(8, dpi, scale)))

        # Scrollable findings + plan body
        scroll_body = ScrollablePage(dialog, bg=BG)
        scroll_body.pack(fill="both", expand=True, padx=px(14, dpi, scale), pady=px(10, dpi, scale))
        body = scroll_body.content

        findings_box = tk.Frame(body, bg=BG)
        findings_box.pack(fill="x")
        plan_box = tk.Frame(body, bg=BG)
        plan_box.pack(fill="x", pady=(px(10, dpi, scale), 0))

        state: dict[str, Any] = {
            "diagnosis": self._diagnosis,
            "plan": None,
            "quarantine_vars": {},
            "replace_confirm_var": tk.BooleanVar(value=False),
            "busy": False,
            "op_queue": queue.Queue(),
            "poll_job": None,
        }

        def cancel_poll() -> None:
            job = state.get("poll_job")
            if job is not None:
                try:
                    dialog.after_cancel(job)
                except tk.TclError:
                    pass
                state["poll_job"] = None

        def close_modal() -> None:
            if state["busy"]:
                return
            cancel_poll()
            self._doctor_dialog = None
            try:
                dialog.destroy()
            except tk.TclError:
                pass

        def set_busy(busy: bool, msg: str = "") -> None:
            state["busy"] = busy
            if msg:
                status_lbl.configure(text=msg, fg=TEXT if busy else MUTED)
            for b in (rescan_btn, restore_btn, repair_btn, close_btn):
                b.configure(state="disabled" if busy else "normal")
            if busy:
                if not pbar.winfo_manager():
                    pbar.pack(side="right", padx=(8, 0))
                pbar.start(12)
            else:
                pbar.stop()
                if pbar.winfo_manager():
                    pbar.pack_forget()

        def selected_quarantine() -> tuple[str, ...]:
            return tuple(path for path, var in state["quarantine_vars"].items() if var.get())

        def rebuild_plan_view() -> None:
            for child in plan_box.winfo_children():
                child.destroy()
            diag: EnvironmentDiagnosis | None = state["diagnosis"]
            if diag is None or diag.game_exe is None:
                state["plan"] = None
                repair_btn.configure(state="disabled")
                return
            try:
                plan: RepairPlan = self.runtime_doctor.build_repair_plan(
                    diag, quarantine_plugins=selected_quarantine()
                )
            except Exception as error:
                state["plan"] = None
                repair_btn.configure(state="disabled")
                tk.Label(plan_box, text=f"无法生成修复计划：{error}", bg=BG, fg=RED, font=font_spec("caption", dpi=dpi, scale=scale)).pack(anchor="w")
                return
            state["plan"] = plan
            card = RoundedPanel(
                plan_box,
                fill=SURFACE,
                outline=BORDER,
                radius=px(10, dpi),
                height=None,
                content_padx=px(12, dpi, scale),
                content_pady=px(10, dpi, scale),
            )
            card.pack(fill="x")
            tk.Label(
                card.content,
                text="自动修复计划与变更预览",
                bg=SURFACE,
                fg=TEXT,
                font=font_spec("section", dpi=dpi, scale=scale),
            ).pack(anchor="w", pady=(0, 6))
            if plan.empty:
                tk.Label(
                    card.content,
                    text="当前无需自动修复操作；运行环境正常。",
                    bg=SURFACE,
                    fg=GREEN,
                    font=font_spec("body", dpi=dpi, scale=scale),
                ).pack(anchor="w")
                repair_btn.configure(state="disabled")
            else:
                for desc in plan.descriptions:
                    dlbl = tk.Label(
                        card.content,
                        text=f"• {desc}",
                        bg=SURFACE,
                        fg=TEXT_SECONDARY,
                        anchor="w",
                        justify="left",
                        wraplength=px(560, dpi, scale),
                        font=font_spec("caption", dpi=dpi, scale=scale),
                    )
                    dlbl.pack(fill="x", pady=1)
                    dlbl.bind("<Configure>", lambda e: e.widget.configure(wraplength=max(200, e.width - 6)))
                if plan.will_replace_existing_bepinex:
                    warn_frame = tk.Frame(
                        card.content,
                        bg=AMBER_BG,
                        highlightthickness=1,
                        highlightbackground=AMBER_BORDER,
                        padx=10,
                        pady=8,
                    )
                    warn_frame.pack(fill="x", pady=(8, 0))
                    wlbl = tk.Label(
                        warn_frame,
                        text="注意：检测到游戏目录已有旧版或不同来源的 BepInEx。修复前将自动完整备份原核心文件，并保留 plugins 与配置。",
                        bg=AMBER_BG,
                        fg=AMBER,
                        anchor="w",
                        justify="left",
                        wraplength=px(540, dpi, scale),
                        font=font_spec("caption_bold", dpi=dpi, scale=scale),
                    )
                    wlbl.pack(fill="x")
                    wlbl.bind("<Configure>", lambda e: e.widget.configure(wraplength=max(200, e.width - 6)))
                    confirm_row = tk.Frame(warn_frame, bg=AMBER_BG)
                    confirm_row.pack(fill="x", pady=(6, 0))
                    ToggleSwitch(
                        confirm_row,
                        variable=state["replace_confirm_var"],
                        active_color=ACCENT,
                        dpi=dpi,
                        scale=scale,
                    ).pack(side="left")
                    tk.Label(
                        confirm_row,
                        text="确认备份并替换为工具箱配套 BepInEx 版本",
                        bg=AMBER_BG,
                        fg=TEXT,
                        font=font_spec("caption_bold", dpi=dpi, scale=scale),
                    ).pack(side="left", padx=(8, 0))
                repair_btn.configure(state="normal" if not state["busy"] else "disabled")

        def render_diagnosis(diag: EnvironmentDiagnosis) -> None:
            state["diagnosis"] = diag
            self._apply_diagnosis(diag)
            kind = "ok" if diag.ready else ("warn" if not diag.has_errors else "error")
            pill_lbl = "● 已就绪" if diag.ready else ("▲ 需处理" if kind == "warn" else "● 环境异常")
            d_pill.set_status(pill_lbl, kind)
            bep = diag.bepinex_version or "未安装"
            unity = diag.unity_version or "未知"
            d_meta.configure(text=f"BepInEx {bep}  ·  Unity {unity}  ·  {diag.game_exe or '未定位游戏'}")
            restore_btn.configure(state="normal" if diag.latest_backup and not state["busy"] else "disabled")

            for child in findings_box.winfo_children():
                child.destroy()
            state["quarantine_vars"].clear()

            for finding in diag.findings:
                row_card = tk.Frame(
                    findings_box,
                    bg=SURFACE,
                    highlightthickness=1,
                    highlightbackground=BORDER,
                    padx=10,
                    pady=7,
                )
                row_card.pack(fill="x", pady=(0, 6))
                top = tk.Frame(row_card, bg=SURFACE)
                top.pack(fill="x")
                sev_label = {"ok": "正常", "warn": "提示", "error": "异常"}.get(finding.severity, "提示")
                StatusPill(top, sev_label, kind=finding.severity, dpi=dpi, scale=scale).pack(side="left", padx=(0, 8))
                tk.Label(
                    top,
                    text=finding.title,
                    bg=SURFACE,
                    fg=TEXT,
                    font=font_spec("body_bold", dpi=dpi, scale=scale),
                ).pack(side="left")
                if finding.repairable:
                    StatusPill(top, "可自动修复", kind="accent", dpi=dpi, scale=scale).pack(side="right")
                detail_lbl = tk.Label(
                    row_card,
                    text=finding.detail,
                    bg=SURFACE,
                    fg=TEXT_SECONDARY,
                    anchor="w",
                    justify="left",
                    wraplength=px(580, dpi, scale),
                    font=font_spec("caption", dpi=dpi, scale=scale),
                )
                detail_lbl.pack(fill="x", pady=(4, 0))
                detail_lbl.bind("<Configure>", lambda e: e.widget.configure(wraplength=max(200, e.width - 6)))

                # Opt-in plugin quarantine checkboxes for plugin findings
                plugin_paths = [
                    p for p in finding.affected_paths if p.replace("\\", "/").casefold().startswith("bepinex/plugins/")
                ]
                if plugin_paths and finding.severity != "ok":
                    q_wrap = tk.Frame(row_card, bg=SURFACE_ALT, padx=8, pady=5)
                    q_wrap.pack(fill="x", pady=(6, 0))
                    tk.Label(
                        q_wrap,
                        text="可选隔离（默认不改动第三方插件，勾选后移至隔离区可还原）：",
                        bg=SURFACE_ALT,
                        fg=MUTED,
                        font=font_spec("badge", dpi=dpi, scale=scale),
                    ).pack(anchor="w")
                    for rel in plugin_paths:
                        var = tk.BooleanVar(value=False)
                        state["quarantine_vars"][rel] = var
                        q_line = tk.Frame(q_wrap, bg=SURFACE_ALT)
                        q_line.pack(fill="x", pady=2)
                        ToggleSwitch(
                            q_line,
                            variable=var,
                            command=lambda _v: rebuild_plan_view(),
                            active_color=AMBER,
                            dpi=dpi,
                            scale=scale,
                        ).pack(side="left")
                        tk.Label(
                            q_line,
                            text=rel,
                            bg=SURFACE_ALT,
                            fg=TEXT,
                            font=font_spec("caption", dpi=dpi, scale=scale),
                        ).pack(side="left", padx=(8, 0))

            rebuild_plan_view()

        def run_diag() -> None:
            if state["busy"]:
                return
            set_busy(True, "正在执行 10 项只读体检…")

            def worker() -> None:
                try:
                    result = self.runtime_doctor.diagnose()
                except Exception as err:
                    state["op_queue"].put(("diag_err", err))
                else:
                    state["op_queue"].put(("diag_ok", result))

            threading.Thread(target=worker, name="LC2DoctorModalDiag", daemon=True).start()

        def run_repair() -> None:
            plan: RepairPlan | None = state["plan"]
            if state["busy"] or plan is None or plan.empty:
                return
            confirm_replace = bool(state["replace_confirm_var"].get())
            if plan.will_replace_existing_bepinex and not confirm_replace:
                messagebox.showwarning(
                    "需要确认替换",
                    "请先开启“确认备份并替换为工具箱配套 BepInEx 版本”开关，再执行自动修复。",
                    parent=dialog,
                )
                return
            quarantine = selected_quarantine()
            set_busy(True, "正在备份原文件并执行事务性自动修复，请保持游戏关闭…")

            def worker() -> None:
                try:
                    result: RepairResult = self.runtime_doctor.repair(
                        plan,
                        confirm_replace_existing=confirm_replace,
                        quarantine_plugins=quarantine,
                    )
                except Exception as err:
                    state["op_queue"].put(("repair_err", err))
                else:
                    state["op_queue"].put(("repair_ok", result))

            threading.Thread(target=worker, name="LC2DoctorModalRepair", daemon=True).start()

        def run_restore() -> None:
            if state["busy"]:
                return
            if not messagebox.askyesno(
                "还原上次备份",
                "将把游戏目录中的运行环境文件还原到最近一次修复前的备份状态。\n\n请确保游戏已完全关闭。是否继续？",
                parent=dialog,
            ):
                return
            set_busy(True, "正在从备份还原运行环境…")

            def worker() -> None:
                try:
                    result: RepairResult = self.runtime_doctor.restore_last_backup()
                except Exception as err:
                    state["op_queue"].put(("restore_err", err))
                else:
                    state["op_queue"].put(("restore_ok", result))

            threading.Thread(target=worker, name="LC2DoctorModalRestore", daemon=True).start()

        def poll_modal() -> None:
            state["poll_job"] = None
            if self._destroying or not dialog.winfo_exists():
                return
            try:
                while True:
                    kind, payload = state["op_queue"].get_nowait()
                    set_busy(False)
                    if kind == "diag_ok":
                        render_diagnosis(payload)
                        status_lbl.configure(text=f"体检完成：{payload.summary}", fg=GREEN if payload.ready else AMBER)
                    elif kind == "diag_err":
                        status_lbl.configure(text=f"体检失败：{payload}", fg=RED)
                    elif kind in {"repair_ok", "restore_ok"}:
                        res: RepairResult = payload
                        if res.diagnosis_after is not None:
                            render_diagnosis(res.diagnosis_after)
                        else:
                            run_diag()
                        status_lbl.configure(text=res.summary, fg=GREEN if res.ok else RED)
                        self._emit_status(res.summary)
                        self.refresh(force=True)
                    elif kind in {"repair_err", "restore_err"}:
                        status_lbl.configure(text=f"操作未能完成：{payload}", fg=RED)
                        messagebox.showerror("操作失败", str(payload), parent=dialog)
            except queue.Empty:
                pass
            if not self._destroying and dialog.winfo_exists():
                state["poll_job"] = dialog.after(120, poll_modal)

        dialog.protocol("WM_DELETE_WINDOW", close_modal)
        dialog.bind("<Escape>", lambda _e: close_modal())
        dialog.bind("<Destroy>", lambda e: cancel_poll() if e.widget is dialog else None)
        # Expose lightweight handles for deterministic testing & introspection
        dialog._doctor_state = state  # type: ignore[attr-defined]
        dialog._repair_btn = repair_btn  # type: ignore[attr-defined]
        dialog._restore_btn = restore_btn  # type: ignore[attr-defined]
        dialog._rescan_btn = rescan_btn  # type: ignore[attr-defined]
        dialog._run_repair = run_repair  # type: ignore[attr-defined]
        dialog._run_restore = run_restore  # type: ignore[attr-defined]
        dialog._rebuild_plan = rebuild_plan_view  # type: ignore[attr-defined]
        dialog._render_diagnosis = render_diagnosis  # type: ignore[attr-defined]
        if self._diagnosis is not None:
            render_diagnosis(self._diagnosis)
        else:
            run_diag()
        state["poll_job"] = dialog.after(120, poll_modal)

    def _confirm_restore_last_backup(self) -> None:
        if self.runtime_doctor is None:
            return
        self.open_doctor_dialog()

    # ------------------------------------------------------------------
    # Tab 1: Built-in Modules (LC2ToolboxFeatures 2.0.0)
    # ------------------------------------------------------------------

    def _build_builtin_tab(self, parent: tk.Misc) -> tk.Frame:
        dpi, scale = self._dpi, self._scale
        outer = tk.Frame(parent, bg=BG)
        scroll = ScrollablePage(outer, bg=BG)
        scroll.pack(fill="both", expand=True)
        body = scroll.content

        # Group A header: Recommended Default-On
        g1_head = tk.Frame(body, bg=BG)
        g1_head.pack(fill="x", pady=(0, px(6, dpi, scale)))
        tk.Label(
            g1_head,
            text="默认推荐开启",
            bg=BG,
            fg=TEXT,
            font=font_spec("section", dpi=dpi, scale=scale),
        ).pack(side="left")
        StatusPill(g1_head, "工具箱自研 · 纯只读零侵入", kind="ok", dpi=dpi, scale=scale).pack(
            side="left", padx=(px(8, dpi, scale), 0)
        )
        ActionButton(
            g1_head,
            "恢复推荐默认",
            self._reset_builtin_defaults,
            variant="subtle",
            compact=True,
            dpi=dpi,
            scale=scale,
        ).pack(side="right")

        # Card A1: enemy_hp_bars (Default-On)
        hp_card = RoundedPanel(
            body,
            fill=SURFACE,
            outline=BORDER,
            radius=px(10, dpi),
            height=None,
            content_padx=px(12, dpi, scale),
            content_pady=px(10, dpi, scale),
            accent_bar=GREEN,
            accent_side="left",
        )
        hp_card.pack(fill="x", pady=(0, px(8, dpi, scale)))
        self._build_enemy_hp_card(hp_card.content)

        # Core built-in status strip (read-only overview of Combat / Team / Loadout)
        core_strip = RoundedPanel(
            body,
            fill=SURFACE_ALT,
            outline=BORDER,
            radius=px(10, dpi),
            height=None,
            content_padx=px(12, dpi, scale),
            content_pady=px(8, dpi, scale),
        )
        core_strip.pack(fill="x", pady=(0, px(12, dpi, scale)))
        cs = core_strip.content
        cs_left = tk.Frame(cs, bg=SURFACE_ALT)
        tk.Label(
            cs_left,
            text="核心辅助组件状态",
            bg=SURFACE_ALT,
            fg=TEXT_SECONDARY,
            font=font_spec("caption_bold", dpi=dpi, scale=scale),
        ).pack(side="left")
        cs_right = tk.Frame(cs, bg=SURFACE_ALT)
        self._core_combat_pill = StatusPill(cs_right, "战斗监测 · 就绪", kind="ok", dpi=dpi, scale=scale)
        self._core_combat_pill.pack(side="left", padx=(0, px(6, dpi, scale)))
        self._core_team_pill = StatusPill(cs_right, "队友状态 · 按需开启", kind="neutral", dpi=dpi, scale=scale)
        self._core_team_pill.pack(side="left", padx=(0, px(6, dpi, scale)))
        self._core_loadout_pill = StatusPill(cs_right, "营地配装 · 已开启", kind="ok", dpi=dpi, scale=scale)
        self._core_loadout_pill.pack(side="left")
        responsive_pair(cs, cs_left, cs_right)

        # Group B header: Optional Toggleable Built-in Switches (Default-Off)
        g2_head = tk.Frame(body, bg=BG)
        g2_head.pack(fill="x", pady=(0, px(6, dpi, scale)))
        tk.Label(
            g2_head,
            text="内置可选开关",
            bg=BG,
            fg=TEXT,
            font=font_spec("section", dpi=dpi, scale=scale),
        ).pack(side="left")
        StatusPill(g2_head, "默认关闭 · 按个人习惯开启", kind="info", dpi=dpi, scale=scale).pack(
            side="left", padx=(px(8, dpi, scale), 0)
        )

        # Card B1: frame_boost
        fb_card = RoundedPanel(
            body, fill=SURFACE, outline=BORDER, radius=px(10, dpi), height=None,
            content_padx=px(12, dpi, scale), content_pady=px(10, dpi, scale),
        )
        fb_card.pack(fill="x", pady=(0, px(8, dpi, scale)))
        self._build_frame_boost_card(fb_card.content)

        # Card B2: summon_hp_overlay
        sm_card = RoundedPanel(
            body, fill=SURFACE, outline=BORDER, radius=px(10, dpi), height=None,
            content_padx=px(12, dpi, scale), content_pady=px(10, dpi, scale),
        )
        sm_card.pack(fill="x", pady=(0, px(8, dpi, scale)))
        self._build_summon_hp_card(sm_card.content)

        # Card B3: camera_zoom
        cz_card = RoundedPanel(
            body, fill=SURFACE, outline=BORDER, radius=px(10, dpi), height=None,
            content_padx=px(12, dpi, scale), content_pady=px(10, dpi, scale),
        )
        cz_card.pack(fill="x", pady=(0, px(8, dpi, scale)))
        self._build_camera_zoom_card(cz_card.content)

        # Card B4: cinema_mode
        cm_card = RoundedPanel(
            body, fill=SURFACE, outline=BORDER, radius=px(10, dpi), height=None,
            content_padx=px(12, dpi, scale), content_pady=px(10, dpi, scale),
        )
        cm_card.pack(fill="x", pady=(0, px(8, dpi, scale)))
        self._build_cinema_mode_card(cm_card.content)

        return outer

    def _module_header(
        self,
        parent: tk.Frame,
        module_id: str,
        title: str,
        badge_text: str,
        badge_kind: str,
        subtitle: str,
        *,
        default_on: bool = False,
    ) -> ToggleSwitch:
        dpi, scale = self._dpi, self._scale
        top = tk.Frame(parent, bg=SURFACE)
        top.pack(fill="x")
        tk.Label(
            top, text=title, bg=SURFACE, fg=TEXT, font=font_spec("card_title", dpi=dpi, scale=scale)
        ).pack(side="left")
        StatusPill(top, badge_text, kind=badge_kind, dpi=dpi, scale=scale).pack(
            side="left", padx=(px(8, dpi, scale), 0)
        )
        sw = ToggleSwitch(
            top,
            value=default_on,
            command=lambda val, mid=module_id: self._update_builtin_module(mid, enabled=val),
            dpi=dpi,
            scale=scale,
        )
        sw.pack(side="right")
        sub = tk.Label(
            parent,
            text=subtitle,
            bg=SURFACE,
            fg=MUTED,
            anchor="w",
            justify="left",
            font=font_spec("caption", dpi=dpi, scale=scale),
        )
        sub.pack(fill="x", pady=(px(3, dpi, scale), px(8, dpi, scale)))
        sub.bind("<Configure>", lambda e: e.widget.configure(wraplength=max(160, e.width - 6)))
        return sw

    def _build_enemy_hp_card(self, parent: tk.Frame) -> None:
        dpi, scale = self._dpi, self._scale
        sw = self._module_header(
            parent,
            "enemy_hp_bars",
            "小怪与首领头顶血条",
            "默认推荐",
            "ok",
            "实时显示小怪、精英与首领头顶血条及数值；纯只读零侵入 · 不占用 F8 快捷键。",
            default_on=True,
        )
        row1 = tk.Frame(parent, bg=SURFACE)
        row1.pack(fill="x", pady=(0, px(6, dpi, scale)))
        size_grp = tk.Frame(row1, bg=SURFACE)
        tk.Label(size_grp, text="尺寸", bg=SURFACE, fg=MUTED, font=font_spec("caption", dpi=dpi, scale=scale)).pack(
            side="left", padx=(0, 6)
        )
        size_seg = SegmentedControl(
            size_grp,
            (("compact", "紧凑"), ("standard", "标准"), ("large", "大号")),
            value="standard",
            command=lambda v: self._update_builtin_module("enemy_hp_bars", size_preset=v),
            dpi=dpi,
            scale=scale,
            compact=True,
        )
        size_seg.pack(side="left")

        color_grp = tk.Frame(row1, bg=SURFACE)
        tk.Label(color_grp, text="配色", bg=SURFACE, fg=MUTED, font=font_spec("caption", dpi=dpi, scale=scale)).pack(
            side="left", padx=(0, 6)
        )
        color_seg = SegmentedControl(
            color_grp,
            (("crimson", "绯红"), ("emerald", "翠绿"), ("amber", "琥珀")),
            value="crimson",
            command=lambda v: self._update_builtin_module("enemy_hp_bars", color_preset=v),
            dpi=dpi,
            scale=scale,
            compact=True,
        )
        color_seg.pack(side="left")
        responsive_pair(row1, size_grp, color_grp)

        row2 = tk.Frame(parent, bg=SURFACE)
        row2.pack(fill="x")
        toggles_grp = tk.Frame(row2, bg=SURFACE)
        boss_sw = ToggleSwitch(
            toggles_grp,
            value=True,
            command=lambda v: self._update_builtin_module("enemy_hp_bars", show_boss=v),
            dpi=dpi,
            scale=scale,
        )
        boss_sw.pack(side="left")
        tk.Label(toggles_grp, text="显示首领血条", bg=SURFACE, fg=TEXT_SECONDARY, font=font_spec("caption", dpi=dpi, scale=scale)).pack(
            side="left", padx=(6, 14)
        )
        num_sw = ToggleSwitch(
            toggles_grp,
            value=True,
            command=lambda v: self._update_builtin_module("enemy_hp_bars", show_numbers=v),
            dpi=dpi,
            scale=scale,
        )
        num_sw.pack(side="left")
        tk.Label(toggles_grp, text="显示具体数值", bg=SURFACE, fg=TEXT_SECONDARY, font=font_spec("caption", dpi=dpi, scale=scale)).pack(
            side="left", padx=(6, 0)
        )
        offset_grp = tk.Frame(row2, bg=SURFACE)
        tk.Label(offset_grp, text="纵向偏移", bg=SURFACE, fg=MUTED, font=font_spec("caption", dpi=dpi, scale=scale)).pack(
            side="left", padx=(0, 6)
        )
        y_var = tk.StringVar(value="0.0")
        y_spin = ttk.Spinbox(
            offset_grp,
            from_=-2.0,
            to=2.0,
            increment=0.1,
            textvariable=y_var,
            width=6,
            command=lambda: self._apply_y_offset(y_var.get()),
            font=font_spec("caption", dpi=dpi, scale=scale),
        )
        y_spin.pack(side="left")
        y_spin.bind("<Return>", lambda _e: self._apply_y_offset(y_var.get()))
        y_spin.bind("<FocusOut>", lambda _e: self._apply_y_offset(y_var.get()))
        responsive_pair(row2, toggles_grp, offset_grp)

        self._builtin_controls["enemy_hp_bars"] = {
            "switch": sw,
            "size_preset": size_seg,
            "color_preset": color_seg,
            "show_boss": boss_sw,
            "show_numbers": num_sw,
            "y_offset": y_var,
            "segments": (size_seg, color_seg),
        }

    def _apply_y_offset(self, raw: str) -> None:
        try:
            val = round(max(-2.0, min(2.0, float(raw))), 2)
        except ValueError:
            return
        self._update_builtin_module("enemy_hp_bars", y_offset=val)

    def _build_frame_boost_card(self, parent: tk.Frame) -> None:
        dpi, scale = self._dpi, self._scale
        sw = self._module_header(
            parent,
            "frame_boost",
            "帧率解锁与画质档位",
            "可选 · 默认关闭",
            "neutral",
            "解锁高刷新率上限并可切换 URP 画质档位；关闭后自动恢复游戏默认设置。",
            default_on=False,
        )
        row1 = tk.Frame(parent, bg=SURFACE)
        row1.pack(fill="x", pady=(0, px(6, dpi, scale)))
        fps_grp = tk.Frame(row1, bg=SURFACE)
        tk.Label(fps_grp, text="目标帧率", bg=SURFACE, fg=MUTED, font=font_spec("caption", dpi=dpi, scale=scale)).pack(
            side="left", padx=(0, 6)
        )
        fps_seg = SegmentedControl(
            fps_grp,
            (("60", "60"), ("120", "120"), ("144", "144"), ("240", "240"), ("0", "不限")),
            value="144",
            command=lambda v: self._update_builtin_module("frame_boost", target_fps=int(v)),
            dpi=dpi,
            scale=scale,
            compact=True,
        )
        fps_seg.pack(side="left")

        q_grp = tk.Frame(row1, bg=SURFACE)
        tk.Label(q_grp, text="画质", bg=SURFACE, fg=MUTED, font=font_spec("caption", dpi=dpi, scale=scale)).pack(
            side="left", padx=(0, 6)
        )
        q_seg = SegmentedControl(
            q_grp,
            (("original", "原画质"), ("balanced", "均衡"), ("performance", "性能")),
            value="original",
            command=lambda v: self._update_builtin_module("frame_boost", quality_preset=v),
            dpi=dpi,
            scale=scale,
            compact=True,
        )
        q_seg.pack(side="left")
        responsive_pair(row1, fps_grp, q_grp)

        row2 = tk.Frame(parent, bg=SURFACE)
        row2.pack(fill="x")
        vsync_grp = tk.Frame(row2, bg=SURFACE)
        vsync_sw = ToggleSwitch(
            vsync_grp,
            value=True,
            command=lambda v: self._update_builtin_module("frame_boost", disable_vsync=v),
            dpi=dpi,
            scale=scale,
        )
        vsync_sw.pack(side="left")
        tk.Label(vsync_grp, text="关闭垂直同步 (VSync)", bg=SURFACE, fg=TEXT_SECONDARY, font=font_spec("caption", dpi=dpi, scale=scale)).pack(
            side="left", padx=(6, 0)
        )
        pill_grp = tk.Frame(row2, bg=SURFACE)
        pill_sw = ToggleSwitch(
            pill_grp,
            value=False,
            command=lambda v: self._update_builtin_module("frame_boost", show_fps_pill=v),
            dpi=dpi,
            scale=scale,
        )
        pill_sw.pack(side="left")
        tk.Label(pill_grp, text="显示右上角 FPS 胶囊", bg=SURFACE, fg=TEXT_SECONDARY, font=font_spec("caption", dpi=dpi, scale=scale)).pack(
            side="left", padx=(6, 0)
        )
        responsive_pair(row2, vsync_grp, pill_grp)
        self._builtin_controls["frame_boost"] = {
            "switch": sw,
            "target_fps": fps_seg,
            "quality_preset": q_seg,
            "disable_vsync": vsync_sw,
            "show_fps_pill": pill_sw,
            "segments": (fps_seg, q_seg),
        }

    def _build_summon_hp_card(self, parent: tk.Frame) -> None:
        dpi, scale = self._dpi, self._scale
        sw = self._module_header(
            parent,
            "summon_hp_overlay",
            "召唤物血量监视",
            "可选 · 默认关闭",
            "neutral",
            "在战场中轻量显示己方召唤物血量与状态；当已安装「海克斯锻体」时可自动让位避免重复叠加。",
            default_on=False,
        )
        row = tk.Frame(parent, bg=SURFACE)
        row.pack(fill="x")
        yield_sw = ToggleSwitch(
            row,
            value=True,
            command=lambda v: self._update_builtin_module("summon_hp_overlay", auto_yield_hexbody=v),
            dpi=dpi,
            scale=scale,
        )
        yield_sw.pack(side="left")
        tk.Label(
            row,
            text="检测到海克斯锻体时自动让位",
            bg=SURFACE,
            fg=TEXT_SECONDARY,
            font=font_spec("caption", dpi=dpi, scale=scale),
        ).pack(side="left", padx=(6, 0))
        self._builtin_controls["summon_hp_overlay"] = {
            "switch": sw,
            "auto_yield_hexbody": yield_sw,
            "segments": (),
        }

    def _build_camera_zoom_card(self, parent: tk.Frame) -> None:
        dpi, scale = self._dpi, self._scale
        sw = self._module_header(
            parent,
            "camera_zoom",
            "游戏内视距缩放 100%–300%",
            "可选 · 默认关闭",
            "neutral",
            "游戏内按住 Alt + 鼠标滚轮平滑拉远/拉近镜头，按 Alt + L 一键恢复默认视距。",
            default_on=False,
        )
        row = tk.Frame(parent, bg=SURFACE)
        row.pack(fill="x")
        zoom_left = tk.Frame(row, bg=SURFACE)
        tk.Label(zoom_left, text="默认倍率", bg=SURFACE, fg=MUTED, font=font_spec("caption", dpi=dpi, scale=scale)).pack(
            side="left", padx=(0, 6)
        )
        zoom_seg = SegmentedControl(
            zoom_left,
            (("1.0", "100%"), ("1.25", "125%"), ("1.5", "150%"), ("2.0", "200%")),
            value="1.0",
            command=lambda v: self._update_builtin_module("camera_zoom", default_scale=float(v)),
            dpi=dpi,
            scale=scale,
            compact=True,
        )
        zoom_seg.pack(side="left")
        zoom_right = tk.Frame(row, bg=SURFACE)
        StatusPill(zoom_right, "Alt+滚轮 缩放 · Alt+L 复位", kind="info", dpi=dpi, scale=scale).pack(side="left")
        responsive_pair(row, zoom_left, zoom_right)
        self._builtin_controls["camera_zoom"] = {
            "switch": sw,
            "default_scale": zoom_seg,
            "segments": (zoom_seg,),
        }

    def _build_cinema_mode_card(self, parent: tk.Frame) -> None:
        dpi, scale = self._dpi, self._scale
        sw = self._module_header(
            parent,
            "cinema_mode",
            "沉浸式电影模式",
            "可选 · 默认关闭",
            "neutral",
            "一键切换 21:9 宽屏黑边或隐藏界面 HUD，适合录屏与截图；快捷键 Alt+M（避开 Alt+Q）。",
            default_on=False,
        )
        row = tk.Frame(parent, bg=SURFACE)
        row.pack(fill="x")
        cm_left = tk.Frame(row, bg=SURFACE)
        lb_sw = ToggleSwitch(
            cm_left,
            value=True,
            command=lambda v: self._update_builtin_module("cinema_mode", letterbox_21_9=v),
            dpi=dpi,
            scale=scale,
        )
        lb_sw.pack(side="left")
        tk.Label(cm_left, text="21:9 黑边", bg=SURFACE, fg=TEXT_SECONDARY, font=font_spec("caption", dpi=dpi, scale=scale)).pack(
            side="left", padx=(6, 14)
        )
        hud_sw = ToggleSwitch(
            cm_left,
            value=False,
            command=lambda v: self._update_builtin_module("cinema_mode", hide_hud=v),
            dpi=dpi,
            scale=scale,
        )
        hud_sw.pack(side="left")
        tk.Label(cm_left, text="隐藏游戏 HUD", bg=SURFACE, fg=TEXT_SECONDARY, font=font_spec("caption", dpi=dpi, scale=scale)).pack(
            side="left", padx=(6, 0)
        )
        cm_right = tk.Frame(row, bg=SURFACE)
        StatusPill(cm_right, "快捷键 Alt+M", kind="accent", dpi=dpi, scale=scale).pack(side="left")
        responsive_pair(row, cm_left, cm_right)
        self._builtin_controls["cinema_mode"] = {
            "switch": sw,
            "letterbox_21_9": lb_sw,
            "hide_hud": hud_sw,
            "segments": (),
        }

    def _refresh_builtin_tab(self) -> None:
        if self.feature_service is None:
            return
        self._syncing_builtin = True
        try:
            modules = (
                self.feature_service.builtin_modules()
                if hasattr(self.feature_service, "builtin_modules")
                else default_builtin_modules()
            )
            settings = self.feature_service.settings()
            self._core_team_pill.set_status(
                "队友状态 · 已开启" if settings.get("team_enabled") else "队友状态 · 按需开启",
                "ok" if settings.get("team_enabled") else "neutral",
            )
            self._core_loadout_pill.set_status(
                "营地配装 · 已开启" if settings.get("loadout_enabled") else "营地配装 · 已关闭",
                "ok" if settings.get("loadout_enabled") else "neutral",
            )

            hp = modules.get("enemy_hp_bars", {})
            c = self._builtin_controls["enemy_hp_bars"]
            c["switch"].set(bool(hp.get("enabled", True)))
            c["size_preset"].set(str(hp.get("size_preset", "standard")))
            c["color_preset"].set(str(hp.get("color_preset", "crimson")))
            c["show_boss"].set(bool(hp.get("show_boss", True)))
            c["show_numbers"].set(bool(hp.get("show_numbers", True)))
            c["y_offset"].set(f"{float(hp.get('y_offset', 0.0)):.1f}")

            fb = modules.get("frame_boost", {})
            c = self._builtin_controls["frame_boost"]
            c["switch"].set(bool(fb.get("enabled", False)))
            fps_key = str(int(fb.get("target_fps", 144)))
            if fps_key in c["target_fps"].buttons:
                c["target_fps"].set(fps_key)
            c["quality_preset"].set(str(fb.get("quality_preset", "original")))
            c["disable_vsync"].set(bool(fb.get("disable_vsync", True)))
            c["show_fps_pill"].set(bool(fb.get("show_fps_pill", False)))

            sm = modules.get("summon_hp_overlay", {})
            c = self._builtin_controls["summon_hp_overlay"]
            c["switch"].set(bool(sm.get("enabled", False)))
            c["auto_yield_hexbody"].set(bool(sm.get("auto_yield_hexbody", True)))

            cz = modules.get("camera_zoom", {})
            c = self._builtin_controls["camera_zoom"]
            c["switch"].set(bool(cz.get("enabled", False)))
            z_key = str(float(cz.get("default_scale", 1.0)))
            if z_key in c["default_scale"].buttons:
                c["default_scale"].set(z_key)

            cm = modules.get("cinema_mode", {})
            c = self._builtin_controls["cinema_mode"]
            c["switch"].set(bool(cm.get("enabled", False)))
            c["letterbox_21_9"].set(bool(cm.get("letterbox_21_9", True)))
            c["hide_hud"].set(bool(cm.get("hide_hud", False)))
        finally:
            self._syncing_builtin = False

    def _update_builtin_module(self, module_id: str, **updates: Any) -> None:
        if self._syncing_builtin or self.feature_service is None:
            return
        # H-14 gate: ensure runtime is installed before writing BepInEx/config/LC2Toolbox/settings.json
        if (
            not getattr(self.feature_service, "is_demo", False)
            and hasattr(self.feature_service, "runtime_installed")
            and not self.feature_service.runtime_installed()
        ):
            if self.on_ensure_runtime is None or not self.on_ensure_runtime():
                self._refresh_builtin_tab()
                self._emit_status("请先初始化 BepInEx 运行环境后再开启内置模块。")
                return
        try:
            self.feature_service.set_builtin_module(module_id, **updates)
        except (GameFeatureError, OSError, ValueError) as error:
            messagebox.showerror("无法保存内置模块设置", str(error), parent=self.winfo_toplevel())
            self._refresh_builtin_tab()
            return
        self._emit_status("内置模块设置已保存；进游戏自动生效。")
        self._refresh_tab_badges()
        if self.on_after_mod_change is not None:
            self.on_after_mod_change()

    def _reset_builtin_defaults(self) -> None:
        if self.feature_service is None:
            return
        if (
            not getattr(self.feature_service, "is_demo", False)
            and hasattr(self.feature_service, "runtime_installed")
            and not self.feature_service.runtime_installed()
        ):
            if self.on_ensure_runtime is None or not self.on_ensure_runtime():
                return
        defaults = default_builtin_modules()
        try:
            for mid, cfg in defaults.items():
                self.feature_service.set_builtin_module(mid, **cfg)
        except (GameFeatureError, OSError, ValueError) as error:
            messagebox.showerror("重置失败", str(error), parent=self.winfo_toplevel())
            return
        self._refresh_builtin_tab()
        self._refresh_tab_badges()
        self._emit_status("已恢复内置模块推荐默认配置（仅开启小怪与首领头顶血条）。")

    # ------------------------------------------------------------------
    # Tab 2: Curated Community MOD Library
    # ------------------------------------------------------------------

    def _build_library_tab(self, parent: tk.Misc) -> tk.Frame:
        dpi, scale = self._dpi, self._scale
        frame = tk.Frame(parent, bg=BG)

        # Row 1: Search + Quick filter + Show outdated + Exact Count (M-06)
        top_bar = tk.Frame(frame, bg=BG)
        top_bar.pack(fill="x", pady=(0, px(5, dpi, scale)))

        search_wrap = tk.Frame(top_bar, bg=BG)
        self.lib_search = SearchInput(
            search_wrap,
            variable=self._search_var,
            placeholder="搜索 MOD / 作者 / 热键（空格多关键词）",
            on_change=lambda _q: self._populate_library_tree(),
            dpi=dpi,
            scale=scale,
        )
        # Keep intrinsic entry width compact so Search + Filters fit on 1 row in compact shell (~880px)
        self.lib_search.entry.configure(width=8)
        self.lib_search.pack(fill="x", expand=True)

        filter_controls = tk.Frame(top_bar, bg=BG)
        self._cat_combo_frame = tk.Frame(filter_controls, bg=BG)
        self._cat_combo = ttk.Combobox(
            self._cat_combo_frame,
            textvariable=self._category_combo_var,
            values=tuple(MOD_CATEGORIES.values()),
            state="readonly",
            width=7,
            style="Toolbox.TCombobox",
            font=font_spec("caption", dpi=dpi, scale=scale),
        )
        self._cat_combo.pack(side="left")
        self._cat_combo.bind("<<ComboboxSelected>>", self._on_cat_combo_changed)

        self.lib_quick_seg = SegmentedControl(
            filter_controls,
            (("all", "全部"), ("installed", "已安装"), ("conflicts", "热键冲突")),
            value="all",
            command=self._set_quick_filter,
            dpi=dpi,
            scale=scale,
            compact=True,
        )
        self.lib_quick_seg.pack(side="left", padx=(0, px(6, dpi, scale)))

        self.outdated_btn = ActionButton(
            filter_controls,
            "显示旧版",
            self._toggle_show_outdated,
            variant="subtle",
            compact=True,
            dpi=dpi,
            scale=scale,
        )
        self.outdated_btn.pack(side="left", padx=(0, px(8, dpi, scale)))
        self.lib_count_label = tk.Label(
            filter_controls,
            text="0 / 0 项",
            bg=BG,
            fg=MUTED,
            font=font_spec("caption_bold", dpi=dpi, scale=scale),
        )
        self.lib_count_label.pack(side="left")
        responsive_pair(top_bar, search_wrap, filter_controls)

        # Row 2: Category pills (hidden in compact mode where inline Combobox replaces it to preserve vertical rows)
        self._cat_host = tk.Frame(frame, bg=BG)
        self._cat_host.pack(fill="x", pady=(0, px(6, dpi, scale)))
        self._cat_pills_frame = tk.Frame(self._cat_host, bg=BG)
        self._cat_buttons: dict[str, tk.Button] = {}
        for cat_key, cat_label in MOD_CATEGORIES.items():
            btn = tk.Button(
                self._cat_pills_frame,
                text=cat_label,
                command=lambda k=cat_key: self._set_category(k),
                relief="flat",
                bd=0,
                highlightthickness=1,
                padx=px(8, dpi, scale),
                pady=px(3, dpi, scale),
                cursor="hand2",
                font=font_spec("caption", dpi=dpi, scale=scale),
            )
            btn.pack(side="left", padx=(0, px(4, dpi, scale)))
            self._cat_buttons[cat_key] = btn

        self._sync_category_chrome()
        self._style_category_pills()

        # Bottom Halley-hierarchy Detail Card (packed bottom first so list expands above it without double scroll!)
        self.lib_detail_panel = RoundedPanel(
            frame,
            fill=SURFACE,
            outline=BORDER,
            radius=px(10, dpi),
            height=None,
            content_padx=px(12, dpi, scale),
            content_pady=px(6, dpi, scale),
        )
        self.lib_detail_panel.pack(side="bottom", fill="x", pady=(px(5, dpi, scale), 0))
        self._build_library_detail(self.lib_detail_panel.content)

        # Clamped Treeview container (fills remaining vertical space cleanly, min height guaranteed)
        tree_card = tk.Frame(
            frame,
            bg=SURFACE,
            highlightthickness=1,
            highlightbackground=BORDER,
            padx=2,
            pady=2,
        )
        self._lib_tree_card = tree_card
        tree_card.pack(fill="both", expand=True)
        self.lib_tree = ttk.Treeview(
            tree_card,
            columns=("version", "author", "compat", "hotkey", "status"),
            displaycolumns=("version", "author", "compat", "hotkey", "status"),
            show="tree headings",
            style="Toolbox.Treeview",
            selectmode="browse",
            height=4,
        )
        self.lib_tree.heading("#0", text="MOD 名称")
        self.lib_tree.heading("version", text="版本")
        self.lib_tree.heading("author", text="作者")
        self.lib_tree.heading("compat", text="兼容性")
        self.lib_tree.heading("hotkey", text="快捷键")
        self.lib_tree.heading("status", text="状态")
        self.lib_tree.column("#0", anchor="w", stretch=False)
        self.lib_tree.column("version", anchor="center", stretch=False)
        self.lib_tree.column("author", anchor="center", stretch=False)
        self.lib_tree.column("compat", anchor="center", stretch=False)
        self.lib_tree.column("hotkey", anchor="center", stretch=False)
        self.lib_tree.column("status", anchor="center", stretch=False)
        self.lib_tree.tag_configure("installed", foreground=GREEN)
        self.lib_tree.tag_configure("outdated", foreground=MUTED)
        self.lib_tree.tag_configure("conflict", foreground=AMBER)

        scroll = ttk.Scrollbar(
            tree_card, orient="vertical", command=self.lib_tree.yview, style="Toolbox.Vertical.TScrollbar"
        )
        self.lib_tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.lib_tree.pack(side="left", fill="both", expand=True)
        self.lib_tree.bind("<<TreeviewSelect>>", self._on_library_selected)
        self.lib_tree.bind("<Double-1>", self._on_library_double_click)
        self.lib_tree.bind("<Configure>", self._resize_library_columns)
        return frame

    def _build_library_detail(self, detail: tk.Frame) -> None:
        dpi, scale = self._dpi, self._scale
        # 1. What + Current Status (title + right-aligned status pill; semantic pills on row 2 so long names never collide)
        top = tk.Frame(detail, bg=SURFACE)
        top.pack(fill="x")
        self.lib_detail_status_pill = StatusPill(top, "未安装", kind="neutral", dpi=dpi, scale=scale)
        self.lib_detail_status_pill.pack(side="right", padx=(px(8, dpi, scale), 0))
        self.lib_detail_title = tk.Label(
            top,
            text="请选择一个 MOD",
            bg=SURFACE,
            fg=TEXT,
            anchor="w",
            justify="left",
            font=font_spec("card_title", dpi=dpi, scale=scale),
        )
        self.lib_detail_title.pack(side="left", fill="x", expand=True)
        self.lib_detail_title.bind(
            "<Configure>", lambda e: e.widget.configure(wraplength=max(140, e.width - 4))
        )

        self.lib_detail_badges_row = tk.Frame(detail, bg=SURFACE)
        self.lib_detail_badges_row.pack(fill="x", pady=(px(4, dpi, scale), 0))
        self.lib_detail_compat_pill = StatusPill(self.lib_detail_badges_row, "", kind="ok", dpi=dpi, scale=scale)
        self.lib_detail_suite_pill = StatusPill(self.lib_detail_badges_row, "", kind="info", dpi=dpi, scale=scale)
        self.lib_detail_hotkey_pill = StatusPill(self.lib_detail_badges_row, "", kind="accent", dpi=dpi, scale=scale)
        self.lib_detail_meta = tk.Label(
            self.lib_detail_badges_row,
            text="",
            bg=SURFACE,
            fg=MUTED,
            anchor="w",
            font=font_spec("caption", dpi=dpi, scale=scale),
        )
        self.lib_detail_meta.pack(side="right", padx=(px(6, dpi, scale), 0))

        # Inline warning line (packed BEFORE summary+actions row when active)
        self.lib_detail_warning = tk.Label(
            detail,
            text="",
            bg=SURFACE,
            fg=AMBER,
            anchor="w",
            justify="left",
            font=font_spec("caption_bold", dpi=dpi, scale=scale),
        )
        self.lib_detail_warning.bind(
            "<Configure>", lambda e: e.widget.configure(wraplength=max(160, e.width - 6))
        )

        # Inline action feedback line (shown only during/after install, cancel, or launch)
        self.lib_detail_feedback = tk.Label(
            detail,
            text="",
            bg=SURFACE,
            fg=GREEN,
            anchor="w",
            justify="left",
            font=font_spec("caption_bold", dpi=dpi, scale=scale),
        )
        self.lib_detail_feedback.bind(
            "<Configure>", lambda e: e.widget.configure(wraplength=max(160, e.width - 6))
        )

        # Collapsible long usage instructions (packed BEFORE summary+actions row when active)
        self.lib_usage_group = CollapsibleGroup(
            detail,
            "展开使用说明与注意事项",
            expanded=False,
            bg=SURFACE,
            hover_bg=SURFACE_ALT,
            dpi=dpi,
            scale=scale,
        )
        self.lib_detail_usage = tk.Label(
            self.lib_usage_group.body,
            text="",
            bg=SURFACE,
            fg=TEXT_SECONDARY,
            anchor="w",
            justify="left",
            font=font_spec("caption", dpi=dpi, scale=scale),
        )
        self.lib_detail_usage.pack(fill="x", padx=(px(16, dpi, scale), 0), pady=(2, 4))
        self.lib_detail_usage.bind(
            "<Configure>", lambda e: e.widget.configure(wraplength=max(160, e.width - 8))
        )

        # 3. Combined Summary (left) + Halley Action Hierarchy bar (right) — eliminates dead vertical whitespace
        self._lib_summary_actions_row = tk.Frame(detail, bg=SURFACE)
        self._lib_summary_actions_row.pack(fill="x", pady=(px(4, dpi, scale), 0))
        actions = tk.Frame(self._lib_summary_actions_row, bg=SURFACE)
        actions.pack(side="right", padx=(px(8, dpi, scale), 0))
        self.lib_btn_remove = ActionButton(
            actions,
            "卸载",
            lambda: self._library_selected_id and self._uninstall_mod(self._library_selected_id),
            variant="danger",
            compact=True,
            dpi=dpi,
            scale=scale,
        )
        self.lib_btn_remove.pack(side="right")
        self.lib_btn_reinstall = ActionButton(
            actions,
            "重新安装",
            lambda: self._library_selected_id and self._install_mod(self._library_selected_id),
            variant="secondary",
            compact=True,
            dpi=dpi,
            scale=scale,
        )
        self.lib_btn_primary = ActionButton(
            actions,
            "一键安装",
            lambda: self._library_selected_id and self._run_primary_mod_action(self._library_selected_id, "library"),
            variant="primary",
            compact=True,
            dpi=dpi,
            scale=scale,
        )
        self.lib_btn_primary.pack(side="right", padx=(0, px(6, dpi, scale)))

        self.lib_detail_summary = tk.Label(
            self._lib_summary_actions_row,
            text="",
            bg=SURFACE,
            fg=TEXT,
            anchor="w",
            justify="left",
            font=font_spec("body", dpi=dpi, scale=scale),
        )
        self.lib_detail_summary.pack(side="left", fill="x", expand=True)
        self.lib_detail_summary.bind(
            "<Configure>", lambda e: e.widget.configure(wraplength=max(140, e.width - 6))
        )

    def _sync_category_chrome(self) -> None:
        if self._compact:
            self._cat_pills_frame.pack_forget()
            self._cat_host.pack_forget()
            if not self._cat_combo_frame.winfo_manager():
                self._cat_combo_frame.pack(
                    side="left",
                    padx=(0, px(6, self._dpi, self._scale)),
                    before=self.lib_quick_seg,
                )
        else:
            self._cat_combo_frame.pack_forget()
            if not self._cat_host.winfo_manager():
                pack_kw: dict[str, Any] = {"fill": "x", "pady": (0, px(6, self._dpi, self._scale))}
                if hasattr(self, "_lib_tree_card"):
                    pack_kw["before"] = self._lib_tree_card
                self._cat_host.pack(**pack_kw)
            if not self._cat_pills_frame.winfo_manager():
                self._cat_pills_frame.pack(fill="x")

    def _style_category_pills(self) -> None:
        for key, btn in self._cat_buttons.items():
            selected = key == self._category_key
            btn.configure(
                bg=ACCENT_SOFT if selected else SURFACE,
                fg=ACCENT_SOFT_TEXT if selected else TEXT_SECONDARY,
                highlightbackground=ACCENT if selected else BORDER,
                activebackground=SELECTION,
                activeforeground=ACCENT_SOFT_TEXT,
            )

    def _set_category(self, cat_key: str) -> None:
        self._category_key = cat_key if cat_key in MOD_CATEGORIES else "all"
        self._category_combo_var.set(MOD_CATEGORIES[self._category_key])
        self._style_category_pills()
        self._populate_library_tree()

    def _on_cat_combo_changed(self, _event: Any = None) -> None:
        label = self._category_combo_var.get()
        key = next((k for k, v in MOD_CATEGORIES.items() if v == label), "all")
        self._set_category(key)

    def _set_quick_filter(self, key: str) -> None:
        self._quick_filter = key
        self._populate_library_tree()

    def _toggle_show_outdated(self) -> None:
        self._show_outdated = not self._show_outdated
        self.outdated_btn.set_variant("soft" if self._show_outdated else "subtle")
        self.outdated_btn.configure(text="隐藏旧版" if self._show_outdated else "显示旧版")
        self._refresh_tab_badges()
        self._populate_library_tree()

    def _resize_library_columns(self, event: Any = None) -> None:
        if not hasattr(self, "lib_tree"):
            return
        try:
            avail = int(event.width) - 4 if event is not None else max(300, int(self.lib_tree.winfo_width()) - 4)
        except tk.TclError:
            return
        widths = clamped_library_column_widths(
            avail, compact=self._compact, scale=self._scale, dpi=self._dpi
        )
        display_cols = (
            ("version", "author", "status")
            if widths["compat"] == 0
            else ("version", "author", "compat", "hotkey", "status")
        )
        self.lib_tree.configure(displaycolumns=display_cols)
        self.lib_tree.column("#0", width=widths["name"], minwidth=60)
        self.lib_tree.column("version", width=widths["version"], minwidth=40)
        self.lib_tree.column("author", width=widths["author"], minwidth=54)
        if widths["compat"] > 0:
            self.lib_tree.column("compat", width=widths["compat"], minwidth=64)
            self.lib_tree.column("hotkey", width=widths["hotkey"], minwidth=50)
        self.lib_tree.column("status", width=widths["status"], minwidth=54)

    def _user_mod_id_set(self) -> set[str]:
        ids: set[str] = set()
        for entry in self.mod_manager.catalog.entries:
            if classify_mod_origin(entry) == "user":
                ids.add(entry.mod_id)
        return ids

    def _library_scope_entries(self) -> list[ModDescriptor]:
        user_ids = self._user_mod_id_set()
        entries = [e for e in self.mod_manager.catalog.entries if e.mod_id not in user_ids]
        if not self._show_outdated:
            entries = [e for e in entries if not getattr(e.operation, "is_outdated", False)]
        return entries

    def _compute_hotkey_conflicts(self) -> dict[str, list[HotkeyConflict]]:
        extra = self.extra_hotkeys_provider() if self.extra_hotkeys_provider is not None else None
        mapping: dict[str, list[HotkeyConflict]] = {}
        try:
            conflicts = self.mod_manager.hotkey_conflicts(
                installed_only=True, extra_hotkeys=extra
            )
        except Exception:
            return mapping
        for conflict in conflicts:
            for mid in conflict.mod_ids:
                mapping.setdefault(mid, []).append(conflict)
        return mapping

    def _populate_library_tree(self) -> None:
        scope_entries = self._library_scope_entries()
        self._library_scope_count = len(scope_entries)
        self._conflict_map = self._compute_hotkey_conflicts()

        filtered = filter_mods(
            scope_entries,
            self._search_var.get(),
            self._category_key,
            include_outdated=self._show_outdated,
        )
        if self._quick_filter == "installed":
            filtered = [
                e for e in filtered if getattr(self._status_cache.get(e.mod_id), "installed", False)
            ]
        elif self._quick_filter == "conflicts":
            filtered = [e for e in filtered if e.mod_id in self._conflict_map]

        ordered = sort_library_entries_grouped(filtered)
        selected = self._library_selected_id
        for iid in self.lib_tree.get_children(""):
            self.lib_tree.delete(iid)

        self._library_visible_ids = []
        for desc in ordered:
            st = self._status_cache.get(desc.mod_id)
            st_label, _st_kind = self._mod_status_badge(desc, st)
            compat_label, _c_kind = compat_badge_info(desc.operation)
            hotkeys = " / ".join(getattr(desc.operation, "hotkeys", ()) or ()) or "—"
            author = normalize_display_author(desc.display.author)

            is_bundled = (
                bool(st.source_bundled)
                if st is not None
                else (self.mod_manager.bundled_source(desc.mod_id) is not None)
            )
            role = getattr(desc.operation, "suite_role", None)
            if role == "core":
                display_name = f"◆ [核心] {desc.display.name}"
            elif role == "addon":
                display_name = f"   └ [扩展] {desc.display.name}"
            elif (
                getattr(desc.operation, "optional_addon_pack", False)
                and not is_bundled
                and not (st is not None and st.installed)
            ):
                display_name = f"◇ {desc.display.name}"
            else:
                display_name = desc.display.name

            tags: list[str] = []
            if st is not None and st.installed:
                tags.append("installed")
            if getattr(desc.operation, "is_outdated", False):
                tags.append("outdated")
            if desc.mod_id in self._conflict_map:
                tags.append("conflict")
                hotkeys = f"⚠ {hotkeys}"

            self.lib_tree.insert(
                "",
                "end",
                iid=desc.mod_id,
                text=display_name,
                values=(desc.display.version, author, compat_label, hotkeys, st_label),
                tags=tuple(tags),
            )
            self._library_visible_ids.append(desc.mod_id)

        # M-06 fix: count badge always matches exact visible list / exact scope list
        self.lib_count_label.configure(
            text=f"{len(self._library_visible_ids)} / {self._library_scope_count} 项"
        )
        if selected not in self._library_visible_ids:
            selected = self._library_visible_ids[0] if self._library_visible_ids else None
        self._library_selected_id = selected
        if selected is not None:
            self.lib_tree.selection_set(selected)
            self.lib_tree.focus(selected)
            self.lib_tree.see(selected)
        self._update_library_detail()

    def _on_library_selected(self, _event: Any = None) -> None:
        sel = self.lib_tree.selection()
        self._library_selected_id = sel[0] if sel else None
        self._update_library_detail()

    def _on_library_double_click(self, event: Any) -> None:
        region = self.lib_tree.identify_region(event.x, event.y)
        if region not in {"tree", "cell"}:
            return
        row_id = self.lib_tree.identify_row(event.y)
        if not row_id:
            return
        self._library_selected_id = row_id
        self.lib_tree.selection_set(row_id)
        self._update_library_detail()
        self._run_primary_mod_action(row_id, "library")

    def _set_library_feedback(self, mod_id: str | None, text: str, color: str = GREEN) -> None:
        self._lib_feedback = (mod_id, text, color) if (mod_id and text) else None
        self._update_library_detail()

    def _update_library_detail(self) -> None:
        mod_id = self._library_selected_id
        for pill in (self.lib_detail_compat_pill, self.lib_detail_suite_pill, self.lib_detail_hotkey_pill):
            pill.pack_forget()
        self.lib_detail_warning.pack_forget()
        self.lib_detail_feedback.pack_forget()
        self.lib_usage_group.pack_forget()

        if mod_id is None:
            self.lib_detail_title.configure(text="没有匹配的 MOD")
            self.lib_detail_meta.configure(text="尝试清空搜索关键词或切换分类筛选。")
            self.lib_detail_summary.configure(text="")
            self.lib_detail_status_pill.set_status("—", "neutral")
            self.lib_btn_primary.configure(state="disabled")
            self.lib_btn_reinstall.pack_forget()
            self.lib_btn_remove.configure(state="disabled")
            return

        desc = self.mod_manager.descriptor(mod_id)
        st = self._status_cache.get(mod_id) or self.mod_manager.status(mod_id)
        is_bundled = self.mod_manager.bundled_source(mod_id) is not None
        is_split_unbundled = (
            bool(getattr(desc.operation, "optional_addon_pack", False))
            and not is_bundled
            and not st.installed
        )
        st_label, st_kind = self._mod_status_badge(desc, st)
        if self._busy:
            st_label = "安装中…" if desc.operation.is_game_plugin else "配置中…"
            st_kind = "warn"

        self.lib_detail_title.configure(text=f"{desc.display.name}  v{desc.display.version}")
        self.lib_detail_status_pill.set_status(st_label, st_kind)

        # Compat badge
        c_label, c_kind = compat_badge_info(desc.operation)
        self.lib_detail_compat_pill.set_status(c_label, c_kind)
        self.lib_detail_compat_pill.pack(side="left", padx=(0, 6))

        # Suite / optional pack badge (NEVER show split-addon pill when bundled source is present!)
        role = getattr(desc.operation, "suite_role", None)
        retired_trainer = is_retired_soulstone_trainer(desc)
        if retired_trainer:
            self.lib_detail_suite_pill.set_status("已内置替代 · 推荐工坊", "accent")
            self.lib_detail_suite_pill.pack(side="left", padx=(0, 6))
        elif role == "core":
            self.lib_detail_suite_pill.set_status("套件核心", "info")
            self.lib_detail_suite_pill.pack(side="left", padx=(0, 6))
        elif role == "addon":
            self.lib_detail_suite_pill.set_status("套件扩展", "info")
            self.lib_detail_suite_pill.pack(side="left", padx=(0, 6))
        elif is_split_unbundled:
            self.lib_detail_suite_pill.set_status("可选独立扩展包", "warn")
            self.lib_detail_suite_pill.pack(side="left", padx=(0, 6))

        # Hotkey / conflict pill
        conflicts = self._conflict_map.get(mod_id, [])
        if conflicts:
            keys = " / ".join(c.hotkey for c in conflicts)
            self.lib_detail_hotkey_pill.set_status(f"⚠ 热键冲突 {keys}", "conflict")
            self.lib_detail_hotkey_pill.pack(side="left", padx=(0, 6))
        elif desc.operation.hotkeys:
            self.lib_detail_hotkey_pill.set_status(" / ".join(desc.operation.hotkeys), "accent")
            self.lib_detail_hotkey_pill.pack(side="left", padx=(0, 6))

        author = normalize_display_author(desc.display.author)
        cat_name = MOD_CATEGORIES.get(mod_category(mod_id), "其他工具")
        self.lib_detail_meta.configure(text=f"{cat_name}  ·  作者：{author}")
        self.lib_detail_summary.configure(text=desc.display.summary)

        # Warnings (outdated reason, hotkey conflict details, missing dependencies, suite alignment)
        warnings: list[str] = []
        if retired_trainer:
            reason = (
                getattr(desc.operation, "compat_reason", "")
                or "旧版第三方工具存在闪退缺陷；请改用工具箱内置「配装助手 → 灵魂石工坊」。"
            )
            warnings.append(f"已停用提示：{reason}")
        elif getattr(desc.operation, "is_outdated", False):
            reason = getattr(desc.operation, "compat_reason", "") or "与当前游戏版本不兼容，建议暂不安装。"
            warnings.append(f"不兼容说明：{reason}")
        if conflicts:
            details = "；".join(f"{c.hotkey} 与 {'、'.join(o for o in c.owners if o != desc.display.name)}" for c in conflicts)
            warnings.append(f"热键冲突：{details}")
        missing_deps = self.mod_manager.missing_dependencies(mod_id) if hasattr(self.mod_manager, "missing_dependencies") else ()
        if missing_deps:
            dep_names = "、".join(d.display.name for d in missing_deps)
            warnings.append(f"依赖提示：安装时将自动提示并先安装前置核心「{dep_names}」。")
        if getattr(desc.operation, "suite_id", None) == "hex-body":
            warnings.append("联机提示：海克斯锻体套件需房主与客机保持相同版本。")
        if is_split_unbundled:
            warnings.append("提示：当前包未内置此工具，可下载群分享完整版，或点右侧选择 .exe / 扩展包 .zip 配置。")

        if warnings:
            self.lib_detail_warning.configure(
                text="\n".join(warnings),
                fg=RED if getattr(desc.operation, "is_outdated", False) else AMBER,
            )
            self.lib_detail_warning.pack(fill="x", pady=(3, 0), before=self._lib_summary_actions_row)

        if self._lib_feedback is not None and self._lib_feedback[0] == mod_id:
            self.lib_detail_feedback.configure(text=self._lib_feedback[1], fg=self._lib_feedback[2])
            self.lib_detail_feedback.pack(fill="x", pady=(3, 0), before=self._lib_summary_actions_row)

        if desc.display.usage_hint:
            self.lib_detail_usage.configure(text=desc.display.usage_hint)
            self.lib_usage_group.set_expanded(False)
            self.lib_usage_group.pack(fill="x", pady=(3, 0), before=self._lib_summary_actions_row)

        # Apply Halley's Button Hierarchy
        plan = detail_action_plan(
            desc,
            st,
            busy=self._busy,
            source_bundled=is_bundled,
            has_workshop_redirect=self.on_open_soulstone_workshop is not None,
        )
        self.lib_btn_remove.configure(
            text=plan["remove_label"],
            state="normal" if plan["remove_enabled"] else "disabled",
        )
        self.lib_btn_reinstall.pack_forget()
        self.lib_btn_primary.pack_forget()
        if plan["reinstall_visible"]:
            self.lib_btn_reinstall.configure(
                text=plan["reinstall_label"],
                state="normal" if plan["reinstall_enabled"] else "disabled",
            )
            self.lib_btn_reinstall.pack(side="right", padx=(0, px(6, self._dpi, self._scale)))
        if plan["primary_kind"] is not None:
            self.lib_btn_primary.set_variant(plan["primary_variant"])
            self.lib_btn_primary.configure(
                text=plan["primary_label"],
                state="normal" if plan["primary_enabled"] else "disabled",
            )
            self.lib_btn_primary.pack(side="right", padx=(0, px(6, self._dpi, self._scale)))

    # ------------------------------------------------------------------
    # Tab 3: User Imported MODs
    # ------------------------------------------------------------------

    def _build_user_tab(self, parent: tk.Misc) -> tk.Frame:
        dpi, scale = self._dpi, self._scale
        frame = tk.Frame(parent, bg=BG)

        # Dedicated top bar: Import / Open Dir / Format Help (never competing with library install!)
        bar = tk.Frame(frame, bg=BG)
        bar.pack(fill="x", pady=(0, px(8, dpi, scale)))
        self.user_import_btn = ActionButton(
            bar,
            "＋ 导入自有 MOD",
            self._handle_import_user_mod,
            variant="primary",
            dpi=dpi,
            scale=scale,
        )
        self.user_import_btn.pack(side="left")
        ActionButton(
            bar, "打开目录", self._handle_open_user_dir, variant="secondary", dpi=dpi, scale=scale
        ).pack(side="left", padx=(px(8, dpi, scale), 0))
        ActionButton(
            bar, "格式说明", self._handle_format_help, variant="subtle", dpi=dpi, scale=scale
        ).pack(side="left", padx=(px(8, dpi, scale), 0))
        self.user_count_label = tk.Label(
            bar, text="0 项自有 MOD", bg=BG, fg=MUTED, font=font_spec("caption_bold", dpi=dpi, scale=scale)
        )
        self.user_count_label.pack(side="right")

        # Quarantine / recoverable load warning banner
        self.user_warning_banner = tk.Frame(
            frame,
            bg=AMBER_BG,
            highlightthickness=1,
            highlightbackground=AMBER_BORDER,
            padx=10,
            pady=7,
        )
        self.user_warning_label = tk.Label(
            self.user_warning_banner,
            text="",
            bg=AMBER_BG,
            fg=AMBER,
            anchor="w",
            justify="left",
            font=font_spec("caption_bold", dpi=dpi, scale=scale),
        )
        self.user_warning_label.pack(fill="x")
        self.user_warning_label.bind(
            "<Configure>", lambda e: e.widget.configure(wraplength=max(160, e.width - 6))
        )

        # Detail card at bottom
        self.user_detail_panel = RoundedPanel(
            frame,
            fill=SURFACE,
            outline=BORDER,
            radius=px(10, dpi),
            height=None,
            content_padx=px(14, dpi, scale),
            content_pady=px(10, dpi, scale),
        )
        self.user_detail_panel.pack(side="bottom", fill="x", pady=(px(8, dpi, scale), 0))
        ud = self.user_detail_panel.content
        utop = tk.Frame(ud, bg=SURFACE)
        utop.pack(fill="x")
        self.user_detail_title = tk.Label(
            utop, text="尚未导入自有 MOD", bg=SURFACE, fg=TEXT, font=font_spec("card_title", dpi=dpi, scale=scale)
        )
        self.user_detail_title.pack(side="left")
        self.user_detail_status = StatusPill(utop, "—", kind="neutral", dpi=dpi, scale=scale)
        self.user_detail_status.pack(side="right")
        self.user_detail_meta = tk.Label(
            ud, text="将 DLL / ZIP / 7Z / RAR 放入“用户MOD”目录后点击上方“导入自有 MOD”。", bg=SURFACE, fg=MUTED, anchor="w", font=font_spec("caption", dpi=dpi, scale=scale)
        )
        self.user_detail_meta.pack(fill="x", pady=(3, 0))
        self.user_detail_precheck = tk.Label(
            ud, text="", bg=SURFACE, fg=AMBER, anchor="w", justify="left", font=font_spec("caption_bold", dpi=dpi, scale=scale)
        )
        self.user_detail_precheck.bind(
            "<Configure>", lambda e: e.widget.configure(wraplength=max(160, e.width - 6))
        )
        uact = tk.Frame(ud, bg=SURFACE)
        uact.pack(fill="x", pady=(8, 0))
        self.user_btn_remove = ActionButton(
            uact,
            "卸载",
            lambda: self._user_selected_id and self._uninstall_mod(self._user_selected_id),
            variant="danger",
            dpi=dpi,
            scale=scale,
        )
        self.user_btn_remove.pack(side="right")
        self.user_btn_reinstall = ActionButton(
            uact,
            "重新安装",
            lambda: self._user_selected_id and self._install_mod(self._user_selected_id),
            variant="secondary",
            dpi=dpi,
            scale=scale,
        )
        self.user_btn_primary = ActionButton(
            uact,
            "一键安装",
            lambda: self._user_selected_id and self._run_primary_mod_action(self._user_selected_id, "user"),
            variant="primary",
            dpi=dpi,
            scale=scale,
        )
        self.user_btn_primary.pack(side="right", padx=(0, px(6, dpi, scale)))

        # User MODs Treeview
        tree_wrap = tk.Frame(frame, bg=SURFACE, highlightthickness=1, highlightbackground=BORDER, padx=2, pady=2)
        self._user_tree_wrap = tree_wrap
        tree_wrap.pack(fill="both", expand=True)
        self.user_tree = ttk.Treeview(
            tree_wrap,
            columns=("version", "author", "check", "status"),
            show="tree headings",
            style="Toolbox.Treeview",
            selectmode="browse",
            height=5,
        )
        self.user_tree.heading("#0", text="自有 MOD 名称")
        self.user_tree.heading("version", text="版本")
        self.user_tree.heading("author", text="作者")
        self.user_tree.heading("check", text="静态检查")
        self.user_tree.heading("status", text="状态")
        for col in ("version", "author", "check", "status"):
            self.user_tree.column(col, anchor="center", stretch=False)
        self.user_tree.column("#0", anchor="w", stretch=False)
        scroll = ttk.Scrollbar(
            tree_wrap, orient="vertical", command=self.user_tree.yview, style="Toolbox.Vertical.TScrollbar"
        )
        self.user_tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.user_tree.pack(side="left", fill="both", expand=True)
        self.user_tree.bind("<<TreeviewSelect>>", self._on_user_selected)
        self.user_tree.bind("<Double-1>", self._on_user_double_click)
        self.user_tree.bind("<Configure>", self._resize_user_columns)
        return frame

    def _resize_user_columns(self, event: Any = None) -> None:
        if not hasattr(self, "user_tree"):
            return
        try:
            avail = int(event.width) - 4 if event is not None else max(300, int(self.user_tree.winfo_width()) - 4)
        except tk.TclError:
            return
        widths = clamped_library_column_widths(avail, compact=self._compact, scale=self._scale, dpi=self._dpi)
        if self._compact or widths["compat"] == 0:
            self.user_tree.configure(displaycolumns=("version", "author", "status"))
            self.user_tree.column("#0", width=widths["name"], minwidth=60)
            self.user_tree.column("version", width=widths["version"], minwidth=40)
            self.user_tree.column("author", width=widths["author"], minwidth=54)
            self.user_tree.column("status", width=widths["status"], minwidth=54)
        else:
            check_w = widths["compat"] + widths["hotkey"]
            self.user_tree.configure(displaycolumns=("version", "author", "check", "status"))
            self.user_tree.column("#0", width=widths["name"], minwidth=60)
            self.user_tree.column("version", width=widths["version"], minwidth=40)
            self.user_tree.column("author", width=widths["author"], minwidth=54)
            self.user_tree.column("check", width=check_w, minwidth=80)
            self.user_tree.column("status", width=widths["status"], minwidth=54)

    def _precheck_warnings_for_user_mod(self, descriptor: ModDescriptor) -> tuple[str, ...]:
        cached = self._user_precheck_cache.get(descriptor.mod_id)
        if cached is not None:
            return cached
        notes: list[str] = []
        # Check duplicate GUID conflicts against installed plugins
        if hasattr(self.mod_manager, "find_guid_conflicts_for_mod"):
            try:
                guid_conflicts = self.mod_manager.find_guid_conflicts_for_mod(descriptor.mod_id)
                for guid, path in guid_conflicts:
                    notes.append(f"重复插件 GUID ({guid})：与已安装 {path.name} 冲突")
            except Exception:
                pass
        # Static precheck on bundled user DLL payload
        src = self.mod_manager.bundled_source(descriptor.mod_id)
        if src is not None:
            dll_path: Path | None = None
            if src.is_file() and src.suffix.casefold() == ".dll":
                dll_path = src
            elif src.is_dir():
                for candidate in src.rglob("*.dll"):
                    if candidate.name.casefold() == descriptor.operation.expected_filename.casefold():
                        dll_path = candidate
                        break
            if dll_path is not None and dll_path.is_file():
                try:
                    pre = static_precheck_dll(dll_path.read_bytes())
                    if getattr(pre, "is_mono_bepinex5", False):
                        notes.append("检测到 BepInEx 5 Mono 插件，无法在 IL2CPP 环境下加载")
                    for w in getattr(pre, "warnings", ()):
                        notes.append(str(w))
                except Exception:
                    pass
        result = tuple(dict.fromkeys(notes))
        self._user_precheck_cache[descriptor.mod_id] = result
        return result

    def _populate_user_tree(self) -> None:
        # Show recoverable warning banner if UserModRegistry quarantined a corrupt catalog
        warnings = tuple(getattr(self.user_mod_registry, "last_load_warnings", ()) or ())
        if warnings:
            self.user_warning_label.configure(text="⚠ " + "；".join(warnings))
            if not self.user_warning_banner.winfo_manager():
                self.user_warning_banner.pack(
                    fill="x",
                    pady=(0, px(8, self._dpi, self._scale)),
                    before=self._user_tree_wrap,
                )
        elif self.user_warning_banner.winfo_manager():
            self.user_warning_banner.pack_forget()

        user_entries = [e for e in self.mod_manager.catalog.entries if classify_mod_origin(e) == "user"]
        selected = self._user_selected_id
        for iid in self.user_tree.get_children(""):
            self.user_tree.delete(iid)
        self._user_visible_ids = []
        for desc in user_entries:
            st = self._status_cache.get(desc.mod_id)
            st_label, _st_kind = self._mod_status_badge(desc, st)
            author = normalize_display_author(desc.display.author)
            pre_warns = self._precheck_warnings_for_user_mod(desc)
            check_text = f"⚠ {len(pre_warns)} 项提示" if pre_warns else "通过"
            self.user_tree.insert(
                "",
                "end",
                iid=desc.mod_id,
                text=desc.display.name,
                values=(desc.display.version, author, check_text, st_label),
            )
            self._user_visible_ids.append(desc.mod_id)

        self.user_count_label.configure(text=f"{len(self._user_visible_ids)} 项自有 MOD")
        if selected not in self._user_visible_ids:
            selected = self._user_visible_ids[0] if self._user_visible_ids else None
        self._user_selected_id = selected
        if selected is not None:
            self.user_tree.selection_set(selected)
            self.user_tree.focus(selected)
        self._update_user_detail()

    def _on_user_selected(self, _event: Any = None) -> None:
        sel = self.user_tree.selection()
        self._user_selected_id = sel[0] if sel else None
        self._update_user_detail()

    def _on_user_double_click(self, event: Any) -> None:
        region = self.user_tree.identify_region(event.x, event.y)
        if region not in {"tree", "cell"}:
            return
        row_id = self.user_tree.identify_row(event.y)
        if not row_id:
            return
        self._user_selected_id = row_id
        self.user_tree.selection_set(row_id)
        self._update_user_detail()
        self._run_primary_mod_action(row_id, "user")

    def _update_user_detail(self) -> None:
        mod_id = self._user_selected_id
        self.user_detail_precheck.pack_forget()
        if mod_id is None:
            self.user_detail_title.configure(text="尚未导入自有 MOD")
            self.user_detail_status.set_status("—", "neutral")
            self.user_detail_meta.configure(
                text="将第三方 DLL / ZIP / 7Z / RAR 放入“用户MOD”目录后点击上方“导入自有 MOD”。"
            )
            self.user_btn_primary.configure(state="disabled")
            self.user_btn_reinstall.pack_forget()
            self.user_btn_remove.configure(state="disabled")
            return

        desc = self.mod_manager.descriptor(mod_id)
        st = self._status_cache.get(mod_id) or self.mod_manager.status(mod_id)
        st_label, st_kind = self._mod_status_badge(desc, st)
        self.user_detail_title.configure(text=f"{desc.display.name}  v{desc.display.version}")
        self.user_detail_status.set_status(st_label, st_kind)
        author = normalize_display_author(desc.display.author)
        self.user_detail_meta.configure(text=f"作者：{author}  ·  {desc.display.summary}")

        pre_warns = self._precheck_warnings_for_user_mod(desc)
        if pre_warns:
            self.user_detail_precheck.configure(text="静态预检提示：" + "；".join(pre_warns))
            self.user_detail_precheck.pack(fill="x", pady=(4, 0))

        is_bundled = self.mod_manager.bundled_source(mod_id) is not None
        plan = detail_action_plan(desc, st, busy=self._busy, source_bundled=is_bundled)
        self.user_btn_remove.configure(
            text=plan["remove_label"], state="normal" if plan["remove_enabled"] else "disabled"
        )
        self.user_btn_reinstall.pack_forget()
        self.user_btn_primary.pack_forget()
        if plan["reinstall_visible"]:
            self.user_btn_reinstall.configure(
                text=plan["reinstall_label"],
                state="normal" if plan["reinstall_enabled"] else "disabled",
            )
            self.user_btn_reinstall.pack(side="right", padx=(0, px(6, self._dpi, self._scale)))
        if plan["primary_kind"] is not None:
            self.user_btn_primary.set_variant(plan["primary_variant"])
            self.user_btn_primary.configure(
                text=plan["primary_label"],
                state="normal" if plan["primary_enabled"] else "disabled",
            )
            self.user_btn_primary.pack(side="right", padx=(0, px(6, self._dpi, self._scale)))

    # ------------------------------------------------------------------
    # MOD actions (install / dependencies / open panel / uninstall)
    # ------------------------------------------------------------------

    def _launch_or_open_mod(self, mod_id: str, kind: str) -> None:
        desc = self.mod_manager.descriptor(mod_id)
        try:
            if self.on_open_mod_panel is not None:
                self.on_open_mod_panel(mod_id)
            elif kind == "launch":
                self.mod_manager.launch(mod_id)
        except Exception as error:
            msg = self._friendly_mod_error(error)
            self._set_library_feedback(mod_id, f"启动失败：{msg}", RED)
            messagebox.showerror("启动失败", msg, parent=self.winfo_toplevel())
            return
        if kind == "launch":
            self._emit_status(f"已触发启动「{desc.display.name}」。")

    def _run_primary_mod_action(self, mod_id: str, _origin: str) -> None:
        if self._busy:
            self._set_library_feedback(mod_id, "正在执行上一项操作，请稍候…", AMBER)
            self._emit_status("正在执行上一项操作，请稍候…")
            return
        desc = self.mod_manager.descriptor(mod_id)
        try:
            st = self.mod_manager.status(mod_id)
            self._status_cache[mod_id] = st
        except Exception:
            st = self._status_cache.get(mod_id)
        is_bundled = self.mod_manager.bundled_source(mod_id) is not None
        plan = detail_action_plan(
            desc,
            st,
            busy=self._busy,
            source_bundled=is_bundled,
            has_workshop_redirect=self.on_open_soulstone_workshop is not None,
        )
        kind = plan["primary_kind"]
        if kind is None or not plan["primary_enabled"]:
            return
        if kind == "open_workshop":
            if self.on_open_soulstone_workshop is not None:
                try:
                    self.on_open_soulstone_workshop()
                except Exception as error:
                    msg = self._friendly_mod_error(error)
                    self._set_library_feedback(mod_id, f"无法打开灵魂石工坊：{msg}", RED)
                    messagebox.showerror("无法跳转", msg, parent=self.winfo_toplevel())
            return
        if kind == "install":
            self._install_mod(mod_id)
        elif kind in {"open_panel", "launch"}:
            self._launch_or_open_mod(mod_id, kind)

    def _prompt_unbundled_source(self, desc: ModDescriptor, *, is_dependency: bool = False) -> Path | None:
        """Explain why a file is needed before opening the Windows file picker (never pop abruptly!)."""
        op = desc.operation
        if not is_dependency:
            if op.launchable:
                title = "未内置该工具"
                body = (
                    f"当前安装包未内置「{desc.display.name} v{desc.display.version}」。\n\n"
                    "请下载群分享完整版直接一键配置，\n"
                    f"或点「是」手动选择已下载的 .exe 程序（{op.expected_filename}）或扩展包 .zip 文件。"
                )
            else:
                title = "未内置该 MOD 文件"
                body = (
                    f"当前安装包未内置「{desc.display.name} v{desc.display.version}」。\n\n"
                    "请下载群分享完整版，\n"
                    f"或点「是」手动选择已下载的 {op.expected_filename} 或对应压缩包（.zip / .7z / .rar）。"
                )
            if not messagebox.askyesno(title, body, parent=self.winfo_toplevel()):
                action_word = "安装" if op.is_game_plugin else "配置"
                cancel_msg = f"已取消{action_word}「{desc.display.name}」。"
                self._set_library_feedback(desc.mod_id, cancel_msg, MUTED)
                self._emit_status(cancel_msg)
                return None

        picker_title = (
            f"选择前置核心 {desc.display.name} {desc.display.version}"
            if is_dependency
            else f"选择 {desc.display.name} {desc.display.version}"
        )
        chosen = filedialog.askopenfilename(
            parent=self.winfo_toplevel(),
            title=picker_title,
            filetypes=file_picker_filetypes(op),
        )
        if not chosen:
            if not is_dependency:
                action_word = "安装" if op.is_game_plugin else "配置"
                cancel_msg = f"未选择文件，已取消{action_word}「{desc.display.name}」。"
                self._set_library_feedback(desc.mod_id, cancel_msg, MUTED)
                self._emit_status(cancel_msg)
            return None
        return Path(chosen)

    def _install_mod(self, mod_id: str) -> None:
        if self._busy:
            self._set_library_feedback(mod_id, "正在执行上一项操作，请稍候…", AMBER)
            return
        desc = self.mod_manager.descriptor(mod_id)
        # Keep explicit_source=None for bundled MODs so ModManager resolves target & prerequisites cleanly
        bundled_src = self.mod_manager.bundled_source(mod_id)
        explicit_source: Path | None = None
        if bundled_src is None:
            explicit_source = self._prompt_unbundled_source(desc, is_dependency=False)
            if explicit_source is None:
                return

        install_deps = False
        dep_explicit_sources: list[tuple[str, Path]] = []
        missing = (
            self.mod_manager.missing_dependencies(mod_id)
            if hasattr(self.mod_manager, "missing_dependencies")
            else ()
        )
        if missing:
            dep_names = "、".join(d.display.name for d in missing)
            if not messagebox.askyesno(
                "同时安装前置核心",
                f"「{desc.display.name}」需要先安装前置核心：{dep_names}。\n\n是否一并安装？",
                parent=self.winfo_toplevel(),
            ):
                return
            install_deps = True
            plan_entries = (
                [
                    d
                    for d in self.mod_manager.install_plan(mod_id)
                    if d.mod_id != mod_id and not self.mod_manager.status(d.mod_id).installed
                ]
                if hasattr(self.mod_manager, "install_plan")
                else list(missing)
            )
            for dep in plan_entries:
                if self.mod_manager.bundled_source(dep.mod_id) is None:
                    dep_chosen = self._prompt_unbundled_source(dep, is_dependency=True)
                    if dep_chosen is None:
                        return
                    dep_explicit_sources.append((dep.mod_id, dep_chosen))
        elif desc.operation.is_game_plugin:
            if not messagebox.askyesno(
                "安装游戏插件",
                f"将「{desc.display.name}」安装到游戏插件目录。\n\n安装后需重启游戏生效，是否继续？",
                parent=self.winfo_toplevel(),
            ):
                return

        if desc.operation.is_game_plugin and self.on_ensure_runtime is not None:
            if not self.on_ensure_runtime():
                return

        self._busy = True
        busy_msg = (
            f"正在安装并校验「{desc.display.name}」，请稍候…"
            if desc.operation.is_game_plugin
            else f"正在配置并校验「{desc.display.name}」，请稍候…"
        )
        self._lib_feedback = (mod_id, busy_msg, AMBER)
        self._emit_status(busy_msg)
        self._update_library_detail()
        self._update_user_detail()

        def worker() -> None:
            try:
                for dep_id, dep_path in dep_explicit_sources:
                    self.mod_manager.install(
                        dep_id,
                        dep_path,
                        install_dependencies=True,
                        require_dependencies=True,
                    )
                if install_deps:
                    self.mod_manager.install(
                        mod_id,
                        explicit_source,
                        install_dependencies=True,
                        require_dependencies=True,
                    )
                else:
                    self.mod_manager.install(
                        mod_id,
                        explicit_source,
                        require_dependencies=True,
                    )
                if hasattr(self.mod_manager, "missing_dependencies"):
                    still_missing = self.mod_manager.missing_dependencies(mod_id)
                    if still_missing:
                        raise ModDependencyError(tuple(item.mod_id for item in still_missing))
                if not self.mod_manager.status(mod_id).installed:
                    raise ModManagerError(f"「{desc.display.name}」安装后校验未通过。")
            except Exception as error:
                self._mod_op_queue.put(("install", mod_id, False, self._friendly_mod_error(error)))
            else:
                if desc.operation.launchable:
                    done_msg = f"「{desc.display.name}」已配置就绪，点击「启动工具」即可运行。"
                elif install_deps:
                    done_msg = f"「{desc.display.name}」及前置核心已安装。"
                else:
                    done_msg = f"「{desc.display.name}」已安装。"
                self._mod_op_queue.put(("install", mod_id, True, done_msg))

        threading.Thread(target=worker, name="LC2ModCenterInstall", daemon=True).start()

    def _uninstall_mod(self, mod_id: str) -> None:
        if self._busy:
            return
        desc = self.mod_manager.descriptor(mod_id)
        is_plugin = desc.operation.is_game_plugin
        warnings = (
            self.mod_manager.uninstall_warnings(mod_id)
            if hasattr(self.mod_manager, "uninstall_warnings")
            else ()
        )
        prompt = f"确定卸载「{desc.display.name}」吗？" if is_plugin else f"确定删除「{desc.display.name}」的本地副本吗？"
        if warnings:
            prompt = "\n".join(warnings) + "\n\n" + prompt
        if not messagebox.askyesno("卸载确认", prompt, parent=self.winfo_toplevel()):
            return
        try:
            self.mod_manager.uninstall(mod_id)
        except Exception as error:
            messagebox.showerror("卸载失败", self._friendly_mod_error(error), parent=self.winfo_toplevel())
            return
        done_msg = f"已卸载「{desc.display.name}」。" if is_plugin else f"已删除「{desc.display.name}」的本地副本。"
        self._lib_feedback = (mod_id, done_msg, MUTED)
        self._refresh_mod_statuses_sync()
        self._refresh_tab_badges()
        self._populate_library_tree()
        self._populate_user_tree()
        self._emit_status(done_msg)
        if self.on_after_mod_change is not None:
            self.on_after_mod_change()

    def _handle_import_user_mod(self) -> None:
        if self.on_import_user_mod is not None:
            self.on_import_user_mod()

    def _handle_open_user_dir(self) -> None:
        if self.on_open_user_mod_dir is not None:
            self.on_open_user_mod_dir()

    def _handle_format_help(self) -> None:
        if self.on_show_format_help is not None:
            self.on_show_format_help()

    # ------------------------------------------------------------------
    # Status helpers & background polling
    # ------------------------------------------------------------------

    @staticmethod
    def _mod_status_badge(descriptor: Any, status: ModStatus | None) -> tuple[str, str]:
        if status is None:
            return ("待查看", "neutral")
        is_plugin = bool(getattr(descriptor.operation, "is_game_plugin", True))
        if status.state == "installed":
            return ("已安装" if is_plugin else "已配置", "ok")
        if status.state == "integrity_error":
            return ("校验异常", "error")
        if status.state == "game_not_configured":
            return ("未定位游戏", "neutral")
        return ("未安装" if is_plugin else "未配置", "neutral")

    @staticmethod
    def _friendly_mod_error(error: Exception) -> str:
        if isinstance(error, ModGameRunning):
            return str(error)
        if isinstance(error, ModDependencyError):
            return f"缺少前置核心 MOD：{'、'.join(error.missing)}。"
        if isinstance(error, ModConflictError):
            return f"检测到插件冲突：{'、'.join(error.conflicts)}。请先卸载冲突项。"
        if isinstance(error, ModIntegrityError):
            return f"文件校验未通过（{error.code}）：请确认所选版本与目录一致。"
        if isinstance(error, ModGamePathRequired):
            return "未定位 LostCastle2.exe，请先在设置中指定游戏路径。"
        if isinstance(error, ModSourceRequired):
            return "缺少可安装的原文件，请重新选择对应的 MOD 文件。"
        if isinstance(error, (ModManagerError, OSError)):
            return str(error)
        return f"操作失败：{type(error).__name__}"

    def _refresh_mod_statuses_sync(self) -> None:
        statuses: dict[str, ModStatus] = {}
        for entry in self.mod_manager.catalog.entries:
            try:
                statuses[entry.mod_id] = self.mod_manager.status(entry.mod_id)
            except Exception:
                pass
        self._status_cache = statuses

    def _refresh_tab_badges(self) -> None:
        builtin_on = 0
        if self.feature_service is not None and hasattr(self.feature_service, "builtin_modules"):
            try:
                mods = self.feature_service.builtin_modules()
                builtin_on = sum(1 for cfg in mods.values() if isinstance(cfg, dict) and cfg.get("enabled"))
            except Exception:
                pass
        user_ids = self._user_mod_id_set()
        scope_entries = self._library_scope_entries()
        lib_total = len(scope_entries)
        lib_installed = sum(
            1
            for e in scope_entries
            if getattr(self._status_cache.get(e.mod_id), "installed", False)
        )
        labels = {
            "builtin": f"内置模块 ({builtin_on}/5 开)",
            "library": f"精选 MOD 库 ({lib_installed}/{lib_total})",
            "user": f"自有 MOD ({len(user_ids)})",
        }
        if hasattr(self.tier_tabs, "buttons") and set(self.tier_tabs.buttons) == set(labels):
            for key, text in labels.items():
                self.tier_tabs.buttons[key].configure(text=text)
        else:
            self.tier_tabs.set_options(tuple(labels.items()), selected=self._active_tab)

    def _emit_status(self, message: str) -> None:
        if self.on_status_message is not None:
            try:
                self.on_status_message(message)
            except Exception:
                pass

    def _schedule_poll(self) -> None:
        if self._destroying:
            return
        try:
            self._poll_job = self.after(150, self._poll_queues)
        except tk.TclError:
            self._poll_job = None

    def _poll_queues(self) -> None:
        if self._destroying:
            return
        try:
            while True:
                item = self._diag_queue.get_nowait()
                self._diag_inflight = False
                if isinstance(item, EnvironmentDiagnosis):
                    self._apply_diagnosis(item)
                else:
                    self.health_pill.set_status("● 体检异常", "error")
                    self.health_summary.configure(text=str(item), fg=RED)
        except queue.Empty:
            pass

        try:
            while True:
                op, op_mod_id, ok, msg = self._mod_op_queue.get_nowait()
                self._busy = False
                self._lib_feedback = (op_mod_id, msg, GREEN if ok else RED)
                self._refresh_mod_statuses_sync()
                self._refresh_tab_badges()
                self._populate_library_tree()
                self._populate_user_tree()
                self._emit_status(msg)
                if ok:
                    if self.on_after_mod_change is not None:
                        self.on_after_mod_change()
                    if op == "install":
                        try:
                            done_desc = self.mod_manager.descriptor(op_mod_id)
                        except Exception:
                            done_desc = None
                        if done_desc is not None and getattr(done_desc.operation, "launchable", False):
                            if messagebox.askyesno(
                                "配置完成",
                                f"「{done_desc.display.name}」已配置完成并校验通过。\n\n是否立即启动工具？",
                                parent=self.winfo_toplevel(),
                            ):
                                self._launch_or_open_mod(op_mod_id, "launch")
                else:
                    messagebox.showerror("操作失败", msg, parent=self.winfo_toplevel())
        except queue.Empty:
            pass

        self._schedule_poll()


__all__ = [
    "ModCenterView",
    "clamped_library_column_widths",
    "normalize_display_author",
    "classify_mod_origin",
    "compat_badge_info",
    "detail_action_plan",
    "file_picker_filetypes",
    "is_retired_soulstone_trainer",
    "sort_library_entries_grouped",
]
