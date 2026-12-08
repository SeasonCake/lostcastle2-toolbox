from __future__ import annotations

from dataclasses import asdict, dataclass
import inspect
import os
from pathlib import Path
import queue
import re
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from tkinter import filedialog, messagebox, ttk
from typing import Any, Callable, Iterable, Mapping, Protocol
import webbrowser

from .combat_aggregator import CombatAggregator, CombatSnapshot
from .combat_archive import CombatArchiveError, CombatDiagnosticsController
from .combat_transport import CombatEventPump
from .game_features import GameFeatureError, GameFeatureService
from .macro_model import MacroProfile
from .mod_categories import MOD_CATEGORIES, filter_mods, mod_category
from .mod_inspector import ModDraft, ModInspectionError, ModPackageInspector
from .mod_manager import (
    ModConflictError,
    ModDescriptor,
    ModGamePathRequired,
    ModGameRunning,
    ModIntegrityError,
    ModManager,
    ModManagerError,
)
from .support_diagnostics import SupportDiagnostics, SupportExport
from .ui_theme import (
    ACCENT,
    ACCENT_HOVER,
    ACCENT_SOFT,
    ACCENT_SOFT_HOVER,
    ACCENT_SOFT_TEXT,
    ACCENT_TEXT,
    AMBER,
    AMBER_BG,
    AMBER_BORDER,
    BG,
    BLUE,
    BLUE_BG,
    BORDER,
    BORDER_STRONG,
    FONT_FAMILY,
    FONT_NUMERIC,
    GOLD,
    GOLD_BG,
    GREEN,
    GREEN_BG,
    HUD_DARK_ACCENT,
    HUD_DARK_AMBER,
    HUD_DARK_BG,
    HUD_DARK_BLUE,
    HUD_DARK_BORDER,
    HUD_DARK_GREEN,
    HUD_DARK_MUTED,
    HUD_DARK_RED,
    HUD_DARK_SELECTION,
    HUD_DARK_SURFACE,
    HUD_DARK_SURFACE_ALT,
    HUD_DARK_TEXT,
    MUTED,
    RED,
    RED_BG,
    SELECTION,
    SIDEBAR,
    SIDEBAR_HOVER,
    SURFACE,
    SURFACE_ALT,
    TEXT,
    TEXT_SECONDARY,
    UNKNOWN_AUTHOR_LABEL,
    configure_ttk_styles,
    dpi_scale,
    font_spec,
    get_cached_font,
    measure_text,
    px,
    theme_dict,
    truncate_text,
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
    VitalMeter,
    bind_ellipsis_label,
    center_window_over,
    responsive_pair,
    tk_geometry,
)
from .user_mod_registry import UserModRegistry, UserModRegistryError, draft_fingerprint
from .windows_windowing import (
    clamp_to_nearest_work_area,
    move_tk_window_no_activate,
    nearest_monitor_work_area,
    place_tk_window,
    prepare_tk_overlay,
    show_tk_window_no_activate,
    tk_window_is_visible,
    window_dpi,
)


HUD_TRANSPARENT = "#010203"
TOOLBOX_AUTHOR = "加菲_barista"
TOOLBOX_REPOSITORY_URL = "https://github.com/SeasonCake/lostcastle2-toolbox"
TOOLBOX_BILIBILI_URL = "https://space.bilibili.com/88048665?"
HUD_LEFT_MOD_CLEARANCE = 500
MAX_PARTY_MEMBERS = 16
HUD_TEAMMATES_PER_COLUMN = 3
MAX_HUD_TEAMMATES = MAX_PARTY_MEMBERS - 1
SUPPORT_LABEL = "支持我们"
SUPPORT_TITLE = "一起为热爱投喂猫罐头"
SUPPORT_NOTE = (
    "我们都是因为喜欢《失落城堡2》聚在这里。愿意支持加菲、顺便催催更新的话，"
    "可以自愿投喂一点猫罐头。"
)
SUPPORT_QR_FILENAME = "微信赞助码.png"
TAKEN_DAMAGE_LABEL = "受击承伤"
COMBAT_ROUNDING_HINT = "法力按底层小数累计，界面最终取整；与逐次整数相加可能有少量差异。"

TOOLBOX_WINDOW_PRESETS = {
    "compact": (840, 650),
    "standard": (1000, 720),
    "spacious": (1280, 900),
}
TOOLBOX_UI_SCALES = {
    "compact": 0.9,
    "standard": 1.0,
    "spacious": 1.15,
}
DEFAULT_TOOLBOX_WINDOW_PRESET = "spacious"

MODE_SHORT_LABELS = {
    "once": "单次",
    "hold_repeat": "按住循环",
    "toggle_repeat": "开关循环",
}

COLOR_PRESET_LABELS: dict[str, str] = {
    "soft_mist": "柔雾",
    "ice_blue": "冰蓝",
    "mint": "薄荷",
    "warm_sand": "暖砂",
    "berry": "莓紫",
    "classic": "经典",
}


def color_preset_label(preset_id: str) -> str:
    key = str(preset_id or "").strip()
    return COLOR_PRESET_LABELS.get(key, key)

DEFAULT_WORKBENCH_BLOCKS: tuple[str, ...] = (
    "runtime_health",
    "builtin_modules",
    "combat_overview",
    "camp_quick",
)
ALL_WORKBENCH_BLOCKS: tuple[tuple[str, str, str], ...] = (
    ("runtime_health", "运行环境健康", "查看 BepInEx / Unity 引擎状态并一键体检修复"),
    ("builtin_modules", "内置模块快捷开关", "快速切换 5 项工具箱自研内置模块"),
    ("combat_overview", "实时战斗概览", "查看伤害、秒伤与承伤，一键弹出战斗 HUD"),
    ("camp_quick", "队伍与配装快捷入口", "快速进入队伍状态、配装助手与队伍小窗"),
    ("input_quick", "键位与宏快捷控制", "查看按键悬浮窗与按键宏状态，一键切换"),
)
WORKBENCH_BLOCK_META: dict[str, tuple[str, str]] = {
    block_id: (title, desc) for block_id, title, desc in ALL_WORKBENCH_BLOCKS
}
BUILTIN_MODULE_SPECS: tuple[tuple[str, str, str, bool], ...] = (
    ("enemy_hp_bars", "头顶血条", "默认推荐", True),
    ("frame_boost", "帧率优化", "可选", False),
    ("summon_hp_overlay", "召唤物血量", "可选", False),
    ("camera_zoom", "视距缩放", "可选", False),
    ("cinema_mode", "电影模式", "可选", False),
)
SIDEBAR_GROUP_TITLES: tuple[tuple[str, str], ...] = (
    ("mods_env", "MOD 与环境"),
    ("camp_team", "营地与队伍"),
    ("combat_input", "战斗与输入"),
    ("settings_help", "设置与帮助"),
)
HUD_OPACITY_PRESETS: tuple[tuple[str, str, float], ...] = (
    ("75", "75%", 0.75),
    ("88", "88%", 0.88),
    ("100", "100%", 1.0),
)
_RELEASE_NOTE_RE = re.compile(r"LC2_([0-9]+(?:\.[0-9]+)*)_RELEASE_NOTES\.zh-CN\.md$", re.IGNORECASE)
_UPDATE_GUIDE_RE = re.compile(r"^([0-9]+(?:\.[0-9]+)+)更新说明\.txt$")


def toolbox_author_label() -> str:
    return f"作者：{TOOLBOX_AUTHOR}"


def normalize_workbench_blocks(raw: Any) -> list[str]:
    """Validate persisted workbench card order without breaking unknown or empty configs."""
    valid = set(WORKBENCH_BLOCK_META)
    if not isinstance(raw, (list, tuple)):
        return list(DEFAULT_WORKBENCH_BLOCKS)
    result: list[str] = []
    for item in raw:
        key = str(item)
        if key in valid and key not in result:
            result.append(key)
    return result or list(DEFAULT_WORKBENCH_BLOCKS)


def discover_release_notes(resource_root: Path) -> list[tuple[str, Path]]:
    """Locate newest user update guide (*更新说明.txt) and docs release notes sorted newest-first."""
    entries: list[tuple[str, Path]] = []
    seen: set[Path] = set()
    guides_by_ver: dict[tuple[int, ...], tuple[str, Path]] = {}
    for guide_dir in (resource_root, resource_root / "package_assets"):
        if not guide_dir.is_dir():
            continue
        try:
            for item in guide_dir.iterdir():
                if not item.is_file():
                    continue
                match = _UPDATE_GUIDE_RE.match(item.name)
                if not match:
                    continue
                ver_str = match.group(1)
                ver_tuple = tuple(int(part) for part in ver_str.split("."))
                if ver_tuple in guides_by_ver:
                    continue
                try:
                    resolved = item.resolve()
                except OSError:
                    continue
                guides_by_ver[ver_tuple] = (f"v{ver_str} 更新说明", resolved)
        except OSError:
            continue
    if guides_by_ver:
        newest_ver = max(guides_by_ver)
        title, resolved = guides_by_ver[newest_ver]
        seen.add(resolved)
        entries.append((title, resolved))

    docs_dir = resource_root / "docs"
    versioned: list[tuple[tuple[int, ...], str, Path]] = []
    if docs_dir.is_dir():
        try:
            for item in docs_dir.iterdir():
                if not item.is_file():
                    continue
                match = _RELEASE_NOTE_RE.search(item.name)
                if not match:
                    continue
                ver_str = match.group(1)
                ver_tuple = tuple(int(part) for part in ver_str.split("."))
                resolved = item.resolve()
                if resolved not in seen:
                    seen.add(resolved)
                    versioned.append((ver_tuple, f"v{ver_str} 发布记录", resolved))
        except OSError:
            pass
    versioned.sort(key=lambda item: item[0], reverse=True)
    for _ver_tuple, title, path in versioned:
        entries.append((title, path))
    return entries


def combat_hud_initial_position(
    screen_width: int,
    screen_height: int,
    hud_width: int,
    hud_height: int,
    *,
    ui_scale: float = 1.0,
) -> tuple[int, int]:
    """Return a visible top-left first-run position in Tk screen coordinates."""

    margin = max(10, round(16 * min(1.25, max(0.85, float(ui_scale)))))
    maximum_x = max(0, int(screen_width) - int(hud_width) - margin)
    return (
        min(max(margin, HUD_LEFT_MOD_CLEARANCE), maximum_x),
        min(margin, max(0, int(screen_height) - int(hud_height))),
    )


def mod_tree_column_widths(available_width: int, *, text_scale: float = 1.0) -> dict[str, int]:
    """Allocate readable MOD columns without letting author/version run together."""

    scale = max(1.0, float(text_scale))
    total = max(round(420 * scale), int(available_width))
    version = round(76 * scale)
    status = round(82 * scale)
    author = min(round(220 * scale), max(round(136 * scale), round(total * 0.24)))
    name = max(round(126 * scale), total - version - author - status)
    return {
        "name": name,
        "version": version,
        "author": author,
        "status": status,
    }


def macro_tree_column_widths(
    available_width: int,
    *,
    dpi: int | float = 96,
    scale: float = 1.0,
) -> dict[str, int]:
    """Allocate DPI-scaled macro list columns so 状态 and 运行方式 never clip."""
    factor = dpi_scale(dpi) * max(0.9, float(scale))
    enabled = max(72, round(86 * factor))
    trigger = max(120, round(148 * factor))
    mode = max(96, round(112 * factor))
    steps = max(56, round(66 * factor))
    minimum_total = enabled + trigger + mode + steps + max(130, round(160 * factor))
    total = max(minimum_total, int(available_width))
    name = max(130, total - enabled - trigger - mode - steps)
    return {
        "enabled": enabled,
        "name": name,
        "trigger": trigger,
        "mode": mode,
        "steps": steps,
    }


@dataclass(frozen=True)
class ModLaunchAction:
    kind: str
    label: str
    enabled: bool


def mod_launch_action(
    operation: Any,
    *,
    installed: bool,
    busy: bool,
    game_process_id: int | None,
    game_started_ns: int | None,
    installed_mtime_ns: int | None,
) -> ModLaunchAction:
    if operation.launchable:
        return ModLaunchAction("launch_external", "启动", installed and not busy)
    if not operation.has_game_panel:
        return ModLaunchAction("launch_game", "启动游戏", installed and not busy)
    if not installed:
        return ModLaunchAction("install_required", "打开 MOD 面板", not busy)
    if game_process_id is None:
        return ModLaunchAction("launch_game", "启动游戏", not busy)
    if (
        game_started_ns is None
        or installed_mtime_ns is None
        or installed_mtime_ns >= game_started_ns
    ):
        return ModLaunchAction("restart_game", "需重启游戏", not busy)
    return ModLaunchAction("open_panel", "打开 MOD 面板", not busy)


def combat_state_label(state: str, *, compact: bool = False) -> str:
    labels = {
        "live": ("● 实时", "● 实时估算"),
        "connecting": ("● 连接中", "● 正在连接战斗桥接"),
        "stale": ("● 延迟", "● 战斗桥接响应延迟"),
        "error": ("● 重连中", "● 战斗数据异常，正在重连"),
        "ended": ("● 已结束", "● 本轮战斗已结束"),
        "disconnected": ("● 等待数据", "● 等待战斗桥接数据"),
    }
    short, full = labels.get(state, labels["disconnected"])
    return short if compact else full


def combat_state_color(state: str) -> str:
    if state == "live":
        return GREEN
    if state == "error":
        return RED
    if state == "stale":
        return GOLD
    return MUTED


@dataclass(frozen=True)
class CombatStatusPresentation:
    """Visible combat-data status without conflating transport and value basis."""

    kind: str
    label: str
    color: str
    explanation: str = ""

    @property
    def text(self) -> str:
        if not self.explanation:
            return self.label
        return f"{self.label} · {self.explanation}"


def combat_status_presentation(
    snapshot: CombatSnapshot,
    *,
    compact: bool = False,
) -> CombatStatusPresentation:
    """Map a snapshot to an honest, stable status for full and compact surfaces."""

    state = snapshot.connection_state
    degraded = bool(snapshot.diagnostic_warning)
    incomplete = bool(getattr(snapshot, "data_incomplete", False))
    official_complete = bool(
        snapshot.official_damage_complete
        and snapshot.official_boss_damage_complete
        and snapshot.official_taken_damage_complete
    )

    if state in {"connecting", "stale", "error", "disconnected"}:
        return CombatStatusPresentation(
            kind=state,
            label=("● 重连中" if compact else "● 正在恢复连接（本轮数据有缺口）")
            if incomplete
            else combat_state_label(state, compact=compact),
            color=GOLD if incomplete else combat_state_color(state),
        )

    if incomplete:
        return CombatStatusPresentation(
            kind="incomplete",
            label="● 数据有缺口" if compact else "● 本轮数据有缺口",
            color=GOLD,
            explanation=""
            if compact
            else (
                "结算值已更新，过程数据仅供参考"
                if official_complete
                else "已结束，已采集数据仅供参考"
                if state == "ended"
                else "继续采集中，累计值仅供参考"
            ),
        )

    if degraded and compact:
        return CombatStatusPresentation(kind="degraded", label="● 数据有缺口", color=GOLD)

    if official_complete:
        label = "● 官方" if compact else "● 官方结算"
        if degraded and not compact:
            label += "（有事件跳过）"
        return CombatStatusPresentation(
            kind="official",
            label=label,
            color=GREEN,
        )

    if state == "live":
        label = combat_state_label(state, compact=compact)
        if degraded and not compact:
            label += "（有事件跳过）"
        return CombatStatusPresentation(
            kind="estimate",
            label=label,
            color=GOLD if not compact else GREEN,
            explanation="" if compact else "结算可能校正",
        )

    if state == "ended":
        label = combat_state_label(state, compact=compact)
        if degraded and not compact:
            label += "（有事件跳过）"
        return CombatStatusPresentation(
            kind="ended",
            label=label,
            color=GOLD if degraded and not compact else MUTED,
            explanation="" if compact else "实时估算 · 结算可能校正",
        )

    return CombatStatusPresentation(
        kind="disconnected",
        label=combat_state_label("disconnected", compact=compact),
        color=MUTED,
    )


def clamp_main_window_size(
    width: int,
    height: int,
    *,
    screen_width: int,
    screen_height: int,
    tk_scaling: float,
) -> tuple[int, int]:
    minimum_width, minimum_height = main_window_min_size(tk_scaling)
    maximum_width = max(minimum_width, screen_width - 80)
    maximum_height = max(minimum_height, screen_height - 80)
    return (
        min(maximum_width, max(minimum_width, int(width))),
        min(maximum_height, max(minimum_height, int(height))),
    )


class KeyboardModule(Protocol):
    visible: bool
    selected_keys: list[str]
    display_mode: str
    color_preset: str
    ui_scale: float
    background_opacity: float
    click_through: bool
    key_only: bool
    game_process_id: int | None
    game_process_started_ns: int | None
    toolbox_window_size: tuple[int, int]
    toolbox_ui_scale: float
    hud_ui_scale: float

    def toggle_visible(self) -> None: ...

    def is_visible_on_desktop(self) -> bool: ...

    def open_settings(self) -> None: ...

    def set_ui_scale(self, value: float) -> None: ...

    def restore_interaction(self) -> None: ...

    def set_display_mode(self, mode: str) -> None: ...

    def set_toolbox_window_size(self, width: int, height: int) -> None: ...

    def set_toolbox_ui_scale(self, value: float) -> None: ...

    def set_hud_ui_scale(self, value: float) -> None: ...

    def open_game_panel_hotkey(self, hotkey: str) -> bool: ...


class MacroModule(Protocol):
    profiles: tuple[MacroProfile, ...]
    errors: list[str]

    def open_window(self) -> None: ...

    @property
    def controller(self) -> Any: ...


@dataclass(frozen=True)
class MacroRow:
    enabled_label: str
    name: str
    trigger: str
    mode: str
    steps: int
    description: str


def format_trigger(profile: MacroProfile) -> str:
    parts = (*profile.trigger.modifiers, profile.trigger.key)
    return " + ".join(parts)


def macro_rows(profiles: Iterable[MacroProfile]) -> tuple[MacroRow, ...]:
    rows: list[MacroRow] = []
    for profile in profiles:
        trigger = format_trigger(profile)
        mode = MODE_SHORT_LABELS.get(profile.trigger.mode, profile.trigger.mode)
        enabled = "已启用" if profile.enabled else "已停用"
        rows.append(
            MacroRow(
                enabled_label=enabled,
                name=profile.name,
                trigger=trigger,
                mode=mode,
                steps=len(profile.steps),
                description=(
                    f"{profile.name} · {enabled} · {trigger} · {mode} · "
                    f"{len(profile.steps)} 个步骤 · 最长 {profile.limits.max_runtime_ms} ms"
                ),
            )
        )
    return tuple(rows)


def ordered_keyboard_keys(
    items: Iterable[tuple[str, str, tuple[int, int, int, int]]]
) -> tuple[str, ...]:
    """Return labels in physical row/column order, independent of selection order."""

    return tuple(
        label
        for _key_id, label, _geometry in sorted(
            items,
            key=lambda item: (
                item[2][1],
                item[2][0],
                item[0],
            ),
        )
    )


def format_metric(value: float | int) -> str:
    numeric = float(value)
    if numeric.is_integer():
        return f"{int(numeric):,}"
    return f"{numeric:,.1f}".rstrip("0").rstrip(".")


def format_whole_metric(value: float | int) -> str:
    """Format player-visible resource values using the game's integer presentation."""

    numeric = max(0.0, float(value))
    return f"{int(numeric + 0.5):,}"


def format_room_area(room_index: int | None) -> str | None:
    if room_index is None:
        return None
    special = {
        0: "入口",
        99: "首领前区域",
        100: "BOSS 区域",
        101: "准备区",
    }
    return special.get(room_index, f"第 {room_index} 区")


def format_location_label(snapshot: CombatSnapshot) -> str:
    scenario = snapshot.current_scenario_label
    area = format_room_area(snapshot.current_room_index)
    if scenario and area:
        return f"{scenario} · {area}"
    if scenario:
        return scenario
    if area:
        return area
    return "尚未进入地图"


def format_stage_location(snapshot: CombatSnapshot) -> str:
    location = format_location_label(snapshot)
    if snapshot.current_stage_level is None or snapshot.current_stage_level <= 0:
        return location
    return f"第 {snapshot.current_stage_level} 阶段 · {location}"


def boss_damage_share(total_damage: float | int, boss_damage: float | int) -> float:
    """Return a safe 0..1 composition ratio for the HUD damage bar."""

    total = float(total_damage)
    if total <= 0:
        return 0.0
    return max(0.0, min(1.0, float(boss_damage) / total))


def combat_hud_size(
    tk_scaling: float,
    ui_scale: float = 1.0,
    *,
    player_count: int = 1,
    controls_row: bool = False,
) -> tuple[int, int]:
    """Keep the compact HUD readable when Windows uses high-DPI fonts."""

    high_dpi = max(0.0, min(1.0, float(tk_scaling) - 1.5))
    scale = min(1.25, max(0.85, float(ui_scale)))
    remote_players = max(0, min(MAX_HUD_TEAMMATES, int(player_count) - 1))
    teammate_columns = (
        (remote_players + HUD_TEAMMATES_PER_COLUMN - 1) // HUD_TEAMMATES_PER_COLUMN
    )
    teammate_column_width = round((230 + 20 * high_dpi) * scale)
    multiplayer = int(player_count) >= 2
    mid_dpi = max(0.0, min(0.5, float(tk_scaling) - 1.0))
    if multiplayer:
        height = 474 + round(40 * mid_dpi) + round(140 * high_dpi)
    else:
        height = 474 + round(84 * high_dpi)
    if controls_row:
        height += round(22 * max(1.0, float(tk_scaling) / 1.5))
    return (
        round((350 + 40 * high_dpi) * scale)
        + teammate_columns * teammate_column_width,
        round(height * scale),
    )


def hud_panel_height(
    base_height: int,
    tk_scaling: float,
    *,
    high_dpi_gain: int = 12,
) -> int:
    """Reserve enough card height for high-DPI label baselines."""

    high_dpi = max(0.0, min(1.0, float(tk_scaling) - 1.5))
    return int(base_height) + round(high_dpi_gain * high_dpi)


def hud_recent_panel_height(tk_scaling: float, *, multiplayer: bool) -> int:
    """Reserve the multiplayer share label and bar at high DPI."""

    if multiplayer:
        mid_dpi = max(0.0, min(0.5, float(tk_scaling) - 1.0))
        high_dpi = max(0.0, min(1.0, float(tk_scaling) - 1.5))
        return 114 + round(40 * mid_dpi) + round(72 * high_dpi)
    return hud_panel_height(
        114,
        tk_scaling,
        high_dpi_gain=34,
    )


def main_window_min_size(tk_scaling: float) -> tuple[int, int]:
    mid_dpi = max(0.0, min(0.5, float(tk_scaling) - 1.0))
    high_dpi = max(0.0, min(1.0, float(tk_scaling) - 1.5))
    return (
        780 + round(840 * high_dpi),
        700 + round(40 * mid_dpi) + round(260 * high_dpi),
    )


def main_font_size(size: int, scale: float = 1.0) -> int:
    preferred = 10 if size <= 8 else 12 if size <= 12 else size
    return max(12, round(preferred * scale))


def main_pixel_font_size(size: int, scale: float, dpi: int) -> int:
    return -max(12, round(main_font_size(size, scale) * max(72, min(384, dpi)) / 72))


def main_metric_card_height(tk_scaling: float) -> int:
    high_dpi = max(0.0, min(1.0, float(tk_scaling) - 1.5))
    return 133 + round(36 * high_dpi)


def main_team_panel_height(tk_scaling: float) -> int:
    high_dpi = max(0.0, min(1.0, float(tk_scaling) - 1.5))
    return 115 + round(36 * high_dpi)


def combat_team_grid_layout(
    visible_count: int,
    viewport_width: int,
    ui_scale: float,
) -> tuple[int, int, bool]:
    """Return card/content widths and whether horizontal recovery is needed."""

    viewport = max(1, int(viewport_width))
    actual_columns = max(0, min(MAX_PARTY_MEMBERS, int(visible_count)))
    columns = max(4, actual_columns)
    cell_width = max(round(150 * float(ui_scale)), viewport // 4)
    content_width = cell_width * columns
    needs_scroll = cell_width * actual_columns > viewport
    return cell_width, content_width, needs_scroll


def hud_teammate_card_height(tk_scaling: float) -> int:
    high_dpi = max(0.0, min(1.0, float(tk_scaling) - 1.5))
    return 150 + round(56 * high_dpi)


def combat_table_numeric_width(tk_scaling: float, ui_scale: float = 1.0) -> int:
    high_dpi = max(0.0, min(1.0, float(tk_scaling) - 1.5))
    base_width = 90 + round(30 * high_dpi)
    return round(base_width * max(1.0, min(1.15, float(ui_scale))))


def combat_table_source_width(tk_scaling: float) -> int:
    high_dpi = max(0.0, min(1.0, (float(tk_scaling) - 1.25) / 0.75))
    return 110 + round(22 * high_dpi)


def metric_font_size(
    text: str,
    *,
    base_size: int,
    characters_at_base: int,
    minimum_size: int = 10,
) -> int:
    visible_length = max(1, len(text))
    if visible_length <= characters_at_base:
        return base_size
    return max(
        minimum_size,
        min(base_size, int(base_size * characters_at_base / visible_length)),
    )


def _set_metric_label(
    label: tk.Label,
    text: str,
    *,
    base_size: int,
    characters_at_base: int,
    minimum_size: int = 10,
    pixel_sizes: bool = False,
) -> None:
    """Measure and apply metric text using the M-04 cached font pool (zero font leaks)."""
    available_width = int(label.winfo_width()) - 6
    if available_width > 20:
        size = base_size
        while size > minimum_size:
            font = get_cached_font(
                label,
                family=FONT_NUMERIC,
                size=-size if pixel_sizes else size,
                weight="bold",
            )
            if font.measure(text) <= available_width:
                break
            size -= 1
    else:
        size = metric_font_size(
            text,
            base_size=base_size,
            characters_at_base=characters_at_base,
            minimum_size=minimum_size,
        )
    target_font = (FONT_NUMERIC, -size if pixel_sizes else size, "bold")
    last_sig = getattr(label, "_lc2_metric_sig", None)
    next_sig = (text, target_font)
    if last_sig == next_sig:
        return
    label._lc2_metric_sig = next_sig  # type: ignore[attr-defined]
    label.configure(text=text, font=target_font)


def _set_fitting_text(
    label: tk.Label,
    text: str,
    *,
    base_size: int = 8,
    minimum_size: int = 6,
) -> None:
    """Fit full operational location text using cached fonts without inventing an ellipsis."""
    size = base_size
    available_width = int(label.winfo_width()) - 6
    if available_width > 20:
        while size > minimum_size:
            font = get_cached_font(label, family=FONT_FAMILY, size=size)
            if font.measure(text) <= available_width:
                break
            size -= 1
    elif len(text) > 12:
        size = max(minimum_size, base_size - 1)
    target_font = (FONT_FAMILY, size)
    last_sig = getattr(label, "_lc2_fit_sig", None)
    next_sig = (text, target_font)
    if last_sig == next_sig:
        return
    label._lc2_fit_sig = next_sig  # type: ignore[attr-defined]
    label.configure(text=text, font=target_font)


def combat_team_rows(
    snapshot: CombatSnapshot,
    *,
    maximum: int = 4,
) -> list[tuple[str, int, int, float]]:
    """Return active privacy-safe party rows in stable display order."""

    rows: list[tuple[str, int, int, float]] = []
    for values in snapshot.player_breakdown.values():
        if not values.get("active", False):
            continue
        rows.append(
            (
                str(values.get("label") or "队友"),
                int(values.get("damage_dealt") or 0),
                int(values.get("boss_damage") or 0),
                max(0.0, min(1.0, float(values.get("damage_share") or 0.0))),
            )
        )
        if len(rows) >= max(1, int(maximum)):
            break
    return rows


def combat_uses_personal_scope(snapshot: CombatSnapshot) -> bool:
    """Read display_scope directly from CombatSnapshot (H-10), with legacy fallback."""
    scope = getattr(snapshot, "display_scope", None)
    if scope in {"personal", "total"}:
        return scope == "personal"
    values = tuple(getattr(snapshot, "player_breakdown", {}).values())
    return any(bool(item.get("is_local")) for item in values) and any(
        not bool(item.get("is_local")) for item in values
    )


def combat_recent_10s_dps(snapshot: CombatSnapshot) -> float:
    """Return recent 10s DPS matching snapshot.display_scope (H-10)."""
    if combat_uses_personal_scope(snapshot):
        val = getattr(snapshot, "personal_recent_10s_dps", None)
        if val is not None:
            return float(val)
        return float(getattr(snapshot, "personal_recent_dps", 0.0))
    val = getattr(snapshot, "recent_10s_dps", None)
    if val is not None:
        return float(val)
    return float(getattr(snapshot, "recent_dps", getattr(snapshot, "personal_recent_dps", 0.0)))


def combat_boss_dps(snapshot: CombatSnapshot) -> float:
    """Return Boss DPS matching snapshot.display_scope (H-10)."""
    if combat_uses_personal_scope(snapshot):
        return float(getattr(snapshot, "personal_boss_dps", 0.0) or 0.0)
    return float(getattr(snapshot, "boss_dps", 0.0) or 0.0)


def combat_source_rows(
    snapshot: CombatSnapshot,
    *,
    filter_mode: str = "damage",
) -> list[tuple[str, str, str, str, str]]:
    """Build filtered, cleanly sorted combat breakdown rows (H-10: damage separated from heal/MP)."""
    personal_scope = combat_uses_personal_scope(snapshot)
    source_breakdown = (
        snapshot.personal_source_breakdown
        if personal_scope
        else snapshot.source_breakdown
    )
    items = list(source_breakdown.items())
    if filter_mode == "damage":
        filtered = [
            item for item in items if float(item[1].get("damage_dealt", 0) or 0) > 0
        ]
        filtered.sort(
            key=lambda item: (
                float(item[1].get("damage_dealt", 0) or 0),
                float(item[1].get("boss_damage", 0) or 0),
            ),
            reverse=True,
        )
    elif filter_mode == "resource":
        filtered = [
            item
            for item in items
            if (
                float(item[1].get("effective_healing", 0) or 0) > 0
                or float(item[1].get("mp_spent", 0) or 0) > 0
                or float(item[1].get("mp_gained", 0) or 0) > 0
            )
        ]
        filtered.sort(
            key=lambda item: (
                float(item[1].get("effective_healing", 0) or 0)
                + float(item[1].get("mp_spent", 0) or 0)
                + float(item[1].get("mp_gained", 0) or 0)
            ),
            reverse=True,
        )
    else:
        filtered = list(items)
        filtered.sort(
            key=lambda item: (
                float(item[1].get("damage_dealt", 0) or 0),
                float(item[1].get("effective_healing", 0) or 0)
                + float(item[1].get("mp_spent", 0) or 0)
                + float(item[1].get("mp_gained", 0) or 0),
            ),
            reverse=True,
        )

    return [
        (
            str(values.get("label", "未知来源")),
            format_metric(values.get("damage_dealt", 0)),
            format_whole_metric(values.get("effective_healing", 0)),
            format_whole_metric(values.get("mp_spent", 0)),
            format_whole_metric(values.get("mp_gained", 0)),
        )
        for _token, values in filtered
    ]


def combat_personal_share(snapshot: CombatSnapshot) -> float:
    total = float(snapshot.total_damage)
    if total <= 0:
        return 0.0
    return max(0.0, min(1.0, float(snapshot.personal_damage) / total))


def combat_teammate_rows(
    snapshot: CombatSnapshot,
) -> list[tuple[str, int, int, float]]:
    """Return only active remote players for the HUD side cards."""

    rows: list[tuple[str, int, int, float]] = []
    for values in snapshot.player_breakdown.values():
        if not values.get("active", False) or values.get("is_local", False):
            continue
        rows.append(
            (
                str(values.get("label") or f"队友 {len(rows) + 1}"),
                int(values.get("damage_dealt") or 0),
                int(values.get("boss_damage") or 0),
                max(0.0, min(1.0, float(values.get("damage_share") or 0.0))),
            )
        )
        if len(rows) >= MAX_HUD_TEAMMATES:
            break
    return rows


def seed_demo_combat(
    aggregator: CombatAggregator,
    *,
    scale: int = 1,
    scenario_id: str = "MudSwamp",
    room_index: int = 4,
    party_size: int = 1,
    local_player_slot: int = 0,
    diagnostic_warning: str | None = None,
) -> None:
    """Load deterministic synthetic data for visual QA; never used in normal mode."""

    if scale <= 0:
        raise ValueError("scale must be positive")
    if not scenario_id:
        raise ValueError("scenario_id must not be empty")
    if not 0 <= room_index <= 101:
        raise ValueError("room_index must be between 0 and 101")
    if not 1 <= party_size <= MAX_PARTY_MEMBERS:
        raise ValueError(f"party_size must be between 1 and {MAX_PARTY_MEMBERS}")
    if not 0 <= local_player_slot < party_size:
        raise ValueError("local_player_slot must identify a player in the party")

    scenario = aggregator.scenario_registry.resolve(scenario_id)
    stage_level = scenario.stage_level if scenario.stage_level is not None else 0
    map_file_name = f"Demo_{scenario_id}_{room_index}"

    common: dict[str, Any] = {
        "schema_version": 2,
        "session_id": "demo-session",
        "room_id": f"L{stage_level}:{scenario_id}:{room_index}:{map_file_name}",
        "stage_level": stage_level,
        "scenario_id": scenario_id,
        "room_index": room_index,
        "map_file_name": map_file_name,
        "aggregate": True,
        "hook_path": "demo.fixture",
    }
    sequence = 0

    def ingest(event_type: str, **values: Any) -> None:
        nonlocal sequence
        event = {
            **common,
            "event_id": f"demo-session:{sequence}",
            "event_type": event_type,
            "sequence": sequence,
            "monotonic_ms": sequence * 500,
            **values,
        }
        aggregator.ingest(event)
        sequence += 1

    ingest("status", status="session_started")
    ingest("status", status="room_started")
    ingest(
        "status",
        status="party_updated",
        aggregate=False,
        party_members=[
            {
                "player_id": f"demo-player-{index + 1}",
                "player_slot": index,
                "is_local": index == local_player_slot,
            }
            for index in range(party_size)
        ],
    )
    for damage_index, (damage, source, is_boss) in enumerate((
        (18_760 * scale, "combat.player.normal", False),
        (8_940 * scale, "combat.player.element", True),
        (480 * scale, "combat.player.element", False),
        (6_148 * scale, "combat.summon", False),
    )):
        ingest(
            "damage_resolution",
            damage_direction="dealt",
            settlement_damage=damage,
            applied_hp_damage=damage,
            mitigated_damage=0,
            overkill_damage=0,
            damage_outcome="applied",
            is_boss=is_boss,
            source_token=source,
            owner_player_id=f"demo-player-{damage_index % party_size + 1}",
        )
    for player_index in range(4, party_size):
        damage = (player_index + 1) * 137 * scale
        ingest(
            "damage_resolution",
            damage_direction="dealt",
            settlement_damage=damage,
            applied_hp_damage=damage,
            mitigated_damage=0,
            overkill_damage=0,
            damage_outcome="applied",
            is_boss=False,
            source_token="combat.player.normal",
            owner_player_id=f"demo-player-{player_index + 1}",
        )
    ingest(
        "damage_resolution",
        damage_direction="taken",
        settlement_damage=264 * scale,
        applied_hp_damage=183 * scale,
        mitigated_damage=63 * scale,
        overkill_damage=0,
        damage_outcome="applied",
        is_boss=False,
        source_token="enemy.damage",
    )
    for resource, delta, source, overflow in (
        ("hp", -18 * scale, "resource.self_damage", 0),
        ("hp", 32 * scale, "ExhaustProps#Banana_0", 4 * scale),
        ("hp", 62 * scale, "Gem#A_015_2", 0),
        ("mp", -168 * scale, "resource.skill_cost", 0),
        ("mp", 140 * scale, "resource.mana_recovery", 0),
    ):
        ingest(
            "resource_change",
            resource=resource,
            effective_delta=delta,
            blocked=False,
            overflow=overflow,
            source_token=source,
        )
    if diagnostic_warning:
        ingest(
            "status",
            status="live",
            detail=f"degraded:{diagnostic_warning}",
            aggregate=False,
        )


def _hud_status_color(status: CombatStatusPresentation) -> str:
    """Map semantic status colors to dark-HUD high-contrast equivalents."""
    if status.color == GREEN:
        return HUD_DARK_GREEN
    if status.color == RED:
        return HUD_DARK_RED
    if status.color in {GOLD, AMBER}:
        return HUD_DARK_AMBER
    return HUD_DARK_MUTED


class CombatHudWindow:
    """Compact translucent dark 1-row-header HUD with click-through lock & position memory."""

    def __init__(
        self,
        owner: tk.Misc,
        aggregator: CombatAggregator,
        *,
        ui_scale: float = 1.0,
        opacity: float = 0.88,
        locked: bool = False,
        toggle_team_mini: Callable[[], None] | None = None,
        show_toolbox: Callable[[], None] | None = None,
        position_provider: Callable[[], tuple[int, int] | None] | None = None,
        on_position_changed: Callable[[int, int], None] | None = None,
        on_lock_changed: Callable[[bool], None] | None = None,
    ) -> None:
        self.owner = owner
        self.toggle_team_mini = toggle_team_mini
        self.show_toolbox = show_toolbox
        self.position_provider = position_provider
        self.on_position_changed = on_position_changed
        self.on_lock_changed = on_lock_changed
        self.team_mini_button: tk.Button | None = None
        self.lock_button: tk.Button | None = None
        self._team_mini_visible = False
        self._locked = bool(locked)
        self.opacity = min(1.0, max(0.55, float(opacity)))
        self.aggregator = aggregator
        self.window: tk.Toplevel | None = None
        self.labels: dict[str, tk.Label] = {}
        self._drag_origin: tuple[int, int, int, int] | None = None
        self._drag_last_pos: tuple[int, int] | None = None
        self._boss_share = 0.0
        self.boss_share_bar: tk.Canvas | None = None
        self.panels: dict[str, RoundedPanel] = {}
        self.team_side_host: tk.Frame | None = None
        self.teammate_columns: list[tk.Frame] = []
        self._teammate_column_width = 0
        self.teammate_panels: list[RoundedPanel] = []
        self.teammate_labels: list[
            tuple[tk.Label, tk.Label, tk.Label, tk.Label]
        ] = []
        self.teammate_bars: list[tk.Canvas] = []
        self._teammate_shares = [0.0] * MAX_HUD_TEAMMATES
        self.self_share_host: tk.Frame | None = None
        self.self_share_bar: tk.Canvas | None = None
        self._self_share = 0.0
        self._team_visible = False
        self._last_player_count = 1
        self._tk_scaling = 1.5
        self._last_refresh_sig: Any = None
        self.ui_scale = min(1.25, max(0.85, float(ui_scale)))

    @property
    def locked(self) -> bool:
        return self._locked

    def _px(self, value: int) -> int:
        return max(1, round(value * self.ui_scale))

    def _font(self, family: str, size: int, weight: str = "normal") -> tuple[str, int, str]:
        return family, max(6, round(size * self.ui_scale)), weight

    def set_opacity(self, value: float) -> None:
        self.opacity = min(1.0, max(0.55, float(value)))
        if self.window is not None:
            try:
                self.window.attributes("-alpha", self.opacity)
            except tk.TclError:
                pass

    def set_locked(self, locked: bool, *, notify: bool = True) -> None:
        self._locked = bool(locked)
        if self.window is not None:
            try:
                prepare_tk_overlay(self.window, click_through=self._locked)
            except tk.TclError:
                pass
        if self.lock_button is not None:
            try:
                self.lock_button.configure(
                    text="已锁" if self._locked else "锁定",
                    bg=HUD_DARK_ACCENT if self._locked else HUD_DARK_SURFACE_ALT,
                    fg=HUD_DARK_BG if self._locked else HUD_DARK_TEXT,
                )
            except tk.TclError:
                pass
        hint = self.labels.get("lock_hint")
        if hint is not None:
            try:
                if self._locked:
                    if not hint.winfo_manager():
                        hint.pack(side="bottom", fill="x", pady=(self._px(2), 0))
                elif hint.winfo_manager():
                    hint.pack_forget()
            except tk.TclError:
                pass
        if notify and self.on_lock_changed is not None:
            self.on_lock_changed(self._locked)

    def toggle_locked(self) -> None:
        self.set_locked(not self._locked, notify=True)

    def set_ui_scale(self, value: float) -> None:
        next_scale = round(min(1.25, max(0.85, float(value))) / 0.05) * 0.05
        if abs(next_scale - self.ui_scale) < 0.001:
            self.show()
            return
        position: tuple[int, int] | None = None
        was_visible = False
        if self.window is not None:
            try:
                position = (self.window.winfo_x(), self.window.winfo_y())
                was_visible = tk_window_is_visible(self.window)
            except tk.TclError:
                position = None
            self.close()
        self.ui_scale = next_scale
        if was_visible:
            self.show()
            if self.window is not None and position is not None:
                width, height = combat_hud_size(
                    self._tk_scaling,
                    self.ui_scale,
                    player_count=self._last_player_count,
                    controls_row=False,
                )
                x, y = clamp_to_nearest_work_area(
                    position[0],
                    position[1],
                    width,
                    height,
                    fallback_width=self.window.winfo_screenwidth(),
                    fallback_height=self.window.winfo_screenheight(),
                )
                place_tk_window(self.window, width, height, x, y)

    def show(self) -> None:
        if self.window is not None:
            try:
                show_tk_window_no_activate(self.window)
                return
            except tk.TclError:
                self.window = None
        window = tk.Toplevel(self.owner)
        window.withdraw()
        self.window = window
        self._tk_scaling = float(window.tk.call("tk", "scaling"))
        self._last_refresh_sig = None
        window.title("LC2 战斗 HUD")
        window.configure(bg=HUD_DARK_BORDER)
        window.minsize(self._px(330), self._px(360))
        window.overrideredirect(True)
        window.attributes("-topmost", True)
        try:
            window.attributes("-toolwindow", True)
            window.attributes("-alpha", self.opacity)
        except tk.TclError:
            pass
        width, height, init_x, init_y = self._initial_bounds(window)
        window.geometry(tk_geometry(width, height, init_x, init_y))

        self.panels.clear()
        self.teammate_columns.clear()
        self.teammate_panels.clear()
        self.teammate_labels.clear()
        self.teammate_bars.clear()
        self._team_visible = False
        self._last_player_count = 1
        layout = tk.Frame(window, bg=HUD_DARK_BG, padx=1, pady=1)
        layout.pack(fill="both", expand=True)
        base_width, base_height = combat_hud_size(
            self._tk_scaling,
            self.ui_scale,
            player_count=1,
            controls_row=False,
        )
        left_host = tk.Frame(
            layout,
            bg=HUD_DARK_BG,
            width=base_width - 2,
            height=base_height - 2,
        )
        left_host.pack(side="left", fill="y")
        left_host.pack_propagate(False)

        # Compact 1-row header combining title + live status + action pills
        header = tk.Frame(
            left_host,
            bg=HUD_DARK_SURFACE,
            padx=self._px(8),
            pady=self._px(5),
        )
        header.pack(fill="x")
        title_label = tk.Label(
            header,
            text="LC2 战斗",
            bg=HUD_DARK_SURFACE,
            fg=HUD_DARK_TEXT,
            font=self._font(FONT_FAMILY, 10, "bold"),
        )
        title_label.pack(side="left")
        self.labels["hud_status"] = tk.Label(
            header,
            text="● 等待数据",
            bg=HUD_DARK_SURFACE,
            fg=HUD_DARK_MUTED,
            font=self._font(FONT_FAMILY, 8, "bold"),
        )
        self.labels["hud_status"].pack(side="left", padx=(self._px(6), 0))

        def _hud_btn(text: str, cmd: Callable[[], Any], *, fg: str = HUD_DARK_TEXT) -> tk.Button:
            return tk.Button(
                header,
                text=text,
                command=cmd,
                bg=HUD_DARK_SURFACE_ALT,
                fg=fg,
                activebackground=HUD_DARK_SELECTION,
                activeforeground=HUD_DARK_TEXT,
                relief="flat",
                bd=0,
                padx=self._px(6),
                pady=self._px(2),
                cursor="hand2",
                font=self._font(FONT_FAMILY, 8, "bold"),
            )

        _hud_btn("×", window.withdraw, fg=HUD_DARK_MUTED).pack(side="right")
        self.lock_button = _hud_btn("已锁" if self._locked else "锁定", self.toggle_locked)
        self.lock_button.pack(side="right", padx=(0, self._px(3)))
        if self.toggle_team_mini is not None:
            self.team_mini_button = _hud_btn("队伍", self.toggle_team_mini)
            if self._team_mini_visible:
                self.team_mini_button.configure(bg=HUD_DARK_ACCENT, fg=HUD_DARK_BG)
            self.team_mini_button.pack(side="right", padx=(0, self._px(3)))
        if self.show_toolbox is not None:
            _hud_btn("盒子", self.show_toolbox).pack(side="right", padx=(0, self._px(3)))

        for widget in (header, title_label, self.labels["hud_status"]):
            widget.bind("<ButtonPress-1>", self._begin_drag)
            widget.bind("<B1-Motion>", self._drag_window)
            widget.bind("<ButtonRelease-1>", self._end_drag)

        tk.Frame(left_host, bg=HUD_DARK_BORDER, height=1).pack(fill="x")

        body = tk.Frame(left_host, bg=HUD_DARK_BG, padx=self._px(7), pady=self._px(6))
        body.pack(fill="both", expand=True)
        self.labels["lock_hint"] = tk.Label(
            body,
            text="穿透已锁定 · 在主窗口顶部点击「解锁战斗 HUD」恢复拖动",
            bg=HUD_DARK_SELECTION,
            fg=HUD_DARK_AMBER,
            anchor="center",
            pady=self._px(2),
            font=self._font(FONT_FAMILY, 8),
        )
        self._build_damage_group(body)
        self._build_resource_group(body)
        self._build_recent_group(body)
        self._build_teammate_side(layout)
        window.protocol("WM_DELETE_WINDOW", window.withdraw)
        window.update_idletasks()
        place_tk_window(window, width, height, init_x, init_y)
        prepare_tk_overlay(window, click_through=self._locked)
        if self._locked:
            self.set_locked(True, notify=False)
        show_tk_window_no_activate(window)
        self.refresh()

    def set_team_mini_visible(self, visible: bool) -> None:
        self._team_mini_visible = visible
        if self.team_mini_button is not None:
            try:
                self.team_mini_button.configure(
                    bg=HUD_DARK_ACCENT if visible else HUD_DARK_SURFACE_ALT,
                    fg=HUD_DARK_BG if visible else HUD_DARK_TEXT,
                )
            except tk.TclError:
                pass

    def _begin_drag(self, event: tk.Event[Any]) -> None:
        if self.window is None or self._locked:
            return
        self._drag_last_pos = None
        self._drag_origin = (
            event.x_root,
            event.y_root,
            self.window.winfo_x(),
            self.window.winfo_y(),
        )

    def _drag_window(self, event: tk.Event[Any]) -> None:
        if self.window is None or self._drag_origin is None or self._locked:
            return
        start_x, start_y, window_x, window_y = self._drag_origin
        next_x = int(window_x + event.x_root - start_x)
        next_y = int(window_y + event.y_root - start_y)
        self._drag_last_pos = (next_x, next_y)
        # Use Win32 SetWindowPos so negative virtual-desktop coordinates on left/top
        # monitors stay absolute instead of Tk right/bottom-edge geometry offsets.
        if not move_tk_window_no_activate(self.window, next_x, next_y):
            self.window.geometry(f"{next_x:+d}{next_y:+d}")

    def _end_drag(self, _event: tk.Event[Any] | None = None) -> None:
        if self._drag_origin is None:
            return
        self._drag_origin = None
        last_pos = self._drag_last_pos
        self._drag_last_pos = None
        if self.window is not None and self.on_position_changed is not None:
            try:
                if last_pos is not None:
                    self.on_position_changed(int(last_pos[0]), int(last_pos[1]))
                else:
                    self.on_position_changed(int(self.window.winfo_x()), int(self.window.winfo_y()))
            except tk.TclError:
                pass

    def _hud_panel(
        self,
        parent: tk.Frame,
        *,
        height: int,
        high_dpi_gain: int = 12,
        panel_key: str | None = None,
    ) -> tk.Frame:
        panel = RoundedPanel(
            parent,
            fill=HUD_DARK_SURFACE,
            outline=HUD_DARK_BORDER,
            radius=12,
            height=self._px(
                hud_panel_height(
                    height,
                    self._tk_scaling,
                    high_dpi_gain=high_dpi_gain,
                )
            ),
            content_padx=self._px(10),
            content_pady=self._px(6),
        )
        panel.pack(fill="x", pady=(0, self._px(5)))
        if panel_key is not None:
            self.panels[panel_key] = panel
        return panel.content

    def _build_damage_group(self, parent: tk.Frame) -> None:
        cell = self._hud_panel(parent, height=126, panel_key="damage")
        tk.Frame(cell, bg=HUD_DARK_AMBER, height=self._px(2)).pack(
            fill="x", pady=(0, self._px(5))
        )
        self.boss_share_bar = tk.Canvas(
            cell,
            bg=HUD_DARK_SURFACE,
            height=self._px(8),
            highlightthickness=0,
            bd=0,
        )
        self.boss_share_bar.pack(side="bottom", fill="x", pady=(self._px(8), 0))
        self.boss_share_bar.bind("<Configure>", self._draw_boss_share)
        columns = tk.Frame(cell, bg=HUD_DARK_SURFACE)
        columns.pack(fill="both", expand=True)
        columns.grid_columnconfigure(0, weight=1, uniform="damage")
        columns.grid_columnconfigure(1, weight=1, uniform="damage")
        total = tk.Frame(columns, bg=HUD_DARK_SURFACE)
        total.grid(row=0, column=0, sticky="nsew", padx=(0, self._px(6)))
        self.labels["damage_scope"] = tk.Label(
            total,
            text="总伤害",
            bg=HUD_DARK_SURFACE,
            fg=HUD_DARK_MUTED,
            anchor="w",
            font=self._font(FONT_FAMILY, 9),
        )
        self.labels["damage_scope"].pack(fill="x")
        self.labels["damage"] = tk.Label(
            total,
            text="—",
            bg=HUD_DARK_SURFACE,
            fg=HUD_DARK_AMBER,
            anchor="w",
            font=self._font(FONT_NUMERIC, 19, "bold"),
        )
        self.labels["damage"].pack(fill="x", pady=(self._px(1), self._px(5)))
        boss = tk.Frame(columns, bg=HUD_DARK_SURFACE, padx=self._px(6))
        boss.grid(row=0, column=1, sticky="nsew", padx=(self._px(6), 0))
        tk.Label(
            boss,
            text="BOSS 伤害",
            bg=HUD_DARK_SURFACE,
            fg=HUD_DARK_RED,
            anchor="e",
            font=self._font(FONT_FAMILY, 9, "bold"),
        ).pack(fill="x")
        self.labels["boss"] = tk.Label(
            boss,
            text="—",
            bg=HUD_DARK_SURFACE,
            fg=HUD_DARK_RED,
            anchor="e",
            font=self._font(FONT_NUMERIC, 16, "bold"),
        )
        self.labels["boss"].pack(fill="x", pady=(0, self._px(5)))

    def _build_teammate_side(self, parent: tk.Frame) -> None:
        full_width, _ = combat_hud_size(
            self._tk_scaling,
            self.ui_scale,
            player_count=2,
        )
        base_width, _ = combat_hud_size(
            self._tk_scaling,
            self.ui_scale,
            player_count=1,
        )
        self._teammate_column_width = max(self._px(210), full_width - base_width)
        host = tk.Frame(
            parent,
            bg=HUD_DARK_BG,
            width=self._teammate_column_width,
        )
        host.pack_propagate(False)
        self.team_side_host = host
        card_height = self._px(hud_teammate_card_height(self._tk_scaling))
        for _column_index in range(
            (MAX_HUD_TEAMMATES + HUD_TEAMMATES_PER_COLUMN - 1)
            // HUD_TEAMMATES_PER_COLUMN
        ):
            column = tk.Frame(
                host,
                bg=HUD_DARK_BG,
                width=self._teammate_column_width,
                padx=self._px(6),
                pady=self._px(6),
            )
            column.pack_propagate(False)
            self.teammate_columns.append(column)
        for index in range(MAX_HUD_TEAMMATES):
            column = self.teammate_columns[index // HUD_TEAMMATES_PER_COLUMN]
            panel = RoundedPanel(
                column,
                fill=HUD_DARK_SURFACE,
                outline=HUD_DARK_BORDER,
                radius=self._px(12),
                height=card_height,
                content_padx=self._px(10),
                content_pady=self._px(6),
            )
            cell = panel.content
            name = tk.Label(
                cell,
                text=f"队友 {index + 1}",
                bg=HUD_DARK_SURFACE,
                fg=HUD_DARK_TEXT,
                anchor="w",
                font=self._font(FONT_FAMILY, 10, "bold"),
            )
            name.pack(fill="x")
            damage = tk.Label(
                cell,
                text="0",
                bg=HUD_DARK_SURFACE,
                fg=HUD_DARK_AMBER,
                anchor="w",
                font=self._font(FONT_NUMERIC, 14, "bold"),
            )
            damage.pack(fill="x", pady=(self._px(2), 0))
            share = tk.Label(
                cell,
                text="队伍占比 0%",
                bg=HUD_DARK_SURFACE,
                fg=HUD_DARK_MUTED,
                anchor="w",
                font=self._font(FONT_FAMILY, 8),
            )
            share.pack(fill="x")
            bar = tk.Canvas(
                cell,
                bg=HUD_DARK_SURFACE,
                height=self._px(8),
                highlightthickness=0,
                bd=0,
            )
            bar.pack(fill="x", pady=(self._px(3), self._px(3)))
            bar.bind(
                "<Configure>",
                lambda _event, bar_index=index: self._draw_teammate_share(bar_index),
            )
            boss = tk.Label(
                cell,
                text="Boss 0",
                bg=HUD_DARK_SURFACE,
                fg=HUD_DARK_RED,
                anchor="w",
                font=self._font(FONT_FAMILY, 9),
            )
            boss.pack(fill="x")
            self.teammate_panels.append(panel)
            self.teammate_labels.append((name, damage, share, boss))
            self.teammate_bars.append(bar)

    def _draw_boss_share(self, _event: tk.Event[Any] | None = None) -> None:
        bar = self.boss_share_bar
        if bar is None:
            return
        width = max(1, bar.winfo_width())
        height = max(1, bar.winfo_height())
        left, right = 4, max(4, width - 4)
        y = height / 2
        bar.delete("all")
        bar.create_line(
            left,
            y,
            right,
            y,
            fill="#66573C",
            width=self._px(6),
            capstyle=tk.ROUND,
        )
        if self._boss_share > 0:
            boss_left = right - (right - left) * self._boss_share
            bar.create_line(
                boss_left,
                y,
                right,
                y,
                fill=HUD_DARK_RED,
                width=self._px(6),
                capstyle=tk.ROUND,
            )

    def _draw_teammate_share(self, index: int) -> None:
        if not 0 <= index < len(self.teammate_bars):
            return
        bar = self.teammate_bars[index]
        width = max(1, bar.winfo_width())
        height = max(1, bar.winfo_height())
        left, right = 4, max(4, width - 4)
        y = height / 2
        share = max(0.0, min(1.0, self._teammate_shares[index]))
        bar.delete("all")
        bar.create_line(
            left,
            y,
            right,
            y,
            fill=HUD_DARK_BORDER,
            width=self._px(6),
            capstyle=tk.ROUND,
        )
        if share > 0:
            bar.create_line(
                left,
                y,
                left + (right - left) * share,
                y,
                fill=HUD_DARK_AMBER,
                width=self._px(6),
                capstyle=tk.ROUND,
            )

    def _build_resource_group(self, parent: tk.Frame) -> None:
        cell = self._hud_panel(parent, height=152, panel_key="resource")
        columns = tk.Frame(cell, bg=HUD_DARK_SURFACE)
        columns.pack(fill="both", expand=True)
        for column in range(3):
            columns.grid_columnconfigure(column, weight=1 if column != 1 else 0)
        hp = tk.Frame(columns, bg=HUD_DARK_SURFACE)
        hp.grid(row=0, column=0, sticky="nsew", padx=(0, self._px(8)))
        tk.Frame(hp, bg=HUD_DARK_RED, height=self._px(2)).pack(
            fill="x", pady=(0, self._px(5))
        )
        tk.Label(
            hp,
            text=TAKEN_DAMAGE_LABEL,
            bg=HUD_DARK_SURFACE,
            fg=HUD_DARK_MUTED,
            anchor="w",
            font=self._font(FONT_FAMILY, 9),
        ).pack(fill="x")
        self.labels["hp_loss"] = tk.Label(
            hp,
            text="—",
            bg=HUD_DARK_SURFACE,
            fg=HUD_DARK_RED,
            anchor="w",
            font=self._font(FONT_NUMERIC, 17, "bold"),
        )
        self.labels["hp_loss"].pack(fill="x")
        self.labels["healing"] = tk.Label(
            hp,
            text="回复 +0",
            bg=HUD_DARK_SURFACE,
            fg=HUD_DARK_GREEN,
            anchor="w",
            font=self._font(FONT_FAMILY, 9),
        )
        self.labels["healing"].pack(fill="x")
        tk.Frame(columns, bg=HUD_DARK_BORDER, width=self._px(1)).grid(
            row=0, column=1, sticky="ns"
        )
        mp = tk.Frame(columns, bg=HUD_DARK_SURFACE)
        mp.grid(row=0, column=2, sticky="nsew", padx=(self._px(8), 0))
        tk.Frame(mp, bg=HUD_DARK_BLUE, height=self._px(2)).pack(
            fill="x", pady=(0, self._px(5))
        )
        tk.Label(
            mp,
            text="法力消耗",
            bg=HUD_DARK_SURFACE,
            fg=HUD_DARK_MUTED,
            anchor="w",
            font=self._font(FONT_FAMILY, 9),
        ).pack(fill="x")
        self.labels["mp_spent"] = tk.Label(
            mp,
            text="—",
            bg=HUD_DARK_SURFACE,
            fg=HUD_DARK_BLUE,
            anchor="w",
            font=self._font(FONT_NUMERIC, 17, "bold"),
        )
        self.labels["mp_spent"].pack(fill="x")
        self.labels["mp_gained"] = tk.Label(
            mp,
            text="恢复 +0",
            bg=HUD_DARK_SURFACE,
            fg=HUD_DARK_BLUE,
            anchor="w",
            font=self._font(FONT_FAMILY, 9),
        )
        self.labels["mp_gained"].pack(fill="x")

    def _build_recent_group(self, parent: tk.Frame) -> None:
        cell = self._hud_panel(
            parent,
            height=114,
            high_dpi_gain=34,
            panel_key="recent",
        )
        tk.Frame(cell, bg=HUD_DARK_GREEN, height=self._px(2)).pack(
            fill="x", pady=(0, self._px(4))
        )
        row = tk.Frame(cell, bg=HUD_DARK_SURFACE)
        row.pack(fill="both", expand=True)
        row.grid_columnconfigure(0, weight=1)
        row.grid_columnconfigure(1, weight=0, minsize=self._px(150))
        row.grid_rowconfigure(0, weight=1)
        copy = tk.Frame(row, bg=HUD_DARK_SURFACE)
        copy.grid(row=0, column=0, sticky="nsew")
        tk.Label(
            copy,
            text="近 10 秒平均秒伤",
            bg=HUD_DARK_SURFACE,
            fg=HUD_DARK_MUTED,
            anchor="w",
            font=self._font(FONT_FAMILY, 9),
        ).pack(fill="x")
        self.labels["dps"] = tk.Label(
            copy,
            text="—",
            bg=HUD_DARK_SURFACE,
            fg=HUD_DARK_GREEN,
            anchor="w",
            font=self._font(FONT_NUMERIC, 16, "bold"),
        )
        self.labels["dps"].pack(fill="x")
        self.labels["room"] = tk.Label(
            row,
            text="尚未进入地图",
            bg=HUD_DARK_SURFACE,
            fg=HUD_DARK_MUTED,
            anchor="e",
            font=self._font(FONT_FAMILY, 9),
        )
        self.labels["room"].grid(
            row=0,
            column=1,
            sticky="e",
            padx=(self._px(8), 0),
        )
        self.self_share_host = tk.Frame(cell, bg=HUD_DARK_SURFACE)
        self.labels["self_share"] = tk.Label(
            self.self_share_host,
            text="自己队伍占比 0%",
            bg=HUD_DARK_SURFACE,
            fg=HUD_DARK_MUTED,
            anchor="w",
            font=self._font(FONT_FAMILY, 8),
        )
        self.labels["self_share"].pack(fill="x")
        self.self_share_bar = tk.Canvas(
            self.self_share_host,
            bg=HUD_DARK_SURFACE,
            height=self._px(7),
            highlightthickness=0,
            bd=0,
        )
        self.self_share_bar.pack(fill="x", pady=(self._px(1), 0))
        self.self_share_bar.bind("<Configure>", self._draw_self_share)

    def refresh(self) -> None:
        if self.window is None:
            return
        try:
            snapshot = self.aggregator.snapshot()
            personal = combat_uses_personal_scope(snapshot)
            dps_val = combat_recent_10s_dps(snapshot)
            status = combat_status_presentation(snapshot, compact=True)
            teammate_rows = combat_teammate_rows(snapshot)
            sig = (
                status.text,
                status.color,
                personal,
                snapshot.personal_damage,
                snapshot.personal_boss_damage,
                snapshot.taken_settlement_damage,
                round(float(snapshot.effective_healing), 1),
                round(float(snapshot.mp_spent), 1),
                round(float(snapshot.mp_gained), 1),
                round(dps_val, 1),
                format_location_label(snapshot),
                tuple(teammate_rows),
                round(combat_personal_share(snapshot), 3),
            )
            if sig == self._last_refresh_sig:
                return
            self._last_refresh_sig = sig

            self.labels["hud_status"].configure(
                text=status.text,
                fg=_hud_status_color(status),
            )
            _set_metric_label(
                self.labels["damage"],
                format_metric(snapshot.personal_damage),
                base_size=max(8, round(19 * self.ui_scale)),
                characters_at_base=7,
            )
            self.labels["damage_scope"].configure(
                text="个人伤害" if personal else "总伤害"
            )
            _set_metric_label(
                self.labels["boss"],
                format_metric(snapshot.personal_boss_damage),
                base_size=max(8, round(16 * self.ui_scale)),
                characters_at_base=6,
            )
            self._boss_share = boss_damage_share(
                snapshot.personal_damage,
                snapshot.personal_boss_damage,
            )
            self._draw_boss_share()
            _set_metric_label(
                self.labels["hp_loss"],
                format_whole_metric(snapshot.taken_settlement_damage),
                base_size=max(8, round(17 * self.ui_scale)),
                characters_at_base=7,
            )
            self.labels["healing"].configure(
                text=f"回复 +{format_whole_metric(snapshot.effective_healing)}"
            )
            _set_metric_label(
                self.labels["mp_spent"],
                format_whole_metric(snapshot.mp_spent),
                base_size=max(8, round(17 * self.ui_scale)),
                characters_at_base=7,
            )
            self.labels["mp_gained"].configure(
                text=f"恢复 +{format_whole_metric(snapshot.mp_gained)}"
            )
            _set_metric_label(
                self.labels["dps"],
                format_metric(dps_val),
                base_size=max(8, round(16 * self.ui_scale)),
                characters_at_base=9,
            )
            _set_fitting_text(
                self.labels["room"],
                format_location_label(snapshot),
                base_size=max(8, round(9 * self.ui_scale)),
                minimum_size=max(7, round(7 * self.ui_scale)),
            )
            self._refresh_team(snapshot, teammate_rows)
        except tk.TclError:
            self.window = None

    def _refresh_team(
        self,
        snapshot: CombatSnapshot,
        rows: list[tuple[str, int, int, float]] | None = None,
    ) -> None:
        rows = combat_teammate_rows(snapshot) if rows is None else rows
        player_count = 1 + len(rows)
        visible = bool(rows)
        previous_visible = self._team_visible
        previous_player_count = self._last_player_count
        self._team_visible = visible
        self._last_player_count = player_count if visible else 1
        recent_panel = self.panels.get("recent")
        if recent_panel is not None:
            recent_panel.configure(
                height=self._px(
                    hud_recent_panel_height(
                        self._tk_scaling,
                        multiplayer=visible,
                    )
                )
            )
        column_count = (
            (len(rows) + HUD_TEAMMATES_PER_COLUMN - 1) // HUD_TEAMMATES_PER_COLUMN
            if visible
            else 0
        )
        if self.team_side_host is not None:
            if visible:
                self.team_side_host.configure(
                    width=max(1, column_count) * self._teammate_column_width
                )
                if not self.team_side_host.winfo_manager():
                    self.team_side_host.pack(side="left", fill="y")
            elif self.team_side_host.winfo_manager():
                self.team_side_host.pack_forget()
        for index, column in enumerate(self.teammate_columns):
            if visible and index < column_count:
                if not column.winfo_manager():
                    column.pack(side="left", fill="y")
            elif column.winfo_manager():
                column.pack_forget()
        self._self_share = combat_personal_share(snapshot) if visible else 0.0
        if self.self_share_host is not None:
            if visible:
                self.labels["self_share"].configure(
                    text=f"自己队伍占比 {round(self._self_share * 100)}%"
                )
                if not self.self_share_host.winfo_manager():
                    self.self_share_host.pack(side="bottom", fill="x", pady=(self._px(2), 0))
                self._draw_self_share()
            elif self.self_share_host.winfo_manager():
                self.self_share_host.pack_forget()

        for index, panel in enumerate(self.teammate_panels):
            if visible and index < len(rows):
                label, damage, boss, share = rows[index]
                name_label, damage_label, share_label, boss_label = self.teammate_labels[index]
                name_label.configure(text=label)
                _set_metric_label(
                    damage_label,
                    format_metric(damage),
                    base_size=max(8, round(14 * self.ui_scale)),
                    characters_at_base=10,
                    minimum_size=max(7, round(9 * self.ui_scale)),
                )
                share_label.configure(text=f"队伍占比 {round(share * 100)}%")
                boss_label.configure(text=f"Boss {format_metric(boss)}")
                self._teammate_shares[index] = share
                panel.pack(fill="x", pady=(0, self._px(5)))
                self._draw_teammate_share(index)
            else:
                self._teammate_shares[index] = 0.0
                panel.pack_forget()
        if previous_visible != visible or previous_player_count != self._last_player_count:
            self._resize_for_party()

    def _draw_self_share(self, _event: tk.Event[Any] | None = None) -> None:
        bar = self.self_share_bar
        if bar is None:
            return
        width = max(1, bar.winfo_width())
        height = max(1, bar.winfo_height())
        left, right = 4, max(4, width - 4)
        y = height / 2
        line_width = self._px(5)
        bar.delete("all")
        bar.create_line(
            left,
            y,
            right,
            y,
            fill=HUD_DARK_BORDER,
            width=line_width,
            capstyle=tk.ROUND,
        )
        if self._self_share > 0:
            bar.create_line(
                left,
                y,
                left + (right - left) * self._self_share,
                y,
                fill=HUD_DARK_AMBER,
                width=line_width,
                capstyle=tk.ROUND,
            )

    def _resize_for_party(self) -> None:
        if self.window is None:
            return
        width, height = combat_hud_size(
            self._tk_scaling,
            self.ui_scale,
            player_count=self._last_player_count,
            controls_row=False,
        )
        x, y = clamp_to_nearest_work_area(
            self.window.winfo_x(),
            self.window.winfo_y(),
            width,
            height,
            fallback_width=self.window.winfo_screenwidth(),
            fallback_height=self.window.winfo_screenheight(),
        )
        place_tk_window(self.window, width, height, x, y)

    def close(self) -> None:
        if self.window is not None:
            if self.on_position_changed is not None:
                try:
                    self.on_position_changed(int(self.window.winfo_x()), int(self.window.winfo_y()))
                except tk.TclError:
                    pass
            try:
                self.window.destroy()
            except tk.TclError:
                pass
        self.window = None

    def _initial_bounds(self, window: tk.Toplevel) -> tuple[int, int, int, int]:
        width, height = combat_hud_size(
            float(window.tk.call("tk", "scaling")),
            self.ui_scale,
            player_count=self._last_player_count,
            controls_row=False,
        )
        saved = self.position_provider() if self.position_provider is not None else None
        if saved is not None:
            x, y = clamp_to_nearest_work_area(
                saved[0],
                saved[1],
                width,
                height,
                fallback_width=window.winfo_screenwidth(),
                fallback_height=window.winfo_screenheight(),
            )
            return width, height, x, y
        x, y = combat_hud_initial_position(
            window.winfo_screenwidth(),
            window.winfo_screenheight(),
            width,
            height,
            ui_scale=self.ui_scale,
        )
        return width, height, x, y

    def _initial_geometry(self, window: tk.Toplevel) -> str:
        width, height, x, y = self._initial_bounds(window)
        return tk_geometry(width, height, x, y)


class ToolboxShell:
    """Warm-studio v2.0.0 desktop shell with Codex-style collapsible sidebar and workbench."""

    def __init__(
        self,
        root: tk.Tk,
        *,
        keyboard: KeyboardModule,
        macro_feature: MacroModule,
        mod_manager: ModManager,
        mod_inspector: ModPackageInspector,
        user_mod_registry: UserModRegistry,
        mod_inbox: Path,
        support_directory: Path | None = None,
        support_exporter: SupportDiagnostics | None = None,
        combat_aggregator: CombatAggregator,
        combat_event_pump: CombatEventPump | None,
        combat_diagnostics: CombatDiagnosticsController | None,
        keyboard_preview_provider: Callable[
            [], Iterable[tuple[str, str, tuple[int, int, int, int]]]
        ],
        launch_game: Callable[[], None],
        ensure_game_runtime: Callable[[], bool],
        choose_game_path: Callable[[], None],
        close_command: Callable[[], None],
        app_version: str,
        persist_window_geometry: bool = True,
        game_features: GameFeatureService | None = None,
        display_dpi_override: int | None = None,
        runtime_doctor: Any = None,
        runtime_setup: Any = None,
        resource_root: Path | None = None,
    ) -> None:
        self.root = root
        self.keyboard = keyboard
        self.macro_feature = macro_feature
        self.mod_manager = mod_manager
        self.mod_inspector = mod_inspector
        self.user_mod_registry = user_mod_registry
        self.mod_inbox = mod_inbox.resolve()
        self.mod_help_file = self.mod_inbox.parent / "MOD自动添加说明.txt"
        self.support_directory = (
            support_directory.resolve() if support_directory is not None else None
        )
        self.combat_aggregator = combat_aggregator
        self.combat_event_pump = combat_event_pump
        self.combat_diagnostics = combat_diagnostics
        self.support_exporter = support_exporter
        self.runtime_doctor = runtime_doctor
        self.runtime_setup = runtime_setup
        self.resource_root = (
            resource_root.resolve()
            if resource_root is not None
            else Path(__file__).resolve().parents[1]
        )

        self.support_export_button: tk.Button | None = None
        self._support_export_busy = False
        self._support_export_results: queue.Queue[tuple[str, Any]] = queue.Queue()
        self._support_export_dialog: tk.Toplevel | None = None
        self._support_export_status: tk.Label | None = None
        self._support_export_open: tk.Button | None = None
        self._support_export_progress: ttk.Progressbar | None = None
        self._last_support_connection: tuple[str, str | None] | None = None
        self.last_support_export: Path | None = None

        self.keyboard_preview_provider = keyboard_preview_provider
        self.launch_game = launch_game
        self.ensure_game_runtime = ensure_game_runtime
        self.choose_game_path = choose_game_path
        self.close_command = close_command
        self.app_version = app_version
        self.persist_window_geometry = persist_window_geometry
        self.game_features = game_features
        self.current_page = "home"
        self.feature_pages: Any = None
        self.mod_center: Any = None
        self.main_ui_scale = min(1.8, max(0.9, float(keyboard.toolbox_ui_scale)))
        self._display_dpi_override = display_dpi_override
        self._monitor_dpi = display_dpi_override or window_dpi(root)
        self._last_monitor_size: tuple[int, int] | None = None
        self._compact_layout_mode: bool | None = None

        settings_map = getattr(keyboard, "settings", {}) or {}
        hud_opacity = float(settings_map.get("combat_hud_opacity", 0.88))
        hud_locked = bool(settings_map.get("combat_hud_locked", False))
        self.hud_unlock_header_button: ActionButton | None = None
        self.hud_unlock_settings_button: ActionButton | None = None
        self.hud_opacity_seg: SegmentedControl | None = None
        self.window_preset_seg: SegmentedControl | None = None
        self.input_mode_seg_settings: SegmentedControl | None = None
        self.input_tab_segs: dict[str, SegmentedControl] = {}

        self.hud = CombatHudWindow(
            root,
            combat_aggregator,
            ui_scale=keyboard.hud_ui_scale,
            opacity=hud_opacity,
            locked=hud_locked,
            toggle_team_mini=self._toggle_team_mini,
            show_toolbox=self._show_toolbox,
            position_provider=self._load_combat_hud_position,
            on_position_changed=self._save_combat_hud_position,
            on_lock_changed=self._on_hud_lock_changed,
        )
        from .team_mini_ui import TeamMiniWindow

        self.team_mini = TeamMiniWindow(
            root,
            game_features,
            lambda: getattr(game_features, "demo_pid", keyboard.game_process_id),
            self._toggle_team_reading,
            self.hud.set_team_mini_visible,
            position_provider=self._load_team_mini_position,
            on_position_changed=self._save_team_mini_position,
        )

        # Navigation & page registries
        self.pages: dict[str, tk.Frame] = {}
        self.nav_buttons: dict[str, tk.Button] = {}
        self.nav_indicators: dict[str, tk.Frame] = {}
        self.nav_groups: dict[str, CollapsibleGroup] = {}
        self.labels: dict[str, tk.Label] = {}
        self.module_action_buttons: dict[str, tk.Button] = {}
        self.support_entry_buttons: dict[str, tk.Button] = {}

        # Home workbench state
        self._workbench_blocks: list[str] = normalize_workbench_blocks(
            settings_map.get("home_workbench_blocks")
        )
        raw_collapsed = settings_map.get("home_workbench_collapsed")
        self._workbench_collapsed: set[str] = (
            {str(k) for k in raw_collapsed if str(k) in WORKBENCH_BLOCK_META}
            if isinstance(raw_collapsed, (list, tuple, set))
            else set()
        )
        self._workbench_grid: tk.Frame | None = None
        self._workbench_columns = 2
        self._workbench_health_pill: StatusPill | None = None
        self._workbench_builtin_switches: dict[str, ToggleSwitch] = {}
        self._workbench_cards_sig: Any = None
        self._doctor_diag_cache: Any = None
        self._doctor_diag_time: float = 0.0
        self._doctor_diag_busy = False
        self._doctor_diag_results: queue.Queue[Any] = queue.Queue()
        self._backup_restore_busy = False
        self._backup_restore_results: queue.Queue[tuple[bool, Any]] = queue.Queue()

        # Combat state & M-04 memoization
        self._combat_source_filter = "damage"
        self.combat_source_filter_seg: SegmentedControl | None = None
        self._combat_tree_sig: Any = None
        self._combat_page_sig: Any = None
        self._keyboard_preview_sig: Any = None
        self._macro_tree_sig: Any = None
        self._macro_row_descriptions: list[str] = []
        self._macro_inline_switch: ToggleSwitch | None = None
        self._macro_inline_state_label: tk.Label | None = None
        self._macro_selected_profile_id: str | None = None

        # Legacy MOD fallback attributes (preserved for tests/test_mod_refresh.py & fallback mode)
        self.mod_buttons: dict[str, dict[str, tk.Button]] = {}
        self.mod_tree: ttk.Treeview | None = None
        self.mod_search_var = tk.StringVar(value="")
        self.mod_category_var = tk.StringVar(value=MOD_CATEGORIES["all"])
        self.mod_state_var = tk.StringVar(value="全部状态")
        self._mod_status_cache: dict[str, Any] = {}
        self._mod_status_cache_time = 0.0
        self._mod_game_identity: Any = None
        self._mod_scan_generation = 0
        self._mod_scan_job: Any = None
        self._mod_scan_reader: ModManager | None = None
        self._mod_scan_results: queue.Queue[Any] = queue.Queue()
        self._mod_scan_error = False
        self.mod_selected_id: str | None = None
        self.mod_detail_labels: dict[str, tk.Label] = {}
        self.mod_action_buttons: dict[str, tk.Button] = {}
        self.input_mode_buttons: dict[str, tk.Button] = {}

        # Combat team & diagnostics widgets
        self.combat_team_panel: RoundedPanel | None = None
        self.combat_team_canvas: tk.Canvas | None = None
        self.combat_team_grid: tk.Frame | None = None
        self.combat_team_scrollbar: ttk.Scrollbar | None = None
        self._combat_team_grid_window: int | None = None
        self._combat_team_visible_count = 0
        self.combat_detail_panel: RoundedPanel | None = None
        self.diagnostics_toggle_button: tk.Button | None = None
        self.diagnostics_export_button: tk.Button | None = None
        self.combat_team_cells: list[tk.Frame] = []
        self.combat_team_labels: list[tuple[tk.Label, tk.Label, tk.Label]] = []
        self.combat_team_bars: list[tk.Canvas] = []
        self._combat_team_shares = [0.0] * MAX_PARTY_MEMBERS
        self._combat_metric_cards_frame: tk.Frame | None = None
        self._combat_metric_panels: list[RoundedPanel] = []
        self._combat_metric_columns = 4

        self._mod_busy = False
        self._mod_results: queue.Queue[tuple[bool, Exception | None]] = queue.Queue()
        self._mod_import_results: queue.Queue[
            tuple[list[ModDraft], list[tuple[str, str]]]
        ] = queue.Queue()
        self._after_id: str | None = None
        self._support_hide_after_id: str | None = None
        self._support_popup: tk.Toplevel | None = None
        self._support_qr_image: tk.PhotoImage | None = None
        self._support_button: tk.Button | None = None
        self._support_popup_anchor: tk.Misc | None = None
        self._changelog_dialog: tk.Toplevel | None = None
        self._closed = False
        self._main_roots: list[tk.Misc] = []
        self._main_font_bases: dict[tk.Misc, tuple[str, int, str, str]] = {}
        self._main_padding_bases: dict[tuple[tk.Misc, str], int] = {}
        self._main_panel_height_bases: dict[RoundedPanel, int] = {}
        self._dpi_managed_widgets: list[Any] = []
        self._status_pills: list[StatusPill] = []

        if hasattr(self.macro_feature, "set_on_profiles_changed"):
            try:
                self.macro_feature.set_on_profiles_changed(self._on_macro_profiles_changed)
            except Exception:
                pass

        root.title("失落城堡 2 工具箱")
        root.configure(bg=BG)
        root.geometry(
            self._initial_geometry(root, *keyboard.toolbox_window_size, dpi=self._monitor_dpi)
        )
        self._update_main_min_size()
        root.protocol("WM_DELETE_WINDOW", close_command)
        self._configure_tree_style()
        self._build()
        self._capture_main_ui_bases()
        self._apply_main_ui_scale()
        self._sync_hud_lock_buttons()
        self._last_monitor_size = (root.winfo_width(), root.winfo_height())
        root.bind("<Configure>", self._on_root_configure, add="+")
        self.show_page("home")
        self.refresh()
        self._after_id = root.after(500, self._tick)

    # ------------------------------------------------------------------
    # Settings persistence helpers
    # ------------------------------------------------------------------

    def _save_ui_settings(self, **updates: Any) -> None:
        settings = getattr(self.keyboard, "settings", None)
        if not isinstance(settings, dict):
            return
        settings.update(updates)
        saver = getattr(self.keyboard, "_save_current_settings", None)
        if callable(saver):
            try:
                saver()
            except Exception:
                pass

    def _load_saved_xy(self, key: str) -> tuple[int, int] | None:
        settings = getattr(self.keyboard, "settings", None)
        if not isinstance(settings, Mapping):
            return None
        raw = settings.get(key)
        if isinstance(raw, (list, tuple)) and len(raw) == 2:
            x, y = raw[0], raw[1]
            if (
                isinstance(x, (int, float))
                and not isinstance(x, bool)
                and isinstance(y, (int, float))
                and not isinstance(y, bool)
            ):
                return int(round(x)), int(round(y))
        return None

    def _load_combat_hud_position(self) -> tuple[int, int] | None:
        return self._load_saved_xy("combat_hud_pos")

    def _save_combat_hud_position(self, x: int, y: int) -> None:
        self._save_ui_settings(combat_hud_pos=[int(x), int(y)])

    def _load_team_mini_position(self) -> tuple[int, int] | None:
        return self._load_saved_xy("team_mini_pos")

    def _save_team_mini_position(self, x: int, y: int) -> None:
        self._save_ui_settings(team_mini_pos=[int(x), int(y)])

    def _on_hud_lock_changed(self, locked: bool) -> None:
        self._save_ui_settings(combat_hud_locked=bool(locked))
        self._sync_hud_lock_buttons()

    def _sync_hud_lock_buttons(self) -> None:
        locked = bool(getattr(self.hud, "locked", False))
        btn = self.hud_unlock_header_button
        if btn is not None:
            try:
                if locked and not btn.winfo_manager():
                    btn.pack(side="right", padx=(0, px(8, self._monitor_dpi, self.main_ui_scale)))
                elif not locked and btn.winfo_manager():
                    btn.pack_forget()
            except tk.TclError:
                pass
        sbtn = self.hud_unlock_settings_button
        if sbtn is not None:
            try:
                sbtn.configure(
                    text="解锁穿透" if locked else "锁定穿透",
                    state="normal",
                )
                if isinstance(sbtn, ActionButton):
                    sbtn.set_variant("soft" if locked else "secondary")
            except tk.TclError:
                pass

    def _unlock_combat_hud(self) -> None:
        self.hud.set_locked(False, notify=True)
        self.hud.show()

    def _toggle_combat_hud_lock(self) -> None:
        self.hud.toggle_locked()
        if not self.hud.locked:
            self.hud.show()

    def _set_combat_hud_opacity(self, key: str) -> None:
        mapping = {code: val for code, _label, val in HUD_OPACITY_PRESETS}
        target = mapping.get(key, 0.88)
        self.hud.set_opacity(target)
        self._save_ui_settings(combat_hud_opacity=target)

    # ------------------------------------------------------------------
    # Single-DPI styling & scaling (eliminates Wave 1 double-DPI bloat)
    # ------------------------------------------------------------------

    def _configure_tree_style(self) -> None:
        configure_ttk_styles(
            self.root,
            dpi=getattr(self, "_monitor_dpi", window_dpi(self.root)),
            scale=self.main_ui_scale,
        )

    @staticmethod
    def _walk_widgets(root: tk.Misc) -> Iterable[tk.Misc]:
        yield root
        for child in root.winfo_children():
            yield from ToolboxShell._walk_widgets(child)

    def _walk_scalable_widgets(self, root: tk.Misc) -> Iterable[tk.Misc]:
        if self.mod_center is not None and root is self.mod_center:
            return
        if isinstance(
            root,
            (ActionButton, SegmentedControl, ToggleSwitch, SearchInput, VitalMeter),
        ):
            self._dpi_managed_widgets.append(root)
            return
        if isinstance(root, StatusPill):
            self._status_pills.append(root)
            return
        if isinstance(root, CollapsibleGroup):
            self._dpi_managed_widgets.append(root)
            for child in root.body.winfo_children():
                yield from self._walk_scalable_widgets(child)
            return
        yield root
        for child in root.winfo_children():
            yield from self._walk_scalable_widgets(child)

    def _capture_main_ui_bases(self) -> None:
        self._main_font_bases.clear()
        self._main_padding_bases.clear()
        self._main_panel_height_bases.clear()
        self._dpi_managed_widgets.clear()
        self._status_pills.clear()
        for root in self._main_roots:
            for widget in self._walk_scalable_widgets(root):
                try:
                    font_value = widget.cget("font")
                    if font_value:
                        font = tkfont.Font(root=self.root, font=font_value)
                        self._main_font_bases[widget] = (
                            str(font.actual("family")),
                            abs(int(font.actual("size"))),
                            str(font.actual("weight")),
                            str(font.actual("slant")),
                        )
                except (KeyError, tk.TclError, TypeError, ValueError):
                    pass
                for option in ("padx", "pady"):
                    try:
                        value = int(float(widget.cget(option)))
                    except (KeyError, tk.TclError, TypeError, ValueError):
                        continue
                    self._main_padding_bases[(widget, option)] = value
                if isinstance(widget, RoundedPanel) and not widget._auto_height:
                    self._main_panel_height_bases[widget] = int(float(widget.cget("height")))

    def _apply_main_ui_scale(self) -> None:
        scale = self.main_ui_scale
        dpi = getattr(self, "_monitor_dpi", window_dpi(self.root))
        density = dpi / 96
        for widget, (family, size, weight, slant) in list(self._main_font_bases.items()):
            try:
                widget.configure(font=self._main_font(family, size, weight, slant))
            except tk.TclError:
                pass
        for (widget, option), base in list(self._main_padding_bases.items()):
            try:
                widget.configure(**{option: round(base * scale * density)})
            except tk.TclError:
                pass
        for panel, base_height in list(self._main_panel_height_bases.items()):
            try:
                panel.configure(height=round(base_height * max(1.0, scale) * density))
            except tk.TclError:
                pass
        for widget in list(self._dpi_managed_widgets):
            try:
                if not widget.winfo_exists():
                    continue
                if isinstance(widget, CollapsibleGroup):
                    badge_font = font_spec("badge", dpi=dpi, scale=scale)
                    widget.chevron.configure(font=badge_font)
                    widget.title_label.configure(font=badge_font)
                    widget.badge_label.configure(font=badge_font)
                elif hasattr(widget, "set_dpi"):
                    widget.set_dpi(dpi, scale)
            except tk.TclError:
                pass
        for pill in list(self._status_pills):
            try:
                if pill.winfo_exists():
                    pill.configure(
                        font=font_spec("badge", dpi=dpi, scale=scale),
                        padx=px(8, dpi, scale),
                        pady=px(2, dpi, scale),
                    )
            except tk.TclError:
                pass

        if hasattr(self, "sidebar"):
            self.sidebar.configure(width=round(206 * scale * density))
        self._configure_tree_style()
        if self.feature_pages is not None:
            self.feature_pages.set_ui_scale(scale * density)
        if self.mod_center is not None and hasattr(self.mod_center, "set_dpi"):
            try:
                self.mod_center.set_dpi(dpi, scale)
            except Exception:
                pass
        self._apply_nav_button_styles()
        self.root.update_idletasks()
        if hasattr(self, "navigation"):
            self.navigation._sync()
            nav_key = "keyboard" if self.current_page == "macro" else self.current_page
            if nav_key in self.nav_buttons:
                self.navigation.reveal(self.nav_buttons[nav_key])

    def _main_font(
        self, family: str, size: int, weight: str = "normal", slant: str = "roman"
    ) -> tuple[str, int, str, str]:
        dpi = getattr(self, "_monitor_dpi", window_dpi(self.root))
        return family, main_pixel_font_size(size, self.main_ui_scale, dpi), weight, slant

    def _main_work_area(self) -> tuple[int, int, int, int]:
        return nearest_monitor_work_area(
            self.root.winfo_x(),
            self.root.winfo_y(),
            self.root.winfo_width(),
            self.root.winfo_height(),
            fallback_width=self.root.winfo_screenwidth(),
            fallback_height=self.root.winfo_screenheight(),
        )

    def _update_main_min_size(self) -> None:
        work = self._main_work_area()
        density = self._monitor_dpi / 96
        self.root.minsize(
            min(round(820 * density), max(600, work[2] - work[0] - 24)),
            min(round(620 * density), max(420, work[3] - work[1] - 64)),
        )

    def _refresh_monitor_dpi(self) -> None:
        if self._display_dpi_override is not None:
            return
        dpi = window_dpi(self.root)
        size = (self.root.winfo_width(), self.root.winfo_height())
        if dpi == self._monitor_dpi:
            self._last_monitor_size = size
            return
        ratio = dpi / self._monitor_dpi
        previous = self._last_monitor_size or size
        self._monitor_dpi = dpi
        self._update_main_min_size()
        self._apply_main_ui_scale()
        if self.root.state() == "normal":
            work = self._main_work_area()
            width = min(round(previous[0] * ratio), work[2] - work[0] - 24)
            height = min(round(previous[1] * ratio), work[3] - work[1] - 64)
            x, y = clamp_to_nearest_work_area(
                self.root.winfo_x(),
                self.root.winfo_y(),
                width,
                height,
                fallback_width=self.root.winfo_screenwidth(),
                fallback_height=self.root.winfo_screenheight(),
            )
            place_tk_window(self.root, width, height, x, y)
        self._last_monitor_size = (self.root.winfo_width(), self.root.winfo_height())

    def _on_root_configure(self, event: tk.Event[Any]) -> None:
        if event.widget is not self.root:
            return
        width = int(getattr(event, "width", 0) or 0)
        if width <= 1:
            return
        compact = width < px(960, self._monitor_dpi)
        if compact != self._compact_layout_mode:
            self._compact_layout_mode = compact
            if self.mod_center is not None and hasattr(self.mod_center, "set_layout_mode"):
                try:
                    self.mod_center.set_layout_mode(compact)
                except Exception:
                    pass

    # ------------------------------------------------------------------
    # Top chrome, Codex-style grouped collapsible sidebar, & footer
    # ------------------------------------------------------------------

    def _build(self) -> None:
        dpi = self._monitor_dpi
        scale = self.main_ui_scale

        # Top header bar with crisp 1px bottom hairline
        header = tk.Frame(self.root, bg=SURFACE, padx=18, pady=10)
        header.pack(fill="x")
        self._main_roots.append(header)
        tk.Frame(self.root, bg=BORDER, height=1).pack(fill="x")

        title = tk.Frame(header, bg=SURFACE)
        brand_pill = StatusPill(title, "LC2", kind="accent", dpi=dpi, scale=scale)
        brand_pill.pack(side="left", padx=(0, px(10, dpi, scale)))
        tk.Label(
            title,
            text="失落城堡 2 工具箱",
            bg=SURFACE,
            fg=TEXT,
            font=(FONT_FAMILY, 16, "bold"),
        ).pack(side="left")
        self.labels["app_version"] = StatusPill(
            title,
            f"v{self.app_version}",
            kind="neutral",
            dpi=dpi,
            scale=scale,
        )
        self.labels["app_version"].pack(side="left", padx=(px(10, dpi, scale), 0))

        header_actions = tk.Frame(header, bg=SURFACE)
        header_actions.pack(side="right")
        ActionButton(
            header_actions,
            "启动游戏",
            self.launch_game,
            variant="primary",
            compact=True,
            dpi=dpi,
            scale=scale,
        ).pack(side="right")
        if self.support_exporter is not None:
            self.support_export_button = ActionButton(
                header_actions,
                "导出诊断",
                self._export_support_diagnostics,
                variant="secondary",
                compact=True,
                dpi=dpi,
                scale=scale,
            )
            self.support_export_button.pack(side="right", padx=(0, px(8, dpi, scale)))
        self.hud_unlock_header_button = ActionButton(
            header_actions,
            "解锁战斗 HUD",
            self._unlock_combat_hud,
            variant="soft",
            compact=True,
            dpi=dpi,
            scale=scale,
        )
        title.pack(side="left", fill="x", expand=True)
        responsive_pair(header, title, header_actions)

        # Bottom slim status strip (packed before body so it stays pinned)
        footer_border = tk.Frame(self.root, bg=BORDER, height=1)
        footer_border.pack(side="bottom", fill="x")
        footer = tk.Frame(self.root, bg=SURFACE, padx=18, pady=5)
        footer.pack(side="bottom", fill="x")
        self._main_roots.append(footer)

        footer_meta = tk.Frame(footer, bg=SURFACE)
        footer_meta.pack(side="left")
        tk.Label(
            footer_meta,
            text=toolbox_author_label(),
            bg=SURFACE,
            fg=MUTED,
            font=(FONT_FAMILY, 8),
        ).pack(side="left")
        tk.Button(
            footer_meta,
            text="GitHub 仓库",
            command=self._open_repository,
            bg=SURFACE,
            fg=BLUE,
            activebackground=SIDEBAR,
            activeforeground=BLUE,
            relief="flat",
            bd=0,
            padx=8,
            cursor="hand2",
            font=(FONT_FAMILY, 8),
        ).pack(side="left", padx=(8, 0))
        tk.Button(
            footer_meta,
            text="bilibili",
            command=self._open_bilibili,
            bg=SURFACE,
            fg="#C8435B",
            activebackground="#F4E4E7",
            activeforeground="#A8324A",
            relief="flat",
            bd=0,
            padx=8,
            cursor="hand2",
            font=(FONT_FAMILY, 8),
        ).pack(side="left", padx=(4, 0))

        footer_exit = tk.Frame(footer, bg=SURFACE)
        tk.Button(
            footer_exit,
            text="退出工具箱",
            command=self.close_command,
            bg=SURFACE,
            fg=MUTED,
            activebackground=SIDEBAR,
            activeforeground=TEXT,
            relief="flat",
            bd=0,
            cursor="hand2",
            font=(FONT_FAMILY, 8),
        ).pack(side="right")
        responsive_pair(footer, footer_meta, footer_exit)

        # Main body: Codex-style grouped collapsible sidebar + 1px divider + page host
        body = tk.Frame(self.root, bg=BG)
        body.pack(fill="both", expand=True)

        self.sidebar = tk.Frame(body, bg=SIDEBAR, width=206, padx=8, pady=8)
        self.sidebar.pack(side="left", fill="y")
        self.sidebar.pack_propagate(False)
        self._main_roots.append(self.sidebar)
        tk.Frame(body, bg=BORDER, width=1).pack(side="left", fill="y")

        # Fixed sidebar footer: live game status + SINGLE deduplicated "支持我们" entry with hover-QR
        sidebar_footer = tk.Frame(self.sidebar, bg=SIDEBAR)
        sidebar_footer.pack(side="bottom", fill="x", pady=(6, 0))
        tk.Frame(sidebar_footer, bg=BORDER, height=1).pack(fill="x", pady=(0, 6))
        self.labels["sidebar_game"] = tk.Label(
            sidebar_footer,
            text="● 正在检测游戏",
            bg=SIDEBAR,
            fg=MUTED,
            anchor="w",
            justify="left",
            font=(FONT_FAMILY, 8),
        )
        self.labels["sidebar_game"].pack(fill="x", padx=6, pady=(0, 6))
        self.labels["sidebar_game"].bind(
            "<Configure>",
            lambda event: event.widget.configure(wraplength=max(80, event.width - 8)),
        )
        self._support_button = tk.Button(
            sidebar_footer,
            text=f"♥  {SUPPORT_LABEL}",
            command=self._open_support_directory,
            bg=GOLD_BG,
            fg=GOLD,
            activebackground=ACCENT_SOFT,
            activeforeground=ACCENT_SOFT_TEXT,
            relief="flat",
            bd=0,
            highlightthickness=1,
            highlightbackground=BORDER,
            anchor="w",
            padx=10,
            pady=5,
            cursor="hand2",
            font=(FONT_FAMILY, 9, "bold"),
        )
        self._support_button.pack(fill="x", padx=2, pady=(0, 2))
        self._support_button.bind(
            "<Enter>",
            lambda event: self._show_support_popup(event, anchor=self._support_button),
        )
        self._support_button.bind("<Leave>", self._schedule_support_popup_hide)
        self.support_entry_buttons["sidebar"] = self._support_button

        # Scrollable collapsible navigation groups (Settings never clips in compact mode)
        self.navigation = ScrollablePage(self.sidebar, bg=SIDEBAR)
        self.navigation.canvas.configure(width=1)
        self.navigation.pack(fill="both", expand=True)
        self.sidebar.bind("<Configure>", lambda _e: self.navigation._sync(), add="+")

        settings_map = getattr(self.keyboard, "settings", {}) or {}
        raw_collapsed_groups = settings_map.get("sidebar_collapsed_groups")
        collapsed_groups = (
            {str(item) for item in raw_collapsed_groups}
            if isinstance(raw_collapsed_groups, (list, tuple, set))
            else set()
        )

        group_items: dict[str, tuple[tuple[str, str, Callable[[], None]], ...]] = {
            "mods_env": (
                ("mods", "MOD 中心", lambda: self.show_page("mods")),
                ("enhancement", "LC 增强计划", lambda: self.show_page("enhancement")),
            ),
            "camp_team": (
                ("home", "首页工作台", lambda: self.show_page("home")),
                ("team", "队伍状态", lambda: self.show_page("team")),
                ("loadout", "配装助手", lambda: self.show_page("loadout")),
            ),
            "combat_input": (
                ("combat", "战斗统计", lambda: self.show_page("combat")),
                ("keyboard", "键位与宏", lambda: self.show_page("keyboard")),
            ),
            "settings_help": (
                ("settings", "设置", lambda: self.show_page("settings")),
                ("changelog", "更新日志", self._open_changelog_modal),
                ("diag_export", "诊断导出", self._export_support_diagnostics),
            ),
        }

        for group_id, group_title in SIDEBAR_GROUP_TITLES:
            group = CollapsibleGroup(
                self.navigation.content,
                group_title,
                expanded=group_id not in collapsed_groups,
                bg=SIDEBAR,
                hover_bg=SIDEBAR_HOVER,
                fg=MUTED,
                on_toggle=lambda expanded, gid=group_id: self._on_sidebar_group_toggled(
                    gid, expanded
                ),
                dpi=dpi,
                scale=scale,
            )
            group.pack(fill="x", pady=(0, 3))
            self.nav_groups[group_id] = group
            for item_id, label, command in group_items[group_id]:
                self._add_sidebar_item(group.body, item_id, label, command)

        # Page content host
        self.content = tk.Frame(body, bg=BG, padx=18, pady=14)
        self.content.pack(side="left", fill="both", expand=True)
        self._main_roots.append(self.content)

        self._build_home_page()
        self._build_combat_page()
        self._build_keyboard_page()
        self._build_macro_page()
        self._build_mod_page()
        from .feature_ui import FeaturePages

        self.feature_pages = FeaturePages(self, theme_dict(), RoundedPanel)
        self._build_settings_page()

    def _add_sidebar_item(
        self,
        parent: tk.Frame,
        item_id: str,
        label: str,
        command: Callable[[], None],
    ) -> None:
        row = tk.Frame(parent, bg=SIDEBAR)
        row.pack(fill="x", pady=1)
        indicator = tk.Frame(row, bg=SIDEBAR, width=3)
        indicator.pack(side="left", fill="y", padx=(0, 3), pady=3)
        button = tk.Button(
            row,
            text=label,
            command=command,
            bg=SIDEBAR,
            fg=TEXT_SECONDARY,
            activebackground=SIDEBAR_HOVER,
            activeforeground=TEXT,
            relief="flat",
            bd=0,
            highlightthickness=0,
            anchor="w",
            padx=9,
            pady=2,
            cursor="hand2",
            font=(FONT_FAMILY, 10),
        )
        button.pack(side="left", fill="x", expand=True)
        button.bind("<FocusIn>", lambda event: self.navigation.reveal(event.widget))

        def _on_enter(_event: Any, iid: str = item_id, btn: tk.Button = button) -> None:
            active_nav = "keyboard" if self.current_page == "macro" else self.current_page
            if iid != active_nav:
                btn.configure(bg=SIDEBAR_HOVER, fg=TEXT)

        def _on_leave(_event: Any, iid: str = item_id, btn: tk.Button = button) -> None:
            active_nav = "keyboard" if self.current_page == "macro" else self.current_page
            if iid != active_nav:
                btn.configure(bg=SIDEBAR, fg=TEXT_SECONDARY)

        button.bind("<Enter>", _on_enter, add="+")
        button.bind("<Leave>", _on_leave, add="+")
        self.nav_buttons[item_id] = button
        self.nav_indicators[item_id] = indicator

    def _on_sidebar_group_toggled(self, _group_id: str, _expanded: bool) -> None:
        collapsed = [
            gid for gid, grp in self.nav_groups.items() if not grp.expanded
        ]
        self._save_ui_settings(sidebar_collapsed_groups=collapsed)

    def _apply_nav_button_styles(self) -> None:
        active_nav = "keyboard" if self.current_page == "macro" else self.current_page
        dpi = getattr(self, "_monitor_dpi", window_dpi(self.root))
        for current_id, button in self.nav_buttons.items():
            selected = current_id == active_nav
            try:
                button.configure(
                    bg=ACCENT_SOFT if selected else SIDEBAR,
                    fg=ACCENT_SOFT_TEXT if selected else TEXT_SECONDARY,
                    activebackground=ACCENT_SOFT_HOVER if selected else SIDEBAR_HOVER,
                    activeforeground=ACCENT_SOFT_TEXT if selected else TEXT,
                    font=(
                        FONT_FAMILY,
                        main_pixel_font_size(11, self.main_ui_scale, dpi),
                        "bold" if selected else "normal",
                    ),
                )
            except tk.TclError:
                pass
            indicator = self.nav_indicators.get(current_id)
            if indicator is not None:
                try:
                    indicator.configure(bg=ACCENT if selected else SIDEBAR)
                except tk.TclError:
                    pass

    def _new_page(self, page_id: str) -> tk.Frame:
        page = ScrollablePage(self.content)
        self.pages[page_id] = page
        return page.content

    def _page_heading(
        self,
        parent: tk.Frame,
        title: str,
        subtitle: str,
        *,
        action: tuple[str, Callable[[], None]] | None = None,
        extra_actions: Iterable[tuple[str, Callable[[], None], str]] = (),
    ) -> tk.Frame:
        row = tk.Frame(parent, bg=BG)
        row.pack(fill="x", pady=(0, 10))
        copy = tk.Frame(row, bg=BG)
        copy.pack(side="left", fill="x", expand=True)
        tk.Label(
            copy,
            text=title,
            bg=BG,
            fg=TEXT,
            font=(FONT_FAMILY, 15, "bold"),
        ).pack(anchor="w")
        if subtitle:
            label = tk.Label(
                copy,
                text=subtitle,
                bg=BG,
                fg=MUTED,
                anchor="w",
                justify="left",
                font=(FONT_FAMILY, 8),
            )
            label.pack(fill="x", pady=(2, 0))
            label.bind("<Configure>", self._wrap_mod_description)
        actions_box = tk.Frame(row, bg=BG)
        actions_box.pack(side="right")
        dpi = self._monitor_dpi
        scale = self.main_ui_scale
        if action is not None:
            ActionButton(
                actions_box,
                action[0],
                action[1],
                variant="primary",
                compact=True,
                dpi=dpi,
                scale=scale,
            ).pack(side="right")
        for caption, cmd, variant in extra_actions:
            ActionButton(
                actions_box,
                caption,
                cmd,
                variant=variant,
                compact=True,
                dpi=dpi,
                scale=scale,
            ).pack(side="right", padx=(0, px(6, dpi, scale)))
        return row

    # ------------------------------------------------------------------
    # Customizable Zero-Scroll 2×2 Home Workbench
    # ------------------------------------------------------------------

    def _build_home_page(self) -> None:
        page = self._new_page("home")
        self._page_heading(
            page,
            "首页工作台",
            "一键掌握运行环境、内置模块与实时战况；支持自由增减与排序卡片。",
            action=("＋ 添加功能块", self._open_add_workbench_block_dialog),
            extra_actions=(("恢复默认布局", self._reset_workbench_layout, "secondary"),),
        )
        self._workbench_grid = tk.Frame(page, bg=BG)
        self._workbench_grid.pack(fill="both", expand=True)
        self._workbench_grid.bind("<Configure>", self._on_workbench_resize)
        self._rebuild_workbench_cards()

    def _on_workbench_resize(self, event: tk.Event[Any]) -> None:
        width = int(getattr(event, "width", 0) or 0)
        if width <= 1:
            return
        target_cols = 1 if width < px(560, self._monitor_dpi) else 2
        if target_cols != self._workbench_columns:
            self._workbench_columns = target_cols
            self._layout_workbench_grid()

    def _layout_workbench_grid(self) -> None:
        grid = self._workbench_grid
        if grid is None:
            return
        children = list(grid.winfo_children())
        cols = max(1, self._workbench_columns)
        for col in range(2):
            grid.columnconfigure(col, weight=1 if col < cols else 0, uniform="wb" if col < cols else "")
        gap = px(10, self._monitor_dpi, self.main_ui_scale)
        for index, card in enumerate(children):
            row = index // cols
            col = index % cols
            padx = (0, gap) if cols > 1 and col == 0 else (0, 0)
            pady = (0, gap)
            card.grid(row=row, column=col, sticky="nsew", padx=padx, pady=pady)

    def _rebuild_workbench_cards(self) -> None:
        grid = self._workbench_grid
        if grid is None:
            return
        for child in list(grid.winfo_children()):
            child.destroy()
        self._workbench_builtin_switches.clear()
        self._workbench_health_pill = None
        for key in (
            "wb_runtime_detail",
            "wb_runtime_meta",
            "wb_camp_detail",
            "combat_status",
            "combat_summary",
            "keyboard_status",
            "keyboard_summary",
            "macro_status",
            "macro_summary",
        ):
            self.labels.pop(key, None)

        for index, block_id in enumerate(self._workbench_blocks):
            self._build_workbench_card(grid, block_id, index)
        self._layout_workbench_grid()
        if self._main_roots:
            self._capture_main_ui_bases()
            self._apply_main_ui_scale()
        self._refresh_workbench_cards()

    def _build_workbench_card(self, parent: tk.Frame, block_id: str, index: int) -> None:
        dpi = self._monitor_dpi
        scale = self.main_ui_scale
        title, _desc = WORKBENCH_BLOCK_META.get(block_id, (block_id, ""))
        collapsed = block_id in self._workbench_collapsed
        accent_map = {
            "runtime_health": GREEN,
            "builtin_modules": ACCENT,
            "combat_overview": GOLD,
            "camp_quick": BLUE,
            "input_quick": TEXT_SECONDARY,
        }
        panel = RoundedPanel(
            parent,
            fill=SURFACE,
            outline=BORDER,
            radius=12,
            height=None,
            content_padx=12,
            content_pady=10,
            accent_bar=accent_map.get(block_id, ACCENT),
            accent_side="top",
        )
        card = panel.content

        # Card header with collapse / reorder / remove micro-controls
        hdr = tk.Frame(card, bg=SURFACE)
        hdr.pack(fill="x", pady=(0, 0 if collapsed else 8))
        tk.Label(
            hdr,
            text=title,
            bg=SURFACE,
            fg=TEXT,
            anchor="w",
            font=(FONT_FAMILY, 11, "bold"),
        ).pack(side="left")

        if block_id == "runtime_health":
            self._workbench_health_pill = StatusPill(hdr, "检测中", kind="neutral", dpi=dpi, scale=scale)
            self._workbench_health_pill.pack(side="left", padx=(px(8, dpi, scale), 0))

        ctrl = tk.Frame(hdr, bg=SURFACE)
        ctrl.pack(side="right")

        def _micro_btn(symbol: str, cmd: Callable[[], None], tip: str, enabled: bool = True) -> tk.Button:
            btn = tk.Button(
                ctrl,
                text=symbol,
                command=cmd,
                bg=SURFACE,
                fg=MUTED if enabled else BORDER_STRONG,
                activebackground=SURFACE_ALT,
                activeforeground=TEXT,
                relief="flat",
                bd=0,
                padx=4,
                pady=1,
                state="normal" if enabled else "disabled",
                cursor="hand2" if enabled else "arrow",
                font=(FONT_NUMERIC, 9, "bold"),
            )
            btn.pack(side="left", padx=1)
            Tooltip(btn, tip)
            return btn

        _micro_btn(
            "▸" if collapsed else "▾",
            lambda bid=block_id: self._toggle_workbench_card_collapse(bid),
            "展开卡片" if collapsed else "折叠卡片",
        )
        _micro_btn(
            "‹",
            lambda bid=block_id: self._move_workbench_card(bid, -1),
            "向前移动",
            enabled=index > 0,
        )
        _micro_btn(
            "›",
            lambda bid=block_id: self._move_workbench_card(bid, 1),
            "向后移动",
            enabled=index < len(self._workbench_blocks) - 1,
        )
        _micro_btn(
            "×",
            lambda bid=block_id: self._remove_workbench_card(bid),
            "从工作台移除",
            enabled=len(self._workbench_blocks) > 1,
        )

        if collapsed:
            return

        body = tk.Frame(card, bg=SURFACE)
        body.pack(fill="both", expand=True)

        if block_id == "runtime_health":
            self.labels["wb_runtime_meta"] = tk.Label(
                body,
                text="正在检查 BepInEx 运行环境与游戏版本…",
                bg=SURFACE,
                fg=TEXT_SECONDARY,
                anchor="w",
                justify="left",
                font=(FONT_FAMILY, 9, "bold"),
            )
            self.labels["wb_runtime_meta"].pack(fill="x")
            self.labels["wb_runtime_meta"].bind("<Configure>", self._wrap_mod_description)
            self.labels["wb_runtime_detail"] = tk.Label(
                body,
                text="可在 MOD 中心查看详细诊断结果，修复前自动备份。",
                bg=SURFACE,
                fg=MUTED,
                anchor="w",
                justify="left",
                font=(FONT_FAMILY, 8),
            )
            self.labels["wb_runtime_detail"].pack(fill="x", pady=(4, 10))
            self.labels["wb_runtime_detail"].bind("<Configure>", self._wrap_mod_description)
            actions = tk.Frame(body, bg=SURFACE)
            actions.pack(fill="x")
            ActionButton(
                actions,
                "一键体检",
                self._open_runtime_doctor,
                variant="primary",
                compact=True,
                dpi=dpi,
                scale=scale,
            ).pack(side="left")
            ActionButton(
                actions,
                "打开 MOD 中心",
                lambda: self.show_page("mods"),
                variant="secondary",
                compact=True,
                dpi=dpi,
                scale=scale,
            ).pack(side="left", padx=(px(6, dpi, scale), 0))

        elif block_id == "builtin_modules":
            modules_cfg = self._read_builtin_modules_safe()
            for mod_id, mod_name, tag_text, default_on in BUILTIN_MODULE_SPECS:
                row = tk.Frame(body, bg=SURFACE)
                row.pack(fill="x", pady=2)
                tk.Label(
                    row,
                    text=mod_name,
                    bg=SURFACE,
                    fg=TEXT,
                    anchor="w",
                    font=(FONT_FAMILY, 9, "bold" if default_on else "normal"),
                ).pack(side="left")
                if default_on:
                    StatusPill(row, tag_text, kind="ok", dpi=dpi, scale=scale).pack(
                        side="left", padx=(px(6, dpi, scale), 0)
                    )
                enabled_val = bool(modules_cfg.get(mod_id, {}).get("enabled", default_on))
                sw = ToggleSwitch(
                    row,
                    value=enabled_val,
                    command=lambda val, mid=mod_id: self._toggle_workbench_builtin_module(mid, val),
                    dpi=dpi,
                    scale=scale,
                )
                sw.pack(side="right")
                self._workbench_builtin_switches[mod_id] = sw
            foot = tk.Frame(body, bg=SURFACE)
            foot.pack(fill="x", pady=(6, 0))
            ActionButton(
                foot,
                "调整详细参数 →",
                self._open_builtin_modules_tab,
                variant="subtle",
                compact=True,
                dpi=dpi,
                scale=scale,
            ).pack(side="right")

        elif block_id == "combat_overview":
            self.labels["combat_status"] = tk.Label(
                body,
                text="● 等待战斗桥接数据",
                bg=SURFACE,
                fg=MUTED,
                anchor="w",
                font=(FONT_FAMILY, 9, "bold"),
            )
            self.labels["combat_status"].pack(fill="x")
            self.labels["combat_summary"] = tk.Label(
                body,
                text="总伤害 0\n受击承伤 / 回复 0 / 0",
                bg=SURFACE,
                fg=TEXT,
                anchor="w",
                justify="left",
                font=(FONT_FAMILY, 10),
            )
            self.labels["combat_summary"].pack(fill="x", pady=(4, 10))
            self.labels["combat_summary"].bind("<Configure>", self._wrap_mod_description)
            actions = tk.Frame(body, bg=SURFACE)
            actions.pack(fill="x")
            primary_btn = ActionButton(
                actions,
                "打开 HUD",
                self.hud.show,
                variant="primary",
                compact=True,
                dpi=dpi,
                scale=scale,
            )
            primary_btn.pack(side="left")
            secondary_btn = ActionButton(
                actions,
                "查看详情",
                lambda: self.show_page("combat"),
                variant="secondary",
                compact=True,
                dpi=dpi,
                scale=scale,
            )
            secondary_btn.pack(side="left", padx=(px(6, dpi, scale), 0))
            self.module_action_buttons["combat_status_primary"] = primary_btn
            self.module_action_buttons["combat_status_secondary"] = secondary_btn

        elif block_id == "camp_quick":
            self.labels["wb_camp_detail"] = tk.Label(
                body,
                text="配装助手支持方案预设；队伍状态按需开启，支持悬浮队伍小窗。",
                bg=SURFACE,
                fg=MUTED,
                anchor="w",
                justify="left",
                font=(FONT_FAMILY, 8),
            )
            self.labels["wb_camp_detail"].pack(fill="x", pady=(0, 8))
            self.labels["wb_camp_detail"].bind("<Configure>", self._wrap_mod_description)
            btn_grid = tk.Frame(body, bg=SURFACE)
            btn_grid.pack(fill="x")
            btn_grid.columnconfigure(0, weight=1, uniform="camp_q")
            btn_grid.columnconfigure(1, weight=1, uniform="camp_q")
            quick_items = (
                ("灵魂石工坊", self._open_soulstone_workshop, "soft"),
                ("配装助手", lambda: self.show_page("loadout"), "secondary"),
                ("队伍状态", lambda: self.show_page("team"), "secondary"),
                ("弹出队伍小窗", self._toggle_team_mini, "subtle"),
            )
            for idx, (lbl, cmd, var) in enumerate(quick_items):
                ActionButton(
                    btn_grid,
                    lbl,
                    cmd,
                    variant=var,
                    compact=True,
                    dpi=dpi,
                    scale=scale,
                ).grid(
                    row=idx // 2,
                    column=idx % 2,
                    sticky="ew",
                    padx=(0, px(6, dpi, scale)) if idx % 2 == 0 else (0, 0),
                    pady=(0, px(6, dpi, scale)) if idx < 2 else (0, 0),
                )

        elif block_id == "input_quick":
            self.labels["keyboard_status"] = tk.Label(
                body,
                text="● 悬浮窗已隐藏",
                bg=SURFACE,
                fg=MUTED,
                anchor="w",
                font=(FONT_FAMILY, 9, "bold"),
            )
            self.labels["keyboard_status"].pack(fill="x")
            self.labels["keyboard_summary"] = tk.Label(
                body,
                text="—",
                bg=SURFACE,
                fg=TEXT,
                anchor="w",
                justify="left",
                font=(FONT_FAMILY, 9),
            )
            self.labels["keyboard_summary"].pack(fill="x", pady=(2, 6))
            self.labels["macro_status"] = tk.Label(
                body,
                text="● 前台限定 · 默认停用",
                bg=SURFACE,
                fg=MUTED,
                anchor="w",
                font=(FONT_FAMILY, 8),
            )
            self.labels["macro_status"].pack(fill="x")
            self.labels["macro_summary"] = tk.Label(
                body,
                text="—",
                bg=SURFACE,
                fg=TEXT_SECONDARY,
                anchor="w",
                font=(FONT_FAMILY, 9),
            )
            self.labels["macro_summary"].pack(fill="x", pady=(2, 8))
            actions = tk.Frame(body, bg=SURFACE)
            actions.pack(fill="x")
            ActionButton(
                actions,
                "显示 / 隐藏键位",
                self.keyboard.toggle_visible,
                variant="primary",
                compact=True,
                dpi=dpi,
                scale=scale,
            ).pack(side="left")
            ActionButton(
                actions,
                "编辑宏",
                self.macro_feature.open_window,
                variant="secondary",
                compact=True,
                dpi=dpi,
                scale=scale,
            ).pack(side="left", padx=(px(6, dpi, scale), 0))

    def _toggle_workbench_card_collapse(self, block_id: str) -> None:
        if block_id in self._workbench_collapsed:
            self._workbench_collapsed.remove(block_id)
        else:
            self._workbench_collapsed.add(block_id)
        self._save_ui_settings(home_workbench_collapsed=sorted(self._workbench_collapsed))
        self._rebuild_workbench_cards()

    def _move_workbench_card(self, block_id: str, delta: int) -> None:
        if block_id not in self._workbench_blocks:
            return
        idx = self._workbench_blocks.index(block_id)
        target = idx + delta
        if not 0 <= target < len(self._workbench_blocks):
            return
        self._workbench_blocks[idx], self._workbench_blocks[target] = (
            self._workbench_blocks[target],
            self._workbench_blocks[idx],
        )
        self._save_ui_settings(home_workbench_blocks=list(self._workbench_blocks))
        self._rebuild_workbench_cards()

    def _remove_workbench_card(self, block_id: str) -> None:
        if len(self._workbench_blocks) <= 1 or block_id not in self._workbench_blocks:
            return
        self._workbench_blocks.remove(block_id)
        self._workbench_collapsed.discard(block_id)
        self._save_ui_settings(
            home_workbench_blocks=list(self._workbench_blocks),
            home_workbench_collapsed=sorted(self._workbench_collapsed),
        )
        self._rebuild_workbench_cards()

    def _add_workbench_card(self, block_id: str) -> None:
        if block_id not in WORKBENCH_BLOCK_META or block_id in self._workbench_blocks:
            return
        self._workbench_blocks.append(block_id)
        self._workbench_collapsed.discard(block_id)
        self._save_ui_settings(
            home_workbench_blocks=list(self._workbench_blocks),
            home_workbench_collapsed=sorted(self._workbench_collapsed),
        )
        self._rebuild_workbench_cards()

    def _reset_workbench_layout(self) -> None:
        """Reset ONLY homepage cards and sidebar collapse state; keep all user configs/MODs."""
        self._workbench_blocks = list(DEFAULT_WORKBENCH_BLOCKS)
        self._workbench_collapsed.clear()
        for group in self.nav_groups.values():
            group.set_expanded(True, notify=False)
        self._save_ui_settings(
            home_workbench_blocks=list(self._workbench_blocks),
            home_workbench_collapsed=[],
            sidebar_collapsed_groups=[],
        )
        self._rebuild_workbench_cards()

    def _open_add_workbench_block_dialog(self) -> None:
        dpi = self._monitor_dpi
        scale = self.main_ui_scale
        dialog = tk.Toplevel(self.root)
        dialog.title("添加首页功能块")
        dialog.configure(bg=BG)
        dialog.transient(self.root)
        dialog.resizable(False, False)

        body = tk.Frame(dialog, bg=BG, padx=px(18, dpi, scale), pady=px(14, dpi, scale))
        body.pack(fill="both", expand=True)
        tk.Label(
            body,
            text="选择要显示在首页工作台的功能块",
            bg=BG,
            fg=TEXT,
            anchor="w",
            font=font_spec("card_title", dpi=dpi, scale=scale),
        ).pack(fill="x", pady=(0, px(10, dpi, scale)))

        for block_id, title, desc in ALL_WORKBENCH_BLOCKS:
            present = block_id in self._workbench_blocks
            row_panel = RoundedPanel(
                body,
                fill=SURFACE,
                outline=BORDER,
                radius=10,
                height=None,
                content_padx=px(10, dpi, scale),
                content_pady=px(8, dpi, scale),
            )
            row_panel.pack(fill="x", pady=(0, px(6, dpi, scale)))
            r = row_panel.content
            copy = tk.Frame(r, bg=SURFACE)
            copy.pack(side="left", fill="x", expand=True)
            tk.Label(
                copy,
                text=title,
                bg=SURFACE,
                fg=TEXT,
                anchor="w",
                font=font_spec("body_bold", dpi=dpi, scale=scale),
            ).pack(fill="x")
            tk.Label(
                copy,
                text=desc,
                bg=SURFACE,
                fg=MUTED,
                anchor="w",
                font=font_spec("caption", dpi=dpi, scale=scale),
            ).pack(fill="x")

            def _toggle_block(bid: str = block_id, is_on: bool = present) -> None:
                if is_on:
                    self._remove_workbench_card(bid)
                else:
                    self._add_workbench_card(bid)
                _close()

            ActionButton(
                r,
                "已在首页" if present else "添加",
                _toggle_block,
                variant="subtle" if present else "primary",
                compact=True,
                dpi=dpi,
                scale=scale,
            ).pack(side="right", padx=(px(10, dpi, scale), 0))

        foot = tk.Frame(body, bg=BG)
        foot.pack(fill="x", pady=(px(6, dpi, scale), 0))

        def _close() -> None:
            try:
                dialog.grab_release()
            except tk.TclError:
                pass
            try:
                dialog.destroy()
            except tk.TclError:
                pass

        ActionButton(foot, "完成", _close, variant="secondary", compact=True, dpi=dpi, scale=scale).pack(
            side="right"
        )
        dialog.bind("<Escape>", lambda _e: _close())
        dialog.update_idletasks()
        center_window_over(
            dialog,
            self.root,
            max(px(460, dpi, scale), dialog.winfo_reqwidth()),
            dialog.winfo_reqheight(),
        )
        try:
            dialog.grab_set()
        except tk.TclError:
            pass

    def _read_builtin_modules_safe(self) -> dict[str, dict[str, Any]]:
        if self.game_features is None or not hasattr(self.game_features, "builtin_modules"):
            return {}
        try:
            return dict(self.game_features.builtin_modules())
        except Exception:
            return {}

    def _toggle_workbench_builtin_module(self, module_id: str, enabled: bool) -> None:
        if self.game_features is None or not hasattr(self.game_features, "set_builtin_module"):
            return
        if (
            enabled
            and not getattr(self.game_features, "is_demo", False)
            and hasattr(self.game_features, "runtime_installed")
            and not self.game_features.runtime_installed()
        ):
            if not self.ensure_game_runtime():
                sw = self._workbench_builtin_switches.get(module_id)
                if sw is not None:
                    sw.set(False, notify=False)
                return
        try:
            self.game_features.set_builtin_module(module_id, enabled=bool(enabled))
        except GameFeatureError as exc:
            messagebox.showwarning("内置模块", str(exc), parent=self.root)
            sw = self._workbench_builtin_switches.get(module_id)
            if sw is not None:
                sw.set(not enabled, notify=False)
            return
        if self.mod_center is not None and hasattr(self.mod_center, "refresh"):
            try:
                self.mod_center.refresh(force=True)
            except Exception:
                pass

    def _open_builtin_modules_tab(self) -> None:
        self.show_page("mods")
        if self.mod_center is not None and hasattr(self.mod_center, "focus_tab"):
            try:
                self.mod_center.focus_tab("builtin")
            except Exception:
                pass

    def _open_runtime_doctor(self) -> None:
        self.show_page("mods")
        if self.mod_center is not None and hasattr(self.mod_center, "open_doctor_dialog"):
            try:
                self.mod_center.open_doctor_dialog()
                return
            except Exception:
                pass
        if self.runtime_doctor is None:
            messagebox.showinfo("运行环境体检", "请先在设置中定位 LostCastle2.exe。", parent=self.root)
            return
        try:
            diag = self.runtime_doctor.diagnose()
        except Exception as exc:
            messagebox.showerror("运行环境体检失败", str(exc), parent=self.root)
            return
        lines = [
            f"状态：{diag.summary}",
            f"Unity 版本：{diag.unity_version or '未检测到'}",
            f"BepInEx 版本：{diag.bepinex_version or '未安装'}",
            "",
            *[f"• [{item.severity.upper()}] {item.title}：{item.detail}" for item in diag.findings],
        ]
        messagebox.showinfo("运行环境体检结果", "\n".join(lines), parent=self.root)

    def _schedule_doctor_diag_refresh(self, *, force: bool = False) -> None:
        if self.runtime_doctor is None or self._doctor_diag_busy or self._closed:
            return
        now = time.monotonic()
        if not force and self._doctor_diag_cache is not None and (now - self._doctor_diag_time) < 10.0:
            return
        self._doctor_diag_busy = True
        doctor = self.runtime_doctor
        results = self._doctor_diag_results

        def worker() -> None:
            try:
                diag = doctor.diagnose()
            except Exception as exc:
                results.put(("error", exc))
            else:
                results.put(("ok", diag))

        threading.Thread(target=worker, name="LC2RuntimeHealth", daemon=True).start()

    def _drain_doctor_diag_results(self) -> None:
        try:
            kind, value = self._doctor_diag_results.get_nowait()
        except queue.Empty:
            return
        self._doctor_diag_busy = False
        self._doctor_diag_time = time.monotonic()
        if kind == "ok":
            self._doctor_diag_cache = value
            self._refresh_workbench_cards()
            self._refresh_settings_runtime_info()

    def _refresh_workbench_cards(self) -> None:
        # Built-in switches sync
        modules_cfg = self._read_builtin_modules_safe()
        for mod_id, _name, _tag, default_on in BUILTIN_MODULE_SPECS:
            sw = self._workbench_builtin_switches.get(mod_id)
            if sw is not None:
                try:
                    if sw.winfo_exists():
                        sw.set(bool(modules_cfg.get(mod_id, {}).get("enabled", default_on)), notify=False)
                except tk.TclError:
                    pass

        # Camp quick summary
        camp_lbl = self.labels.get("wb_camp_detail")
        if camp_lbl is not None:
            try:
                if camp_lbl.winfo_exists():
                    team_on = False
                    preset_count = 0
                    if self.game_features is not None:
                        try:
                            team_on = bool(self.game_features.settings().get("team_enabled", False))
                        except Exception:
                            pass
                        if hasattr(self.game_features, "list_presets"):
                            try:
                                preset_count = len(self.game_features.list_presets())
                            except Exception:
                                pass
                    camp_text = (
                        f"队伍读取：{'已开启' if team_on else '按需开启'}  ·  "
                        f"已保存配装方案：{preset_count} 套"
                    )
                    if camp_lbl.cget("text") != camp_text:
                        camp_lbl.configure(text=camp_text)
            except tk.TclError:
                pass

        # Runtime health card
        diag = self._doctor_diag_cache
        pill = self._workbench_health_pill
        meta_lbl = self.labels.get("wb_runtime_meta")
        detail_lbl = self.labels.get("wb_runtime_detail")
        if diag is not None and pill is not None and meta_lbl is not None and detail_lbl is not None:
            try:
                if pill.winfo_exists():
                    if diag.status == "ready":
                        pill.set_status("● 就绪", "ok")
                    elif diag.status == "needs_attention":
                        pill.set_status("● 需关注", "warn")
                    else:
                        pill.set_status("● 异常", "error")
                    unity_txt = diag.unity_version or "待识别"
                    bep_txt = diag.bepinex_version or "未安装"
                    meta_lbl.configure(text=f"Unity {unity_txt}  ·  BepInEx {bep_txt}")
                    detail_lbl.configure(text=diag.summary)
            except tk.TclError:
                pass
        elif self.runtime_doctor is None and pill is not None and meta_lbl is not None:
            try:
                if pill.winfo_exists():
                    pill.set_status("待定位", "neutral")
                    meta_lbl.configure(text="请在设置中定位 LostCastle2.exe 后体检")
            except tk.TclError:
                pass

    # ------------------------------------------------------------------
    # Combat Page (auto-height cards, H-10 scope & sort, reset_run, M-04 diff)
    # ------------------------------------------------------------------

    def _build_combat_page(self) -> None:
        page = self._new_page("combat")
        self._page_heading(
            page,
            "战斗统计",
            "完整详情在主窗口；游戏中只保留紧凑悬浮 HUD。",
            action=("打开紧凑 HUD", self.hud.show),
            extra_actions=(("清空统计", self._reset_combat_run, "secondary"),),
        )
        self.labels["combat_connection"] = tk.Label(
            page,
            text="● 等待战斗桥接数据",
            bg=SURFACE_ALT,
            fg=MUTED,
            anchor="w",
            padx=12,
            pady=7,
            highlightthickness=1,
            highlightbackground=BORDER,
            font=(FONT_FAMILY, 9, "bold"),
        )
        self.labels["combat_connection"].pack(fill="x", pady=(0, 8))

        cards = tk.Frame(page, bg=BG)
        cards.pack(fill="x")
        self._combat_metric_cards_frame = cards
        self._combat_metric_panels = [
            self._metric_card(cards, 0, "造成伤害", "combat_damage", "combat_boss", GOLD, title_key="combat_damage_title"),
            self._metric_card(cards, 1, "近 10 秒秒伤", "combat_dps", "combat_boss_dps", GREEN),
            self._metric_card(cards, 2, TAKEN_DAMAGE_LABEL, "combat_hp", "combat_heal", RED),
            self._metric_card(cards, 3, "法力消耗", "combat_mp", "combat_mp_gain", BLUE),
        ]
        self._layout_combat_metric_cards(4)
        cards.bind("<Configure>", self._on_combat_cards_resize)

        self.labels["combat_rounding_hint"] = tk.Label(
            page,
            text=COMBAT_ROUNDING_HINT,
            bg=BG,
            fg=MUTED,
            anchor="w",
            font=(FONT_FAMILY, 8),
        )
        self.labels["combat_rounding_hint"].pack(fill="x", pady=(5, 0))

        # Auto-height multiplayer team panel (eliminates double-DPI vertical inflation)
        team_panel = RoundedPanel(
            page,
            height=None,
            content_padx=12,
            content_pady=8,
        )
        self.combat_team_panel = team_panel
        team = team_panel.content
        team_heading = tk.Frame(team, bg=SURFACE)
        team_heading.pack(fill="x", pady=(0, 4))
        self.labels["combat_team_heading"] = tk.Label(
            team_heading,
            text="队伍伤害",
            bg=SURFACE,
            fg=TEXT,
            anchor="w",
            font=(FONT_FAMILY, 9, "bold"),
        )
        self.labels["combat_team_heading"].pack(side="left")
        self.labels["combat_team_unattributed"] = tk.Label(
            team_heading,
            text="",
            bg=SURFACE,
            fg=MUTED,
            anchor="e",
            font=(FONT_FAMILY, 8),
        )
        self.labels["combat_team_unattributed"].pack(side="right")
        team_scroll_host = tk.Frame(team, bg=SURFACE)
        team_scroll_host.pack(fill="both", expand=True)
        self.combat_team_canvas = tk.Canvas(
            team_scroll_host,
            bg=SURFACE,
            highlightthickness=0,
            bd=0,
            height=px(66, self._monitor_dpi, self.main_ui_scale),
        )
        self.combat_team_canvas.pack(side="top", fill="both", expand=True)
        self.combat_team_scrollbar = ttk.Scrollbar(
            team_scroll_host,
            orient="horizontal",
            command=self.combat_team_canvas.xview,
        )
        self.combat_team_canvas.configure(
            xscrollcommand=self.combat_team_scrollbar.set
        )
        team_grid = tk.Frame(self.combat_team_canvas, bg=SURFACE)
        self.combat_team_grid = team_grid
        self._combat_team_grid_window = self.combat_team_canvas.create_window(
            0,
            0,
            anchor="nw",
            window=team_grid,
        )
        team_grid.bind("<Configure>", self._resize_combat_team_grid)
        self.combat_team_canvas.bind("<Configure>", self._resize_combat_team_grid)
        for column in range(MAX_PARTY_MEMBERS):
            team_grid.grid_columnconfigure(column, weight=1, uniform="party")
        for index in range(MAX_PARTY_MEMBERS):
            player = tk.Frame(team_grid, bg=SURFACE)
            player.grid(
                row=0,
                column=index,
                sticky="nsew",
                padx=(0 if index == 0 else 7, 7),
            )
            player_heading = tk.Frame(player, bg=SURFACE)
            player_heading.pack(fill="x")
            name = tk.Label(
                player_heading,
                text="队友",
                bg=SURFACE,
                fg=TEXT,
                anchor="w",
                font=(FONT_FAMILY, 9, "bold"),
            )
            name.pack(side="left")
            boss = tk.Label(
                player_heading,
                text="Boss 0",
                bg=SURFACE,
                fg=RED,
                anchor="e",
                font=(FONT_FAMILY, 8),
            )
            boss.pack(side="right")
            damage = tk.Label(
                player,
                text="伤害 0 · 0%",
                bg=SURFACE,
                fg=GOLD,
                anchor="w",
                font=(FONT_FAMILY, 8),
            )
            damage.pack(fill="x")
            share_bar = tk.Canvas(
                player,
                bg=SURFACE,
                height=max(4, round(6 * self.main_ui_scale)),
                highlightthickness=0,
                bd=0,
            )
            share_bar.pack(fill="x", pady=(2, 2))
            share_bar.bind(
                "<Configure>",
                lambda _event, bar_index=index: self._draw_combat_team_share(bar_index),
            )
            self.combat_team_cells.append(player)
            self.combat_team_labels.append((name, damage, boss))
            self.combat_team_bars.append(share_bar)

        # Source Breakdown Panel with Damage / Resource / All SegmentedControl (H-10)
        detail_panel = RoundedPanel(
            page,
            height=None,
            content_padx=12,
            content_pady=8,
        )
        self.combat_detail_panel = detail_panel
        detail_panel.pack(fill="both", expand=True, pady=(8, 0))
        detail = detail_panel.content
        heading = tk.Frame(detail, bg=SURFACE)
        heading.pack(fill="x", pady=(0, 6))
        self.labels["combat_detail_title"] = tk.Label(
            heading,
            text="来源明细",
            bg=SURFACE,
            fg=TEXT,
            font=(FONT_FAMILY, 10, "bold"),
        )
        self.labels["combat_detail_title"].pack(side="left")
        self.combat_source_filter_seg = SegmentedControl(
            heading,
            (
                ("damage", "伤害来源"),
                ("resource", "回复与法力"),
                ("all", "全部来源"),
            ),
            value="damage",
            command=self._set_combat_source_filter,
            dpi=self._monitor_dpi,
            scale=self.main_ui_scale,
            compact=True,
        )
        self.combat_source_filter_seg.pack(side="left", padx=(px(10, self._monitor_dpi, self.main_ui_scale), 0))

        if self.combat_diagnostics is not None:
            self.diagnostics_export_button = ActionButton(
                heading,
                "导出对局",
                self._export_candidate_diagnostics,
                variant="secondary",
                compact=True,
                dpi=self._monitor_dpi,
                scale=self.main_ui_scale,
            )
            self.diagnostics_export_button.pack(side="right")
            self.diagnostics_toggle_button = ActionButton(
                heading,
                "暂停记录",
                self._toggle_candidate_diagnostics,
                variant="subtle",
                compact=True,
                dpi=self._monitor_dpi,
                scale=self.main_ui_scale,
            )
            self.diagnostics_toggle_button.pack(side="right", padx=(0, px(5, self._monitor_dpi, self.main_ui_scale)))
            self.labels["combat_diagnostics"] = tk.Label(
                heading,
                text="候选诊断 · 正在读取状态",
                bg=SURFACE,
                fg=MUTED,
                anchor="e",
                font=(FONT_FAMILY, 8, "bold"),
            )
            self.labels["combat_diagnostics"].pack(side="right", padx=(0, 8))
        self.labels["combat_detail_hint"] = tk.Label(
            heading,
            text="尚无事件；连接后按来源显示有效值",
            bg=SURFACE,
            fg=MUTED,
            font=(FONT_FAMILY, 8),
        )
        self.labels["combat_detail_hint"].pack(side="right", padx=(0, 8))

        tree_host = tk.Frame(detail, bg=SURFACE)
        self.combat_tree = ttk.Treeview(
            tree_host,
            columns=("source", "damage", "healing", "mp_spent", "mp_gained"),
            show="headings",
            style="Toolbox.Treeview",
            height=4,
        )
        tk_scaling = float(self.root.tk.call("tk", "scaling"))
        numeric_width = max(
            combat_table_numeric_width(tk_scaling, self.main_ui_scale),
            measure_text(
                self.root,
                "999,999,999",
                font_spec("body", dpi=self._monitor_dpi, scale=self.main_ui_scale),
            )
            + 18,
        )
        for column, title, width, anchor in (
            ("source", "来源", combat_table_source_width(tk_scaling), "w"),
            ("damage", "伤害", numeric_width, "e"),
            ("healing", "有效回复", numeric_width, "e"),
            ("mp_spent", "法力消耗", numeric_width, "e"),
            ("mp_gained", "法力恢复", numeric_width, "e"),
        ):
            self.combat_tree.heading(column, text=title)
            self.combat_tree.column(column, width=width, anchor=anchor, stretch=column == "source")
        combat_scrollbar = ttk.Scrollbar(
            tree_host,
            orient="vertical",
            command=self.combat_tree.yview,
            style="Toolbox.Vertical.TScrollbar",
        )
        self.combat_tree.configure(yscrollcommand=combat_scrollbar.set)
        self.combat_tree.pack(side="left", fill="both", expand=True)
        combat_scrollbar.pack(side="right", fill="y")
        self.labels["combat_totals"] = tk.Label(
            detail,
            text=f"{TAKEN_DAMAGE_LABEL}、实际战斗掉血、减伤与治疗溢出会分列，不互相替代。",
            bg=SURFACE,
            fg=MUTED,
            anchor="w",
            font=(FONT_FAMILY, 8),
        )
        self.labels["combat_totals"].pack(side="bottom", fill="x", pady=(6, 0))
        tree_host.pack(fill="both", expand=True)

    def _on_combat_cards_resize(self, event: tk.Event[Any]) -> None:
        width = int(getattr(event, "width", 0) or 0)
        if width <= 1:
            return
        cols = 2 if width < px(640, self._monitor_dpi) else 4
        if cols != self._combat_metric_columns:
            self._layout_combat_metric_cards(cols)

    def _layout_combat_metric_cards(self, cols: int) -> None:
        frame = self._combat_metric_cards_frame
        if frame is None:
            return
        self._combat_metric_columns = cols
        for col in range(4):
            frame.grid_columnconfigure(
                col,
                weight=1 if col < cols else 0,
                uniform="combat" if col < cols else "",
            )
        gap = 6
        for idx, panel in enumerate(self._combat_metric_panels):
            r = idx // cols
            c = idx % cols
            panel.grid(
                row=r,
                column=c,
                sticky="nsew",
                padx=(0 if c == 0 else gap, 0),
                pady=(0 if r == 0 else gap, 0),
            )

    def _metric_card(
        self,
        parent: tk.Frame,
        column: int,
        title: str,
        value_key: str,
        detail_key: str,
        accent: str,
        *,
        title_key: str | None = None,
    ) -> RoundedPanel:
        panel = RoundedPanel(
            parent,
            height=None,
            content_padx=11,
            content_pady=8,
            accent_bar=accent,
            accent_side="top",
        )
        card = panel.content
        lbl_title = tk.Label(
            card,
            text=title,
            bg=SURFACE,
            fg=MUTED,
            anchor="w",
            font=(FONT_FAMILY, 8, "bold"),
        )
        lbl_title.pack(fill="x")
        if title_key is not None:
            self.labels[title_key] = lbl_title
        self.labels[value_key] = tk.Label(
            card,
            text="0",
            bg=SURFACE,
            fg=accent,
            anchor="w",
            font=(FONT_NUMERIC, 20, "bold"),
        )
        self.labels[value_key].pack(fill="x", pady=(2, 0))
        self.labels[detail_key] = tk.Label(
            card,
            text="等待数据",
            bg=SURFACE,
            fg=MUTED,
            anchor="w",
            justify="left",
            font=(FONT_FAMILY, 8),
        )
        self.labels[detail_key].pack(fill="x", pady=(2, 0))
        return panel

    def _set_combat_source_filter(self, filter_mode: str) -> None:
        self._combat_source_filter = filter_mode
        self._combat_tree_sig = None
        self._refresh_combat()

    def _reset_combat_run(self) -> None:
        if hasattr(self.combat_aggregator, "reset_run"):
            self.combat_aggregator.reset_run()
        else:
            self.combat_aggregator.reset()
        self._combat_tree_sig = None
        self._combat_page_sig = None
        self.hud._last_refresh_sig = None
        self._refresh_combat()
        self._refresh_module_statuses()
        self.hud.refresh()

    # ------------------------------------------------------------------
    # Unified 键位与宏 (Keyboard + Macro pages sharing a top SegmentedControl)
    # ------------------------------------------------------------------

    def _build_input_page_tabs(self, parent: tk.Frame, active_key: str) -> None:
        bar = tk.Frame(parent, bg=BG)
        bar.pack(fill="x", pady=(0, 8))
        seg = SegmentedControl(
            bar,
            (("keyboard", "按键显示"), ("macro", "按键宏")),
            value=active_key,
            command=lambda key: self.show_page(key),
            dpi=self._monitor_dpi,
            scale=self.main_ui_scale,
        )
        seg.pack(side="left")
        self.input_tab_segs[active_key] = seg

    def _build_keyboard_page(self) -> None:
        page = self._new_page("keyboard")
        self._build_input_page_tabs(page, "keyboard")
        self._page_heading(
            page,
            "按键显示",
            "按键按设备真实物理位置排列；可切换键盘或手柄，点击完整设置调整配色与按键。",
            action=("显示 / 隐藏", self.keyboard.toggle_visible),
            extra_actions=(("打开完整设置", self.keyboard.open_settings, "secondary"),),
        )
        preview_panel = RoundedPanel(
            page,
            fill="#202B35",
            outline="#526674",
            radius=14,
            height=300,
            content_padx=12,
            content_pady=9,
        )
        preview_panel.pack(fill="both", expand=True)
        preview_host = preview_panel.content
        top = tk.Frame(preview_host, bg="#202B35")
        top.pack(fill="x")
        self.labels["keyboard_page_status"] = tk.Label(
            top,
            text="● 悬浮窗已隐藏",
            bg="#202B35",
            fg="#9FB1BD",
            font=(FONT_FAMILY, 8, "bold"),
        )
        self.labels["keyboard_page_status"].pack(side="left")
        tk.Label(
            top,
            text="实时布局预览",
            bg="#202B35",
            fg="#9FB1BD",
            font=(FONT_FAMILY, 8),
        ).pack(side="right")
        self.keyboard_canvas = tk.Canvas(
            preview_host,
            bg="#202B35",
            highlightthickness=0,
            height=245,
        )
        self.keyboard_canvas.pack(fill="both", expand=True, pady=(5, 0))
        self.keyboard_canvas.bind(
            "<Configure>", lambda _event: self._draw_keyboard_preview(force=True)
        )

        controls = tk.Frame(page, bg=BG)
        controls.pack(fill="x", pady=(10, 0))
        self.labels["keyboard_page_summary"] = tk.Label(
            controls,
            text="正在读取设置…",
            bg=BG,
            fg=MUTED,
            anchor="w",
            justify="left",
            font=(FONT_FAMILY, 8),
        )
        self.labels["keyboard_page_summary"].pack(side="left", fill="x", expand=True)
        dpi = self._monitor_dpi
        scale = self.main_ui_scale
        self.input_mode_buttons["gamepad"] = ActionButton(
            controls,
            "手柄",
            lambda: self._set_input_display_mode("gamepad"),
            variant="secondary",
            compact=True,
            dpi=dpi,
            scale=scale,
        )
        self.input_mode_buttons["keyboard"] = ActionButton(
            controls,
            "键盘",
            lambda: self._set_input_display_mode("keyboard"),
            variant="primary",
            compact=True,
            dpi=dpi,
            scale=scale,
        )
        self.input_mode_buttons["gamepad"].pack(side="right", padx=(px(6, dpi, scale), 0))
        self.input_mode_buttons["keyboard"].pack(side="right", padx=(px(6, dpi, scale), 0))

    def _build_macro_page(self) -> None:
        dpi = self._monitor_dpi
        scale = self.main_ui_scale
        page = self._new_page("macro")
        self._build_input_page_tabs(page, "macro")
        self._page_heading(
            page,
            "按键宏",
            "直接在列表下方开关启停方案，或打开完整宏编辑器调整触发键与步骤。",
            action=("打开宏编辑器", self.macro_feature.open_window),
            extra_actions=(
                ("停止全部", lambda: self.macro_feature.controller.stop_all("toolbox_stop"), "secondary"),
            ),
        )
        safety_panel = RoundedPanel(
            page,
            fill=AMBER_BG,
            outline=AMBER_BORDER,
            radius=10,
            height=None,
            content_padx=12,
            content_pady=7,
        )
        safety_panel.pack(fill="x", pady=(0, 8))
        safety = safety_panel.content
        tk.Label(
            safety,
            text="紧急停止：Ctrl + Shift + F12",
            bg=AMBER_BG,
            fg=AMBER,
            font=(FONT_FAMILY, 9, "bold"),
        ).pack(side="left")
        tk.Label(
            safety,
            text="切出游戏、游戏退出或修改配置时也会立即停止并释放按键。",
            bg=AMBER_BG,
            fg=TEXT_SECONDARY,
            font=(FONT_FAMILY, 8),
        ).pack(side="right")

        tree_panel = RoundedPanel(page, height=None, content_padx=8, content_pady=8)
        tree_panel.pack(fill="both", expand=True)
        tree_host = tree_panel.content
        self.macro_tree = ttk.Treeview(
            tree_host,
            columns=("enabled", "name", "trigger", "mode", "steps"),
            show="headings",
            style="Toolbox.Treeview",
            height=8,
            selectmode="browse",
        )
        initial = macro_tree_column_widths(640, dpi=dpi, scale=scale)
        for column, title, anchor in (
            ("enabled", "状态", "center"),
            ("name", "名称", "w"),
            ("trigger", "触发组合", "center"),
            ("mode", "运行方式", "center"),
            ("steps", "步骤", "center"),
        ):
            self.macro_tree.heading(column, text=title, anchor=anchor)
            self.macro_tree.column(
                column,
                width=initial[column],
                minwidth=min(initial[column], 60),
                anchor=anchor,
                stretch=column == "name",
            )
        macro_scroll = ttk.Scrollbar(
            tree_host,
            orient="vertical",
            command=self.macro_tree.yview,
            style="Toolbox.Vertical.TScrollbar",
        )
        self.macro_tree.configure(yscrollcommand=macro_scroll.set)
        self.macro_tree.pack(side="left", fill="both", expand=True)
        macro_scroll.pack(side="right", fill="y")
        self.macro_tree.bind("<<TreeviewSelect>>", self._show_full_macro_description)
        self.macro_tree.bind("<Configure>", self._resize_macro_tree_columns)
        self.macro_tree.bind("<Double-1>", self._on_macro_tree_double_click)
        self.macro_tree.bind("<space>", self._on_macro_tree_space)

        # Inline quick enable/disable strip directly below macro list
        quick_panel = RoundedPanel(page, height=None, content_padx=12, content_pady=8)
        quick_panel.pack(fill="x", pady=(8, 0))
        quick = quick_panel.content
        quick_right = tk.Frame(quick, bg=SURFACE)
        quick_right.pack(side="right", padx=(px(10, dpi, scale), 0))
        self._macro_inline_state_label = tk.Label(
            quick_right,
            text="未选择",
            bg=SURFACE,
            fg=MUTED,
            font=(FONT_FAMILY, 9, "bold"),
        )
        self._macro_inline_state_label.pack(side="left", padx=(0, px(8, dpi, scale)))
        self._macro_inline_switch = ToggleSwitch(
            quick_right,
            value=False,
            command=self._on_macro_inline_toggle,
            dpi=dpi,
            scale=scale,
            state="disabled",
        )
        self._macro_inline_switch.pack(side="left")

        self.labels["macro_full_description"] = tk.Label(
            quick,
            text="选择一个方案后，这里显示完整名称与限制，可直接开关启用。",
            bg=SURFACE,
            fg=TEXT_SECONDARY,
            anchor="w",
            justify="left",
            wraplength=560,
            font=(FONT_FAMILY, 8),
        )
        self.labels["macro_full_description"].pack(side="left", fill="x", expand=True)
        self.labels["macro_full_description"].bind("<Configure>", self._wrap_mod_description)

        actions = tk.Frame(page, bg=BG)
        actions.pack(fill="x", pady=(6, 0))
        self.labels["macro_page_status"] = tk.Label(
            actions,
            text="所有示例默认停用。",
            bg=BG,
            fg=MUTED,
            font=(FONT_FAMILY, 8),
        )
        self.labels["macro_page_status"].pack(side="left")

    def _resize_macro_tree_columns(self, event: tk.Event[Any]) -> None:
        if not hasattr(self, "macro_tree") or event.widget is not self.macro_tree:
            return
        widths = macro_tree_column_widths(
            max(320, int(event.width) - 6),
            dpi=self._monitor_dpi,
            scale=self.main_ui_scale,
        )
        for col, w in widths.items():
            self.macro_tree.column(col, width=w)

    def _on_macro_profiles_changed(self) -> None:
        self._macro_tree_sig = None
        try:
            self._refresh_macro_rows()
            self._refresh_module_statuses()
        except tk.TclError:
            pass

    def _on_macro_inline_toggle(self, enabled: bool) -> None:
        profile_id = self._macro_selected_profile_id
        if not profile_id:
            return
        setter = getattr(self.macro_feature, "set_profile_enabled", None)
        toggler = getattr(self.macro_feature, "toggle_profile_enabled", None)
        try:
            if callable(setter):
                setter(profile_id, bool(enabled))
            elif callable(toggler):
                toggler(profile_id)
            else:
                self.macro_feature.open_window()
                return
        except Exception as exc:
            messagebox.showerror("无法切换宏状态", str(exc), parent=self.root)
            self._macro_tree_sig = None
            self._refresh_macro_rows()
            return
        self._macro_tree_sig = None
        self._refresh_macro_rows()
        self._refresh_module_statuses()

    def _on_macro_tree_double_click(self, event: tk.Event[Any]) -> None:
        col = self.macro_tree.identify_column(event.x)
        if col == "#1" and self._macro_selected_profile_id:
            self._toggle_selected_macro_inline()
            return
        self.macro_feature.open_window()

    def _on_macro_tree_space(self, _event: tk.Event[Any]) -> str | None:
        if self._macro_selected_profile_id:
            self._toggle_selected_macro_inline()
            return "break"
        return None

    def _toggle_selected_macro_inline(self) -> None:
        profile_id = self._macro_selected_profile_id
        if not profile_id:
            return
        profile = next((p for p in self.macro_feature.profiles if p.id == profile_id), None)
        if profile is None:
            return
        self._on_macro_inline_toggle(not profile.enabled)

    # ------------------------------------------------------------------
    # MOD Center Integration (with graceful fallback while mod_center_ui loads)
    # ------------------------------------------------------------------

    def _extra_hotkeys_for_conflict_check(self) -> dict[str, str]:
        hotkeys: dict[str, str] = {}
        for profile in getattr(self.macro_feature, "profiles", ()):
            if getattr(profile, "enabled", False):
                hotkeys[f"宏：{profile.name}"] = format_trigger(profile)
        raw_map = getattr(self.keyboard, "settings", {}).get("overlay_hotkeys")
        if isinstance(raw_map, Mapping) and getattr(self.keyboard, "visible", False):
            for key_name, spec in raw_map.items():
                if isinstance(spec, str) and spec.strip():
                    hotkeys[f"键位悬浮窗({key_name})"] = spec.strip()
        return hotkeys

    def _open_mod_panel_from_center(self, mod_id: str) -> None:
        self._launch_selected_mod(mod_id)

    def _open_soulstone_workshop(self) -> None:
        self.show_page("loadout")
        focus_tab = getattr(self.feature_pages, "focus_loadout_tab", None)
        if callable(focus_tab):
            focus_tab("workshop")

    def _on_mod_center_status(self, message: str) -> None:
        self._record_support_event("mod_center_status", message=message)

    def _on_after_mod_change(self) -> None:
        self._doctor_diag_time = 0.0
        self._schedule_doctor_diag_refresh(force=True)
        self._refresh_workbench_cards()
        if self.feature_pages is not None:
            try:
                self.feature_pages.refresh()
            except Exception:
                pass

    def _build_mod_page(self) -> None:
        try:
            from .mod_center_ui import ModCenterView
        except ImportError:
            ModCenterView = None

        if ModCenterView is not None:
            page = tk.Frame(self.content, bg=BG)
            self.pages["mods"] = page
            mod_center_kwargs: dict[str, Any] = {
                "mod_manager": self.mod_manager,
                "feature_service": self.game_features,
                "runtime_doctor": self.runtime_doctor,
                "runtime_manager": self.runtime_setup,
                "user_mod_registry": self.user_mod_registry,
                "on_open_mod_panel": self._open_mod_panel_from_center,
                "on_import_user_mod": self._add_user_mod,
                "on_open_user_mod_dir": self._open_mod_inbox,
                "on_show_format_help": self._open_mod_help,
                "on_ensure_runtime": self.ensure_game_runtime,
                "on_status_message": self._on_mod_center_status,
                "on_after_mod_change": self._on_after_mod_change,
                "extra_hotkeys_provider": self._extra_hotkeys_for_conflict_check,
                "dpi": self._monitor_dpi,
                "scale": self.main_ui_scale,
            }
            if "on_open_soulstone_workshop" in inspect.signature(ModCenterView.__init__).parameters:
                mod_center_kwargs["on_open_soulstone_workshop"] = self._open_soulstone_workshop
            self.mod_center = ModCenterView(page, **mod_center_kwargs)
            self.mod_center.pack(fill="both", expand=True)
            return

        # Graceful fallback MOD view when mod_center_ui.py is not yet mounted
        page = self._new_page("mods")
        self._page_heading(
            page,
            "MOD 中心",
            "管理精选社区 MOD 与本地用户 MOD；安装或卸载前请先退出游戏。",
        )

        filters = tk.Frame(page, bg=BG)
        filters.pack(fill="x", pady=(0, 8))
        tk.Label(filters, text="功能分类", bg=BG, fg=MUTED, font=(FONT_FAMILY, 8)).pack(
            side="left", padx=(0, 7)
        )
        categories = ttk.Combobox(
            filters,
            textvariable=self.mod_category_var,
            values=tuple(MOD_CATEGORIES.values()),
            state="readonly",
            width=14,
        )
        categories.pack(side="left", padx=(0, 14))
        categories.bind("<<ComboboxSelected>>", lambda _event: self._populate_mod_tree())
        tk.Label(filters, text="状态", bg=BG, fg=MUTED, font=(FONT_FAMILY, 8)).pack(
            side="left", padx=(0, 7)
        )
        states = ttk.Combobox(
            filters,
            textvariable=self.mod_state_var,
            values=("全部状态", "已安装", "未安装"),
            state="readonly",
            width=10,
        )
        states.pack(side="left")
        states.bind("<<ComboboxSelected>>", lambda _event: self._populate_mod_tree())
        self.mod_count_label = tk.Label(filters, text="", bg=BG, fg=MUTED, font=(FONT_FAMILY, 8))
        self.mod_count_label.pack(side="right")

        toolbar = tk.Frame(page, bg=BG)
        toolbar.pack(fill="x", pady=(0, 8))
        dpi = self._monitor_dpi
        scale = self.main_ui_scale
        ActionButton(toolbar, "打开目录", self._open_mod_inbox, variant="secondary", compact=True, dpi=dpi, scale=scale).pack(
            side="right", padx=(6, 0)
        )
        ActionButton(toolbar, "格式说明", self._open_mod_help, variant="secondary", compact=True, dpi=dpi, scale=scale).pack(
            side="right", padx=(6, 0)
        )
        ActionButton(toolbar, "添加 MOD", self._add_user_mod, variant="primary", compact=True, dpi=dpi, scale=scale).pack(
            side="right"
        )
        search = SearchInput(
            toolbar,
            variable=self.mod_search_var,
            placeholder="搜索 MOD 名称、作者或关键词…",
            dpi=dpi,
            scale=scale,
        )
        search.pack(side="left", fill="x", expand=True, padx=(0, 10))

        mod_content = tk.Frame(page, bg=BG)
        mod_content.pack(fill="both", expand=True)
        mod_content.columnconfigure(0, weight=1)
        mod_content.rowconfigure(0, weight=1)
        mod_content.rowconfigure(1, weight=0)
        list_panel = RoundedPanel(mod_content, height=None, content_padx=8, content_pady=8)
        list_panel.grid(row=0, column=0, sticky="nsew", pady=(0, 8))
        list_frame = list_panel.content
        tree = ttk.Treeview(
            list_frame,
            columns=("name", "version", "author", "status"),
            show="headings",
            height=6,
            style="Toolbox.Treeview",
            selectmode="browse",
        )
        tree.heading("name", text="MOD")
        tree.heading("version", text="版本")
        tree.heading("author", text="作者", anchor="center")
        tree.heading("status", text="状态")
        initial_widths = mod_tree_column_widths(560)
        tree.column("name", width=initial_widths["name"], minwidth=126, stretch=False, anchor="w")
        tree.column("version", width=initial_widths["version"], minwidth=68, stretch=False, anchor="center")
        tree.column(
            "author",
            width=initial_widths["author"],
            minwidth=118,
            stretch=False,
            anchor="center",
        )
        tree.column("status", width=initial_widths["status"], minwidth=72, stretch=False, anchor="center")
        scrollbar = ttk.Scrollbar(
            list_frame, orient="vertical", command=tree.yview, style="Toolbox.Vertical.TScrollbar"
        )
        tree.configure(yscrollcommand=scrollbar.set)
        tree.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        tree.bind("<<TreeviewSelect>>", self._on_mod_selected)
        tree.bind("<Configure>", self._resize_mod_tree_columns)
        self.mod_tree = tree

        detail_panel = RoundedPanel(
            mod_content,
            height=None,
            content_padx=14,
            content_pady=10,
        )
        detail_panel.grid(row=1, column=0, sticky="ew")
        detail = detail_panel.content
        top = tk.Frame(detail, bg=SURFACE)
        top.pack(fill="x")
        self.mod_detail_labels["title"] = tk.Label(
            top,
            text="请选择一个 MOD",
            bg=SURFACE,
            fg=TEXT,
            anchor="w",
            font=(FONT_FAMILY, 11, "bold"),
        )
        self.mod_detail_labels["title"].pack(side="left", fill="x", expand=True)
        self.mod_detail_labels["status"] = tk.Label(
            top,
            text="",
            bg=SURFACE,
            fg=MUTED,
            font=(FONT_FAMILY, 8, "bold"),
        )
        self.mod_detail_labels["status"].pack(side="right", padx=(12, 0))
        self.mod_detail_labels["author"] = tk.Label(
            detail,
            text="",
            bg=SURFACE,
            fg=MUTED,
            anchor="w",
            font=(FONT_FAMILY, 8),
        )
        self.mod_detail_labels["author"].pack(fill="x", pady=(2, 0))
        self.mod_detail_labels["summary"] = tk.Label(
            detail,
            text="",
            bg=SURFACE,
            fg=TEXT,
            anchor="w",
            justify="left",
            font=(FONT_FAMILY, 8),
        )
        self.mod_detail_labels["summary"].pack(fill="x", pady=(7, 0))
        self.mod_detail_labels["usage"] = tk.Label(
            detail,
            text="",
            bg=SURFACE,
            fg=MUTED,
            anchor="w",
            justify="left",
            font=(FONT_FAMILY, 8),
        )
        self.mod_detail_labels["usage"].pack(fill="x", pady=(3, 8))
        actions = tk.Frame(detail, bg=SURFACE)
        actions.pack(fill="x")
        self.mod_action_buttons["remove"] = ActionButton(
            actions,
            "卸载",
            lambda: self.mod_selected_id and self._remove_mod(self.mod_selected_id),
            variant="danger",
            compact=True,
            dpi=dpi,
            scale=scale,
        )
        self.mod_action_buttons["remove"].pack(side="right")
        self.mod_action_buttons["launch"] = ActionButton(
            actions,
            "启动游戏",
            lambda: self.mod_selected_id and self._launch_selected_mod(self.mod_selected_id),
            variant="secondary",
            compact=True,
            dpi=dpi,
            scale=scale,
        )
        self.mod_action_buttons["launch"].pack(side="right", padx=(0, 6))
        self.mod_action_buttons["configure"] = ActionButton(
            actions,
            "一键安装",
            lambda: self.mod_selected_id and self._configure_mod(self.mod_selected_id),
            variant="primary",
            compact=True,
            dpi=dpi,
            scale=scale,
        )
        self.mod_action_buttons["configure"].pack(side="right", padx=(0, 6))

        for name in ("summary", "usage"):
            self.mod_detail_labels[name].bind("<Configure>", self._wrap_mod_description, add="+")
        self.mod_search_var.trace_add("write", lambda *_args: self._populate_mod_tree())
        self._populate_mod_tree()

    @staticmethod
    def _wrap_mod_description(event: tk.Event[Any]) -> None:
        label = event.widget
        inset = 2 * sum(
            label.winfo_pixels(label.cget(option))
            for option in ("padx", "borderwidth", "highlightthickness")
        )
        width = max(1, int(event.width) - inset)
        if label.winfo_pixels(label.cget("wraplength")) != width:
            label.configure(wraplength=width)

    def _filtered_mod_descriptors(self) -> list[ModDescriptor]:
        category = next(
            (key for key, name in MOD_CATEGORIES.items() if name == self.mod_category_var.get()),
            "all",
        )
        entries = filter_mods(
            (entry for entry in self.mod_manager.catalog.entries if entry.mod_id != "enhancement-plan"),
            self.mod_search_var.get(),
            category,
        )
        state = self.mod_state_var.get()
        if state != "全部状态":
            entries = [
                entry
                for entry in entries
                if (
                    bool(getattr(self._mod_status_cache.get(entry.mod_id), "installed", False))
                    == (state == "已安装")
                )
            ]
        return entries

    def _populate_mod_tree(self) -> None:
        tree = self.mod_tree
        if tree is None:
            return
        selected = self.mod_selected_id
        for item in tree.get_children(""):
            tree.delete(item)
        visible_ids: list[str] = []
        for descriptor in self._filtered_mod_descriptors():
            status = self._mod_status_cache.get(descriptor.mod_id)
            label, _color = (
                self._mod_status_text(descriptor, status.state)
                if status is not None
                else ("● 待查看", MUTED)
            )
            author = str(descriptor.display.author or "").strip() or UNKNOWN_AUTHOR_LABEL
            tree.insert(
                "",
                "end",
                iid=descriptor.mod_id,
                values=(
                    descriptor.display.name,
                    descriptor.display.version,
                    author,
                    label.replace("● ", ""),
                ),
            )
            visible_ids.append(descriptor.mod_id)
        self.mod_count_label.configure(
            text=f"{len(visible_ids)} / {len(self.mod_manager.catalog.entries)} 项"
        )
        if selected not in visible_ids:
            selected = visible_ids[0] if visible_ids else None
        self.mod_selected_id = selected
        if selected is not None:
            tree.selection_set(selected)
            tree.focus(selected)
            tree.see(selected)
        self._update_mod_detail()

    def _on_mod_selected(self, _event: tk.Event[Any] | None = None) -> None:
        if self.mod_tree is None:
            return
        selected = self.mod_tree.selection()
        self.mod_selected_id = selected[0] if selected else None
        self._update_mod_detail()

    @staticmethod
    def _mod_status_text(descriptor: Any, state: str) -> tuple[str, str]:
        is_plugin = descriptor.operation.is_game_plugin
        if state == "installed":
            return ("● 已安装" if is_plugin else "● 已配置"), GREEN
        if state == "integrity_error":
            return "● 文件校验失败", RED
        if state == "game_not_configured":
            return "● 未定位游戏", MUTED
        return ("● 未安装" if is_plugin else "● 未配置"), MUTED

    def _update_mod_detail(self) -> None:
        if not self.mod_detail_labels:
            return
        if self.mod_selected_id is None:
            self.mod_detail_labels["title"].configure(text="没有匹配的 MOD")
            for key in ("status", "author", "summary", "usage"):
                self.mod_detail_labels[key].configure(text="")
            for button in self.mod_action_buttons.values():
                button.configure(state="disabled")
            return
        descriptor = self.mod_manager.descriptor(self.mod_selected_id)
        status = self.mod_manager.status(descriptor.mod_id)
        label, color = self._mod_status_text(descriptor, status.state)
        if self._mod_busy:
            label, color = "● 操作中", GOLD
        self.mod_detail_labels["title"].configure(
            text=f"{descriptor.display.name}  v{descriptor.display.version}"
        )
        self.mod_detail_labels["status"].configure(text=label, fg=color)
        author = str(descriptor.display.author or "").strip() or UNKNOWN_AUTHOR_LABEL
        self.mod_detail_labels["author"].configure(
            text=f"{MOD_CATEGORIES[mod_category(descriptor.mod_id)]}  ·  作者：{author}"
        )
        self.mod_detail_labels["summary"].configure(text=descriptor.display.summary)
        self.mod_detail_labels["usage"].configure(text=descriptor.display.usage_hint)
        any_copy = status.state in {"installed", "integrity_error"}
        is_plugin = descriptor.operation.is_game_plugin
        installed_mtime_ns = (
            self.mod_manager.installed_mtime_ns(descriptor.mod_id)
            if status.installed and descriptor.operation.has_game_panel
            else None
        )
        launch_action = mod_launch_action(
            descriptor.operation,
            installed=status.installed,
            busy=self._mod_busy,
            game_process_id=self.keyboard.game_process_id,
            game_started_ns=self.keyboard.game_process_started_ns,
            installed_mtime_ns=installed_mtime_ns,
        )
        self.mod_action_buttons["configure"].configure(
            text=("重新安装" if is_plugin else "重新配置")
            if any_copy
            else ("一键安装" if is_plugin else "一键配置"),
            state="disabled" if self._mod_busy else "normal",
        )
        self.mod_action_buttons["launch"].configure(
            text=launch_action.label,
            state="normal" if launch_action.enabled else "disabled",
        )
        self.mod_action_buttons["remove"].configure(
            text="卸载" if is_plugin else "删除副本",
            state="normal" if any_copy and not self._mod_busy else "disabled",
        )

    def _launch_selected_mod(self, mod_id: str) -> None:
        descriptor = self.mod_manager.descriptor(mod_id)
        status = self.mod_manager.status(mod_id)
        installed_mtime_ns = (
            self.mod_manager.installed_mtime_ns(mod_id)
            if status.installed and descriptor.operation.has_game_panel
            else None
        )
        action = mod_launch_action(
            descriptor.operation,
            installed=status.installed,
            busy=self._mod_busy,
            game_process_id=self.keyboard.game_process_id,
            game_started_ns=self.keyboard.game_process_started_ns,
            installed_mtime_ns=installed_mtime_ns,
        )
        if not action.enabled:
            display_obj = getattr(descriptor, "display", None)
            mod_name = getattr(display_obj, "name", mod_id)
            if self._mod_busy:
                messagebox.showinfo(
                    "正在处理 MOD 操作",
                    "另一个 MOD 安装或配置操作正在进行中，请稍候完成后再试。",
                    parent=self.root,
                )
            elif descriptor.operation.launchable and not status.installed:
                messagebox.showinfo(
                    "请先配置工具",
                    f"“{mod_name}”尚未配置完成，或本地副本已缺失/被安全软件隔离。\n\n"
                    "请先点击「一键配置」完成后，再点击启动。",
                    parent=self.root,
                )
            elif not status.installed:
                messagebox.showinfo(
                    "请先安装 MOD",
                    f"请先安装“{mod_name}”，安装完成后再启动游戏。",
                    parent=self.root,
                )
            return
        if action.kind == "launch_external":
            self._launch_mod(mod_id)
        elif action.kind == "install_required":
            messagebox.showinfo(
                "请先安装 MOD",
                "请先点击“一键安装”，安装完成后再启动游戏。",
                parent=self.root,
            )
        elif action.kind == "launch_game":
            self._launch_game_for_mod(mod_id)
        elif action.kind == "restart_game":
            messagebox.showinfo(
                "需要重启游戏",
                "该 MOD 尚未在本次游戏进程中加载。请关闭游戏，再从工具箱启动。",
                parent=self.root,
            )
        elif action.kind == "open_panel":
            hotkey = descriptor.operation.panel_hotkey
            if hotkey is None or not self.keyboard.open_game_panel_hotkey(hotkey):
                messagebox.showerror(
                    "无法打开 MOD 面板",
                    "未能切换到游戏并打开面板；请确认游戏窗口已正常进入，并重试。",
                    parent=self.root,
                )

    def _open_mod_inbox(self) -> None:
        try:
            self.mod_inbox.mkdir(parents=True, exist_ok=True)
            os.startfile(str(self.mod_inbox))
        except OSError as exception:
            messagebox.showerror(
                "无法打开目录", f"无法打开用户 MOD 目录：\n{exception}", parent=self.root
            )

    def _open_mod_help(self) -> None:
        help_file = self.mod_help_file
        if not help_file.is_file():
            fallback = self.resource_root / "package_assets" / "MOD自动添加说明.txt"
            help_file = fallback if fallback.is_file() else help_file
        try:
            os.startfile(str(help_file))
        except OSError as exception:
            messagebox.showerror(
                "无法打开说明", f"无法打开 MOD 格式说明：\n{exception}", parent=self.root
            )

    def _add_user_mod(self) -> None:
        if self._mod_busy:
            return
        self.mod_inbox.mkdir(parents=True, exist_ok=True)
        candidates = [
            item
            for item in sorted(self.mod_inbox.iterdir(), key=lambda path: path.name.casefold())
            if item.is_dir()
            or item.suffix.casefold() in {".dll", ".zip", ".7z", ".rar"}
        ]
        if not candidates:
            messagebox.showinfo(
                "没有待添加 MOD",
                "请先把 DLL、ZIP、7Z、RAR 或 MOD 文件夹放入“用户MOD”目录。",
                parent=self.root,
            )
            return
        registered = self.user_mod_registry.registered_fingerprints()
        self._mod_busy = True
        self._update_mod_detail()

        def inspect_candidates() -> None:
            drafts: list[ModDraft] = []
            errors: list[tuple[str, str]] = []
            for source in candidates:
                try:
                    draft = self.mod_inspector.inspect(source)
                    if draft_fingerprint(draft) in registered:
                        continue
                    drafts.append(draft)
                except (ModInspectionError, OSError) as exception:
                    errors.append((source.name, str(exception)))
            self._mod_import_results.put((drafts, errors))

        threading.Thread(
            target=inspect_candidates, name="LC2ModInspect", daemon=True
        ).start()

    def _drain_mod_import_results(self) -> None:
        try:
            drafts, errors = self._mod_import_results.get_nowait()
        except queue.Empty:
            return
        self._mod_busy = False
        self._update_mod_detail()
        if drafts:
            self._open_mod_import_dialog(drafts, errors)
            return
        if errors:
            details = "\n".join(f"• {name}：{error}" for name, error in errors[:6])
            if len(errors) > 6:
                details += f"\n• 另有 {len(errors) - 6} 项未通过识别"
            messagebox.showerror("没有可添加的 MOD", details, parent=self.root)
        else:
            messagebox.showinfo(
                "没有新的 MOD",
                "投放目录中的可识别内容都已经添加。",
                parent=self.root,
            )

    def _open_mod_import_dialog(
        self, drafts: list[ModDraft], errors: list[tuple[str, str]]
    ) -> None:
        dpi = self._monitor_dpi
        scale = self.main_ui_scale
        pending = list(drafts)
        dialog = tk.Toplevel(self.root)
        dialog.title("添加用户 MOD")
        dialog.configure(bg=BG)
        dialog.minsize(px(620, dpi), px(460, dpi))
        dialog.transient(self.root)

        body = tk.Frame(dialog, bg=BG, padx=px(18, dpi), pady=px(14, dpi))
        body.pack(fill="both", expand=True)
        tk.Label(
            body,
            text="检查识别结果",
            bg=BG,
            fg=TEXT,
            anchor="w",
            font=font_spec("page_title", dpi=dpi, scale=scale),
        ).pack(fill="x")
        tk.Label(
            body,
            text=f"确认作者与操作方式；证据不足时保留“{UNKNOWN_AUTHOR_LABEL}”。识别阶段不会启动 MOD。",
            bg=BG,
            fg=MUTED,
            anchor="w",
            font=font_spec("caption", dpi=dpi, scale=scale),
        ).pack(fill="x", pady=(3, 10))

        source_var = tk.StringVar()
        selector = ttk.Combobox(body, textvariable=source_var, state="readonly")
        selector.pack(fill="x", pady=(0, 10))

        form = tk.Frame(body, bg=BG)
        form.pack(fill="both", expand=True)
        form.columnconfigure(1, weight=1)
        name_var = tk.StringVar()
        version_var = tk.StringVar()
        author_var = tk.StringVar()

        def add_entry(row: int, label: str, variable: tk.StringVar) -> None:
            tk.Label(
                form,
                text=label,
                bg=BG,
                fg=TEXT,
                anchor="w",
                font=font_spec("body_bold", dpi=dpi, scale=scale),
            ).grid(row=row, column=0, sticky="nw", padx=(0, 10), pady=4)
            tk.Entry(
                form,
                textvariable=variable,
                relief="solid",
                bd=1,
                bg=SURFACE,
                fg=TEXT,
                insertbackground=TEXT,
                font=font_spec("body", dpi=dpi, scale=scale),
            ).grid(row=row, column=1, sticky="ew", pady=4, ipady=4)

        add_entry(0, "名称", name_var)
        add_entry(1, "版本", version_var)
        add_entry(2, "作者", author_var)
        tk.Label(
            form,
            text="功能",
            bg=BG,
            fg=TEXT,
            anchor="w",
            font=font_spec("body_bold", dpi=dpi, scale=scale),
        ).grid(row=3, column=0, sticky="nw", padx=(0, 10), pady=4)
        summary_text = tk.Text(
            form,
            height=3,
            wrap="word",
            relief="solid",
            bd=1,
            bg=SURFACE,
            fg=TEXT,
            insertbackground=TEXT,
            font=font_spec("body", dpi=dpi, scale=scale),
        )
        summary_text.grid(row=3, column=1, sticky="nsew", pady=4)
        tk.Label(
            form,
            text="使用方法",
            bg=BG,
            fg=TEXT,
            anchor="w",
            font=font_spec("body_bold", dpi=dpi, scale=scale),
        ).grid(row=4, column=0, sticky="nw", padx=(0, 10), pady=4)
        usage_text = tk.Text(
            form,
            height=4,
            wrap="word",
            relief="solid",
            bd=1,
            bg=SURFACE,
            fg=TEXT,
            insertbackground=TEXT,
            font=font_spec("body", dpi=dpi, scale=scale),
        )
        usage_text.grid(row=4, column=1, sticky="nsew", pady=4)
        form.rowconfigure(3, weight=1)
        form.rowconfigure(4, weight=1)
        evidence_label = tk.Label(
            body,
            text="",
            bg=BG,
            fg=MUTED,
            anchor="w",
            justify="left",
            font=font_spec("caption", dpi=dpi, scale=scale),
        )
        evidence_label.pack(fill="x", pady=(6, 4))
        result_label = tk.Label(
            body,
            text=(f"另有 {len(errors)} 项未通过自动识别。" if errors else ""),
            bg=BG,
            fg=RED if errors else GREEN,
            anchor="w",
            font=font_spec("caption", dpi=dpi, scale=scale),
        )
        result_label.pack(fill="x")

        def current_draft() -> ModDraft:
            index = max(0, selector.current())
            return pending[index]

        def load_selection(_event: tk.Event[Any] | None = None) -> None:
            if not pending:
                return
            draft = current_draft()
            source_var.set(draft.source.name)
            name_var.set(draft.name)
            version_var.set(draft.version)
            author_var.set(draft.author or UNKNOWN_AUTHOR_LABEL)
            summary_text.delete("1.0", "end")
            summary_text.insert("1.0", draft.summary)
            usage_text.delete("1.0", "end")
            usage_text.insert("1.0", draft.usage_hint)
            notes = [
                f"识别依据：{'、'.join(draft.evidence)}",
                f"载荷：{len(draft.payload)} 个文件 / {sum(item.size_bytes for item in draft.payload):,} 字节",
            ]
            if draft.warnings:
                notes.append("注意：" + "；".join(draft.warnings))
            evidence_label.configure(text="  ·  ".join(notes))

        selector.bind("<<ComboboxSelected>>", load_selection)

        actions = tk.Frame(body, bg=BG)
        actions.pack(fill="x", pady=(10, 0))

        def close_dialog() -> None:
            try:
                dialog.grab_release()
            except tk.TclError:
                pass
            dialog.destroy()

        def register_current() -> None:
            draft = current_draft()
            display = {
                "name": name_var.get(),
                "version": version_var.get(),
                "author": author_var.get().strip() or UNKNOWN_AUTHOR_LABEL,
                "summary": summary_text.get("1.0", "end").strip(),
                "usage_hint": usage_text.get("1.0", "end").strip(),
            }
            try:
                registered = self.user_mod_registry.register(
                    draft,
                    display,
                    reserved_ids={
                        entry.mod_id for entry in self.mod_manager.catalog.entries
                    },
                )
                self.mod_manager.add_descriptor(
                    registered.descriptor, registered.payload_root
                )
            except (ModManagerError, OSError) as exception:
                messagebox.showerror("添加失败", str(exception), parent=dialog)
                return
            self.mod_selected_id = registered.descriptor.mod_id
            pending.remove(draft)
            self._populate_mod_tree()
            if self.mod_center is not None and hasattr(self.mod_center, "refresh"):
                try:
                    self.mod_center.refresh(force=True)
                except Exception:
                    pass
            if not pending:
                close_dialog()
                messagebox.showinfo(
                    "添加完成",
                    "MOD 已加入本地列表，可返回 MOD 中心执行一键安装。",
                    parent=self.root,
                )
                return
            selector.configure(values=[item.source.name for item in pending])
            selector.current(0)
            result_label.configure(
                text=f"已添加“{registered.descriptor.display.name}”；还有 {len(pending)} 项待确认。",
                fg=GREEN,
            )
            load_selection()

        ActionButton(actions, "取消", close_dialog, variant="secondary", dpi=dpi, scale=scale).pack(
            side="right"
        )
        ActionButton(actions, "确认添加", register_current, variant="primary", dpi=dpi, scale=scale).pack(
            side="right", padx=(0, 8)
        )
        selector.configure(values=[item.source.name for item in pending])
        selector.current(0)
        load_selection()
        dialog.update_idletasks()
        center_window_over(dialog, self.root, px(760, dpi), px(540, dpi))
        try:
            dialog.grab_set()
        except tk.TclError:
            pass

    def _configure_mod(self, mod_id: str) -> None:
        if self._mod_busy:
            return
        descriptor = self.mod_manager.descriptor(mod_id)
        source = self.mod_manager.bundled_source(mod_id)
        self._record_support_event(
            "mod_source",
            mod_id=mod_id,
            bundled=descriptor.operation.bundled,
            bundled_source_found=source is not None,
            version=descriptor.display.version,
        )
        if source is None:
            source = self._choose_mod_source(descriptor)
            if source is None:
                return
        if descriptor.operation.kind == "bepinex_plugin" and not messagebox.askyesno(
            "安装游戏插件",
            f"将“{descriptor.display.name}”安装到游戏插件目录。\n\n安装后需重启游戏，是否继续？",
            parent=self.root,
        ):
            return
        if (
            descriptor.operation.kind == "bepinex_plugin"
            and not self.ensure_game_runtime()
        ):
            return
        self._mod_busy = True
        self._refresh_mod_page(force=True)
        self._record_support_event(
            "mod_install_begin",
            mod_id=mod_id,
            source=str(source),
            source_kind="directory" if source.is_dir() else source.suffix.lower(),
        )

        def install() -> None:
            try:
                self.mod_manager.install(mod_id, source)
            except Exception as exception:
                self._record_support_event(
                    "mod_install_failed",
                    mod_id=mod_id,
                    error_type=type(exception).__name__,
                    code=getattr(exception, "code", "operation_failed"),
                    details=getattr(exception, "details", {}),
                    message=str(exception),
                )
                self._finish_mod_action(False, exception)
            else:
                self._record_support_event("mod_install_complete", mod_id=mod_id)
                self._finish_mod_action(True, None)

        threading.Thread(target=install, name="LC2ModInstall", daemon=True).start()

    def _record_support_event(self, event: str, **details: Any) -> None:
        exporter = getattr(self, "support_exporter", None)
        if exporter is not None:
            exporter.record_event(event, **details)

    def _support_snapshot(self) -> dict[str, Any]:
        """Read Tk and live models on the UI thread before starting the I/O worker."""
        snapshot = self.combat_aggregator.snapshot()
        macro_snapshot: dict[str, Any] = {"profiles": []}
        for profile in self.macro_feature.profiles:
            macro_snapshot["profiles"].append(
                {
                    "id": profile.id,
                    "enabled": profile.enabled,
                    "trigger": asdict(profile.trigger),
                    "limits": asdict(profile.limits),
                    "steps": [asdict(step) for step in profile.steps],
                    "state": self.macro_feature.controller.state(profile.id).value,
                }
            )
        macro_snapshot["configuration_errors"] = list(getattr(self.macro_feature, "errors", []))
        macro_snapshot["last_runtime_state"] = str(
            getattr(self.macro_feature, "_runtime_state", "unknown")
        )
        macro_snapshot["unsaved_changes"] = bool(getattr(self.macro_feature, "_dirty", False))
        macro_snapshot["unapplied_step"] = bool(
            getattr(self.macro_feature, "_step_draft_dirty", False)
        )
        return {
            "combat": snapshot.to_dict(),
            "transport": self.combat_event_pump.diagnostic_state()
            if self.combat_event_pump
            else {"state": "not_started"},
            "ui": {
                "main_geometry": self.root.winfo_geometry(),
                "main_viewable": bool(self.root.winfo_viewable()),
                "tk_scaling": float(self.root.tk.call("tk", "scaling")),
                "screen_width": self.root.winfo_screenwidth(),
                "screen_height": self.root.winfo_screenheight(),
                "selected_mod": self.mod_selected_id,
                "mod_busy": self._mod_busy,
                "keyboard_viewable": self.keyboard.is_visible_on_desktop(),
                "keyboard_click_through": bool(getattr(self.keyboard, "click_through", False)),
                "hud_visible": bool(self.hud.window and self.hud.window.winfo_viewable()),
                "hud_locked": bool(getattr(self.hud, "locked", False)),
                "hud_geometry": self.hud.window.winfo_geometry() if self.hud.window else None,
            },
            "macro": macro_snapshot,
            "combat_recording": {
                "available": self.combat_diagnostics is not None,
                "enabled": bool(self.combat_diagnostics and self.combat_diagnostics.enabled),
                "history_included": False,
            },
        }

    # ------------------------------------------------------------------
    # Support Diagnostics Dialog (centered, auto-width buttons, safe grab M-02)
    # ------------------------------------------------------------------

    def _export_support_diagnostics(self) -> None:
        if self.support_exporter is None or self._support_export_busy:
            return
        self._support_export_busy = True
        if self.support_export_button is not None:
            self.support_export_button.configure(state="disabled", text="正在导出…")
        try:
            live_snapshot = self._support_snapshot()
        except Exception as error:
            live_snapshot = {"state": "snapshot_failed", "error_type": type(error).__name__}
            self._record_support_event(
                "support_snapshot_failed",
                error_type=type(error).__name__,
                message=str(error),
            )
        self._record_support_event("support_export_requested")
        if self._support_export_dialog is not None:
            try:
                self._support_export_dialog.destroy()
            except tk.TclError:
                pass
        dpi = getattr(self, "_monitor_dpi", window_dpi(self.root))
        scale = getattr(self, "main_ui_scale", 1.0)
        dialog = tk.Toplevel(self.root)
        self._support_export_dialog = dialog
        dialog.title("导出支持诊断")
        dialog.configure(bg=BG)
        dialog.transient(self.root)
        dialog.resizable(False, False)

        outer = tk.Frame(dialog, bg=BG, padx=px(18, dpi, scale), pady=px(16, dpi, scale))
        outer.pack(fill="both", expand=True)
        card = RoundedPanel(
            outer,
            fill=SURFACE,
            outline=BORDER,
            radius=12,
            height=None,
            content_padx=px(16, dpi, scale),
            content_pady=px(14, dpi, scale),
        )
        card.pack(fill="both", expand=True)
        body = card.content

        tk.Label(
            body,
            text="导出支持诊断包",
            bg=SURFACE,
            fg=TEXT,
            anchor="w",
            font=font_spec("card_title", dpi=dpi, scale=scale),
        ).pack(fill="x")

        # Reserve action buttons at bottom FIRST so expanding path copy can never clip them
        actions = tk.Frame(body, bg=SURFACE)
        actions.pack(side="bottom", fill="x", pady=(px(12, dpi, scale), 0))
        self._support_export_open = ActionButton(
            actions,
            "打开所在文件夹",
            self._open_support_export_folder,
            variant="primary",
            dpi=dpi,
            scale=scale,
        )
        self._support_export_open.configure(state="disabled")
        self._support_export_open.pack(side="left")

        def _close_diag() -> None:
            try:
                dialog.grab_release()
            except tk.TclError:
                pass
            try:
                dialog.destroy()
            except tk.TclError:
                pass

        ActionButton(
            actions,
            "关闭",
            _close_diag,
            variant="secondary",
            dpi=dpi,
            scale=scale,
        ).pack(side="right", padx=(px(16, dpi, scale), 0))

        progress = ttk.Progressbar(body, mode="indeterminate", length=px(480, dpi, scale))
        progress.pack(side="bottom", fill="x", pady=(px(6, dpi, scale), 0))
        progress.start(12)
        self._support_export_progress = progress

        status = tk.Label(
            body,
            text="正在收集版本、运行环境和近期错误…",
            bg=SURFACE,
            fg=MUTED,
            font=font_spec("body", dpi=dpi, scale=scale),
            wraplength=px(500, dpi, scale),
            justify="left",
            anchor="nw",
        )
        status.pack(fill="both", expand=True, pady=(px(10, dpi, scale), 0))
        status.bind(
            "<Configure>",
            lambda event: event.widget.configure(wraplength=max(240, int(event.width) - 8)),
        )
        self._support_export_status = status

        dialog.bind("<Escape>", lambda _event: _close_diag())
        dialog.protocol("WM_DELETE_WINDOW", _close_diag)
        dialog.update_idletasks()
        center_window_over(
            dialog,
            self.root,
            max(px(560, dpi, scale), dialog.winfo_reqwidth()),
            max(px(280, dpi, scale), dialog.winfo_reqheight()),
        )
        try:
            dialog.grab_set()
        except tk.TclError:
            pass

        def export() -> None:
            try:
                assert self.support_exporter is not None
                result = self.support_exporter.export(
                    live_snapshot,
                    progress=lambda text: self._support_export_results.put(("progress", text)),
                )
                self._support_export_results.put(("complete", result))
            except Exception as error:
                self._record_support_event(
                    "support_export_failed",
                    error_type=type(error).__name__,
                    message=str(error),
                )
                self._support_export_results.put(("error", error))

        threading.Thread(target=export, name="LC2SupportExport", daemon=True).start()

    def _open_support_export_folder(self) -> None:
        if self.last_support_export is None:
            return
        try:
            os.startfile(self.last_support_export.parent)
        except OSError:
            messagebox.showinfo("诊断位置", str(self.last_support_export), parent=self.root)

    def _drain_support_export_results(self) -> None:
        while True:
            try:
                kind, value = self._support_export_results.get_nowait()
            except queue.Empty:
                return
            if kind == "progress":
                text = str(value) + "…"
            else:
                self._support_export_busy = False
                if self.support_export_button is not None:
                    self.support_export_button.configure(state="normal", text="导出诊断")
                progress = getattr(self, "_support_export_progress", None)
                if progress is not None:
                    try:
                        progress.stop()
                        progress.pack_forget()
                    except tk.TclError:
                        pass
                if kind == "complete":
                    result: SupportExport = value
                    self.last_support_export = result.path
                    text = "诊断包已保存。"
                    if result.partial:
                        text += "部分信息未能读取，已在报告中标明。"
                    text += f"\n\n{result.path}\n\n请将这个 ZIP 私发维护者，并说明操作步骤。"
                else:
                    text = "诊断包未能保存，请确认目标目录可写后重试。\n" + type(value).__name__
            try:
                if self._support_export_status is not None:
                    self._support_export_status.configure(text=text)
                if kind == "complete" and self._support_export_open is not None:
                    self._support_export_open.configure(state="normal")
                dialog = getattr(self, "_support_export_dialog", None)
                if dialog is not None and dialog.winfo_exists():
                    dialog.update_idletasks()
                    cur_w = max(dialog.winfo_width(), dialog.winfo_reqwidth())
                    req_h = dialog.winfo_reqheight() + 24
                    if req_h > dialog.winfo_height():
                        center_window_over(dialog, self.root, cur_w, req_h)
            except tk.TclError:
                pass

    # ------------------------------------------------------------------
    # Changelog Modal (reads package_assets/2.0.0更新说明.txt + docs/LC2_*_RELEASE_NOTES.zh-CN.md)
    # ------------------------------------------------------------------

    def _open_changelog_modal(self) -> None:
        if self._changelog_dialog is not None:
            try:
                if self._changelog_dialog.winfo_exists():
                    self._changelog_dialog.deiconify()
                    self._changelog_dialog.lift()
                    self._changelog_dialog.focus_force()
                    return
            except tk.TclError:
                self._changelog_dialog = None

        notes = discover_release_notes(self.resource_root)
        dpi = self._monitor_dpi
        scale = self.main_ui_scale
        dialog = tk.Toplevel(self.root)
        self._changelog_dialog = dialog
        dialog.title(f"更新日志 · v{self.app_version}")
        dialog.configure(bg=BG)
        dialog.transient(self.root)
        dialog.minsize(px(560, dpi), px(420, dpi))

        body = tk.Frame(dialog, bg=BG, padx=px(18, dpi, scale), pady=px(14, dpi, scale))
        body.pack(fill="both", expand=True)

        header = tk.Frame(body, bg=BG)
        header.pack(fill="x", pady=(0, px(10, dpi, scale)))
        tk.Label(
            header,
            text="更新日志与版本说明",
            bg=BG,
            fg=TEXT,
            font=font_spec("page_title", dpi=dpi, scale=scale),
        ).pack(side="left")

        selected_var = tk.StringVar(value=notes[0][0] if notes else "")
        if len(notes) > 1:
            combo = ttk.Combobox(
                header,
                textvariable=selected_var,
                values=[title for title, _path in notes],
                state="readonly",
                width=22,
            )
            combo.pack(side="right")
        else:
            combo = None

        text_panel = RoundedPanel(body, height=None, content_padx=10, content_pady=10)
        text_panel.pack(fill="both", expand=True)
        text_wrap = text_panel.content
        viewer = tk.Text(
            text_wrap,
            bg=SURFACE,
            fg=TEXT,
            wrap="char",
            relief="flat",
            bd=0,
            highlightthickness=0,
            padx=px(6, dpi, scale),
            pady=px(4, dpi, scale),
            font=font_spec("body", dpi=dpi, scale=scale),
            height=18,
        )
        vscroll = ttk.Scrollbar(
            text_wrap,
            orient="vertical",
            command=viewer.yview,
            style="Toolbox.Vertical.TScrollbar",
        )
        viewer.configure(yscrollcommand=vscroll.set)
        viewer.pack(side="left", fill="both", expand=True)
        vscroll.pack(side="right", fill="y")

        def load_note(_event: Any = None) -> None:
            viewer.configure(state="normal")
            viewer.delete("1.0", "end")
            if not notes:
                viewer.insert("1.0", f"当前版本：v{self.app_version}\n\n未找到本地更新说明文件。")
            else:
                target_title = selected_var.get()
                target_path = next((p for t, p in notes if t == target_title), notes[0][1])
                try:
                    content = target_path.read_text(encoding="utf-8-sig")
                except OSError as exc:
                    content = f"无法读取 {target_path.name}：{exc}"
                viewer.insert("1.0", content)
            viewer.configure(state="disabled")

        if combo is not None:
            combo.bind("<<ComboboxSelected>>", load_note)
        load_note()

        def _close() -> None:
            try:
                dialog.grab_release()
            except tk.TclError:
                pass
            try:
                dialog.destroy()
            except tk.TclError:
                pass
            self._changelog_dialog = None

        foot = tk.Frame(body, bg=BG)
        foot.pack(fill="x", pady=(px(10, dpi, scale), 0))
        tk.Label(
            foot,
            text=f"当前版本 v{self.app_version}",
            bg=BG,
            fg=MUTED,
            font=font_spec("caption", dpi=dpi, scale=scale),
        ).pack(side="left")
        ActionButton(foot, "关闭", _close, variant="primary", dpi=dpi, scale=scale).pack(side="right")
        dialog.bind("<Escape>", lambda _e: _close())
        dialog.protocol("WM_DELETE_WINDOW", _close)
        dialog.update_idletasks()
        center_window_over(dialog, self.root, px(700, dpi), px(520, dpi))
        try:
            dialog.grab_set()
        except tk.TclError:
            pass

    def _choose_mod_source(self, descriptor: ModDescriptor) -> Path | None:
        operation = descriptor.operation
        if not operation.files:
            is_trainer = operation.kind == "external_trainer"
            if is_trainer and not messagebox.askyesno(
                "未随包附带独立工具",
                f"当前安装包未附带“{descriptor.display.name} {descriptor.display.version}”。\n\n"
                "建议直接下载群分享完整版；如果你已手动下载对应的 .exe 或扩展包 .zip，"
                "点击「是」选择文件完成配置。",
                parent=self.root,
            ):
                return None
            patterns = "*.exe *.zip" if is_trainer else "*.dll *.zip *.7z *.rar"
            file_label = "工具或扩展包" if is_trainer else "MOD 文件"
            selected = filedialog.askopenfilename(
                parent=self.root,
                title=f"选择 {descriptor.display.name} {descriptor.display.version}",
                filetypes=((file_label, patterns), ("所有文件", "*.*")),
            )
            return Path(selected) if selected else None

        dpi = self._monitor_dpi
        scale = self.main_ui_scale
        dialog = tk.Toplevel(self.root)
        dialog.title("选择 MOD 来源")
        dialog.configure(bg=SURFACE)
        dialog.transient(self.root)
        dialog.resizable(False, False)
        body = tk.Frame(dialog, bg=SURFACE, padx=px(20, dpi), pady=px(18, dpi))
        body.pack(fill="both", expand=True)
        tk.Label(
            body,
            text=f"{descriptor.display.name}  {descriptor.display.version}",
            bg=SURFACE,
            fg=TEXT,
            font=font_spec("card_title", dpi=dpi, scale=scale),
            wraplength=px(440, dpi),
            justify="left",
        ).pack(anchor="w")
        explanation = (
            "随包 MOD 文件缺失。请完整解压工具箱，或选择这个版本的原包。"
            if operation.bundled
            else "此版本需要你提供 MOD 文件，请选择对应版本的原包或解压目录。"
        )
        if len(operation.files) > 1:
            explanation += f"\n这个 MOD 需要 {len(operation.files)} 个文件，请提供完整来源。"
        tk.Label(
            body,
            text=explanation,
            bg=SURFACE,
            fg=MUTED,
            font=font_spec("body", dpi=dpi, scale=scale),
            wraplength=px(440, dpi),
            justify="left",
        ).pack(anchor="w", pady=(8, 16))
        actions = tk.Frame(body, bg=SURFACE)
        actions.pack(fill="x")
        choice: list[Path] = []

        def _close_picker() -> None:
            try:
                dialog.grab_release()
            except tk.TclError:
                pass
            dialog.destroy()

        def choose(folder: bool) -> None:
            if folder:
                selected = filedialog.askdirectory(
                    parent=dialog, title="选择 MOD 解压目录", mustexist=True
                )
            else:
                selected = filedialog.askopenfilename(
                    parent=dialog,
                    title=f"选择 {descriptor.display.name} 原包或 DLL",
                    filetypes=(("MOD 原包或 DLL", "*.zip *.7z *.rar *.dll"), ("所有文件", "*.*")),
                )
            if selected:
                choice.append(Path(selected))
                _close_picker()

        ActionButton(actions, "选择原包 / DLL", lambda: choose(False), variant="primary", dpi=dpi, scale=scale).pack(
            side="left"
        )
        ActionButton(actions, "选择文件夹", lambda: choose(True), variant="secondary", dpi=dpi, scale=scale).pack(
            side="left", padx=(8, 0)
        )
        ActionButton(actions, "取消", _close_picker, variant="subtle", dpi=dpi, scale=scale).pack(
            side="right", padx=(16, 0)
        )
        dialog.bind("<Escape>", lambda _event: _close_picker())
        dialog.update_idletasks()
        center_window_over(dialog, self.root, max(px(480, dpi), dialog.winfo_reqwidth()), dialog.winfo_reqheight())
        try:
            dialog.grab_set()
        except tk.TclError:
            pass
        self.root.wait_window(dialog)
        return choice[0] if choice else None

    def _finish_mod_action(self, success: bool, error: Exception | None) -> None:
        self._mod_results.put((success, error))

    def _drain_mod_results(self) -> None:
        try:
            success, error = self._mod_results.get_nowait()
        except queue.Empty:
            return
        self._mod_busy = False
        self._refresh_mod_page(force=True)
        if success:
            messagebox.showinfo("配置完成", "MOD 已配置。", parent=self.root)
        else:
            messagebox.showerror("配置失败", self._mod_error_text(error), parent=self.root)

    @staticmethod
    def _mod_error_text(error: Exception | None) -> str:
        if isinstance(error, ModGameRunning):
            return str(error)
        if isinstance(error, ModConflictError):
            names = "、".join(error.conflicts)
            return f"检测到提供同名插件的已安装 MOD：{names}。请先卸载冲突项。"
        if isinstance(error, ModIntegrityError):
            messages = {
                "source_missing": "选择的 MOD 来源已不存在，请重新选择。",
                "source_member_missing": f"来源中缺少所需文件：{error.details.get('path', '')}。请提供完整原包或解压目录。",
                "source_requires_package": "这个 MOD 需要多个文件，请选择完整原包或解压目录，不能只选其中一个 DLL。",
                "source_type_unsupported": "这个来源格式不支持，请选择 DLL、ZIP、7Z、RAR 或解压目录。",
                "source_unreadable": "无法读取这个来源，可能是压缩包损坏或目录结构不支持。请完整解压后选择文件夹。",
                "source_limit": "这个来源过大，请选择只包含所需 MOD 的原包或目录。",
                "target_modified": f"游戏内已有不同或修改过的文件：{error.details.get('path', '')}。已保留原文件，请先备份并确认需要使用的版本。",
                "source_size_mismatch": f"文件与登记版本大小不同：{error.details.get('path', '')}。请重新选择对应版本。",
                "source_hash_mismatch": f"文件内容与登记版本不同：{error.details.get('path', '')}。请重新选择对应版本。",
            }
            if error.code in messages:
                return messages[error.code]
            return "所选文件与登记版本不一致；请重新选择对应版本。"
        if isinstance(error, ModGamePathRequired):
            return "未找到可用的游戏或 BepInEx 目录；请先在设置中定位游戏程序。"
        if isinstance(error, FileNotFoundError):
            return "未找到已配置的本地文件（可能被移动或被安全软件隔离）；请重新配置后再试。"
        if isinstance(error, OSError):
            winerror = getattr(error, "winerror", None)
            if winerror == 740:
                return "启动该程序需要管理员权限；请右键以管理员身份运行工具箱或手动运行该工具。"
            if winerror in {225, 1260}:
                return "该程序被 Windows 安全中心或杀毒软件拦截；请在安全记录中放行后重试。"
            if winerror == 5:
                return "拒绝访问目标文件或目录；请检查权限或安全软件拦截设置。"
            return f"无法完成 MOD 操作（系统错误：{error.strerror or error}）；请确认文件仍存在且目录可写。"
        if isinstance(error, ModManagerError):
            detail = str(error).strip()
            return detail or "无法完成 MOD 操作；请确认文件仍存在且目录可写。"
        return "MOD 管理发生未预期错误，未启动第三方程序。"

    def _launch_mod(self, mod_id: str) -> None:
        descriptor = self.mod_manager.descriptor(mod_id)
        game_running = getattr(getattr(self, "keyboard", None), "game_process_id", None) is not None
        prompt = f"即将启动“{descriptor.display.name}”。\n\n该工具会修改游戏数据。"
        if not game_running:
            prompt += "\n提示：当前未检测到游戏运行；工具仍可先打开，进入游戏后再执行修改即可。"
        prompt += "\n是否继续？"
        confirmed = messagebox.askyesno(
            "启动第三方修改器",
            prompt,
            parent=self.root,
        )
        if not confirmed:
            return
        try:
            self.mod_manager.launch(mod_id)
        except Exception as exception:
            self._record_support_event(
                "mod_launch_failed",
                mod_id=mod_id,
                error_type=type(exception).__name__,
                winerror=getattr(exception, "winerror", None),
                message=str(exception),
            )
            messagebox.showerror("启动失败", self._mod_error_text(exception), parent=self.root)
        else:
            self._record_support_event("mod_launch_started", mod_id=mod_id, game_running=game_running)

    def _launch_game_for_mod(self, mod_id: str) -> None:
        if not self.mod_manager.status(mod_id).installed:
            return
        self.launch_game()

    def _remove_mod(self, mod_id: str) -> None:
        if self._mod_busy:
            return
        descriptor = self.mod_manager.descriptor(mod_id)
        is_plugin = descriptor.operation.kind == "bepinex_plugin"
        if not messagebox.askyesno(
            "卸载游戏插件" if is_plugin else "删除盒子副本",
            "从游戏插件目录卸载？" if is_plugin else "删除已配置的本地副本？",
            parent=self.root,
        ):
            return
        try:
            removed = self.mod_manager.uninstall(mod_id)
        except Exception as exception:
            messagebox.showerror("删除失败", self._mod_error_text(exception), parent=self.root)
            return
        self._refresh_mod_page(force=True)
        if is_plugin and self.mod_manager.status(mod_id).present:
            messagebox.showinfo(
                "已保留不同文件",
                "目录中不同或修改过的 DLL 已保留，请先备份并确认需要保留的版本。",
                parent=self.root,
            )
            return
        if removed:
            messagebox.showinfo(
                "已卸载" if is_plugin else "已删除",
                "游戏插件已卸载。" if is_plugin else "本地副本已删除。",
                parent=self.root,
            )

    def _refresh_mod_page(self, *, force: bool = False) -> None:
        mod_center = getattr(self, "mod_center", None)
        if mod_center is not None:
            if self.current_page == "mods" or force:
                try:
                    mod_center.refresh(force=force)
                except Exception:
                    pass
            return

        tree = self.mod_tree
        if tree is None:
            return
        if force:
            self._mod_status_cache_time = 0.0
            self._mod_scan_generation += 1
            self._mod_scan_reader = None
            self._mod_scan_error = False
        game_identity = (
            str(getattr(self.keyboard, "settings", {}).get("game_path", "")),
            id(self.mod_manager.catalog),
        )
        changed = game_identity != self._mod_game_identity
        if changed:
            self._mod_game_identity = game_identity
            self._mod_scan_generation += 1
            self._mod_scan_reader = None
            self._mod_status_cache = {}
            self._mod_status_cache_time = 0.0
            self._mod_scan_error = False
        now = time.monotonic()
        accepted = False
        try:
            token, reader, statuses, error = self._mod_scan_results.get_nowait()
        except queue.Empty:
            pass
        else:
            if token == self._mod_scan_job:
                self._mod_scan_job = None
            if token == (self._mod_scan_generation, game_identity) and not self._mod_busy:
                self._mod_status_cache_time = now
                self._mod_scan_error = error is not None
                if error is None:
                    self._mod_status_cache = statuses
                    self._mod_scan_reader = reader
                    accepted = True
        if self.current_page != "mods":
            return
        if (
            now - self._mod_status_cache_time >= 5.0
            and self._mod_scan_job is None
            and not self._mod_busy
            and not self._closed
        ):
            provider = self.mod_manager.game_exe_provider
            game_exe = provider() if provider is not None else None
            reader = self._mod_scan_reader or self.mod_manager.status_reader(game_exe)
            token = (self._mod_scan_generation, game_identity)
            self._mod_scan_job = token
            results = self._mod_scan_results

            def scan() -> None:
                try:
                    statuses = {
                        entry.mod_id: reader.status(entry.mod_id)
                        for entry in reader.catalog.entries
                    }
                except Exception as error:
                    results.put((token, reader, {}, error))
                else:
                    results.put((token, reader, statuses, None))

            threading.Thread(target=scan, name="LC2ModStatus", daemon=True).start()
        if not (accepted or changed):
            self._update_mod_detail()
            if self._mod_scan_error:
                self.mod_count_label.configure(
                    text=f"{len(tree.get_children(''))} / {len(self.mod_manager.catalog.entries)} 项 · 状态刷新失败"
                )
            return
        visible = set(tree.get_children(""))
        expected = {descriptor.mod_id for descriptor in self._filtered_mod_descriptors()}
        if visible != expected:
            self._populate_mod_tree()
            return
        for mod_id in visible:
            descriptor = self.mod_manager.descriptor(mod_id)
            status = self._mod_status_cache.get(mod_id)
            label, _color = (
                self._mod_status_text(descriptor, status.state)
                if status is not None
                else ("● 待查看", MUTED)
            )
            values = list(tree.item(mod_id, "values"))
            if len(values) == 4 and values[3] != label.replace("● ", ""):
                values[3] = label.replace("● ", "")
                tree.item(mod_id, values=values)
        self.mod_count_label.configure(
            text=f"{len(visible)} / {len(self.mod_manager.catalog.entries)} 项"
        )
        self._update_mod_detail()

    # ------------------------------------------------------------------
    # Settings Page (full game path, active presets, HUD controls, backup restore)
    # ------------------------------------------------------------------

    def _build_settings_page(self) -> None:
        dpi = self._monitor_dpi
        scale = self.main_ui_scale
        page = self._new_page("settings")
        self._page_heading(
            page,
            "设置",
            "管理窗口尺寸、悬浮窗外观、游戏路径与运行环境备份。",
        )

        # Card 1: Display & Layout
        display_panel = RoundedPanel(page, height=None, content_padx=14, content_pady=10)
        display_panel.pack(fill="x", pady=(0, 10))
        display = display_panel.content
        tk.Label(
            display,
            text="显示与布局",
            bg=SURFACE,
            fg=ACCENT_SOFT_TEXT,
            anchor="w",
            font=(FONT_FAMILY, 10, "bold"),
        ).pack(fill="x", pady=(0, 6))

        # Active-highlighted window size preset SegmentedControl
        win_row = tk.Frame(display, bg=SURFACE, pady=4)
        win_row.pack(fill="x")
        win_copy = tk.Frame(win_row, bg=SURFACE)
        tk.Label(win_copy, text="主窗口预设", bg=SURFACE, fg=TEXT, anchor="w", font=(FONT_FAMILY, 9, "bold")).pack(side="left")
        self.labels["toolbox_window_size"] = tk.Label(
            win_copy, text="—", bg=SURFACE, fg=MUTED, font=(FONT_FAMILY, 8)
        )
        self.labels["toolbox_window_size"].pack(side="left", padx=(10, 0))
        win_ctrl = tk.Frame(win_row, bg=SURFACE)
        self.window_preset_seg = SegmentedControl(
            win_ctrl,
            (("compact", "紧凑"), ("standard", "标准"), ("spacious", "宽敞")),
            value=self._active_window_preset(),
            command=self._set_toolbox_window_preset,
            dpi=dpi,
            scale=scale,
            compact=True,
        )
        self.window_preset_seg.pack(side="right")
        responsive_pair(win_row, win_copy, win_ctrl)

        tk.Frame(display, bg=BORDER, height=1).pack(fill="x", pady=2)
        self._display_control_row(
            display,
            "字号与按钮",
            "toolbox_font_scale",
            (
                ("缩小", lambda: self._set_main_ui_scale(-0.1)),
                ("默认", lambda: self._set_main_ui_scale(0.0)),
                ("放大", lambda: self._set_main_ui_scale(0.1)),
            ),
        )
        tk.Frame(display, bg=BORDER, height=1).pack(fill="x", pady=2)
        self._settings_row(
            display,
            "首页与侧栏布局",
            "仅恢复首页卡片与侧栏分组默认展开状态，保留全部设置、宏方案与已装 MOD。",
            "恢复默认布局",
            self._reset_workbench_layout,
            last=True,
        )

        # Card 2: Overlays & Input
        overlay_panel = RoundedPanel(page, height=None, content_padx=14, content_pady=10)
        overlay_panel.pack(fill="x", pady=(0, 10))
        ov = overlay_panel.content
        tk.Label(
            ov,
            text="悬浮窗与输入",
            bg=SURFACE,
            fg=ACCENT_SOFT_TEXT,
            anchor="w",
            font=(FONT_FAMILY, 10, "bold"),
        ).pack(fill="x", pady=(0, 6))

        mode_row = tk.Frame(ov, bg=SURFACE, pady=4)
        mode_row.pack(fill="x")
        mode_copy = tk.Frame(mode_row, bg=SURFACE)
        tk.Label(mode_copy, text="按键显示设备", bg=SURFACE, fg=TEXT, anchor="w", font=(FONT_FAMILY, 9, "bold")).pack(side="left")
        self.labels["input_display_mode"] = tk.Label(
            mode_copy, text="—", bg=SURFACE, fg=MUTED, font=(FONT_FAMILY, 8)
        )
        self.labels["input_display_mode"].pack(side="left", padx=(10, 0))
        mode_ctrl = tk.Frame(mode_row, bg=SURFACE)
        self.input_mode_seg_settings = SegmentedControl(
            mode_ctrl,
            (("keyboard", "键盘"), ("gamepad", "手柄")),
            value=self.keyboard.display_mode,
            command=self._set_input_display_mode,
            dpi=dpi,
            scale=scale,
            compact=True,
        )
        self.input_mode_seg_settings.pack(side="right")
        responsive_pair(mode_row, mode_copy, mode_ctrl)

        tk.Frame(ov, bg=BORDER, height=1).pack(fill="x", pady=2)
        self._display_control_row(
            ov,
            "按键显示缩放",
            "keyboard_scale",
            (
                ("缩小", lambda: self._set_keyboard_scale(-0.1)),
                ("重置", lambda: self._set_keyboard_scale(0.0)),
                ("放大", lambda: self._set_keyboard_scale(0.1)),
                ("恢复拖动", self._restore_keyboard_interaction),
            ),
        )
        tk.Frame(ov, bg=BORDER, height=1).pack(fill="x", pady=2)
        self._display_control_row(
            ov,
            "战斗 HUD 缩放",
            "hud_scale",
            (
                ("缩小", lambda: self._set_hud_scale(-0.1)),
                ("重置", lambda: self._set_hud_scale(0.0)),
                ("放大", lambda: self._set_hud_scale(0.1)),
            ),
        )
        tk.Frame(ov, bg=BORDER, height=1).pack(fill="x", pady=2)
        hud_row = tk.Frame(ov, bg=SURFACE, pady=4)
        hud_row.pack(fill="x")
        hud_copy = tk.Frame(hud_row, bg=SURFACE)
        tk.Label(hud_copy, text="战斗 HUD 透明度与穿透", bg=SURFACE, fg=TEXT, anchor="w", font=(FONT_FAMILY, 9, "bold")).pack(side="left")
        hud_ctrl = tk.Frame(hud_row, bg=SURFACE)
        self.hud_unlock_settings_button = ActionButton(
            hud_ctrl,
            "解锁穿透" if self.hud.locked else "锁定穿透",
            self._toggle_combat_hud_lock,
            variant="soft" if self.hud.locked else "secondary",
            compact=True,
            dpi=dpi,
            scale=scale,
        )
        self.hud_unlock_settings_button.pack(side="right", padx=(px(8, dpi, scale), 0))
        current_op_key = min(
            HUD_OPACITY_PRESETS,
            key=lambda item: abs(item[2] - self.hud.opacity),
        )[0]
        self.hud_opacity_seg = SegmentedControl(
            hud_ctrl,
            tuple((code, lbl) for code, lbl, _val in HUD_OPACITY_PRESETS),
            value=current_op_key,
            command=self._set_combat_hud_opacity,
            dpi=dpi,
            scale=scale,
            compact=True,
        )
        self.hud_opacity_seg.pack(side="right")
        responsive_pair(hud_row, hud_copy, hud_ctrl)

        # Card 3: Game Path, BepInEx Health & Quick Links
        env_panel = RoundedPanel(page, height=None, content_padx=14, content_pady=10)
        env_panel.pack(fill="x")
        panel = env_panel.content
        tk.Label(
            panel,
            text="游戏路径与运行环境",
            bg=SURFACE,
            fg=ACCENT_SOFT_TEXT,
            anchor="w",
            font=(FONT_FAMILY, 10, "bold"),
        ).pack(fill="x", pady=(0, 6))

        # Full LostCastle2.exe path row (NEVER empty detail=""!)
        path_row = tk.Frame(panel, bg=SURFACE, pady=5)
        path_row.pack(fill="x")
        path_copy = tk.Frame(path_row, bg=SURFACE)
        tk.Label(path_copy, text="游戏程序（LostCastle2.exe）", bg=SURFACE, fg=TEXT, anchor="w", font=(FONT_FAMILY, 9, "bold")).pack(fill="x")
        self.labels["settings_game_path"] = tk.Label(
            path_copy,
            text=self._resolved_game_path_text(),
            bg=SURFACE,
            fg=MUTED,
            anchor="w",
            justify="left",
            font=(FONT_FAMILY, 8),
        )
        self.labels["settings_game_path"].pack(fill="x", pady=(3, 0))
        self.labels["settings_game_path"].bind("<Configure>", self._wrap_mod_description)
        path_ctrl = tk.Frame(path_row, bg=SURFACE)
        ActionButton(
            path_ctrl,
            "重新定位",
            self._choose_game_path_and_refresh,
            variant="primary",
            compact=True,
            dpi=dpi,
            scale=scale,
        ).pack(side="right")
        ActionButton(
            path_ctrl,
            "打开游戏目录",
            self._open_game_directory,
            variant="secondary",
            compact=True,
            dpi=dpi,
            scale=scale,
        ).pack(side="right", padx=(0, px(6, dpi, scale)))
        responsive_pair(path_row, path_copy, path_ctrl)
        tk.Frame(panel, bg=BORDER, height=1).pack(fill="x", pady=2)

        # BepInEx one-click doctor & restore last backup row
        bep_row = tk.Frame(panel, bg=SURFACE, pady=5)
        bep_row.pack(fill="x")
        bep_copy = tk.Frame(bep_row, bg=SURFACE)
        tk.Label(bep_copy, text="BepInEx 运行环境与备份", bg=SURFACE, fg=TEXT, anchor="w", font=(FONT_FAMILY, 9, "bold")).pack(fill="x")
        self.labels["settings_runtime_summary"] = tk.Label(
            bep_copy,
            text="可在 MOD 中心一键体检并自动修复；修复前会自动备份，支持随时还原。",
            bg=SURFACE,
            fg=MUTED,
            anchor="w",
            justify="left",
            font=(FONT_FAMILY, 8),
        )
        self.labels["settings_runtime_summary"].pack(fill="x", pady=(3, 0))
        self.labels["settings_runtime_summary"].bind("<Configure>", self._wrap_mod_description)
        bep_ctrl = tk.Frame(bep_row, bg=SURFACE)
        ActionButton(
            bep_ctrl,
            "还原上次备份",
            self._restore_last_bepinex_backup,
            variant="secondary",
            compact=True,
            dpi=dpi,
            scale=scale,
        ).pack(side="right")
        ActionButton(
            bep_ctrl,
            "一键体检",
            self._open_runtime_doctor,
            variant="soft",
            compact=True,
            dpi=dpi,
            scale=scale,
        ).pack(side="right", padx=(0, px(6, dpi, scale)))
        responsive_pair(bep_row, bep_copy, bep_ctrl)
        tk.Frame(panel, bg=BORDER, height=1).pack(fill="x", pady=2)

        self._settings_row(
            panel,
            "按键显示完整设置",
            "调整键位配色预设、选择显示按键与热键穿透。",
            "完整设置",
            self.keyboard.open_settings,
        )
        self._settings_row(
            panel,
            "按键宏编辑器",
            "新建、编辑或删除仅在游戏前台触发的按键宏方案。",
            "编辑宏",
            self.macro_feature.open_window,
        )
        self._settings_row(
            panel,
            "战斗悬浮 HUD",
            "显示实时战斗数据浮窗（可拖动并记忆位置，支持锁定穿透）。",
            "打开 HUD",
            self.hud.show,
            last=True,
        )

    def _resolved_game_path_text(self) -> str:
        provider = getattr(self.mod_manager, "game_exe_provider", None)
        if callable(provider):
            try:
                resolved = provider()
                if resolved is not None:
                    return str(resolved)
            except Exception:
                pass
        raw = str(getattr(self.keyboard, "settings", {}).get("game_path", "") or "").strip()
        return raw if raw else "未定位 LostCastle2.exe（请点击右侧“重新定位”）"

    def _choose_game_path_and_refresh(self) -> None:
        self.choose_game_path()
        self._doctor_diag_time = 0.0
        self._refresh_settings_runtime_info()
        self._schedule_doctor_diag_refresh(force=True)
        self._refresh_mod_page(force=True)

    def _open_game_directory(self) -> None:
        raw = self._resolved_game_path_text()
        candidate = Path(raw)
        folder = candidate.parent if candidate.is_file() else (candidate if candidate.is_dir() else None)
        if folder is None or not folder.is_dir():
            messagebox.showinfo("游戏目录", "当前尚未定位到有效的 LostCastle2.exe 路径。", parent=self.root)
            return
        try:
            os.startfile(str(folder))
        except OSError as exc:
            messagebox.showerror("无法打开目录", f"无法打开游戏目录：\n{exc}", parent=self.root)

    def _restore_last_bepinex_backup(self) -> None:
        if self._backup_restore_busy:
            return
        if self.runtime_doctor is None:
            messagebox.showinfo(
                "还原 BepInEx 备份",
                "请先定位 LostCastle2.exe 并至少执行过一次运行环境修复。",
                parent=self.root,
            )
            return
        if not messagebox.askyesno(
            "还原上次 BepInEx 备份",
            "将从最近一次工具箱自动备份还原游戏目录中的 BepInEx 运行环境。\n\n请确认已完全关闭游戏，是否继续？",
            parent=self.root,
        ):
            return
        self._backup_restore_busy = True
        doctor = self.runtime_doctor
        results = self._backup_restore_results

        def worker() -> None:
            try:
                res = doctor.restore_last_backup()
            except Exception as exc:
                results.put((False, exc))
            else:
                results.put((True, res))

        threading.Thread(target=worker, name="LC2RestoreBackup", daemon=True).start()

    def _drain_backup_restore_results(self) -> None:
        try:
            ok, payload = self._backup_restore_results.get_nowait()
        except queue.Empty:
            return
        self._backup_restore_busy = False
        if not ok:
            messagebox.showerror("还原失败", str(payload), parent=self.root)
            return
        if getattr(payload, "ok", False):
            messagebox.showinfo("还原完成", getattr(payload, "summary", "已还原上次 BepInEx 备份。"), parent=self.root)
        else:
            errors = getattr(payload, "errors", ())
            detail = getattr(payload, "summary", "未能还原备份")
            if errors:
                detail += "\n\n" + "\n".join(str(e) for e in errors)
            messagebox.showwarning("还原未完成", detail, parent=self.root)
        self._doctor_diag_time = 0.0
        self._schedule_doctor_diag_refresh(force=True)
        self._refresh_mod_page(force=True)

    def _refresh_settings_runtime_info(self) -> None:
        path_lbl = self.labels.get("settings_game_path")
        if path_lbl is not None:
            try:
                text = self._resolved_game_path_text()
                if path_lbl.cget("text") != text:
                    path_lbl.configure(text=text)
            except tk.TclError:
                pass
        rt_lbl = self.labels.get("settings_runtime_summary")
        if rt_lbl is not None and self._doctor_diag_cache is not None:
            diag = self._doctor_diag_cache
            try:
                bep = diag.bepinex_version or "未安装"
                unity = diag.unity_version or "未识别"
                backup_txt = f" · 最近备份：{diag.latest_backup.name}" if diag.latest_backup else ""
                summary = f"Unity {unity} · BepInEx {bep} · {diag.summary}{backup_txt}"
                if rt_lbl.cget("text") != summary:
                    rt_lbl.configure(text=summary)
            except tk.TclError:
                pass

    def _active_window_preset(self) -> str:
        cur_w, cur_h = self.keyboard.toolbox_window_size
        best = DEFAULT_TOOLBOX_WINDOW_PRESET
        best_dist = 10**9
        for name, (pw, ph) in TOOLBOX_WINDOW_PRESETS.items():
            dist = abs(cur_w - pw) + abs(cur_h - ph)
            if dist < best_dist:
                best_dist = dist
                best = name
        return best

    # ------------------------------------------------------------------
    # Links & Support QR Hover Popup (single sidebar entry)
    # ------------------------------------------------------------------

    def _open_repository(self) -> None:
        if webbrowser.open(TOOLBOX_REPOSITORY_URL, new=2):
            return
        messagebox.showerror(
            "无法打开仓库",
            f"请手动访问：\n{TOOLBOX_REPOSITORY_URL}",
            parent=self.root,
        )

    def _open_bilibili(self) -> None:
        if webbrowser.open(TOOLBOX_BILIBILI_URL, new=2):
            return
        messagebox.showerror(
            "无法打开 Bilibili",
            f"请手动访问：\n{TOOLBOX_BILIBILI_URL}",
            parent=self.root,
        )

    def _open_support_directory(self) -> None:
        directory = self.support_directory
        if directory is None or not directory.is_dir():
            messagebox.showinfo(
                "赞助与投喂",
                f"{SUPPORT_NOTE}\n\n当前副本未找到赞助素材目录。",
                parent=self.root,
            )
            return
        try:
            os.startfile(str(directory))
        except OSError:
            messagebox.showerror(
                "无法打开目录",
                f"请手动打开：\n{directory}",
                parent=self.root,
            )

    def _show_support_popup(
        self, _event: tk.Event[Any] | None = None, *, anchor: tk.Misc | None = None
    ) -> None:
        self._cancel_support_popup_hide()
        self._support_popup_anchor = anchor or self._support_button
        if self._support_popup is not None:
            try:
                self._support_popup.deiconify()
                self._position_support_popup()
                return
            except tk.TclError:
                self._support_popup = None

        popup = tk.Toplevel(self.root)
        self._support_popup = popup
        popup.title("赞助与投喂")
        popup.overrideredirect(True)
        popup.transient(self.root)
        try:
            popup.attributes("-topmost", True)
        except tk.TclError:
            pass
        panel = tk.Frame(
            popup,
            bg=SURFACE,
            padx=14,
            pady=12,
            highlightthickness=1,
            highlightbackground=BORDER_STRONG,
        )
        panel.pack(fill="both", expand=True)
        tk.Label(
            panel,
            text=SUPPORT_TITLE,
            bg=SURFACE,
            fg=TEXT,
            font=self._main_font(FONT_FAMILY, 10, "bold"),
        ).pack(anchor="w")
        tk.Label(
            panel,
            text=SUPPORT_NOTE,
            bg=SURFACE,
            fg=MUTED,
            justify="left",
            wraplength=round(300 * self._monitor_dpi / 96),
            font=self._main_font(FONT_FAMILY, 8),
        ).pack(anchor="w", pady=(5, 8))

        qr_path = (
            self.support_directory / SUPPORT_QR_FILENAME
            if self.support_directory is not None
            else None
        )
        if qr_path is not None and qr_path.is_file():
            try:
                image = tk.PhotoImage(file=str(qr_path))
                factor = max(
                    1,
                    (image.width() + 259) // 260,
                    (image.height() + 359) // 360,
                )
                if factor > 1:
                    image = image.subsample(factor, factor)
                self._support_qr_image = image
                tk.Label(panel, image=image, bg=SURFACE, cursor="hand2").pack()
            except tk.TclError:
                self._support_qr_image = None
        if self._support_qr_image is None:
            tk.Label(
                panel,
                text="点击打开本地赞助说明与收款码",
                bg=SELECTION,
                fg=GOLD,
                padx=12,
                pady=10,
                font=self._main_font(FONT_FAMILY, 8, "bold"),
                cursor="hand2",
            ).pack(fill="x")
        tk.Label(
            panel,
            text="点击查看微信 / 支付宝与完整说明",
            bg=SURFACE,
            fg=GOLD,
            font=self._main_font(FONT_FAMILY, 8),
            cursor="hand2",
        ).pack(pady=(8, 0))

        def bind_popup_tree(widget: tk.Misc) -> None:
            widget.bind("<Enter>", self._cancel_support_popup_hide, add="+")
            widget.bind("<Leave>", self._schedule_support_popup_hide, add="+")
            widget.bind("<Button-1>", lambda _click: self._open_support_directory(), add="+")
            for child in widget.winfo_children():
                bind_popup_tree(child)

        bind_popup_tree(popup)
        popup.update_idletasks()
        self._position_support_popup()

    def _position_support_popup(self) -> None:
        popup = self._support_popup
        button = self._support_popup_anchor or self._support_button
        if popup is None or button is None:
            return
        try:
            popup.update_idletasks()
            width = popup.winfo_reqwidth()
            height = popup.winfo_reqheight()
            x = button.winfo_rootx()
            y = button.winfo_rooty() - height - 8
            left, top, right, bottom = nearest_monitor_work_area(
                button.winfo_rootx(),
                button.winfo_rooty(),
                button.winfo_width(),
                button.winfo_height(),
                fallback_width=popup.winfo_screenwidth(),
                fallback_height=popup.winfo_screenheight(),
            )
            if y < top + 8:
                y = button.winfo_rooty() + button.winfo_height() + 8
            x = min(max(left + 8, x), max(left + 8, right - width - 8))
            y = min(max(top + 8, y), max(top + 8, bottom - height - 8))
            place_tk_window(popup, width, height, x, y)
        except tk.TclError:
            self._support_popup = None

    def _schedule_support_popup_hide(self, _event: tk.Event[Any] | None = None) -> None:
        self._cancel_support_popup_hide()
        try:
            self._support_hide_after_id = self.root.after(220, self._hide_support_popup)
        except tk.TclError:
            self._support_hide_after_id = None

    def _cancel_support_popup_hide(self, _event: tk.Event[Any] | None = None) -> None:
        if self._support_hide_after_id is None:
            return
        try:
            self.root.after_cancel(self._support_hide_after_id)
        except tk.TclError:
            pass
        self._support_hide_after_id = None

    def _hide_support_popup(self) -> None:
        self._support_hide_after_id = None
        if self._support_popup is not None:
            try:
                self._support_popup.withdraw()
            except tk.TclError:
                self._support_popup = None

    def _resize_mod_tree_columns(self, event: tk.Event[Any]) -> None:
        tree = self.mod_tree
        if tree is None or event.widget is not tree:
            return
        text_pixels = abs(self._main_font(FONT_FAMILY, 11)[1])
        widths = mod_tree_column_widths(event.width - 4, text_scale=text_pixels / 13)
        for column, width in widths.items():
            tree.column(column, width=width)
        selected = self.mod_selected_id
        if selected and tree.exists(selected):
            tree.see(selected)

    def _display_control_row(
        self,
        parent: tk.Frame,
        title: str,
        value_key: str,
        actions: tuple[tuple[str, Callable[[], None]], ...],
    ) -> None:
        dpi = self._monitor_dpi
        scale = self.main_ui_scale
        row = tk.Frame(parent, bg=SURFACE, pady=4)
        row.pack(fill="x")
        controls = tk.Frame(row, bg=SURFACE)
        controls.pack(side="right")
        for index, (label, command) in enumerate(actions):
            ActionButton(
                controls,
                label,
                command,
                variant="secondary",
                compact=True,
                dpi=dpi,
                scale=scale,
            ).pack(side="left", padx=(0 if index == 0 else px(5, dpi, scale), 0))
        copy = tk.Frame(row, bg=SURFACE)
        copy.pack(side="left", fill="x", expand=True)
        tk.Label(
            copy,
            text=title,
            bg=SURFACE,
            fg=TEXT,
            anchor="w",
            font=(FONT_FAMILY, 9, "bold"),
        ).pack(side="left")
        self.labels[value_key] = tk.Label(
            copy,
            text="—",
            bg=SURFACE,
            fg=MUTED,
            font=(FONT_FAMILY, 8),
        )
        self.labels[value_key].pack(side="left", padx=(10, 0))
        responsive_pair(row, copy, controls, wrap_controls=True)

    def _settings_row(
        self,
        parent: tk.Frame,
        title: str,
        detail: str,
        action_text: str,
        command: Callable[[], None],
        *,
        last: bool = False,
    ) -> None:
        dpi = self._monitor_dpi
        scale = self.main_ui_scale
        row = tk.Frame(parent, bg=SURFACE, pady=5)
        row.pack(fill="x")
        copy = tk.Frame(row, bg=SURFACE)
        copy.pack(side="left", fill="x", expand=True)
        tk.Label(
            copy, text=title, bg=SURFACE, fg=TEXT, anchor="w", font=(FONT_FAMILY, 9, "bold")
        ).pack(fill="x")
        if detail:
            lbl = tk.Label(
                copy,
                text=detail,
                bg=SURFACE,
                fg=MUTED,
                anchor="w",
                justify="left",
                font=(FONT_FAMILY, 8),
            )
            lbl.pack(fill="x", pady=(2, 0))
            lbl.bind("<Configure>", self._wrap_mod_description)
        ActionButton(
            row, action_text, command, variant="secondary", compact=True, dpi=dpi, scale=scale
        ).pack(side="right", padx=(px(10, dpi, scale), 0))
        if not last:
            tk.Frame(parent, bg=BORDER, height=1).pack(fill="x", pady=2)

    def _set_toolbox_window_preset(self, preset: str) -> None:
        requested_width, requested_height = TOOLBOX_WINDOW_PRESETS[preset]
        density = self._monitor_dpi / 96
        work = self._main_work_area()
        width = min(round(requested_width * density), work[2] - work[0] - 24)
        height = min(round(requested_height * density), work[3] - work[1] - 64)
        self.root.state("normal")
        x, y = clamp_to_nearest_work_area(
            self.root.winfo_x(),
            self.root.winfo_y(),
            width,
            height,
            fallback_width=self.root.winfo_screenwidth(),
            fallback_height=self.root.winfo_screenheight(),
        )
        place_tk_window(self.root, width, height, x, y)
        self.root.update_idletasks()
        density = self._monitor_dpi / 96
        self.keyboard.set_toolbox_window_size(round(width / density), round(height / density))
        if getattr(self, "window_preset_seg", None) is not None:
            self.window_preset_seg.set(preset, notify=False)
        self._refresh_display_settings()
        if hasattr(self, "navigation"):
            self.navigation._sync()
            nav_key = "keyboard" if self.current_page == "macro" else self.current_page
            if nav_key in self.nav_buttons:
                self.navigation.reveal(self.nav_buttons[nav_key])

    def _set_main_ui_scale(self, change: float) -> None:
        self.main_ui_scale = (
            1.15 if change == 0.0 else min(1.8, max(0.9, round(self.main_ui_scale + change, 2)))
        )
        self.keyboard.set_toolbox_ui_scale(self.main_ui_scale)
        self._apply_main_ui_scale()
        self._refresh_display_settings()

    def _toggle_team_mini(self) -> None:
        self.team_mini.toggle(self.hud.window)

    def _show_toolbox(self) -> None:
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def _toggle_team_reading(self) -> None:
        if self.game_features is None:
            return
        currently_enabled = bool(self.game_features.settings().get("team_enabled", False))
        # H-14: verify BepInEx runtime is installed before enabling live team reading
        if (
            not currently_enabled
            and not getattr(self.game_features, "is_demo", False)
            and hasattr(self.game_features, "runtime_installed")
            and not self.game_features.runtime_installed()
        ):
            if not self.ensure_game_runtime():
                return
        try:
            self.game_features.set_enabled("team_enabled", not currently_enabled)
        except GameFeatureError as exc:
            messagebox.showwarning("队伍状态", str(exc), parent=self.root)

    def _set_keyboard_scale(self, change: float) -> None:
        self.keyboard.restore_interaction()
        target = 1.0 if abs(change) < 0.001 else self.keyboard.ui_scale + change
        self.keyboard.set_ui_scale(target)
        self._refresh_display_settings()

    def _set_input_display_mode(self, mode: str) -> None:
        self.keyboard.restore_interaction()
        self.keyboard.set_display_mode(mode)
        self._draw_keyboard_preview()
        self._refresh_module_statuses()
        self._refresh_display_settings()

    def _restore_keyboard_interaction(self) -> None:
        self.keyboard.restore_interaction()
        self._refresh_display_settings()

    def _set_hud_scale(self, change: float) -> None:
        target = 1.0 if abs(change) < 0.001 else self.hud.ui_scale + change
        self.hud.set_ui_scale(target)
        self.keyboard.set_hud_ui_scale(self.hud.ui_scale)
        self.hud.show()
        self._refresh_display_settings()

    def _refresh_display_settings(self) -> None:
        width, height = self.root.winfo_width(), self.root.winfo_height()
        if width <= 1 or height <= 1:
            width, height = self.keyboard.toolbox_window_size
        self.labels["toolbox_window_size"].configure(text=f"{width} × {height}")
        if "toolbox_font_scale" in self.labels:
            self.labels["toolbox_font_scale"].configure(
                text=f"{round(self.main_ui_scale * 100)}% · 显示器 {round(self._monitor_dpi / 96 * 100)}%"
            )
        if self.window_preset_seg is not None:
            self.window_preset_seg.set(self._active_window_preset(), notify=False)
        modes = []
        if self.keyboard.key_only:
            modes.append("纯净")
        if self.keyboard.click_through:
            modes.append("穿透")
        suffix = f" · {' / '.join(modes)}" if modes else " · 可拖动"
        self.labels["keyboard_scale"].configure(
            text=f"{round(self.keyboard.ui_scale * 100)}%{suffix}"
        )
        self.labels["input_display_mode"].configure(
            text="键盘" if self.keyboard.display_mode == "keyboard" else "手柄"
        )
        if self.input_mode_seg_settings is not None:
            self.input_mode_seg_settings.set(self.keyboard.display_mode, notify=False)
        self.labels["hud_scale"].configure(text=f"{round(self.hud.ui_scale * 100)}%")
        self._refresh_settings_runtime_info()

    def _button(
        self,
        parent: tk.Misc,
        text: str,
        command: Callable[[], None],
        *,
        accent: bool = False,
        compact: bool = False,
        width: int = 0,
    ) -> tk.Button:
        return ActionButton(
            parent,
            text,
            command,
            variant="primary" if accent else "secondary",
            compact=compact,
            dpi=getattr(self, "_monitor_dpi", 96),
            scale=getattr(self, "main_ui_scale", 1.0),
            width=width,
        )

    def show_page(self, page_id: str) -> None:
        if page_id not in self.pages:
            raise KeyError(page_id)
        self.current_page = page_id
        for current_id, page in self.pages.items():
            if current_id == page_id:
                page.pack(fill="both", expand=True)
            else:
                page.pack_forget()
        self._apply_nav_button_styles()
        if page_id in self.input_tab_segs:
            self.input_tab_segs[page_id].set(page_id, notify=False)

        if page_id == "home":
            self._schedule_doctor_diag_refresh()
            self._refresh_workbench_cards()
        elif page_id == "keyboard":
            self._draw_keyboard_preview(force=True)
        elif page_id == "macro":
            self._macro_tree_sig = None
            self._refresh_macro_rows()
        elif page_id == "combat":
            self._combat_page_sig = None
            self._refresh_combat()
        elif page_id == "mods":
            self._refresh_mod_page(force=True)
        elif page_id == "settings":
            self._schedule_doctor_diag_refresh()
            self._refresh_display_settings()
        if self.feature_pages is not None:
            self.feature_pages.refresh()
        self.team_mini.refresh()

    def refresh(self) -> None:
        self._refresh_module_statuses()
        self._refresh_combat()
        self._refresh_macro_rows()
        self._refresh_mod_page()
        self._refresh_display_settings()
        self._draw_keyboard_preview()
        self.hud.refresh()
        if self.feature_pages is not None:
            self.feature_pages.refresh()
        self.team_mini.refresh()

    def _refresh_module_statuses(self) -> None:
        game_running = bool(self.keyboard.game_process_id)
        if "sidebar_game" in self.labels:
            self.labels["sidebar_game"].configure(
                text="● 游戏运行中" if game_running else "● 游戏未运行\n可从顶部启动",
                fg=GREEN if game_running else MUTED,
            )
        snapshot = self.combat_aggregator.snapshot()
        combat_status = combat_status_presentation(snapshot)
        if "combat_status" in self.labels and self.labels["combat_status"].winfo_exists():
            self.labels["combat_status"].configure(
                text=combat_status.label,
                fg=combat_status.color,
            )
        if "combat_summary" in self.labels and self.labels["combat_summary"].winfo_exists():
            dps_val = combat_recent_10s_dps(snapshot)
            self.labels["combat_summary"].configure(
                text=(
                    f"{'个人伤害' if combat_uses_personal_scope(snapshot) else '总伤害'} "
                    f"{format_metric(snapshot.personal_damage)}  ·  近10秒秒伤 {format_metric(dps_val)}\n"
                    f"{TAKEN_DAMAGE_LABEL} / 回复 "
                    f"{format_whole_metric(snapshot.taken_settlement_damage)} / "
                    f"{format_whole_metric(snapshot.effective_healing)}"
                )
            )
        keyboard_visible = self.keyboard.is_visible_on_desktop()
        if "keyboard_status" in self.labels and self.labels["keyboard_status"].winfo_exists():
            self.labels["keyboard_status"].configure(
                text="● 悬浮窗已显示" if keyboard_visible else "● 悬浮窗已隐藏",
                fg=GREEN if keyboard_visible else MUTED,
            )
        preview_items = tuple(self.keyboard_preview_provider())
        if "keyboard_summary" in self.labels and self.labels["keyboard_summary"].winfo_exists():
            if self.keyboard.display_mode == "gamepad":
                self.labels["keyboard_summary"].configure(text="手柄模式 · 常用按键")
            else:
                ordered = ordered_keyboard_keys(preview_items)
                core_keys = {"W", "A", "S", "D", "U", "I", "O", "J", "K", "L", "SPACE"}
                compact_keys = " · ".join(
                    group
                    for group in (
                        "".join(key for key in ("W", "A", "S", "D") if key in ordered),
                        "".join(key for key in ("U", "I", "O", "J", "K", "L") if key in ordered),
                        "SPACE" if "SPACE" in ordered else "",
                    )
                    if group
                )
                remaining = sum(key not in core_keys for key in ordered)
                if remaining:
                    compact_keys = f"{compact_keys} · +{remaining}" if compact_keys else f"+{remaining}"
                self.labels["keyboard_summary"].configure(
                    text=(f"{len(ordered)} 个按键 · {compact_keys}" if ordered else "未选择按键")
                )
        profiles = tuple(self.macro_feature.profiles)
        enabled = sum(profile.enabled for profile in profiles)
        if "macro_status" in self.labels and self.labels["macro_status"].winfo_exists():
            self.labels["macro_status"].configure(
                text="● 配置错误" if self.macro_feature.errors else "● 前台限定 · 默认停用",
                fg=RED if self.macro_feature.errors else MUTED,
            )
        if "macro_summary" in self.labels and self.labels["macro_summary"].winfo_exists():
            self.labels["macro_summary"].configure(
                text=f"{len(profiles)} 个方案 · {enabled} 个已启用"
            )
        if "keyboard_page_status" in self.labels:
            self.labels["keyboard_page_status"].configure(
                text="● 悬浮窗已显示" if keyboard_visible else "● 悬浮窗已隐藏",
                fg="#77D99B" if keyboard_visible else "#9FB1BD",
            )
        mode_copy = (
            "手柄"
            if self.keyboard.display_mode == "gamepad"
            else f"键盘 · 已选择 {len(self.keyboard.selected_keys)} 个按键"
        )
        if "keyboard_page_summary" in self.labels:
            self.labels["keyboard_page_summary"].configure(
                text=(
                    f"{mode_copy} · 预设 {color_preset_label(self.keyboard.color_preset)} · "
                    f"缩放 {round(self.keyboard.ui_scale * 100)}% · "
                    f"背景 {round(self.keyboard.background_opacity * 100)}%"
                )
            )
        for mode, button in self.input_mode_buttons.items():
            selected = mode == self.keyboard.display_mode
            if isinstance(button, ActionButton):
                button.set_variant("primary" if selected else "secondary")
            else:
                button.configure(
                    bg=ACCENT if selected else SURFACE_ALT,
                    fg=ACCENT_TEXT if selected else TEXT,
                )
        if self.current_page == "home":
            self._refresh_workbench_cards()

    def _refresh_combat(self) -> None:
        snapshot = self.combat_aggregator.snapshot()
        combat_status = combat_status_presentation(snapshot)
        personal_scope = combat_uses_personal_scope(snapshot)
        dps_val = combat_recent_10s_dps(snapshot)
        boss_dps_val = combat_boss_dps(snapshot)
        rendered_rows = combat_source_rows(snapshot, filter_mode=self._combat_source_filter)
        team_rows = combat_team_rows(snapshot, maximum=MAX_PARTY_MEMBERS)

        # M-04: skip full combat-page DOM/Treeview updates when snapshot signature is unchanged
        page_sig = (
            combat_status.label,
            combat_status.explanation,
            combat_status.color,
            personal_scope,
            format_stage_location(snapshot),
            snapshot.personal_damage,
            snapshot.personal_boss_damage,
            round(dps_val, 1),
            round(boss_dps_val, 1),
            snapshot.taken_settlement_damage,
            round(float(snapshot.effective_healing), 1),
            round(float(snapshot.mp_spent), 1),
            round(float(snapshot.mp_gained), 1),
            round(float(snapshot.hp_damage_taken), 1),
            round(float(snapshot.mitigated_damage), 1),
            round(float(snapshot.resource_overflow), 1),
            snapshot.detected_player_count,
            snapshot.total_damage,
            snapshot.unattributed_damage,
            tuple(team_rows),
            self._combat_source_filter,
            tuple(rendered_rows),
        )
        if page_sig == self._combat_page_sig:
            self._refresh_candidate_diagnostics()
            return
        self._combat_page_sig = page_sig

        shows_active_data = combat_status.kind in {"estimate", "official"}
        status_parts = [combat_status.label]
        if shows_active_data:
            status_parts.append(format_stage_location(snapshot))
        if combat_status.explanation:
            status_parts.append(combat_status.explanation)
        status_text = " · ".join(status_parts)
        if not shows_active_data:
            status_text += "；键盘和宏不受影响"
        self.labels["combat_connection"].configure(
            text=status_text,
            fg=combat_status.color,
        )
        if "combat_damage_title" in self.labels:
            self.labels["combat_damage_title"].configure(
                text="个人伤害" if personal_scope else "造成伤害"
            )
        base_metric_px = round(20 * self.main_ui_scale * self._monitor_dpi / 72)
        min_metric_px = round(13 * self._monitor_dpi / 72)
        _set_metric_label(
            self.labels["combat_damage"],
            format_metric(snapshot.personal_damage),
            base_size=base_metric_px,
            characters_at_base=9,
            minimum_size=min_metric_px,
            pixel_sizes=True,
        )
        self.labels["combat_boss"].configure(
            text=f"Boss {format_metric(snapshot.personal_boss_damage)}"
        )
        if "combat_dps" in self.labels:
            _set_metric_label(
                self.labels["combat_dps"],
                format_metric(dps_val),
                base_size=base_metric_px,
                characters_at_base=9,
                minimum_size=min_metric_px,
                pixel_sizes=True,
            )
        if "combat_boss_dps" in self.labels:
            self.labels["combat_boss_dps"].configure(
                text=f"Boss 秒伤 {format_metric(boss_dps_val)} /s"
            )
        _set_metric_label(
            self.labels["combat_hp"],
            format_whole_metric(snapshot.taken_settlement_damage),
            base_size=base_metric_px,
            characters_at_base=9,
            minimum_size=min_metric_px,
            pixel_sizes=True,
        )
        self.labels["combat_heal"].configure(
            text=f"回复 +{format_whole_metric(snapshot.effective_healing)}"
        )
        _set_metric_label(
            self.labels["combat_mp"],
            format_whole_metric(snapshot.mp_spent),
            base_size=base_metric_px,
            characters_at_base=9,
            minimum_size=min_metric_px,
            pixel_sizes=True,
        )
        self.labels["combat_mp_gain"].configure(
            text=f"恢复 +{format_whole_metric(snapshot.mp_gained)}"
        )

        self._combat_team_visible_count = len(team_rows)
        team_visible = snapshot.detected_player_count >= 2 and len(team_rows) >= 2
        if self.combat_team_panel is not None:
            if team_visible and not self.combat_team_panel.winfo_manager():
                self.combat_team_panel.pack(
                    fill="x",
                    pady=(8, 0),
                    before=self.combat_detail_panel,
                )
            elif not team_visible and self.combat_team_panel.winfo_manager():
                self.combat_team_panel.pack_forget()
        if (
            self.combat_team_scrollbar is not None
            and not team_visible
            and self.combat_team_scrollbar.winfo_manager()
        ):
            self.combat_team_scrollbar.pack_forget()
        self.labels["combat_team_heading"].configure(
            text=f"队伍伤害 · {max(1, snapshot.detected_player_count)} 人"
        )
        self.labels["combat_team_unattributed"].configure(
            text=(
                f"队伍合计 {format_metric(snapshot.total_damage)}"
                + (
                    f" · 未归属 {format_metric(snapshot.unattributed_damage)}"
                    if snapshot.unattributed_damage > 0
                    else ""
                )
            )
        )
        for index, cell in enumerate(self.combat_team_cells):
            if team_visible and index < len(team_rows):
                label, damage, boss, share = team_rows[index]
                name_label, damage_label, boss_label = self.combat_team_labels[index]
                name_label.configure(text=label)
                damage_label.configure(
                    text=f"伤害 {format_metric(damage)} · {round(share * 100)}%"
                )
                boss_label.configure(text=f"Boss {format_metric(boss)}")
                self._combat_team_shares[index] = share
                cell.grid()
                self._draw_combat_team_share(index)
            else:
                self._combat_team_shares[index] = 0.0
                cell.grid_remove()
        if self.combat_team_canvas is not None:
            self.combat_team_canvas.after_idle(self._resize_combat_team_grid)

        self.labels["combat_detail_title"].configure(
            text="个人来源明细" if personal_scope else "来源明细"
        )
        # M-04: update combat_tree only when rendered rows actually differ
        rows_sig = tuple(rendered_rows)
        if rows_sig != self._combat_tree_sig:
            self._combat_tree_sig = rows_sig
            selected_idx = None
            sel = self.combat_tree.selection()
            if sel:
                try:
                    selected_idx = self.combat_tree.index(sel[0])
                except tk.TclError:
                    selected_idx = None
            yview = self.combat_tree.yview()
            children = self.combat_tree.get_children()
            if children:
                self.combat_tree.delete(*children)
            for row_values in rendered_rows:
                self.combat_tree.insert("", "end", values=row_values)
            new_children = self.combat_tree.get_children()
            if selected_idx is not None and 0 <= selected_idx < len(new_children):
                self.combat_tree.selection_set(new_children[selected_idx])
            if yview:
                self.combat_tree.yview_moveto(yview[0])

        self.labels["combat_detail_hint"].configure(
            text=(f"{len(rendered_rows)} 个来源" if rendered_rows else "尚无符合筛选的记录")
        )
        self.labels["combat_totals"].configure(
            text=(
                f"{TAKEN_DAMAGE_LABEL} {format_whole_metric(snapshot.taken_settlement_damage)} · "
                f"实际战斗掉血 {format_whole_metric(snapshot.hp_damage_taken)} · "
                f"减伤 {format_whole_metric(snapshot.mitigated_damage)} · "
                f"治疗溢出 {format_whole_metric(snapshot.resource_overflow)}"
            )
        )
        self._refresh_candidate_diagnostics()

    def _refresh_candidate_diagnostics(self) -> None:
        controller = self.combat_diagnostics
        label = self.labels.get("combat_diagnostics")
        button = self.diagnostics_toggle_button
        if controller is None or label is None or button is None:
            return
        if controller.last_error:
            label.configure(text="候选诊断 · 写入异常", fg=RED)
        elif controller.enabled:
            label.configure(text="候选诊断 · 记录中 · 上限 128 MiB", fg=GREEN)
        else:
            label.configure(text="候选诊断 · 已暂停", fg=MUTED)
        button.configure(text="暂停记录" if controller.enabled else "开始记录")

    def _toggle_candidate_diagnostics(self) -> None:
        controller = self.combat_diagnostics
        if controller is None:
            return
        try:
            controller.set_enabled(not controller.enabled)
        except (OSError, ValueError) as error:
            messagebox.showerror(
                "候选诊断",
                f"无法切换诊断记录。\n\n{error}",
                parent=self.root,
            )
        self._refresh_candidate_diagnostics()

    def _export_candidate_diagnostics(self) -> None:
        controller = self.combat_diagnostics
        button = self.diagnostics_export_button
        if controller is None:
            return
        if button is not None:
            button.configure(state="disabled", text="正在导出…")
            self.root.update_idletasks()
        try:
            path = controller.export_manual()
        except (CombatArchiveError, OSError, ValueError) as error:
            messagebox.showerror(
                "导出诊断失败",
                f"诊断数据没有导出。\n\n{error}",
                parent=self.root,
            )
        else:
            messagebox.showinfo(
                "诊断已导出",
                f"已保存：{path.name}\n\n目录：{path.parent}",
                parent=self.root,
            )
        finally:
            if button is not None:
                button.configure(state="normal", text="导出对局")
            self._refresh_candidate_diagnostics()

    def _resize_combat_team_grid(self, _event: tk.Event[Any] | None = None) -> None:
        canvas = self.combat_team_canvas
        grid = self.combat_team_grid
        window_id = self._combat_team_grid_window
        if canvas is None or grid is None or window_id is None:
            return
        viewport_width = max(1, canvas.winfo_width())
        cell_width, content_width, needs_scroll = combat_team_grid_layout(
            self._combat_team_visible_count,
            viewport_width,
            self.main_ui_scale,
        )
        visible_count = max(4, min(MAX_PARTY_MEMBERS, self._combat_team_visible_count))
        for column in range(MAX_PARTY_MEMBERS):
            grid.grid_columnconfigure(
                column,
                minsize=cell_width if column < visible_count else 0,
            )
        canvas.itemconfigure(
            window_id,
            width=content_width,
            height=max(1, canvas.winfo_height()),
        )
        canvas.configure(
            scrollregion=(0, 0, content_width, max(1, canvas.winfo_height()))
        )
        scrollbar = self.combat_team_scrollbar
        if scrollbar is not None:
            if self._combat_team_visible_count >= 2 and needs_scroll:
                if not scrollbar.winfo_manager():
                    scrollbar.pack(side="bottom", fill="x")
            elif scrollbar.winfo_manager():
                scrollbar.pack_forget()

    def _draw_combat_team_share(self, index: int) -> None:
        if not 0 <= index < len(self.combat_team_bars):
            return
        bar = self.combat_team_bars[index]
        width = max(1, bar.winfo_width())
        height = max(1, bar.winfo_height())
        left, right = 3, max(3, width - 3)
        y = height / 2
        share = max(0.0, min(1.0, self._combat_team_shares[index]))
        line_width = max(3, round(5 * self.main_ui_scale))
        bar.delete("all")
        bar.create_line(
            left,
            y,
            right,
            y,
            fill=BORDER,
            width=line_width,
            capstyle=tk.ROUND,
        )
        if share > 0:
            bar.create_line(
                left,
                y,
                left + (right - left) * share,
                y,
                fill=GOLD,
                width=line_width,
                capstyle=tk.ROUND,
            )

    def _refresh_macro_rows(self) -> None:
        profiles = tuple(self.macro_feature.profiles)
        rows = macro_rows(profiles)
        errors = tuple(self.macro_feature.errors)
        sig = (
            tuple((p.id, p.enabled, r.name, r.trigger, r.mode, r.steps, r.description) for p, r in zip(profiles, rows)),
            errors,
        )
        if sig == self._macro_tree_sig:
            return
        self._macro_tree_sig = sig

        current_selection = self.macro_tree.selection()
        selected_id = current_selection[0] if current_selection else self._macro_selected_profile_id
        children = self.macro_tree.get_children()
        if children:
            self.macro_tree.delete(*children)
        self._macro_row_descriptions = [row.description for row in rows]
        for profile, row in zip(profiles, rows):
            self.macro_tree.insert(
                "",
                "end",
                iid=profile.id,
                values=(row.enabled_label, row.name, row.trigger, row.mode, row.steps),
            )
        visible_ids = [p.id for p in profiles]
        target_id = selected_id if selected_id in visible_ids else (visible_ids[0] if visible_ids else None)
        if target_id is not None:
            self.macro_tree.selection_set(target_id)
            self.macro_tree.focus(target_id)
            self._show_full_macro_description(None)
        else:
            self._macro_selected_profile_id = None
            self.labels["macro_full_description"].configure(text="尚无宏方案；可打开完整编辑器新建。")
            if self._macro_inline_switch is not None:
                self._macro_inline_switch.set(False, notify=False)
                self._macro_inline_switch.set_state("disabled")
            if self._macro_inline_state_label is not None:
                self._macro_inline_state_label.configure(text="未选择", fg=MUTED)

        if errors:
            self.labels["macro_page_status"].configure(
                text="配置存在错误：" + "；".join(errors), fg=RED
            )
        else:
            enabled = sum(profile.enabled for profile in profiles)
            self.labels["macro_page_status"].configure(
                text=f"{len(rows)} 个方案 · {enabled} 个已启用 · 双击状态列或使用右侧开关即可快速启停",
                fg=MUTED,
            )

    def _show_full_macro_description(self, _event: tk.Event[Any] | None) -> None:
        selection = self.macro_tree.selection()
        if not selection:
            return
        profile_id = selection[0]
        self._macro_selected_profile_id = profile_id
        index = self.macro_tree.index(profile_id)
        if 0 <= index < len(self._macro_row_descriptions):
            self.labels["macro_full_description"].configure(
                text=self._macro_row_descriptions[index]
            )
        profile = next((p for p in self.macro_feature.profiles if p.id == profile_id), None)
        if profile is not None:
            if self._macro_inline_switch is not None:
                self._macro_inline_switch.set_state("disabled" if self.macro_feature.errors else "normal")
                self._macro_inline_switch.set(bool(profile.enabled), notify=False)
            if self._macro_inline_state_label is not None:
                self._macro_inline_state_label.configure(
                    text="已启用" if profile.enabled else "已停用",
                    fg=GREEN if profile.enabled else MUTED,
                )

    def _draw_keyboard_preview(self, *, force: bool = False) -> None:
        if not hasattr(self, "keyboard_canvas"):
            return
        # M-04: never redraw hidden keyboard_canvas every 500ms
        if not force and self.current_page != "keyboard":
            return
        canvas = self.keyboard_canvas
        try:
            if not force and not canvas.winfo_ismapped():
                return
            width = max(1, canvas.winfo_width())
            height = max(1, canvas.winfo_height())
        except tk.TclError:
            return
        items = tuple(self.keyboard_preview_provider())
        sig = (width, height, items)
        if not force and sig == self._keyboard_preview_sig:
            return
        self._keyboard_preview_sig = sig

        canvas.delete("all")
        if not items:
            canvas.create_text(
                width / 2,
                height / 2,
                text="未选择显示按键",
                fill="#9FB1BD",
                font=(FONT_FAMILY, 10),
            )
            return
        max_x = max(x + key_width for _key, _label, (x, _y, key_width, _height) in items)
        max_y = max(y + key_height for _key, _label, (_x, y, _width, key_height) in items)
        scale = min((width - 34) / max_x, (height - 24) / max_y, 0.9)
        offset_x = (width - max_x * scale) / 2
        offset_y = (height - max_y * scale) / 2
        for _key_id, label, (x, y, key_width, key_height) in sorted(
            items, key=lambda item: (item[2][1], item[2][0], item[0])
        ):
            x1 = offset_x + x * scale
            y1 = offset_y + y * scale
            x2 = x1 + key_width * scale
            y2 = y1 + key_height * scale
            canvas.create_rectangle(
                x1,
                y1,
                x2,
                y2,
                fill="#293844",
                outline="#A6BAC6",
                width=1,
            )
            inset = max(2, 4 * scale)
            canvas.create_rectangle(
                x1 + inset,
                y1 + inset,
                x2 - inset,
                y2 - inset,
                fill="",
                outline="#536F7D",
                width=1,
            )
            canvas.create_text(
                (x1 + x2) / 2,
                (y1 + y2) / 2,
                text=label,
                fill="#F3F7F9",
                font=(FONT_NUMERIC, max(7, round(11 * scale)), "bold"),
            )

    def _tick(self) -> None:
        if self._closed:
            return
        self._refresh_monitor_dpi()
        if self.combat_event_pump is not None:
            self.combat_event_pump.note_ui_tick()
            if not self.combat_event_pump.running:
                self.combat_event_pump.drain()
        self._drain_mod_results()
        self._drain_mod_import_results()
        self._drain_support_export_results()
        self._drain_doctor_diag_results()
        self._drain_backup_restore_results()
        if self.current_page in {"home", "settings"}:
            self._schedule_doctor_diag_refresh()
        connection = (
            self.combat_aggregator.snapshot().connection_state,
            self.combat_event_pump.fault_code if self.combat_event_pump else None,
        )
        if connection != self._last_support_connection:
            self._record_support_event(
                "combat_connection", state=connection[0], fault_code=connection[1]
            )
            self._last_support_connection = connection
        self.refresh()
        self._after_id = self.root.after(500, self._tick)

    def close(self) -> None:
        self._closed = True
        self._cancel_support_popup_hide()
        if self._support_popup is not None:
            try:
                self._support_popup.destroy()
            except tk.TclError:
                pass
            self._support_popup = None
        if self._changelog_dialog is not None:
            try:
                self._changelog_dialog.destroy()
            except tk.TclError:
                pass
            self._changelog_dialog = None
        self._support_qr_image = None
        if self._after_id is not None:
            try:
                self.root.after_cancel(self._after_id)
            except tk.TclError:
                pass
        if self.persist_window_geometry:
            try:
                if self.root.state() == "normal":
                    self.keyboard.set_toolbox_window_size(
                        round(self.root.winfo_width() / (self._monitor_dpi / 96)),
                        round(self.root.winfo_height() / (self._monitor_dpi / 96)),
                    )
            except tk.TclError:
                pass
        self.team_mini.close()
        self.hud.close()

    @staticmethod
    def _initial_geometry(
        root: tk.Tk, requested_width: int, requested_height: int, *, dpi: int | None = None
    ) -> str:
        density = (dpi or window_dpi(root)) / 96
        width = min(round(requested_width * density), root.winfo_screenwidth() - 24)
        height = min(round(requested_height * density), root.winfo_screenheight() - 64)
        x = max(20, (root.winfo_screenwidth() - width) // 2)
        y = max(20, (root.winfo_screenheight() - height) // 2)
        return tk_geometry(width, height, x, y)
