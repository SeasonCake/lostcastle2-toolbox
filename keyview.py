from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import inspect
import json
import math
import queue
import re
import shutil
import threading
import os
from pathlib import Path
import random
import subprocess
import struct
import sys
import time
import traceback
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import tkinter.font as tkfont
from typing import Any
import winreg

from toolbox.app_shell import (
    DEFAULT_TOOLBOX_WINDOW_PRESET,
    TOOLBOX_UI_SCALES,
    TOOLBOX_WINDOW_PRESETS,
    ToolboxShell,
    seed_demo_combat,
)
from toolbox.combat_aggregator import CombatAggregator, ScenarioRegistry, SourceRegistry
from toolbox.combat_archive import CombatDiagnosticsController, CombatMatchArchiver
from toolbox.combat_transport import (
    CombatBridgeClient,
    CombatEventPump,
    CombatEventValidator,
    CombatInbox,
)
from toolbox.macro_ui import MacroFeature
from toolbox.mod_inspector import ModPackageInspector
from toolbox.mod_manager import ModCatalog, ModManager, ModManagerError
from toolbox.runtime_doctor import RuntimeDoctor
from toolbox.runtime_setup import (
    RuntimeSetupConflict,
    RuntimeSetupError,
    RuntimeSetupGameRunning,
    RuntimeSetupManager,
)
from toolbox.game_features import GameFeatureService, DemoGameFeatureService
from toolbox.user_mod_registry import UserModRegistry
from toolbox.support_diagnostics import SupportDiagnostics
from toolbox.ui_theme import (
    ACCENT as UI_ACCENT,
    ACCENT_HOVER as UI_ACCENT_HOVER,
    ACCENT_SOFT as UI_ACCENT_SOFT,
    ACCENT_SOFT_TEXT as UI_ACCENT_SOFT_TEXT,
    ACCENT_TEXT as UI_ACCENT_TEXT,
    BG as UI_BG,
    BORDER as UI_BORDER,
    BORDER_STRONG as UI_BORDER_STRONG,
    MUTED as UI_MUTED,
    RED as UI_RED,
    SIDEBAR_HOVER as UI_SIDEBAR_HOVER,
    SURFACE as UI_SURFACE,
    SURFACE_ALT as UI_SURFACE_ALT,
    TEXT as UI_TEXT,
    configure_ttk_styles,
    font_spec,
    px as ui_px,
)
from toolbox.ui_widgets import (
    ActionButton,
    RoundedPanel,
    StatusPill,
    ToggleSwitch,
    center_window_over,
)
from toolbox.windows_input import WindowsInputError, WindowsSendInputBackend, send_hotkey
from toolbox.windows_windowing import (
    clamp_to_nearest_work_area,
    clamp_window_position,
    move_tk_window_no_activate,
    nearest_monitor_work_area,
    place_tk_window,
    start_ui_message_timer,
    stop_ui_message_timer,
    tk_geometry,
    window_dpi,
    tk_window_is_visible,
)


APP_NAME = "失落城堡2工具箱"
APP_VERSION = "2.0.1"
APP_USER_MODEL_ID = "SeasonCake.LostCastle2Toolbox"
STEAM_APP_ID = "2445690"
DEFAULT_GAME_EXE = Path(
    os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")
) / Path(
    r"Steam\steamapps\common\Lost Castle 2\LostCastle2.exe"
)
WINDOW_WIDTH = 600
WINDOW_HEIGHT = 365
TRANSPARENT_COLOR = "#010203"
APP_DIR = (
    Path(sys.executable).resolve().parent
    if getattr(sys, "frozen", False)
    else Path(__file__).resolve().parent
)
RESOURCE_DIR = Path(
    getattr(sys, "_MEIPASS", Path(__file__).resolve().parent)
)
CONFIG_DIR = Path(os.environ.get("KEYVIEW_CONFIG_DIR", APP_DIR / "config"))
CONFIG_FILE = CONFIG_DIR / "settings.json"
LEGACY_CONFIG_FILE = (
    Path(os.environ.get("LOCALAPPDATA", Path.home()))
    / "LostCastle2KeyView"
    / "settings.json"
)
DEFAULT_TOOLBOX_WIDTH, DEFAULT_TOOLBOX_HEIGHT = TOOLBOX_WINDOW_PRESETS[
    DEFAULT_TOOLBOX_WINDOW_PRESET
]
DEFAULT_TOOLBOX_UI_SCALE = TOOLBOX_UI_SCALES[DEFAULT_TOOLBOX_WINDOW_PRESET]
LEGACY_TOOLBOX_DEFAULT_PROFILES = (
    (900, 650, 1.0),
    (1160, 840, 1.15),
)


class BuildProfileError(RuntimeError):
    pass


@dataclass(frozen=True)
class BuildProfile:
    profile_id: str
    combat_diagnostics_available: bool
    bridge_diagnostics_enabled: bool
    default_recording_enabled: bool
    candidate_revision: int | None = None


def load_build_profile(
    resource_dir: Path = RESOURCE_DIR,
    *,
    packaged: bool | None = None,
) -> BuildProfile:
    is_packaged = getattr(sys, "frozen", False) if packaged is None else packaged
    assets = Path(resource_dir) / "assets"
    path = (
        assets / "build_profile.json"
        if is_packaged
        else assets / "build_profiles" / "diagnostic" / "build_profile.json"
    )
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, ValueError) as error:
        raise BuildProfileError("构建配置缺失或无法读取。") from error
    if not isinstance(payload, dict) or payload.get("schema_version") != 1:
        raise BuildProfileError("构建配置版本无效。")
    profile_id = payload.get("profile_id")
    if profile_id not in {"diagnostic", "distribution"}:
        raise BuildProfileError("构建配置名称无效。")
    fields = (
        payload.get("combat_diagnostics_available"),
        payload.get("bridge_diagnostics_enabled"),
        payload.get("default_recording_enabled"),
    )
    if any(not isinstance(value, bool) for value in fields):
        raise BuildProfileError("构建配置开关无效。")
    expected = profile_id == "diagnostic"
    if fields != (expected, expected, expected):
        raise BuildProfileError("构建配置开关与名称不一致。")
    candidate_revision = payload.get("candidate_revision")
    if candidate_revision is not None and (
        profile_id != "diagnostic" or type(candidate_revision) is not int
        or not 1 <= candidate_revision <= 999
    ):
        raise BuildProfileError("诊断候选序号无效。")
    return BuildProfile(profile_id, *fields, candidate_revision)


def validate_packaged_build_profile(
    profile: BuildProfile,
    manifest_path: Path,
    *,
    packaged: bool | None = None,
) -> None:
    is_packaged = getattr(sys, "frozen", False) if packaged is None else packaged
    if not is_packaged:
        return
    try:
        manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, ValueError) as error:
        raise BuildProfileError("运行环境清单无法读取。") from error
    bridge = manifest.get("bridge") if isinstance(manifest, dict) else None
    if (
        not isinstance(bridge, dict)
        or manifest.get("build_profile") != profile.profile_id
        or bridge.get("diagnostics_enabled") is not profile.bridge_diagnostics_enabled
    ):
        raise BuildProfileError("构建配置与 Bridge 运行环境身份不一致。")

DEFAULT_KEY_LAYOUT = {
    "W": (127, 84, 66, 64),
    "A": (51, 156, 66, 64),
    "S": (127, 156, 66, 64),
    "D": (203, 156, 66, 64),
    "I": (358, 84, 66, 64),
    "O": (434, 84, 66, 64),
    "J": (320, 156, 66, 64),
    "K": (396, 156, 66, 64),
    "L": (472, 156, 66, 64),
    "SPACE": (166, 228, 268, 64),
}

LOST_CASTLE_KEYS = ("W", "A", "S", "D", "I", "O", "J", "K", "L", "SPACE")
WASD_KEYS = ("W", "A", "S", "D", "SPACE", "SHIFT", "CTRL")
MAX_DISPLAY_KEYS = 20
GAME_LAYOUT_KEYS = frozenset(("W", "A", "S", "D", "U", "I", "O", "J", "K", "L", "SPACE"))
DEFAULT_COLOR_PRESET = "soft_mist"

COLOR_PRESETS: dict[str, dict[str, str]] = {
    "soft_mist": {
        "name": "柔雾",
        "background": "#1B242E",
        "panel_outline": "#667587",
        "idle": "#2E3945",
        "idle_outline": "#A9B7C5",
        "inner_outline": "#536273",
        "key_text": "#FAFCFF",
        "active": "#F2C861",
        "active_outline": "#FFE6A0",
        "active_text": "#2B2109",
    },
    "ice_blue": {
        "name": "冰蓝",
        "background": "#172838",
        "panel_outline": "#6A98BC",
        "idle": "#31516B",
        "idle_outline": "#9BC6E7",
        "inner_outline": "#46708E",
        "key_text": "#F5FBFF",
        "active": "#72BDF3",
        "active_outline": "#C6E9FF",
        "active_text": "#0A2539",
    },
    "mint": {
        "name": "薄荷",
        "background": "#18322E",
        "panel_outline": "#69A89A",
        "idle": "#31574F",
        "idle_outline": "#98CFC1",
        "inner_outline": "#467468",
        "key_text": "#F4FFFC",
        "active": "#65D5B5",
        "active_outline": "#C4F5E6",
        "active_text": "#09271F",
    },
    "warm_sand": {
        "name": "暖砂",
        "background": "#332A22",
        "panel_outline": "#A18468",
        "idle": "#5B4C3E",
        "idle_outline": "#D2BDA7",
        "inner_outline": "#796653",
        "key_text": "#FFF9F0",
        "active": "#EAAF58",
        "active_outline": "#FFE0A6",
        "active_text": "#2B1908",
    },
    "berry": {
        "name": "莓紫",
        "background": "#2D2234",
        "panel_outline": "#9B7AA8",
        "idle": "#554260",
        "idle_outline": "#C8ADD2",
        "inner_outline": "#725A80",
        "key_text": "#FFF8FF",
        "active": "#D69BEA",
        "active_outline": "#F3D3FF",
        "active_text": "#2A1232",
    },
    "classic": {
        "name": "经典",
        "background": "#0F1217",
        "panel_outline": "#2B313B",
        "idle": "#191D23",
        "idle_outline": "#929BAA",
        "inner_outline": "#353C47",
        "key_text": "#F4F6F9",
        "active": "#F4C74D",
        "active_outline": "#FFE8A1",
        "active_text": "#211A08",
    },
}

KEY_DEFINITIONS: dict[str, tuple[str, int]] = {
    **{chr(code): (chr(code), code) for code in range(0x41, 0x5B)},
    **{str(number): (str(number), 0x30 + number) for number in range(10)},
    "SPACE": ("SPACE", 0x20),
    "SHIFT": ("SHIFT", 0x10),
    "CTRL": ("CTRL", 0x11),
    "ALT": ("ALT", 0x12),
    "TAB": ("TAB", 0x09),
    "ESC": ("ESC", 0x1B),
    "ENTER": ("ENTER", 0x0D),
    "BACKSPACE": ("BACK", 0x08),
    "CAPS": ("CAPS", 0x14),
    "LEFT": ("←", 0x25),
    "UP": ("↑", 0x26),
    "RIGHT": ("→", 0x27),
    "DOWN": ("↓", 0x28),
    "LMB": ("LMB", 0x01),
    "RMB": ("RMB", 0x02),
    "MMB": ("MMB", 0x04),
    **{
        f"F{number}": (f"F{number}", 0x6F + number)
        for number in (*range(1, 8), 12)
    },
}

GAMEPAD_LABELS: dict[str, str] = {
    "PAD_LT": "LT",
    "PAD_LB": "LB",
    "PAD_RB": "RB",
    "PAD_RT": "RT",
    "PAD_UP": "↑",
    "PAD_LEFT": "←",
    "PAD_RIGHT": "→",
    "PAD_DOWN": "↓",
    "PAD_LS": "L摇杆",
    "PAD_VIEW": "视图",
    "PAD_MENU": "菜单",
    "PAD_RS": "R摇杆",
    "PAD_X": "X",
    "PAD_Y": "Y",
    "PAD_A": "A",
    "PAD_B": "B",
}

GAMEPAD_LAYOUT = {
    "PAD_LT": (38, 84, 88, 54),
    "PAD_LB": (136, 84, 88, 54),
    "PAD_RB": (376, 84, 88, 54),
    "PAD_RT": (474, 84, 88, 54),
    "PAD_UP": (86, 160, 54, 54),
    "PAD_LEFT": (28, 218, 54, 54),
    "PAD_RIGHT": (144, 218, 54, 54),
    "PAD_DOWN": (86, 276, 54, 54),
    "PAD_LS": (218, 174, 78, 78),
    "PAD_VIEW": (248, 278, 66, 46),
    "PAD_MENU": (326, 278, 66, 46),
    "PAD_RS": (334, 174, 78, 78),
    "PAD_Y": (470, 160, 54, 54),
    "PAD_X": (412, 218, 54, 54),
    "PAD_B": (528, 218, 54, 54),
    "PAD_A": (470, 276, 54, 54),
}


def gamepad_layout(*, key_only: bool = False) -> dict[str, tuple[int, int, int, int]]:
    y_offset = -70 if key_only else 0
    return {
        key: (x, y + y_offset, width, height)
        for key, (x, y, width, height) in GAMEPAD_LAYOUT.items()
    }


def display_label(input_id: str) -> str:
    if input_id in GAMEPAD_LABELS:
        return GAMEPAD_LABELS[input_id]
    return KEY_DEFINITIONS[input_id][0]

KEY_GROUPS = (
    ("字母", tuple("QWERTYUIOP") + tuple("ASDFGHJKL") + tuple("ZXCVBNM")),
    ("数字", tuple(str(number) for number in range(1, 10)) + ("0",)),
    (
        "常用",
        (
            "SPACE",
            "SHIFT",
            "CTRL",
            "ALT",
            "TAB",
            "ESC",
            "ENTER",
            "BACKSPACE",
            "CAPS",
            "LEFT",
            "UP",
            "DOWN",
            "RIGHT",
            "LMB",
            "RMB",
            "MMB",
        ),
    ),
    ("功能键", tuple(f"F{number}" for number in (*range(1, 8), 12))),
)

def build_physical_key_geometry() -> dict[str, tuple[int, float, float]]:
    geometry: dict[str, tuple[int, float, float]] = {
        "ESC": (0, 0.0, 1.25),
        "BACKSPACE": (1, 11.4, 2.0),
        "TAB": (2, 0.0, 1.55),
        "CAPS": (3, 0.0, 1.75),
        "ENTER": (3, 11.7, 1.9),
        "SHIFT": (4, 0.0, 2.2),
        "CTRL": (5, 0.0, 1.45),
        "ALT": (5, 1.6, 1.45),
        "SPACE": (5, 3.2, 5.0),
        "UP": (5, 9.7, 1.0),
        "LEFT": (6, 8.55, 1.0),
        "DOWN": (6, 9.7, 1.0),
        "RIGHT": (6, 10.85, 1.0),
        "LMB": (7, 4.25, 1.45),
        "MMB": (7, 5.85, 1.45),
        "RMB": (7, 7.45, 1.45),
    }
    function_keys = ("F1", "F2", "F3", "F4", "F5", "F6", "F7", "F12")
    for index, key in enumerate(function_keys):
        geometry[key] = (0, 1.7 + index * 1.25, 1.0)
    for index, key in enumerate(tuple("1234567890")):
        geometry[key] = (1, 0.6 + index * 1.08, 1.0)
    for index, key in enumerate(tuple("QWERTYUIOP")):
        geometry[key] = (2, 1.72 + index * 1.08, 1.0)
    for index, key in enumerate(tuple("ASDFGHJKL")):
        geometry[key] = (3, 1.92 + index * 1.08, 1.0)
    for index, key in enumerate(tuple("ZXCVBNM")):
        geometry[key] = (4, 2.38 + index * 1.08, 1.0)
    return geometry


PHYSICAL_KEY_GEOMETRY = build_physical_key_geometry()

ACCESSORY_KEY_GROUPS = (
    ("modifier", ("TAB", "SHIFT", "CTRL", "ALT", "ESC", "CAPS")),
    ("letter", tuple("QWERTYUIOPASDFGHJKLZXCVBNM")),
    ("commit", ("ENTER", "BACKSPACE")),
    ("navigation", ("LEFT", "UP", "DOWN", "RIGHT")),
    ("mouse", ("LMB", "MMB", "RMB")),
    ("number", tuple("1234567890")),
    ("function", ("F1", "F2", "F3", "F4", "F5", "F6", "F7", "F12")),
)


def accessory_key_width(key: str) -> int:
    return {
        "SHIFT": 88,
        "CTRL": 82,
        "ALT": 74,
        "TAB": 74,
        "ENTER": 92,
        "BACKSPACE": 92,
        "CAPS": 78,
        "LMB": 74,
        "MMB": 74,
        "RMB": 74,
    }.get(key, 64)


def layout_for_keys(
    selected_keys: list[str] | tuple[str, ...], *, key_only: bool = False
) -> dict[str, tuple[int, int, int, int]]:
    selected = [key for key in selected_keys if key in KEY_DEFINITIONS]
    selected_set = set(selected)
    y_offset = -70 if key_only else 0
    game_key_count = len(selected_set.intersection(GAME_LAYOUT_KEYS))
    if selected and game_key_count >= 4:
        layout: dict[str, tuple[int, int, int, int]] = {}
        for key in ("W", "A", "S", "D"):
            if key in selected_set:
                x, y, width, height = DEFAULT_KEY_LAYOUT[key]
                layout[key] = (x, y + y_offset, width, height)
        for row_keys, y in (("UIO", 84), ("JKL", 156)):
            present = [key for key in row_keys if key in selected_set]
            row_width = len(present) * 66 + max(0, len(present) - 1) * 10
            start_x = 320 + (218 - row_width) // 2
            for index, key in enumerate(present):
                layout[key] = (start_x + index * 76, y + y_offset, 66, 64)
        accessory_keys = selected_set - GAME_LAYOUT_KEYS
        ordered_accessories: list[tuple[str, str]] = []
        for group_name, group_keys in ACCESSORY_KEY_GROUPS:
            ordered_accessories.extend(
                (key, group_name) for key in group_keys if key in accessory_keys
            )
        accessory_rows: list[list[tuple[str, int, str]]] = []
        current_row: list[tuple[str, int, str]] = []
        current_width = 0
        previous_group = ""
        for key, group_name in ordered_accessories:
            key_width = accessory_key_width(key)
            gap = 0 if not current_row else 10 if group_name == previous_group else 24
            if current_row and current_width + gap + key_width > 520:
                accessory_rows.append(current_row)
                current_row = []
                current_width = 0
                gap = 0
            current_row.append((key, key_width, group_name))
            current_width += gap + key_width
            previous_group = group_name
        if current_row:
            accessory_rows.append(current_row)

        accessory_start_y = 228 + y_offset
        for row_index, row_entries in enumerate(accessory_rows):
            row_width = 0
            previous_group = ""
            for _key, key_width, group_name in row_entries:
                if row_width:
                    row_width += 10 if group_name == previous_group else 24
                row_width += key_width
                previous_group = group_name
            cursor_x = (WINDOW_WIDTH - row_width) // 2
            previous_group = ""
            for key, key_width, group_name in row_entries:
                if previous_group:
                    cursor_x += 10 if group_name == previous_group else 24
                layout[key] = (
                    cursor_x,
                    accessory_start_y + row_index * 74,
                    key_width,
                    60,
                )
                cursor_x += key_width
                previous_group = group_name

        if "SPACE" in selected_set:
            x, y, width, height = DEFAULT_KEY_LAYOUT["SPACE"]
            space_y = y + y_offset + len(accessory_rows) * 74
            layout["SPACE"] = (x, space_y, width, height)
        return layout
    if not selected:
        return {}
    selected_geometry = {
        key: PHYSICAL_KEY_GEOMETRY[key]
        for key in selected
        if key in PHYSICAL_KEY_GEOMETRY
    }
    if not selected_geometry:
        return {}
    used_rows = sorted({row for row, _x, _width in selected_geometry.values()})
    main_rows = [row for row in used_rows if row < 5]
    row_entries: dict[int, list[tuple[str, float, float]]] = {}
    for key in selected:
        row, x, width = selected_geometry[key]
        row_entries.setdefault(row, []).append((key, x, width))
    for entries in row_entries.values():
        entries.sort(key=lambda entry: entry[1])

    def row_width_units(entries: list[tuple[str, float, float]]) -> float:
        width_units = sum(width for _key, _x, width in entries)
        for left, right in zip(entries, entries[1:]):
            _left_key, left_x, left_width = left
            _right_key, right_x, _right_width = right
            physical_gap = max(0.0, right_x - (left_x + left_width))
            width_units += 0.18 if physical_gap < 0.25 else 0.32 if physical_gap < 1.4 else 0.48
        return width_units

    maximum_row_units = max(
        (row_width_units(row_entries[row]) for row in main_rows), default=9.0
    )
    unit = min(58.0, 520.0 / max(1.0, maximum_row_units))
    key_height = max(42, min(60, round(unit * 1.05)))
    vertical_gap = max(10, round(key_height * 0.2))
    layout: dict[str, tuple[int, int, int, int]] = {}
    start_y = 18 if key_only else 94
    row_stagger = {2: -10, 3: 0, 4: 10}
    for row_index, row in enumerate(main_rows):
        entries = row_entries[row]
        widths = [max(38, round(width * unit)) for _key, _x, width in entries]
        gaps: list[int] = []
        for left, right in zip(entries, entries[1:]):
            _left_key, left_x, left_width = left
            _right_key, right_x, _right_width = right
            physical_gap = max(0.0, right_x - (left_x + left_width))
            gap_units = 0.18 if physical_gap < 0.25 else 0.32 if physical_gap < 1.4 else 0.48
            gaps.append(max(8, round(gap_units * unit)))
        row_width = sum(widths) + sum(gaps)
        stagger = row_stagger.get(row, 0)
        cursor_x = min(
            max(40, (WINDOW_WIDTH - row_width) // 2 + stagger),
            WINDOW_WIDTH - 40 - row_width,
        )
        row_y = start_y + row_index * (key_height + vertical_gap)
        for index, (key, _x, _width) in enumerate(entries):
            layout[key] = (cursor_x, row_y, widths[index], key_height)
            cursor_x += widths[index]
            if index < len(gaps):
                cursor_x += gaps[index]

    utility_groups = (
        ("modifier", ("CTRL", "ALT", "SPACE")),
        ("navigation", ("LEFT", "UP", "DOWN", "RIGHT")),
        ("mouse", ("LMB", "MMB", "RMB")),
    )
    utility_rows: list[list[tuple[str, int, str]]] = []
    current_utility_row: list[tuple[str, int, str]] = []
    current_utility_width = 0
    previous_group = ""
    for group_name, group_keys in utility_groups:
        for key in group_keys:
            if key not in selected_geometry:
                continue
            _row, _x, width_units = selected_geometry[key]
            key_width = max(38, round(width_units * unit))
            gap = (
                0
                if not current_utility_row
                else 10
                if group_name == previous_group
                else 24
            )
            if current_utility_row and current_utility_width + gap + key_width > 520:
                utility_rows.append(current_utility_row)
                current_utility_row = []
                current_utility_width = 0
                gap = 0
            current_utility_row.append((key, key_width, group_name))
            current_utility_width += gap + key_width
            previous_group = group_name
    if current_utility_row:
        utility_rows.append(current_utility_row)

    utility_start_y = start_y + len(main_rows) * (key_height + vertical_gap)
    for row_index, entries in enumerate(utility_rows):
        row_width = 0
        previous_group = ""
        for _key, key_width, group_name in entries:
            if row_width:
                row_width += 10 if group_name == previous_group else 24
            row_width += key_width
            previous_group = group_name
        cursor_x = (WINDOW_WIDTH - row_width) // 2
        previous_group = ""
        for key, key_width, group_name in entries:
            if previous_group:
                cursor_x += 10 if group_name == previous_group else 24
            layout[key] = (
                cursor_x,
                utility_start_y + row_index * (key_height + vertical_gap),
                key_width,
                key_height,
            )
            cursor_x += key_width
            previous_group = group_name
    return layout


def overlay_height(layout: dict[str, tuple[int, int, int, int]], *, key_only: bool) -> int:
    bottom = max((y + height for _x, y, _width, height in layout.values()), default=90)
    if key_only:
        return max(110, bottom + 14)
    return max(WINDOW_HEIGHT, bottom + 72)


user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)


class XInputGamepad(ctypes.Structure):
    _fields_ = (
        ("buttons", wintypes.WORD),
        ("left_trigger", wintypes.BYTE),
        ("right_trigger", wintypes.BYTE),
        ("left_thumb_x", ctypes.c_short),
        ("left_thumb_y", ctypes.c_short),
        ("right_thumb_x", ctypes.c_short),
        ("right_thumb_y", ctypes.c_short),
    )


class XInputState(ctypes.Structure):
    _fields_ = (("packet_number", wintypes.DWORD), ("gamepad", XInputGamepad))


XINPUT_BUTTONS = {
    "PAD_UP": 0x0001,
    "PAD_DOWN": 0x0002,
    "PAD_LEFT": 0x0004,
    "PAD_RIGHT": 0x0008,
    "PAD_MENU": 0x0010,
    "PAD_VIEW": 0x0020,
    "PAD_LS": 0x0040,
    "PAD_RS": 0x0080,
    "PAD_LB": 0x0100,
    "PAD_RB": 0x0200,
    "PAD_A": 0x1000,
    "PAD_B": 0x2000,
    "PAD_X": 0x4000,
    "PAD_Y": 0x8000,
}

HOTKEY_VIRTUAL_KEYS = {
    "F8": 0x77,
    "F9": 0x78,
    "F10": 0x79,
    "F11": 0x7A,
}


def _load_xinput() -> Any | None:
    for library_name in ("xinput1_4.dll", "xinput1_3.dll", "xinput9_1_0.dll"):
        try:
            library = ctypes.WinDLL(library_name)
            library.XInputGetState.argtypes = (wintypes.DWORD, ctypes.POINTER(XInputState))
            library.XInputGetState.restype = wintypes.DWORD
            return library
        except (OSError, AttributeError):
            continue
    return None


XINPUT = _load_xinput()


def read_gamepad_state(index: int | None = None) -> tuple[bool, dict[str, bool]]:
    empty = {key: False for key in GAMEPAD_LABELS}
    if XINPUT is None:
        return False, empty
    slots = (index,) if index is not None else (0, 1, 2, 3)
    state = XInputState()
    connected_slot = None
    for slot in slots:
        if XINPUT.XInputGetState(slot, ctypes.byref(state)) == 0:
            connected_slot = slot
            break
    if connected_slot is None:
        return False, empty
    gamepad = state.gamepad
    active = {
        key: bool(gamepad.buttons & mask)
        for key, mask in XINPUT_BUTTONS.items()
    }
    active["PAD_LT"] = gamepad.left_trigger > 30
    active["PAD_RT"] = gamepad.right_trigger > 30
    active["PAD_LS"] = active["PAD_LS"] or (
        abs(gamepad.left_thumb_x) > 7849 or abs(gamepad.left_thumb_y) > 7849
    )
    active["PAD_RS"] = active["PAD_RS"] or (
        abs(gamepad.right_thumb_x) > 8689 or abs(gamepad.right_thumb_y) > 8689
    )
    return True, active

kernel32.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.QueryFullProcessImageNameW.argtypes = (
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.LPWSTR,
    ctypes.POINTER(wintypes.DWORD),
)
kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
kernel32.GetProcessTimes.argtypes = (
    wintypes.HANDLE,
    ctypes.POINTER(wintypes.FILETIME),
    ctypes.POINTER(wintypes.FILETIME),
    ctypes.POINTER(wintypes.FILETIME),
    ctypes.POINTER(wintypes.FILETIME),
)
kernel32.GetProcessTimes.restype = wintypes.BOOL
kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
kernel32.CloseHandle.restype = wintypes.BOOL
kernel32.CreateMutexW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
kernel32.CreateMutexW.restype = wintypes.HANDLE
kernel32.GetLastError.argtypes = ()
kernel32.GetLastError.restype = wintypes.DWORD
user32.GetParent.argtypes = (wintypes.HWND,)
user32.GetParent.restype = wintypes.HWND
user32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
user32.GetAncestor.restype = wintypes.HWND
user32.GetWindowRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
user32.GetWindowRect.restype = wintypes.BOOL
user32.SendMessageW.argtypes = (
    wintypes.HWND,
    wintypes.UINT,
    wintypes.WPARAM,
    wintypes.LPARAM,
)
user32.SendMessageW.restype = wintypes.LPARAM
user32.SendMessageTimeoutW.argtypes = (
    wintypes.HWND,
    wintypes.UINT,
    wintypes.WPARAM,
    wintypes.LPARAM,
    wintypes.UINT,
    wintypes.UINT,
    ctypes.POINTER(ctypes.c_size_t),
)
user32.SendMessageTimeoutW.restype = wintypes.LPARAM
_get_class_long_ptr = getattr(user32, "GetClassLongPtrW", user32.GetClassLongW)
_get_class_long_ptr.argtypes = (wintypes.HWND, ctypes.c_int)
_get_class_long_ptr.restype = ctypes.c_void_p
user32.GetAsyncKeyState.argtypes = (ctypes.c_int,)
user32.GetAsyncKeyState.restype = ctypes.c_short
user32.GetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int)
user32.GetWindowLongW.restype = wintypes.LONG
user32.SetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int, wintypes.LONG)
user32.SetWindowLongW.restype = wintypes.LONG
user32.SetWindowPos.argtypes = (
    wintypes.HWND,
    wintypes.HWND,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.UINT,
)
user32.SetWindowPos.restype = wintypes.BOOL
user32.GetWindow.argtypes = (wintypes.HWND, wintypes.UINT)
user32.GetWindow.restype = wintypes.HWND
user32.IsWindow.argtypes = (wintypes.HWND,)
user32.IsWindow.restype = wintypes.BOOL
user32.IsWindowVisible.argtypes = (wintypes.HWND,)
user32.IsWindowVisible.restype = wintypes.BOOL
user32.IsIconic.argtypes = (wintypes.HWND,)
user32.IsIconic.restype = wintypes.BOOL
user32.GetForegroundWindow.argtypes = ()
user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetWindowThreadProcessId.argtypes = (
    wintypes.HWND,
    ctypes.POINTER(wintypes.DWORD),
)
user32.GetWindowThreadProcessId.restype = wintypes.DWORD
user32.ShowWindow.argtypes = (wintypes.HWND, ctypes.c_int)
user32.ShowWindow.restype = wintypes.BOOL
user32.SetForegroundWindow.argtypes = (wintypes.HWND,)
user32.SetForegroundWindow.restype = wintypes.BOOL
user32.FindWindowW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR)
user32.FindWindowW.restype = wintypes.HWND


def enable_dpi_awareness() -> None:
    """Keep geometry crisp and predictable on scaled Windows displays."""
    try:
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            user32.SetProcessDPIAware()
    try:
        user32.SetThreadDpiAwarenessContext.argtypes = (ctypes.c_void_p,)
        user32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
        user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    except (AttributeError, OSError):
        pass


def hwnd_is_above(
    candidate: int,
    reference: int,
    get_previous: Any | None = None,
) -> bool:
    """Return whether candidate precedes reference in the Windows Z order."""
    if not candidate or not reference or candidate == reference:
        return False
    previous = get_previous or (lambda hwnd: user32.GetWindow(hwnd, 3))
    current = reference
    visited: set[int] = set()
    for _index in range(1024):
        current = int(previous(current) or 0)
        if not current or current in visited:
            return False
        if current == candidate:
            return True
        visited.add(current)
    return False


def foreground_process_id() -> int | None:
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None
    process_id = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(process_id))
    return int(process_id.value) or None


def should_reassert_overlay_topmost(
    *,
    visible: bool,
    always_on_top: bool,
    game_process_id: int | None,
    foreground_process_id: int | None,
) -> bool:
    return bool(
        visible
        and always_on_top
        and game_process_id is not None
        and foreground_process_id == game_process_id
    )


DEFAULT_OVERLAY_HOTKEYS: dict[str, str] = {
    "F8": "F8",
    "F9": "F9",
    "F10": "F10",
    "F11": "F11",
}


def _quarantine_corrupt_settings(path: Path) -> Path | None:
    try:
        if not path.is_file() or path.is_symlink():
            return None
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        target = path.with_name(f"{path.name}.corrupt.{stamp}.bak")
        shutil.copy2(path, target)
        return target
    except OSError:
        return None


def _normalize_overlay_hotkeys(raw: object) -> dict[str, str]:
    normalized = dict(DEFAULT_OVERLAY_HOTKEYS)
    if not isinstance(raw, dict):
        return normalized
    for key_name in DEFAULT_OVERLAY_HOTKEYS:
        if key_name not in raw:
            continue
        value = raw[key_name]
        if isinstance(value, str) and len(value.strip()) <= 32:
            normalized[key_name] = value.strip()
    return normalized


def load_settings(path: Path = CONFIG_FILE) -> dict[str, Any]:
    defaults: dict[str, Any] = {
        "x": None,
        "y": 90,
        "background_opacity": 0.88,
        "show_background": True,
        "key_only": False,
        "selected_keys": list(LOST_CASTLE_KEYS),
        "input_display_mode": "keyboard",
        "color_preset": DEFAULT_COLOR_PRESET,
        "ui_scale": 1.0,
        "toolbox_width": DEFAULT_TOOLBOX_WIDTH,
        "toolbox_height": DEFAULT_TOOLBOX_HEIGHT,
        "toolbox_ui_scale": DEFAULT_TOOLBOX_UI_SCALE,
        "hud_ui_scale": 1.0,
        "always_on_top": True,
        "candidate_diagnostics_enabled": True,
        "game_path": str(DEFAULT_GAME_EXE),
        "overlay_hotkeys": dict(DEFAULT_OVERLAY_HOTKEYS),
    }
    source_path = path
    loaded_data: dict[str, Any] = {}
    if path == CONFIG_FILE and not path.exists() and LEGACY_CONFIG_FILE.exists():
        source_path = LEGACY_CONFIG_FILE
    if source_path.exists():
        try:
            data = json.loads(source_path.read_text(encoding="utf-8-sig"))
            if isinstance(data, dict):
                loaded_data = data
                defaults.update(data)
                if "background_opacity" not in data and "opacity" in data:
                    defaults["background_opacity"] = data["opacity"]
            elif source_path == path:
                _quarantine_corrupt_settings(path)
        except (OSError, UnicodeError, ValueError, TypeError):
            if source_path == path:
                _quarantine_corrupt_settings(path)
    defaults.pop("opacity", None)

    def safe_int(raw_val: object, default: int) -> int:
        if isinstance(raw_val, bool):
            return default
        if isinstance(raw_val, float) and not math.isfinite(raw_val):
            return default
        try:
            return int(raw_val)
        except (TypeError, ValueError, OverflowError):
            return default

    try:
        raw_profile_w = loaded_data.get("toolbox_width", 900)
        raw_profile_h = loaded_data.get("toolbox_height", 650)
        raw_profile_s = loaded_data.get("toolbox_ui_scale", 1.0)
        if (
            isinstance(raw_profile_w, bool)
            or isinstance(raw_profile_h, bool)
            or isinstance(raw_profile_s, bool)
            or (isinstance(raw_profile_w, float) and not math.isfinite(raw_profile_w))
            or (isinstance(raw_profile_h, float) and not math.isfinite(raw_profile_h))
        ):
            loaded_toolbox_profile = None
        else:
            profile_scale = float(raw_profile_s)
            loaded_toolbox_profile = (
                (int(raw_profile_w), int(raw_profile_h), profile_scale)
                if math.isfinite(profile_scale)
                else None
            )
    except (TypeError, ValueError, OverflowError):
        loaded_toolbox_profile = None
    if loaded_toolbox_profile is not None and any(
        loaded_toolbox_profile[:2] == legacy[:2]
        and abs(loaded_toolbox_profile[2] - legacy[2]) < 0.001
        for legacy in LEGACY_TOOLBOX_DEFAULT_PROFILES
    ):
        defaults["toolbox_width"] = DEFAULT_TOOLBOX_WIDTH
        defaults["toolbox_height"] = DEFAULT_TOOLBOX_HEIGHT
        defaults["toolbox_ui_scale"] = DEFAULT_TOOLBOX_UI_SCALE

    def bounded_float(key: str, default: float, minimum: float, maximum: float) -> float:
        raw_val = defaults.get(key, default)
        if isinstance(raw_val, bool):
            return default
        try:
            value = float(raw_val)
        except (TypeError, ValueError, OverflowError):
            value = default
        if not math.isfinite(value):
            return default
        return min(maximum, max(minimum, value))

    def valid_coord(raw_val: object, default: int | None) -> int | None:
        if raw_val is None:
            return default
        if isinstance(raw_val, bool):
            return default
        if isinstance(raw_val, int):
            return max(-32768, min(32768, raw_val))
        if isinstance(raw_val, float) and math.isfinite(raw_val):
            return max(-32768, min(32768, int(round(raw_val))))
        return default

    defaults["x"] = valid_coord(defaults.get("x"), None)
    defaults["y"] = valid_coord(defaults.get("y", 90), 90)
    if defaults["y"] is None:
        defaults["y"] = 90

    defaults["background_opacity"] = bounded_float(
        "background_opacity", 0.88, 0.0, 1.0
    )
    selected: list[str] = []
    raw_selected = defaults.get("selected_keys", LOST_CASTLE_KEYS)
    if isinstance(raw_selected, (list, tuple)):
        for key in raw_selected:
            key_id = str(key).upper()
            if key_id in KEY_DEFINITIONS and key_id not in selected:
                selected.append(key_id)
    defaults["selected_keys"] = (selected or list(LOST_CASTLE_KEYS))[:MAX_DISPLAY_KEYS]
    input_display_mode = str(defaults.get("input_display_mode", "keyboard"))
    defaults["input_display_mode"] = (
        input_display_mode if input_display_mode in {"keyboard", "gamepad"} else "keyboard"
    )
    color_preset = str(defaults.get("color_preset", DEFAULT_COLOR_PRESET))
    defaults["color_preset"] = (
        color_preset if color_preset in COLOR_PRESETS else DEFAULT_COLOR_PRESET
    )
    defaults["ui_scale"] = bounded_float("ui_scale", 1.0, 0.6, 1.8)
    toolbox_width = safe_int(
        defaults.get("toolbox_width", DEFAULT_TOOLBOX_WIDTH),
        DEFAULT_TOOLBOX_WIDTH,
    )
    toolbox_height = safe_int(
        defaults.get("toolbox_height", DEFAULT_TOOLBOX_HEIGHT),
        DEFAULT_TOOLBOX_HEIGHT,
    )
    defaults["toolbox_width"] = min(1400, max(780, toolbox_width))
    defaults["toolbox_height"] = min(1000, max(560, toolbox_height))
    defaults["toolbox_ui_scale"] = bounded_float(
        "toolbox_ui_scale", DEFAULT_TOOLBOX_UI_SCALE, 0.9, 1.8
    )
    defaults["hud_ui_scale"] = bounded_float("hud_ui_scale", 1.0, 0.85, 1.25)
    defaults["show_background"] = (
        defaults["show_background"]
        if isinstance(defaults.get("show_background"), bool)
        else True
    )
    defaults["key_only"] = (
        defaults["key_only"]
        if isinstance(defaults.get("key_only"), bool)
        else False
    )
    defaults["always_on_top"] = (
        defaults["always_on_top"]
        if isinstance(defaults.get("always_on_top"), bool)
        else True
    )
    defaults["candidate_diagnostics_enabled"] = (
        defaults["candidate_diagnostics_enabled"]
        if isinstance(defaults.get("candidate_diagnostics_enabled"), bool)
        else True
    )
    raw_game_path = defaults.get("game_path")
    defaults["game_path"] = (
        raw_game_path
        if isinstance(raw_game_path, str) and raw_game_path.strip()
        else str(DEFAULT_GAME_EXE)
    )
    defaults["overlay_hotkeys"] = _normalize_overlay_hotkeys(defaults.get("overlay_hotkeys"))
    return defaults


def enable_windows_app_identity() -> None:
    """Give source and packaged windows one stable taskbar application identity."""

    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            APP_USER_MODEL_ID
        )
    except (AttributeError, OSError):
        pass


def apply_app_window_icon(root: tk.Misc) -> None:
    icon_path = RESOURCE_DIR / "assets" / "keyview.ico"
    if not icon_path.is_file():
        return
    try:
        root.iconbitmap(default=str(icon_path))
    except tk.TclError:
        pass


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def _send_window_message_bounded(
    hwnd: int,
    message: int,
    wparam: int,
    lparam: int = 0,
    *,
    timeout_ms: int = 250,
) -> int:
    result = ctypes.c_size_t()
    completed = user32.SendMessageTimeoutW(
        hwnd,
        message,
        wparam,
        lparam,
        0x0002,  # SMTO_ABORTIFHUNG
        max(1, timeout_ms),
        ctypes.byref(result),
    )
    return int(result.value) if completed else 0


def _png_dimensions(path: Path) -> tuple[int, int]:
    header = path.read_bytes()[:24]
    if len(header) < 24 or header[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("QA screenshot must be a PNG file.")
    return struct.unpack(">II", header[16:24])


def _image_dimensions(path: Path) -> tuple[int, int]:
    data = path.read_bytes()
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return _png_dimensions(path)
    if not data.startswith(b"\xff\xd8") or len(data) > 32 * 1024 * 1024:
        raise ValueError("QA screenshot must contain PNG or JPEG image data.")
    position = 2
    while position + 4 <= len(data):
        if data[position] != 0xff:
            break
        while position < len(data) and data[position] == 0xff:
            position += 1
        if position >= len(data):
            break
        marker = data[position]
        position += 1
        if marker in (0xd8, 0xd9) or 0xd0 <= marker <= 0xd7:
            continue
        length = int.from_bytes(data[position:position+2], "big")
        if length < 2 or position + length > len(data):
            break
        if marker in (0xc0, 0xc1, 0xc2, 0xc3, 0xc5, 0xc6, 0xc7, 0xc9, 0xca, 0xcb, 0xcd, 0xce, 0xcf) and length >= 7:
            height, width = struct.unpack(">HH", data[position+3:position+7])
            if width and height:
                return width, height
        position += length
    raise ValueError("QA JPEG screenshot has no valid size record.")


def _top_level_window_rect(window: tk.Misc) -> tuple[int, int, int, int, int]:
    client_hwnd = int(window.winfo_id())
    hwnd = int(user32.GetAncestor(client_hwnd, 2) or client_hwnd)
    rect = wintypes.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        raise OSError("GetWindowRect failed for QA window")
    return (
        hwnd,
        int(rect.left),
        int(rect.top),
        int(rect.right - rect.left),
        int(rect.bottom - rect.top),
    )


def _measure_multiline_text_width(font: tkfont.Font, text: object) -> int:
    """Measure the widest rendered line instead of treating newlines as glyphs."""
    return max(font.measure(line) for line in str(text).split("\n"))


def write_qa_capture_ready_marker(receipt_path: Path, started_ns: int) -> Path:
    """Publish the point after which an external QA screenshot belongs to this run."""
    destination = receipt_path.resolve().with_suffix(".ready.json")
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(
        json.dumps(
            {
                "pid": os.getpid(),
                "capture_after_ns": started_ns,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return destination


def write_qa_progress_marker(receipt_path: Path, stage: str) -> Path:
    destination = receipt_path.resolve().with_suffix(".progress.json")
    destination.write_text(
        json.dumps(
            {
                "pid": os.getpid(),
                "stage": stage,
                "recorded_ns": time.time_ns(),
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return destination


def _widget_receipt(
    widget: tk.Misc,
    *,
    window_left: int,
    window_top: int,
) -> dict[str, object]:
    try:
        font_value = widget.cget("font")
    except tk.TclError:
        font_value = ""
    if not font_value:
        from tkinter import ttk
        font_value = ttk.Style(widget).lookup(widget.cget("style") or widget.winfo_class(), "font") or "TkDefaultFont"
    font = tkfont.Font(root=widget, font=font_value)
    try:
        text = str(widget.cget("text"))
    except tk.TclError:
        text = "\n".join(map(str, widget.get(0, "end"))) if isinstance(widget, tk.Listbox) else ""
    x = widget.winfo_rootx() - window_left
    y = widget.winfo_rooty() - window_top
    width = widget.winfo_width()
    height = widget.winfo_height()
    requested_width = widget.winfo_reqwidth()
    requested_height = widget.winfo_reqheight()
    measured_text_width = _measure_multiline_text_width(
        font,
        text,
    )
    unwrapped_text_width = measured_text_width
    try:
        wraplength = widget.winfo_pixels(widget.cget("wraplength"))
    except tk.TclError:
        wraplength = 0
    if wraplength > 0:
        # Tk's requested width includes the wrapped text and padding. It is a
        # conservative bound; the checker still rejects allocated width/height
        # below the request, including a wraplength wider than the actual label.
        measured_text_width = min(measured_text_width, requested_width)
    font_linespace = font.metrics("linespace")
    return {
        "actual": {
            "x": x,
            "y": y,
            "width": width,
            "height": height,
        },
        "requested": {
            "width": requested_width,
            "height": requested_height,
        },
        "font": {
            "measure": measured_text_width,
            "linespace": font_linespace,
            "unwrapped_measure": unwrapped_text_width,
            "wraplength": wraplength,
            "measurement": "tk_wrapped_request" if wraplength > 0 else "widest_line",
        },
        # Flat aliases keep the receipt compatible with the acceptance
        # checker's original schema as well as its newer grouped fields.
        "requested_width": requested_width,
        "requested_height": requested_height,
        "measured_text_width": measured_text_width,
        "font_linespace": font_linespace,
        "text": text,
    }


def write_qa_ui_receipt(
    *,
    window: tk.Misc,
    labels: dict[str, tk.Misc],
    receipt_path: Path,
    screenshot_path: Path,
) -> None:
    write_qa_progress_marker(receipt_path, "receipt_started")
    window.update_idletasks()
    hwnd, window_left, window_top, window_width, window_height = (
        _top_level_window_rect(window)
    )
    write_qa_progress_marker(receipt_path, "window_measured")
    screenshot = screenshot_path.resolve()
    width, height = _image_dimensions(screenshot)
    visible_frame = None
    try:
        rect = wintypes.RECT()
        query_frame = ctypes.windll.dwmapi.DwmGetWindowAttribute
        query_frame.argtypes = (wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD)
        query_frame.restype = ctypes.c_long
        if query_frame(hwnd, 9, ctypes.byref(rect), ctypes.sizeof(rect)) == 0:
            visible_frame = {
                "x": rect.left, "y": rect.top,
                "width": rect.right - rect.left, "height": rect.bottom - rect.top,
            }
    except (AttributeError, OSError):
        pass
    candidate_files = (
        Path(sys.executable).resolve(),
        Path(__file__).resolve(),
        (RESOURCE_DIR / "toolbox" / "app_shell.py").resolve(),
        (RESOURCE_DIR / "toolbox" / "feature_ui.py").resolve(),
        (RESOURCE_DIR / "toolbox" / "windows_windowing.py").resolve(),
        (RESOURCE_DIR / "toolbox" / "team_mini_ui.py").resolve(),
        (RESOURCE_DIR / "toolbox" / "ui_theme.py").resolve(),
        (RESOURCE_DIR / "assets" / "keyview.ico").resolve(),
        (RESOURCE_DIR / "assets" / "community_mod_catalog.json").resolve(),
        (RESOURCE_DIR / "assets" / "lc2_runtime_manifest.json").resolve(),
    )
    source_files: dict[str, str] = {}
    for path in candidate_files:
        if not path.is_file():
            continue
        try:
            key = path.relative_to(APP_DIR).as_posix()
        except ValueError:
            key = path.name
        source_files[key] = _file_sha256(path)
    write_qa_progress_marker(receipt_path, "source_hashed")
    try:
        ctypes.windll.kernel32.GetCommandLineW.restype = ctypes.c_wchar_p
        command_line = str(ctypes.windll.kernel32.GetCommandLineW())
    except (AttributeError, OSError):
        command_line = subprocess.list2cmdline([sys.executable, *sys.argv])
    icon_handles = {
        "small": _send_window_message_bounded(hwnd, 0x007F, 0),
        "big": _send_window_message_bounded(hwnd, 0x007F, 1),
        "small2": _send_window_message_bounded(hwnd, 0x007F, 2),
        "class_big": int(_get_class_long_ptr(hwnd, -14) or 0),
        "class_small": int(_get_class_long_ptr(hwnd, -34) or 0),
    }
    write_qa_progress_marker(receipt_path, "icons_measured")
    label_receipts = {
        key: _widget_receipt(
            widget,
            window_left=window_left,
            window_top=window_top,
        )
        for key, widget in labels.items()
        if widget.winfo_ismapped()
    }
    write_qa_progress_marker(receipt_path, "labels_measured")
    payload = {
        "recorded_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "process": {
            "pid": os.getpid(),
            "executable": str(Path(sys.executable).resolve()),
            "command_line": command_line,
            "hwnd": hwnd,
        },
        "source": {
            "root": str(APP_DIR.resolve()),
            "files": source_files,
        },
        "window": {
            "title": str(window.wm_title()),
            "x": window_left,
            "y": window_top,
            "width": window_width,
            "height": window_height,
            "client_width": window.winfo_width(),
            "client_height": window.winfo_height(),
            "dpi": window_dpi(window),
            "tk_scaling": float(window.tk.call("tk", "scaling")),
            "visible_frame_physical": visible_frame,
            "icon_handles": icon_handles,
        },
        "screenshot": {
            "path": str(screenshot),
            "bytes": screenshot.stat().st_size,
            "sha256": _file_sha256(screenshot),
            "width": width,
            "height": height,
            "format": "PNG" if screenshot.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n" else "JPEG",
            "physical_pixels_per_image_pixel": (
                {"x": visible_frame["width"] / width, "y": visible_frame["height"] / height}
                if visible_frame is not None else None
            ),
        },
        "labels": label_receipts,
    }
    destination = receipt_path.resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    write_qa_progress_marker(receipt_path, "receipt_written")


def save_settings(settings: dict[str, Any], path: Path = CONFIG_FILE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_suffix(".tmp")
    temp_path.write_text(
        json.dumps(settings, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    temp_path.replace(path)


def steam_root_path() -> Path | None:
    reg_entries = (
        (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamPath"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Valve\Steam", "InstallPath"),
    )
    for hive, key_name, value_name in reg_entries:
        try:
            with winreg.OpenKey(hive, key_name) as key:
                value, _ = winreg.QueryValueEx(key, value_name)
                if isinstance(value, str) and value.strip():
                    candidate = Path(value.strip())
                    if candidate.is_dir():
                        return candidate
        except OSError:
            continue
    return None


def parse_steam_library_folders(vdf_path: Path) -> list[Path]:
    """Parse Steam steamapps/libraryfolders.vdf and return unique library roots."""
    libraries: list[Path] = []
    seen: set[str] = set()
    try:
        text = vdf_path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError):
        return libraries
    for match in re.finditer(r'"path"\s+"([^"]+)"', text, re.IGNORECASE):
        raw_path = match.group(1).replace("\\\\", "\\").strip()
        if not raw_path:
            continue
        folded = raw_path.casefold()
        if folded not in seen:
            seen.add(folded)
            libraries.append(Path(raw_path))
    return libraries


def _install_dir_from_appmanifest(acf_path: Path) -> str:
    try:
        text = acf_path.read_text(encoding="utf-8-sig")
        match = re.search(r'"installdir"\s+"([^"]+)"', text, re.IGNORECASE)
        if match and match.group(1).strip():
            return match.group(1).strip()
    except (OSError, UnicodeError):
        pass
    return "Lost Castle 2"


def steam_library_game_dirs(steam_root: Path | None = None) -> list[Path]:
    """Discover Lost Castle 2 install directories via Steam libraryfolders.vdf + appmanifest_2445690.acf."""
    root = steam_root if steam_root is not None else steam_root_path()
    if root is None:
        return []
    library_roots: list[Path] = [root]
    vdf = root / "steamapps" / "libraryfolders.vdf"
    if vdf.is_file():
        for lib in parse_steam_library_folders(vdf):
            if str(lib).casefold() not in {str(item).casefold() for item in library_roots}:
                library_roots.append(lib)
    found: list[Path] = []
    seen: set[str] = set()
    for lib in library_roots:
        steamapps = lib / "steamapps"
        acf = steamapps / f"appmanifest_{STEAM_APP_ID}.acf"
        if acf.is_file():
            install_dir = _install_dir_from_appmanifest(acf)
            game_dir = steamapps / "common" / install_dir
            if (game_dir / "LostCastle2.exe").is_file():
                folded = str(game_dir).casefold()
                if folded not in seen:
                    seen.add(folded)
                    found.append(game_dir)
        else:
            fallback = steamapps / "common" / "Lost Castle 2"
            if (fallback / "LostCastle2.exe").is_file():
                folded = str(fallback).casefold()
                if folded not in seen:
                    seen.add(folded)
                    found.append(fallback)
    return found


def steam_install_location() -> Path | None:
    uninstall_keys = (
        rf"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\Steam App {STEAM_APP_ID}",
        rf"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\Steam App {STEAM_APP_ID}",
    )
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for key_name in uninstall_keys:
            try:
                with winreg.OpenKey(hive, key_name) as key:
                    value, _ = winreg.QueryValueEx(key, "InstallLocation")
                    if isinstance(value, str) and value.strip():
                        candidate = Path(value.strip())
                        if (candidate / "LostCastle2.exe").is_file():
                            return candidate
            except OSError:
                continue
    library_dirs = steam_library_game_dirs()
    if library_dirs:
        return library_dirs[0]
    return None


def resolve_game_exe(configured_path: str | os.PathLike[str] | None) -> Path | None:
    candidates: list[Path] = []
    if isinstance(configured_path, (str, os.PathLike)):
        text = os.fspath(configured_path).strip()
        if text:
            candidates.append(Path(text))
    candidates.append(DEFAULT_GAME_EXE)
    install_location = steam_install_location()
    if install_location:
        candidates.append(install_location / "LostCastle2.exe")
    for candidate in candidates:
        try:
            if candidate.is_file():
                return candidate.resolve()
        except OSError:
            continue
    return None


class ProcessEntry32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


kernel32.Process32FirstW.argtypes = (wintypes.HANDLE, ctypes.POINTER(ProcessEntry32W))
kernel32.Process32FirstW.restype = wintypes.BOOL
kernel32.Process32NextW.argtypes = (wintypes.HANDLE, ctypes.POINTER(ProcessEntry32W))
kernel32.Process32NextW.restype = wintypes.BOOL


def _process_executable_path(process_id: int) -> Path | None:
    handle = kernel32.OpenProcess(0x1000, False, process_id)
    if not handle:
        return None
    try:
        buffer = ctypes.create_unicode_buffer(32_768)
        size = wintypes.DWORD(len(buffer))
        if not kernel32.QueryFullProcessImageNameW(
            handle, 0, buffer, ctypes.byref(size)
        ):
            return None
        return Path(buffer.value).resolve()
    finally:
        kernel32.CloseHandle(handle)


def _process_creation_time_ns(process_id: int) -> int | None:
    handle = kernel32.OpenProcess(0x1000, False, process_id)
    if not handle:
        return None
    creation = wintypes.FILETIME()
    exit_time = wintypes.FILETIME()
    kernel_time = wintypes.FILETIME()
    user_time = wintypes.FILETIME()
    try:
        if not kernel32.GetProcessTimes(
            handle,
            ctypes.byref(creation),
            ctypes.byref(exit_time),
            ctypes.byref(kernel_time),
            ctypes.byref(user_time),
        ):
            return None
        ticks = (int(creation.dwHighDateTime) << 32) | int(creation.dwLowDateTime)
        unix_ticks = ticks - 116_444_736_000_000_000
        return unix_ticks * 100 if unix_ticks >= 0 else None
    finally:
        kernel32.CloseHandle(handle)


def is_exact_game_process_running(game_exe: Path) -> bool:
    expected = str(game_exe.resolve()).casefold()
    snapshot = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)
    if snapshot in (0, ctypes.c_void_p(-1).value):
        return True
    entry = ProcessEntry32W()
    entry.dwSize = ctypes.sizeof(ProcessEntry32W)
    try:
        if not kernel32.Process32FirstW(snapshot, ctypes.byref(entry)):
            return True
        while True:
            if entry.szExeFile.casefold() == "lostcastle2.exe":
                observed = _process_executable_path(int(entry.th32ProcessID))
                if observed is None or str(observed).casefold() == expected:
                    return True
            if not kernel32.Process32NextW(snapshot, ctypes.byref(entry)):
                break
    finally:
        kernel32.CloseHandle(snapshot)
    return False


def is_any_game_process_running() -> bool | None:
    """Fail-closed probe checking whether ANY LostCastle2.exe instance is running.

    Returns ``True`` if any matching process exists, ``False`` only when Toolhelp32
    enumeration completes with zero matches, and ``None`` on enumeration failure.
    """
    snapshot = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)
    if snapshot in (0, ctypes.c_void_p(-1).value):
        return None
    entry = ProcessEntry32W()
    entry.dwSize = ctypes.sizeof(ProcessEntry32W)
    try:
        if not kernel32.Process32FirstW(snapshot, ctypes.byref(entry)):
            return None
        while True:
            if entry.szExeFile.casefold() == "lostcastle2.exe":
                return True
            if not kernel32.Process32NextW(snapshot, ctypes.byref(entry)):
                break
    finally:
        kernel32.CloseHandle(snapshot)
    return False


def find_game_process_id() -> int | None:
    snapshot = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)
    if snapshot in (0, ctypes.c_void_p(-1).value):
        return None
    entry = ProcessEntry32W()
    entry.dwSize = ctypes.sizeof(ProcessEntry32W)
    try:
        if not kernel32.Process32FirstW(snapshot, ctypes.byref(entry)):
            return None
        while True:
            if entry.szExeFile.casefold() == "lostcastle2.exe":
                return int(entry.th32ProcessID)
            if not kernel32.Process32NextW(snapshot, ctypes.byref(entry)):
                break
    finally:
        kernel32.CloseHandle(snapshot)
    return None


def focus_process_window(process_id: int) -> bool:
    found: list[int] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def callback(hwnd: int, _lparam: int) -> bool:
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == process_id and user32.IsWindowVisible(hwnd):
            found.append(hwnd)
            return False
        return True

    user32.EnumWindows(callback, 0)
    if not found:
        return False
    hwnd = found[0]
    user32.ShowWindow(hwnd, 9)
    user32.SetForegroundWindow(hwnd)
    return True


MODIFIER_VIRTUAL_KEYS = {
    "CTRL": 0x11,
    "ALT": 0x12,
    "SHIFT": 0x10,
}


def parse_overlay_hotkey(spec: str | None) -> tuple[frozenset[str], int] | None:
    """Parse an overlay hotkey spec like 'F8' or 'Ctrl+Alt+F8' into (modifiers, vk_code)."""
    if not isinstance(spec, str):
        return None
    cleaned = re.sub(r"\s+", "", spec).upper()
    if not cleaned:
        return None
    parts = cleaned.split("+")
    modifiers: set[str] = set()
    for part in parts[:-1]:
        if part not in MODIFIER_VIRTUAL_KEYS:
            return None
        modifiers.add(part)
    main_key = parts[-1]
    if main_key in MODIFIER_VIRTUAL_KEYS:
        return None
    if main_key in HOTKEY_VIRTUAL_KEYS:
        return frozenset(modifiers), HOTKEY_VIRTUAL_KEYS[main_key]
    if main_key in KEY_DEFINITIONS:
        return frozenset(modifiers), KEY_DEFINITIONS[main_key][1]
    return None


def should_poll_overlay_hotkey(
    name: str,
    *,
    overlay_visible: bool,
    hotkey_spec: str | None = None,
) -> bool:
    """Block bare F8-F11 global polling while overlay is hidden so community MODs aren't hijacked."""
    spec = DEFAULT_OVERLAY_HOTKEYS.get(name, name) if hotkey_spec is None else hotkey_spec
    parsed = parse_overlay_hotkey(spec)
    if parsed is None:
        return False
    modifiers, _vk = parsed
    if overlay_visible:
        return True
    # Only chorded hotkeys (with modifier) may trigger while overlay is hidden.
    return bool(modifiers)


def is_key_down(vk_code: int) -> bool:
    return bool(user32.GetAsyncKeyState(vk_code) & 0x8000)


def is_overlay_hotkey_active(spec: str | None) -> bool:
    parsed = parse_overlay_hotkey(spec)
    if parsed is None:
        return False
    required_modifiers, vk_code = parsed
    if not is_key_down(vk_code):
        return False
    for mod_name, mod_vk in MODIFIER_VIRTUAL_KEYS.items():
        pressed = is_key_down(mod_vk)
        if (mod_name in required_modifiers) != pressed:
            return False
    return True


def initial_hotkey_state() -> dict[str, bool]:
    """Snapshot held keys so startup polling only reacts to later press edges."""
    return {
        name: is_key_down(vk_code)
        for name, vk_code in HOTKEY_VIRTUAL_KEYS.items()
    }


def rounded_rectangle(
    canvas: tk.Canvas,
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    radius: float,
    **kwargs: Any,
) -> int:
    points = [
        x1 + radius,
        y1,
        x2 - radius,
        y1,
        x2,
        y1,
        x2,
        y1 + radius,
        x2,
        y2 - radius,
        x2,
        y2,
        x2 - radius,
        y2,
        x1 + radius,
        y2,
        x1,
        y2,
        x1,
        y2 - radius,
        x1,
        y1 + radius,
        x1,
        y1,
    ]
    return canvas.create_polygon(points, smooth=True, splinesteps=24, **kwargs)


class KeyViewApp:
    BG = COLOR_PRESETS[DEFAULT_COLOR_PRESET]["background"]
    PANEL_OUTLINE = COLOR_PRESETS[DEFAULT_COLOR_PRESET]["panel_outline"]
    MUTED = "#87909F"
    TEXT = "#F4F6F9"
    IDLE_KEY = COLOR_PRESETS[DEFAULT_COLOR_PRESET]["idle"]
    IDLE_OUTLINE = COLOR_PRESETS[DEFAULT_COLOR_PRESET]["idle_outline"]
    INNER_OUTLINE = COLOR_PRESETS[DEFAULT_COLOR_PRESET]["inner_outline"]
    KEY_TEXT = COLOR_PRESETS[DEFAULT_COLOR_PRESET]["key_text"]
    ACTIVE = COLOR_PRESETS[DEFAULT_COLOR_PRESET]["active"]
    ACTIVE_OUTLINE = COLOR_PRESETS[DEFAULT_COLOR_PRESET]["active_outline"]
    ACTIVE_TEXT = COLOR_PRESETS[DEFAULT_COLOR_PRESET]["active_text"]
    DANGER = "#FF7C73"

    def __init__(
        self,
        root: tk.Misc,
        *,
        demo: bool = False,
        macro_feature: MacroFeature | None = None,
        on_request_close: Any | None = None,
    ) -> None:
        self.root = root
        self.demo = demo
        self.started_at = time.monotonic()
        self.settings = load_settings()
        self.background_opacity = float(self.settings["background_opacity"])
        self.show_background = bool(self.settings["show_background"])
        self.key_only = bool(self.settings["key_only"])
        self.selected_keys = list(self.settings["selected_keys"])
        self.display_mode = str(self.settings["input_display_mode"])
        self.color_preset = str(self.settings["color_preset"])
        self.ui_scale = float(self.settings["ui_scale"])
        self.toolbox_width = int(self.settings["toolbox_width"])
        self.toolbox_height = int(self.settings["toolbox_height"])
        self.toolbox_ui_scale = float(self.settings["toolbox_ui_scale"])
        self.hud_ui_scale = float(self.settings["hud_ui_scale"])
        self.applied_scale = 1.0
        self.canvas_font_bases: dict[int, tuple[str, int, str, str]] = {}
        self.resize_origin: tuple[int, int, float] | None = None
        self._apply_theme_values()
        self.always_on_top = bool(self.settings.get("always_on_top", True))
        self.click_through = False
        self.visible = True
        self.current_layout = self._layout_for_display()
        self.current_height = overlay_height(self.current_layout, key_only=self.key_only)
        self.drag_origin: tuple[int, int, int, int] | None = None
        self.key_items: dict[str, tuple[int, int, int, int]] = {}
        self.key_state: dict[str, bool] = {
            key: False for key in (*KEY_DEFINITIONS, *GAMEPAD_LABELS)
        }
        # A key can still be held while the toolbox starts (for example after
        # switching windows).  Seed the edge detector from the real state so
        # that the first poll cannot turn that held key into a phantom press.
        self.hotkey_state = initial_hotkey_state()
        self.last_process_check = 0.0
        self.last_layer_order_check = 0.0
        self.last_topmost_reassert = 0.0
        self._last_foreground_process_id: int | None = None
        self.game_process_id: int | None = None
        self.game_process_started_ns: int | None = None
        self.settings_window: tk.Toplevel | None = None
        self.settings_vars: dict[str, tk.Variable] = {}
        self.key_toggle_buttons: dict[str, tk.Button] = {}
        self.theme_buttons: dict[str, tk.Button] = {}
        self._owns_macro_feature = macro_feature is None
        self.macro_feature = macro_feature or MacroFeature(root, CONFIG_DIR)
        self._on_request_close = on_request_close
        self.before_game_launch: Any | None = None
        self.runtime_doctor: RuntimeDoctor | None = None
        self.startup_warnings: list[str] = []

        root.title(os.environ.get("KEYVIEW_WINDOW_TITLE", APP_NAME))
        root.overrideredirect(True)
        root.configure(bg=TRANSPARENT_COLOR)
        root.attributes("-transparentcolor", TRANSPARENT_COLOR)
        root.attributes("-alpha", 1.0)
        root.attributes("-topmost", self.always_on_top)
        try:
            root.attributes("-toolwindow", True)
        except tk.TclError:
            pass

        self.canvas = tk.Canvas(
            root,
            width=round(WINDOW_WIDTH * self.ui_scale),
            height=round(self.current_height * self.ui_scale),
            bg=TRANSPARENT_COLOR,
            highlightthickness=0,
            bd=0,
        )
        self.canvas.pack(fill="both", expand=True)
        self._position_window()
        self._create_background_layer()
        self._build_ui()
        self._build_context_menu()
        self._apply_display_mode(save=False)

        for surface in (self.canvas, self.background_canvas):
            surface.bind("<ButtonPress-1>", self._begin_drag)
            surface.bind("<B1-Motion>", self._drag_window)
            surface.bind("<ButtonRelease-1>", self._end_drag)
            surface.bind("<Button-3>", self._show_context_menu)
        root.bind("<Escape>", lambda _event: self.toggle_visible())
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.after_idle(self._apply_window_roles)
        root.after(16, self._tick)

    def _apply_theme_values(self) -> None:
        theme = COLOR_PRESETS[self.color_preset]
        self.BG = theme["background"]
        self.PANEL_OUTLINE = theme["panel_outline"]
        self.IDLE_KEY = theme["idle"]
        self.IDLE_OUTLINE = theme["idle_outline"]
        self.INNER_OUTLINE = theme["inner_outline"]
        self.KEY_TEXT = theme["key_text"]
        self.ACTIVE = theme["active"]
        self.ACTIVE_OUTLINE = theme["active_outline"]
        self.ACTIVE_TEXT = theme["active_text"]

    def _scaled_dimensions(self) -> tuple[int, int]:
        return (
            round(WINDOW_WIDTH * self.ui_scale),
            round(self.current_height * self.ui_scale),
        )

    def _layout_for_display(self) -> dict[str, tuple[int, int, int, int]]:
        if self.display_mode == "gamepad":
            return gamepad_layout(key_only=self.key_only)
        return layout_for_keys(self.selected_keys, key_only=self.key_only)

    def _visible_input_ids(self) -> tuple[str, ...]:
        if self.display_mode == "gamepad":
            return tuple(GAMEPAD_LABELS)
        return tuple(self.selected_keys)

    def _position_window(self) -> None:
        self.root.update_idletasks()
        screen_w = self.root.winfo_screenwidth()
        screen_h = self.root.winfo_screenheight()
        configured_x = self.settings.get("x")
        configured_y = self.settings.get("y", 90)
        scaled_width, scaled_height = self._scaled_dimensions()
        x = int(configured_x) if configured_x is not None else (screen_w - scaled_width) // 2
        y = int(configured_y)
        x, y = clamp_to_nearest_work_area(
            x,
            y,
            scaled_width,
            scaled_height,
            fallback_width=screen_w,
            fallback_height=screen_h,
        )
        place_tk_window(self.root, scaled_width, scaled_height, x, y)
        self.root.update_idletasks()

    def _create_background_layer(self) -> None:
        self.background_window = tk.Toplevel(self.root)
        self.background_window.withdraw()
        self.background_window.overrideredirect(True)
        self.background_window.configure(bg=TRANSPARENT_COLOR)
        self.background_window.attributes("-transparentcolor", TRANSPARENT_COLOR)
        self.background_window.attributes("-alpha", self.background_opacity)
        self.background_window.attributes("-topmost", self.always_on_top)
        try:
            self.background_window.attributes("-toolwindow", True)
        except tk.TclError:
            pass
        self.background_canvas = tk.Canvas(
            self.background_window,
            width=round(WINDOW_WIDTH * self.ui_scale),
            height=round(self.current_height * self.ui_scale),
            bg=TRANSPARENT_COLOR,
            highlightthickness=0,
            bd=0,
        )
        self.background_canvas.pack(fill="both", expand=True)
        self._redraw_background()

    def _redraw_background(self) -> None:
        self.background_canvas.delete("all")
        rounded_rectangle(
            self.background_canvas,
            4,
            4,
            WINDOW_WIDTH - 4,
            self.current_height - 4,
            24,
            fill=self.BG,
            outline=self.PANEL_OUTLINE,
            width=2,
            tags=("background-panel",),
        )

    def _remember_canvas_fonts(self) -> None:
        for item in self.canvas.find_all():
            if self.canvas.type(item) != "text" or item in self.canvas_font_bases:
                continue
            font = tkfont.Font(font=self.canvas.itemcget(item, "font"))
            self.canvas_font_bases[item] = (
                str(font.actual("family")),
                abs(int(font.actual("size"))),
                str(font.actual("weight")),
                str(font.actual("slant")),
            )

    def _scale_canvas_contents(self, target_scale: float) -> None:
        target_scale = min(1.8, max(0.6, float(target_scale)))
        ratio = target_scale / self.applied_scale
        if abs(ratio - 1.0) > 0.0001:
            self.canvas.scale("all", 0, 0, ratio, ratio)
            self.background_canvas.scale("all", 0, 0, ratio, ratio)
        self._remember_canvas_fonts()
        for item, (family, base_size, weight, slant) in list(
            self.canvas_font_bases.items()
        ):
            if self.canvas.type(item) != "text":
                continue
            self.canvas.itemconfigure(
                item,
                font=(
                    family,
                    max(5, round(base_size * target_scale)),
                    weight,
                    slant,
                ),
            )
        self.applied_scale = target_scale
        self.background_canvas.itemconfigure(
            "background-panel", width=max(1, round(2 * target_scale))
        )
        for key_id in self.key_items:
            self._set_key_visual(key_id, self.key_state.get(key_id, False))

    def _resize_windows_to_scale(self) -> None:
        scaled_width, scaled_height = self._scaled_dimensions()
        x, y = self.root.winfo_x(), self.root.winfo_y()
        x, y = clamp_to_nearest_work_area(
            x,
            y,
            scaled_width,
            scaled_height,
            fallback_width=self.root.winfo_screenwidth(),
            fallback_height=self.root.winfo_screenheight(),
        )
        self.canvas.configure(width=scaled_width, height=scaled_height)
        self.background_canvas.configure(width=scaled_width, height=scaled_height)
        place_tk_window(self.root, scaled_width, scaled_height, x, y)
        self.root.update_idletasks()
        self._sync_background_layer()

    def _set_ui_scale(self, value: float, *, save: bool = True) -> None:
        next_scale = round(min(1.8, max(0.6, float(value))) / 0.05) * 0.05
        if abs(next_scale - self.ui_scale) < 0.001:
            return
        self.ui_scale = next_scale
        # Rebuild from unscaled geometry so repeated controls cannot accumulate
        # canvas drift or leave the foreground/background layers at different sizes.
        self._apply_display_mode(save=False)
        variable = self.settings_vars.get("ui_scale")
        if variable is not None:
            variable.set(round(self.ui_scale * 100))
        if hasattr(self, "ui_scale_value"):
            self.ui_scale_value.configure(text=f"{round(self.ui_scale * 100)}%")
        if save:
            self._save_current_settings()

    def set_ui_scale(self, value: float) -> None:
        self._set_ui_scale(value)

    def set_display_mode(self, mode: str) -> None:
        if mode not in {"keyboard", "gamepad"}:
            raise ValueError(f"Unsupported display mode: {mode}")
        if mode == self.display_mode:
            if not self.is_visible_on_desktop():
                self.show_overlay()
            self.root.lift()
            return
        for input_id in self._visible_input_ids():
            self.key_state[input_id] = False
        self.display_mode = mode
        self._apply_display_mode(save=False)
        if not self.is_visible_on_desktop():
            self.show_overlay()
        self.root.lift()
        self._sync_background_layer()
        self._save_current_settings()

    @property
    def toolbox_window_size(self) -> tuple[int, int]:
        return self.toolbox_width, self.toolbox_height

    def set_toolbox_window_size(self, width: int, height: int) -> None:
        self.toolbox_width = min(1400, max(780, int(width)))
        self.toolbox_height = min(1000, max(560, int(height)))
        self.settings["toolbox_width"] = self.toolbox_width
        self.settings["toolbox_height"] = self.toolbox_height
        self._save_current_settings()

    def set_toolbox_ui_scale(self, value: float) -> None:
        self.toolbox_ui_scale = min(1.8, max(0.9, float(value)))
        self.settings["toolbox_ui_scale"] = self.toolbox_ui_scale
        self._save_current_settings()

    def set_hud_ui_scale(self, value: float) -> None:
        self.hud_ui_scale = min(1.25, max(0.85, float(value)))
        self.settings["hud_ui_scale"] = self.hud_ui_scale
        self._save_current_settings()

    def _shell_hwnd(self, widget: tk.Misc) -> int:
        widget.update_idletasks()
        hwnd = int(widget.winfo_toplevel().winfo_id())
        return int(user32.GetParent(hwnd) or user32.GetAncestor(hwnd, 2) or hwnd)

    def _apply_toolwindow_style(
        self, widget: tk.Misc, *, click_through: bool, no_activate: bool = False
    ) -> None:
        try:
            widget.attributes("-toolwindow", True)
        except tk.TclError:
            pass
        hwnd = self._shell_hwnd(widget)
        style = user32.GetWindowLongW(hwnd, -20)
        style |= 0x00000080
        style &= ~0x00040000
        if click_through:
            style |= 0x00000020
        else:
            style &= ~0x00000020
        if no_activate:
            style |= 0x08000000
        else:
            style &= ~0x08000000
        user32.SetWindowLongW(hwnd, -20, style)
        user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, 0x0037)

    def _apply_window_roles(self) -> None:
        self._apply_toolwindow_style(self.root, click_through=self.click_through)
        self._apply_toolwindow_style(
            self.background_window,
            click_through=self.click_through,
            no_activate=self.click_through,
        )
        self._apply_topmost_state()
        self._sync_background_layer()

    def _sync_background_layer(self) -> None:
        if (
            not self.visible
            or self.key_only
            or not self.show_background
            or self.background_opacity <= 0
        ):
            self.background_window.withdraw()
            return
        scaled_width, scaled_height = self._scaled_dimensions()
        x, y = self.root.winfo_x(), self.root.winfo_y()
        self.background_window.geometry(tk_geometry(scaled_width, scaled_height, x, y))
        self.background_window.attributes("-alpha", self.background_opacity)
        self.background_window.attributes("-topmost", self.always_on_top)
        self.background_window.deiconify()
        move_tk_window_no_activate(self.background_window, x, y)
        self.root.lift(self.background_window)
        self._ensure_layer_order(force=True)

    def _reassert_overlay_topmost_no_activate(self) -> bool:
        if not self.visible or not self.always_on_top:
            return False
        try:
            foreground = self._shell_hwnd(self.root)
        except tk.TclError:
            return False
        if not user32.IsWindow(foreground):
            return False
        flags = 0x0001 | 0x0002 | 0x0010 | 0x0040 | 0x0200
        result = bool(
            user32.SetWindowPos(
                foreground,
                wintypes.HWND(-1),
                0,
                0,
                0,
                0,
                flags,
            )
        )
        if result:
            self._ensure_layer_order(force=True)
        return result

    def _show_native_overlay_no_activate(self) -> bool:
        """Map the real Windows shell without taking focus from the game."""
        try:
            foreground = self._shell_hwnd(self.root)
        except tk.TclError:
            return False
        if not user32.IsWindow(foreground):
            return False
        user32.ShowWindow(foreground, 4)  # SW_SHOWNOACTIVATE
        flags = 0x0001 | 0x0002 | 0x0010 | 0x0040 | 0x0200
        insert_after = wintypes.HWND(-1) if self.always_on_top else wintypes.HWND(0)
        user32.SetWindowPos(foreground, insert_after, 0, 0, 0, 0, flags)
        return bool(user32.IsWindowVisible(foreground) and not user32.IsIconic(foreground))

    def _ensure_layer_order(self, *, force: bool = False) -> bool:
        """Keep the translucent backdrop behind the foreground without focus theft."""
        if (
            not self.visible
            or self.key_only
            or not self.show_background
            or self.background_opacity <= 0
        ):
            return False
        try:
            foreground = self._shell_hwnd(self.root)
            background = self._shell_hwnd(self.background_window)
        except tk.TclError:
            return False
        if not user32.IsWindow(foreground) or not user32.IsWindow(background):
            return False
        if not force and not hwnd_is_above(background, foreground):
            return False
        flags = 0x0001 | 0x0002 | 0x0010 | 0x0200
        return bool(user32.SetWindowPos(background, foreground, 0, 0, 0, 0, flags))

    def _build_ui(self) -> None:
        self.canvas.create_text(
            24,
            18,
            text="按键显示",
            fill=self.TEXT,
            font=("Microsoft YaHei UI", 14, "bold"),
            anchor="nw",
            tags=("drag-region", "chrome"),
        )
        self.canvas.create_text(
            25,
            50,
            text="LOST CASTLE 2",
            fill=self.MUTED,
            font=("Segoe UI", 8, "bold"),
            anchor="nw",
            tags=("drag-region", "chrome"),
        )
        self.canvas.create_line(
            22, 72, 578, 72, fill="#3A424E", width=1, tags=("chrome",)
        )

        self.launch_button = self._draw_button(
            314, 17, 126, 40, "▶  启动游戏", "launch-button", accent=True
        )
        self.settings_button = self._draw_button(
            446, 17, 40, 40, "⚙", "settings-button", compact=True
        )
        self.topmost_button = self._draw_button(
            492, 17, 40, 40, "T", "topmost-button", compact=True
        )
        self._draw_button(538, 17, 26, 40, "—", "hide-button", compact=True)
        self._draw_button(568, 17, 26, 40, "×", "close-button", compact=True)

        self._bind_button("launch-button", self.launch_game)
        self._bind_button("settings-button", self.open_settings)
        self._bind_button("topmost-button", self.toggle_topmost)
        self._bind_button("hide-button", self.toggle_visible)
        self._bind_button("close-button", self.close)
        self._update_topmost_button_visual()
        self._rebuild_keys()

        self.status_text = self.canvas.create_text(
            24,
            333,
            text="拖动移动  ·  F8 显示/隐藏  ·  F9 鼠标穿透",
            fill=self.MUTED,
            font=("Microsoft YaHei UI", 9),
            anchor="w",
            tags=("drag-region", "chrome"),
        )
        self.running_text = self.canvas.create_text(
            576,
            333,
            text="● 就绪",
            fill="#7DDC9B",
            font=("Microsoft YaHei UI", 9, "bold"),
            anchor="e",
            tags=("drag-region", "chrome"),
        )
        self.resize_grip = self.canvas.create_text(
            586,
            self.current_height - 12,
            text="◢",
            fill=self.MUTED,
            font=("Segoe UI Symbol", 11),
            tags=("resize-grip", "control", "chrome"),
        )
        self.canvas.tag_bind("resize-grip", "<ButtonPress-1>", self._begin_resize)
        self.canvas.tag_bind("resize-grip", "<B1-Motion>", self._resize_window)
        self.canvas.tag_bind("resize-grip", "<ButtonRelease-1>", self._end_resize)
        self.canvas.tag_bind(
            "resize-grip", "<Enter>", lambda _event: self.canvas.configure(cursor="size_nw_se")
        )
        self.canvas.tag_bind(
            "resize-grip", "<Leave>", lambda _event: self.canvas.configure(cursor="")
        )
        self._update_status_text()

    def _draw_button(
        self,
        x: int,
        y: int,
        width: int,
        height: int,
        text: str,
        tag: str,
        *,
        accent: bool = False,
        compact: bool = False,
    ) -> tuple[int, int]:
        fill = "#332A13" if accent else "#181C22"
        outline = "#8E762B" if accent else "#343B46"
        text_color = "#FFE28A" if accent else self.TEXT
        shape = rounded_rectangle(
            self.canvas,
            x,
            y,
            x + width,
            y + height,
            10,
            fill=fill,
            outline=outline,
            width=1,
            tags=(tag, "control", "chrome"),
        )
        label = self.canvas.create_text(
            x + width / 2,
            y + height / 2,
            text=text,
            fill=text_color,
            font=("Microsoft YaHei UI", 9 if compact else 10, "bold"),
            tags=(tag, "control", "chrome"),
        )
        return shape, label

    def _bind_button(self, tag: str, command: Any) -> None:
        self.canvas.tag_bind(tag, "<Button-1>", lambda _event: command())
        self.canvas.tag_bind(tag, "<Enter>", lambda _event: self.canvas.configure(cursor="hand2"))
        self.canvas.tag_bind(tag, "<Leave>", lambda _event: self.canvas.configure(cursor=""))

    def _draw_key(
        self, key_id: str, x: int, y: int, width: int, height: int
    ) -> None:
        label = display_label(key_id)
        label_size = 18 if len(label) == 1 else 14 if len(label) <= 4 else 11
        shadow = rounded_rectangle(
            self.canvas,
            x,
            y + 4,
            x + width,
            y + height + 4,
            13,
            fill="#05070A",
            outline="",
            tags=("key-item", "drag-region"),
        )
        key = rounded_rectangle(
            self.canvas,
            x,
            y,
            x + width,
            y + height,
            13,
            fill=self.IDLE_KEY,
            outline=self.IDLE_OUTLINE,
            width=2,
            tags=("key-item", "drag-region"),
        )
        inner = rounded_rectangle(
            self.canvas,
            x + 5,
            y + 5,
            x + width - 5,
            y + height - 5,
            9,
            fill="",
            outline=self.INNER_OUTLINE,
            width=1,
            tags=("key-item", "drag-region"),
        )
        text = self.canvas.create_text(
            x + width / 2,
            y + height / 2 - 1,
            text=label,
            fill=self.KEY_TEXT,
            font=("Segoe UI", label_size, "bold"),
            tags=("key-item", "drag-region"),
        )
        self.key_items[key_id] = (shadow, key, inner, text)

    def _rebuild_keys(self) -> None:
        self.canvas.delete("key-item")
        self.key_items.clear()
        self.current_layout = self._layout_for_display()
        for key_id, (x, y, width, height) in self.current_layout.items():
            self._draw_key(key_id, x, y, width, height)

    def _apply_display_mode(self, *, save: bool = True) -> None:
        target_scale = self.ui_scale
        self._scale_canvas_contents(1.0)
        self.current_layout = self._layout_for_display()
        self.current_height = overlay_height(self.current_layout, key_only=self.key_only)
        x, y = self.root.winfo_x(), self.root.winfo_y()
        place_tk_window(self.root, WINDOW_WIDTH, self.current_height, x, y)
        self.canvas.configure(width=WINDOW_WIDTH, height=self.current_height)
        self.background_canvas.configure(width=WINDOW_WIDTH, height=self.current_height)
        self.canvas.itemconfigure("chrome", state="hidden" if self.key_only else "normal")
        footer_y = self.current_height - 32
        self.canvas.coords(self.status_text, 24, footer_y)
        self.canvas.coords(self.running_text, 576, footer_y)
        self.canvas.coords(self.resize_grip, 586, self.current_height - 12)
        self._rebuild_keys()
        self._redraw_background()
        self._scale_canvas_contents(target_scale)
        self._resize_windows_to_scale()
        if save:
            self._save_current_settings()

    def _build_context_menu(self) -> None:
        self.menu = tk.Menu(self.root, tearoff=False)
        self.menu.add_command(label="启动 Lost Castle 2", command=self.launch_game)
        self.menu.add_command(label="显示设置（F10）", command=self.open_settings)
        self.menu.add_command(label="宏设置", command=self.macro_feature.open_window)
        self.menu.add_command(label="切换纯净模式（F11）", command=self.toggle_clean_mode)
        self.menu.add_separator()
        self.menu.add_command(label="切换置顶", command=self.toggle_topmost)
        self.menu.add_command(label="切换鼠标穿透（F9）", command=self.toggle_click_through)
        self.menu.add_command(label="切换显示（F8）", command=self.toggle_visible)
        self.menu.add_command(label="恢复默认位置", command=self.reset_position)
        self.menu.add_command(label="重新定位游戏程序…", command=self.choose_game_path)
        self.menu.add_separator()
        self.menu.add_command(
            label="关闭按键显示" if self._on_request_close is not None else "退出",
            command=self.close,
        )

    def _show_context_menu(self, event: tk.Event[Any]) -> None:
        self.menu.tk_popup(event.x_root, event.y_root)

    def _begin_drag(self, event: tk.Event[Any]) -> None:
        surface = event.widget
        tags = surface.gettags("current") if isinstance(surface, tk.Canvas) else ()
        if "control" in tags:
            return
        if event.widget is self.background_canvas:
            self.root.lift(self.background_window)
        self.drag_origin = (
            event.x_root,
            event.y_root,
            self.root.winfo_x(),
            self.root.winfo_y(),
        )

    def _drag_window(self, event: tk.Event[Any]) -> None:
        if not self.drag_origin:
            return
        start_x, start_y, window_x, window_y = self.drag_origin
        x = window_x + event.x_root - start_x
        y = window_y + event.y_root - start_y
        move_tk_window_no_activate(self.root, x, y)
        if self.visible and self.show_background and self.background_opacity > 0:
            move_tk_window_no_activate(self.background_window, x, y)

    def _end_drag(self, _event: tk.Event[Any]) -> None:
        if self.drag_origin:
            self.drag_origin = None
            self.root.update_idletasks()
            self._sync_background_layer()
            self._save_current_settings()

    def _begin_resize(self, event: tk.Event[Any]) -> str:
        self.resize_origin = (event.x_root, event.y_root, self.ui_scale)
        return "break"

    def _resize_window(self, event: tk.Event[Any]) -> str:
        if self.resize_origin is None:
            return "break"
        start_x, start_y, start_scale = self.resize_origin
        delta_x = (event.x_root - start_x) / WINDOW_WIDTH
        delta_y = (event.y_root - start_y) / max(1, self.current_height)
        self._set_ui_scale(start_scale + max(delta_x, delta_y), save=False)
        return "break"

    def _end_resize(self, _event: tk.Event[Any]) -> str:
        if self.resize_origin is not None:
            self.resize_origin = None
            self._save_current_settings()
        return "break"

    def _set_key_visual(self, key_id: str, active: bool) -> None:
        if key_id not in self.key_items:
            return
        _shadow, key, inner, text = self.key_items[key_id]
        if active:
            self.canvas.itemconfigure(
                key,
                fill=self.ACTIVE,
                outline=self.ACTIVE_OUTLINE,
                width=max(2, round(3 * self.applied_scale)),
            )
            self.canvas.itemconfigure(text, fill=self.ACTIVE_TEXT)
            self.canvas.itemconfigure(
                inner,
                outline=self.ACTIVE_OUTLINE,
                width=max(1, round(1.5 * self.applied_scale)),
            )
        else:
            self.canvas.itemconfigure(
                key,
                fill=self.IDLE_KEY,
                outline=self.IDLE_OUTLINE,
                width=max(1, round(2 * self.applied_scale)),
            )
            self.canvas.itemconfigure(text, fill=self.KEY_TEXT)
            self.canvas.itemconfigure(
                inner,
                outline=self.INNER_OUTLINE,
                width=max(1, round(1.5 * self.applied_scale)),
            )

    def _demo_key_state(self, key_id: str, now: float) -> bool:
        if self.display_mode == "gamepad":
            sequence = (
                ("PAD_LS", "PAD_X"),
                ("PAD_LS", "PAD_A"),
                ("PAD_LB", "PAD_Y"),
                ("PAD_RT", "PAD_B"),
                ("PAD_UP", "PAD_MENU"),
            )
            return key_id in sequence[int((now - self.started_at) / 0.65) % len(sequence)]
        sequence = (
            ("W", "J"),
            ("W", "L"),
            ("A", "K"),
            ("D", "I"),
            ("S", "O", "SPACE"),
        )
        active = sequence[int((now - self.started_at) / 0.65) % len(sequence)]
        if key_id in active:
            return True
        return bool(self.selected_keys) and key_id == self.selected_keys[
            int((now - self.started_at) / 0.65) % len(self.selected_keys)
        ]

    def _tick(self) -> None:
        now = time.monotonic()
        gamepad_connected, gamepad_state = (
            read_gamepad_state() if self.display_mode == "gamepad" and not self.demo else (False, {})
        )
        for key_id in self._visible_input_ids():
            if self.demo:
                active = self._demo_key_state(key_id, now)
            elif self.display_mode == "gamepad":
                active = gamepad_state.get(key_id, False)
            else:
                active = is_key_down(KEY_DEFINITIONS[key_id][1])
            if active != self.key_state[key_id]:
                self.key_state[key_id] = active
                self._set_key_visual(key_id, active)

        if self.display_mode == "gamepad" and hasattr(self, "status_text"):
            if self.click_through:
                self._update_status_text()
            else:
                status = "手柄已连接" if (gamepad_connected or self.demo) else "等待手柄"
                self.canvas.itemconfigure(
                    self.status_text,
                    text=f"{status}  ·  拖动  ·  F8 隐藏  ·  F9 穿透  ·  F10 设置",
                    fill="#7DDC9B" if (gamepad_connected or self.demo) else self.MUTED,
                )

        self._poll_overlay_hotkeys()

        if now - self.last_process_check >= 1.5:
            self.last_process_check = now
            observed_pid = find_game_process_id()
            if observed_pid != self.game_process_id:
                self.game_process_id = observed_pid
                self.game_process_started_ns = (
                    _process_creation_time_ns(observed_pid)
                    if observed_pid is not None
                    else None
                )
            self._refresh_game_status()

        if now - self.last_layer_order_check >= 0.12:
            self.last_layer_order_check = now
            foreground_pid = foreground_process_id()
            foreground_changed = foreground_pid != self._last_foreground_process_id
            self._last_foreground_process_id = foreground_pid
            if should_reassert_overlay_topmost(
                visible=self.visible,
                always_on_top=self.always_on_top,
                game_process_id=self.game_process_id,
                foreground_process_id=foreground_pid,
            ) and (foreground_changed or now - self.last_topmost_reassert >= 0.75):
                self.last_topmost_reassert = now
                self._reassert_overlay_topmost_no_activate()
            else:
                self._ensure_layer_order()
        self.root.after(16, self._tick)

    def _poll_overlay_hotkeys(self) -> None:
        raw_map = getattr(self, "settings", {}).get("overlay_hotkeys")
        hotkeys = _normalize_overlay_hotkeys(raw_map)
        bindings = (
            ("F8", self.toggle_visible),
            ("F9", self.toggle_click_through),
            ("F10", self.open_settings),
            ("F11", self.toggle_clean_mode),
        )
        for name, command in bindings:
            spec = hotkeys.get(name, "")
            if not should_poll_overlay_hotkey(
                name, overlay_visible=bool(self.visible), hotkey_spec=spec
            ):
                # Keep edge state synced without firing commands when overlay is hidden.
                self.hotkey_state[name] = False
                continue
            active = is_overlay_hotkey_active(spec)
            if active and not self.hotkey_state.get(name, False):
                command()
            self.hotkey_state[name] = active

    def _poll_hotkey(self, name: str, vk_code: int, command: Any) -> None:
        if not self.visible:
            self.hotkey_state[name] = False
            return
        active = is_key_down(vk_code)
        if active and not self.hotkey_state[name]:
            command()
        self.hotkey_state[name] = active

    def _refresh_game_status(self) -> None:
        _shape, label = self.launch_button
        if self.game_process_id:
            self.canvas.itemconfigure(label, text="●  游戏运行中", fill="#A5F0BA")
            self.canvas.itemconfigure(self.running_text, text="● 已连接", fill="#7DDC9B")
        else:
            self.canvas.itemconfigure(label, text="▶  启动游戏", fill="#FFE28A")
            self.canvas.itemconfigure(self.running_text, text="● 就绪", fill="#7DDC9B")

    @staticmethod
    def _should_use_steam_launch(game_exe: Path | None) -> bool:
        if game_exe is None:
            return True
        resolved_exe = game_exe.resolve()
        steam_loc = steam_install_location()
        if steam_loc is not None:
            try:
                if resolved_exe.parent == steam_loc.resolve():
                    return True
            except OSError:
                pass
        try:
            if DEFAULT_GAME_EXE.is_file() and resolved_exe == DEFAULT_GAME_EXE.resolve():
                return True
        except OSError:
            pass
        for lib_dir in steam_library_game_dirs():
            try:
                if resolved_exe.parent == lib_dir.resolve():
                    return True
            except OSError:
                continue
        return False

    def launch_game(self) -> None:
        self._record_support_event("game_launch_requested")
        if self.game_process_id and focus_process_window(self.game_process_id):
            self._record_support_event("game_window_focused", pid=self.game_process_id)
            return
        if self.before_game_launch is not None and not self.before_game_launch():
            return
        game_exe = resolve_game_exe(self.settings.get("game_path"))
        if self._should_use_steam_launch(game_exe):
            try:
                os.startfile(f"steam://rungameid/{STEAM_APP_ID}")
                self._record_support_event("game_launch_dispatched", method="steam")
                self.canvas.itemconfigure(self.running_text, text="● 正在启动", fill="#FFD66B")
                return
            except OSError:
                pass
        if game_exe:
            try:
                subprocess.Popen([str(game_exe)], cwd=str(game_exe.parent))
                self._record_support_event("game_launch_dispatched", method="executable", path=str(game_exe))
                self.canvas.itemconfigure(self.running_text, text="● 正在启动", fill="#FFD66B")
                return
            except OSError as exc:
                self._record_support_event("game_launch_failed", error_type=type(exc).__name__, message=str(exc))
                messagebox.showerror(APP_NAME, f"无法启动游戏：\n{exc}")
                return
        if messagebox.askyesno(APP_NAME, "没有找到 LostCastle2.exe，是否现在手动定位？"):
            self.choose_game_path()

    def _record_support_event(self, event: str, **details: Any) -> None:
        sink = getattr(self, "support_event_sink", None)
        if sink is not None:
            sink(event, **details)

    def open_game_panel_hotkey(self, hotkey: str) -> bool:
        process_id = self.game_process_id or find_game_process_id()
        game_exe = resolve_game_exe(self.settings.get("game_path"))
        if process_id is None or game_exe is None:
            return False
        observed = _process_executable_path(process_id)
        if observed is None or str(observed).casefold() != str(game_exe).casefold():
            return False
        if not focus_process_window(process_id):
            return False
        time.sleep(0.08)
        try:
            send_hotkey(WindowsSendInputBackend("LostCastle2.exe"), hotkey)
        except WindowsInputError:
            return False
        return True

    def choose_game_path(self) -> None:
        path = filedialog.askopenfilename(
            title="选择 LostCastle2.exe",
            filetypes=(("Lost Castle 2", "LostCastle2.exe"), ("可执行文件", "*.exe")),
        )
        if not path:
            return
        if Path(path).name.casefold() != "lostcastle2.exe":
            messagebox.showwarning(APP_NAME, "请选择游戏目录中的 LostCastle2.exe。")
            return
        self.settings["game_path"] = path
        self._save_current_settings()

    def _settings_control_button(
        self,
        parent: tk.Misc,
        text: str,
        command: Any,
        *,
        accent: bool = False,
        width: int = 0,
        dpi: int | None = None,
        compact: bool = False,
    ) -> tk.Button:
        resolved_dpi = dpi if dpi is not None else window_dpi(parent)
        return ActionButton(
            parent,
            text,
            command,
            variant="primary" if accent else "secondary",
            compact=compact,
            dpi=resolved_dpi,
            width=width,
        )

    def _settings_checkbutton(
        self,
        parent: tk.Misc,
        text: str,
        variable: tk.BooleanVar,
        command: Any,
        *,
        dpi: int | None = None,
    ) -> tk.Frame:
        resolved_dpi = dpi if dpi is not None else window_dpi(parent)
        row = tk.Frame(parent, bg=UI_SURFACE)
        switch = ToggleSwitch(
            row,
            variable=variable,
            command=lambda _val: command(),
            dpi=resolved_dpi,
        )
        switch.pack(side="left", padx=(0, ui_px(8, resolved_dpi)))
        label = tk.Label(
            row,
            text=text,
            bg=UI_SURFACE,
            fg=UI_TEXT,
            anchor="w",
            cursor="hand2",
            font=font_spec("body", dpi=resolved_dpi),
        )
        label.pack(side="left", fill="x", expand=True)
        label.bind("<Button-1>", lambda _e: switch.toggle())
        return row

    def open_settings(self) -> None:
        if not self.is_visible_on_desktop():
            self.show_overlay()
        if self.settings_window is not None:
            try:
                self.settings_window.deiconify()
                self.settings_window.lift()
                self.settings_window.focus_force()
                return
            except tk.TclError:
                self.settings_window = None

        window = tk.Toplevel(self.root)
        self.settings_window = window
        dpi = window_dpi(self.root)
        self._settings_dpi = dpi
        configure_ttk_styles(window, dpi=dpi)
        window.title(os.environ.get("KEYVIEW_SETTINGS_TITLE", "按键显示设置"))
        window.overrideredirect(True)
        window.configure(bg=UI_BORDER_STRONG)
        window.attributes("-topmost", True)
        try:
            window.attributes("-toolwindow", True)
        except tk.TclError:
            pass
        width = min(ui_px(760, dpi), window.winfo_screenwidth() - 40)
        height = min(ui_px(780, dpi), window.winfo_screenheight() - 60)
        center_window_over(window, self.root, width, height)

        shell = tk.Frame(window, bg=UI_BG)
        shell.pack(fill="both", expand=True, padx=1, pady=1)

        # Warm-studio draggable header
        header = tk.Frame(
            shell,
            bg=UI_SURFACE,
            padx=ui_px(18, dpi),
            pady=ui_px(11, dpi),
        )
        header.pack(fill="x")
        title = tk.Label(
            header,
            text="按键显示设置",
            bg=UI_SURFACE,
            fg=UI_TEXT,
            font=font_spec("page_title", dpi=dpi),
        )
        title.pack(side="left")
        subtitle = StatusPill(
            header,
            f"KEY VIEW · v{APP_VERSION}",
            kind="accent",
            dpi=dpi,
        )
        subtitle.pack(side="left", padx=(ui_px(10, dpi), 0))
        close_button = ActionButton(
            header,
            "×",
            self._close_settings,
            variant="subtle",
            compact=True,
            dpi=dpi,
        )
        close_button.pack(side="right")
        tk.Frame(shell, bg=UI_BORDER, height=1).pack(fill="x")

        drag_state: dict[str, tuple[int, int, int, int] | None] = {"origin": None}

        def begin_drag(event: tk.Event[Any]) -> None:
            drag_state["origin"] = (
                event.x_root,
                event.y_root,
                window.winfo_x(),
                window.winfo_y(),
            )

        def drag(event: tk.Event[Any]) -> None:
            origin = drag_state["origin"]
            if origin is None:
                return
            start_x, start_y, window_x, window_y = origin
            next_x = window_x + event.x_root - start_x
            next_y = window_y + event.y_root - start_y
            move_tk_window_no_activate(window, next_x, next_y)

        for widget in (header, title, subtitle):
            widget.bind("<ButtonPress-1>", begin_drag)
            widget.bind("<B1-Motion>", drag)

        # Pinned footer reserved before expanding scroll body
        tk.Frame(shell, bg=UI_BORDER, height=1).pack(side="bottom", fill="x")
        footer = tk.Frame(
            shell,
            bg=UI_SURFACE,
            padx=ui_px(18, dpi),
            pady=ui_px(10, dpi),
        )
        footer.pack(side="bottom", fill="x")
        self.settings_status = tk.Label(
            footer,
            text="F8/F9/F10/F11 为悬浮窗快捷键，不占用按键显示列表。",
            bg=UI_SURFACE,
            fg=UI_MUTED,
            anchor="w",
            font=font_spec("caption", dpi=dpi),
        )
        self.settings_status.pack(side="left", fill="x", expand=True, padx=(0, ui_px(10, dpi)))
        self._settings_control_button(
            footer, "完成", self._close_settings, accent=True, dpi=dpi, compact=True
        ).pack(side="right")
        self._settings_control_button(
            footer, "宏设置", self.macro_feature.open_window, dpi=dpi, compact=True
        ).pack(side="right", padx=(0, ui_px(8, dpi)))

        body_host = tk.Frame(
            shell,
            bg=UI_BG,
            padx=ui_px(16, dpi),
            pady=ui_px(10, dpi),
        )
        body_host.pack(fill="both", expand=True)
        body_canvas = tk.Canvas(
            body_host,
            bg=UI_BG,
            highlightthickness=0,
            bd=0,
            yscrollincrement=24,
        )
        body_scrollbar = ttk.Scrollbar(
            body_host,
            orient="vertical",
            command=body_canvas.yview,
            style="Toolbox.Vertical.TScrollbar",
        )
        body_canvas.configure(yscrollcommand=body_scrollbar.set)
        body_scrollbar.pack(side="right", fill="y", padx=(ui_px(6, dpi), 0))
        body_canvas.pack(side="left", fill="both", expand=True)
        body = tk.Frame(body_canvas, bg=UI_BG)
        body_window = body_canvas.create_window(0, 0, anchor="nw", window=body)

        def sync_body_scrollregion(_event: tk.Event[Any] | None = None) -> None:
            body_canvas.configure(scrollregion=body_canvas.bbox("all"))

        def fit_body_width(event: tk.Event[Any]) -> None:
            body_canvas.itemconfigure(body_window, width=event.width)

        def scroll_body(event: tk.Event[Any]) -> str:
            if event.delta:
                body_canvas.yview_scroll(-int(event.delta / 120), "units")
            return "break"

        body.bind("<Configure>", sync_body_scrollregion)
        body_canvas.bind("<Configure>", fit_body_width)
        window.bind("<MouseWheel>", scroll_body)

        # Card 1: Appearance & Window (clean 2x2 ToggleSwitch grid + warm sliders)
        appearance_panel = RoundedPanel(
            body,
            fill=UI_SURFACE,
            outline=UI_BORDER,
            radius=ui_px(12, dpi),
            height=None,
            content_padx=ui_px(14, dpi),
            content_pady=ui_px(11, dpi),
        )
        appearance_panel.pack(fill="x", pady=(0, ui_px(10, dpi)))
        appearance = appearance_panel.content
        tk.Label(
            appearance,
            text="外观与窗口",
            bg=UI_SURFACE,
            fg=UI_ACCENT_SOFT_TEXT,
            anchor="w",
            font=font_spec("section", dpi=dpi),
        ).pack(fill="x", pady=(0, ui_px(8, dpi)))

        self.settings_vars = {
            "show_background": tk.BooleanVar(value=self.show_background),
            "key_only": tk.BooleanVar(value=self.key_only),
            "always_on_top": tk.BooleanVar(value=self.always_on_top),
            "click_through": tk.BooleanVar(value=self.click_through),
            "background_opacity": tk.DoubleVar(value=round(self.background_opacity * 100)),
            "ui_scale": tk.DoubleVar(value=round(self.ui_scale * 100)),
        }
        checks_grid = tk.Frame(appearance, bg=UI_SURFACE)
        checks_grid.pack(fill="x", pady=(0, ui_px(8, dpi)))
        checks_grid.columnconfigure(0, weight=1, uniform="kv_chk")
        checks_grid.columnconfigure(1, weight=1, uniform="kv_chk")
        checks = (
            ("显示背景", "show_background"),
            ("纯净模式", "key_only"),
            ("始终置顶", "always_on_top"),
            ("鼠标穿透", "click_through"),
        )
        for idx, (text, key) in enumerate(checks):
            self._settings_checkbutton(
                checks_grid,
                text,
                self.settings_vars[key],  # type: ignore[arg-type]
                self._apply_appearance_settings,
                dpi=dpi,
            ).grid(
                row=idx // 2,
                column=idx % 2,
                sticky="ew",
                padx=(0, ui_px(14, dpi)) if idx % 2 == 0 else (0, 0),
                pady=ui_px(4, dpi),
            )

        sliders = tk.Frame(appearance, bg=UI_SURFACE)
        sliders.pack(fill="x")
        sliders.columnconfigure(0, weight=1)
        sliders.columnconfigure(1, weight=0)

        tk.Label(
            sliders,
            text="背景透明度",
            bg=UI_SURFACE,
            fg=UI_TEXT,
            anchor="w",
            font=font_spec("body", dpi=dpi),
        ).grid(row=0, column=0, sticky="w", pady=(ui_px(4, dpi), 0))
        self.background_opacity_value = tk.Label(
            sliders,
            text=f"{round(self.background_opacity * 100)}%",
            bg=UI_SURFACE,
            fg=UI_ACCENT,
            anchor="e",
            font=font_spec("metric_sm", dpi=dpi),
        )
        self.background_opacity_value.grid(row=0, column=1, sticky="e", pady=(ui_px(4, dpi), 0))
        tk.Scale(
            sliders,
            from_=0,
            to=100,
            orient="horizontal",
            showvalue=False,
            resolution=1,
            variable=self.settings_vars["background_opacity"],
            command=self._on_background_opacity_change,
            bg=UI_SURFACE,
            fg=UI_TEXT,
            troughcolor=UI_BORDER,
            activebackground=UI_ACCENT,
            highlightthickness=0,
            bd=0,
            sliderlength=ui_px(18, dpi),
        ).grid(row=1, column=0, columnspan=2, sticky="ew", pady=(0, ui_px(4, dpi)))

        tk.Label(
            sliders,
            text="界面缩放",
            bg=UI_SURFACE,
            fg=UI_TEXT,
            anchor="w",
            font=font_spec("body", dpi=dpi),
        ).grid(row=2, column=0, sticky="w", pady=(ui_px(4, dpi), 0))
        self.ui_scale_value = tk.Label(
            sliders,
            text=f"{round(self.ui_scale * 100)}%",
            bg=UI_SURFACE,
            fg=UI_ACCENT,
            anchor="e",
            font=font_spec("metric_sm", dpi=dpi),
        )
        self.ui_scale_value.grid(row=2, column=1, sticky="e", pady=(ui_px(4, dpi), 0))
        tk.Scale(
            sliders,
            from_=60,
            to=180,
            orient="horizontal",
            showvalue=False,
            resolution=5,
            variable=self.settings_vars["ui_scale"],
            command=self._on_ui_scale_change,
            bg=UI_SURFACE,
            fg=UI_TEXT,
            troughcolor=UI_BORDER,
            activebackground=UI_ACCENT,
            highlightthickness=0,
            bd=0,
            sliderlength=ui_px(18, dpi),
        ).grid(row=3, column=0, columnspan=2, sticky="ew", pady=(0, ui_px(4, dpi)))

        tk.Label(
            appearance,
            text="背景可完全透明；纯净模式仅隐藏控件，不改变穿透（F11 返回，F9 穿透）。",
            bg=UI_SURFACE,
            fg=UI_MUTED,
            anchor="w",
            font=font_spec("caption", dpi=dpi),
        ).pack(fill="x", pady=(ui_px(2, dpi), 0))

        # Card 2: Key Color Presets
        theme_panel_wrap = RoundedPanel(
            body,
            fill=UI_SURFACE,
            outline=UI_BORDER,
            radius=ui_px(12, dpi),
            height=None,
            content_padx=ui_px(14, dpi),
            content_pady=ui_px(11, dpi),
        )
        theme_panel_wrap.pack(fill="x", pady=(0, ui_px(10, dpi)))
        theme_panel = theme_panel_wrap.content
        theme_header = tk.Frame(theme_panel, bg=UI_SURFACE)
        theme_header.pack(fill="x", pady=(0, ui_px(8, dpi)))
        tk.Label(
            theme_header,
            text="按键配色",
            bg=UI_SURFACE,
            fg=UI_ACCENT_SOFT_TEXT,
            font=font_spec("section", dpi=dpi),
        ).pack(side="left")
        tk.Label(
            theme_header,
            text="预设会同步调整按键、按下高亮与背景色",
            bg=UI_SURFACE,
            fg=UI_MUTED,
            font=font_spec("caption", dpi=dpi),
        ).pack(side="right")
        theme_buttons = tk.Frame(theme_panel, bg=UI_SURFACE)
        theme_buttons.pack(fill="x")
        self.theme_buttons.clear()
        for index, (preset_id, theme) in enumerate(COLOR_PRESETS.items()):
            button = tk.Button(
                theme_buttons,
                text=theme["name"],
                command=lambda current=preset_id: self._set_color_preset(current),
                bg=theme["idle"],
                fg=theme["key_text"],
                activebackground=theme["active"],
                activeforeground=theme["active_text"],
                relief="flat",
                bd=0,
                highlightthickness=2,
                highlightbackground=UI_BORDER,
                padx=ui_px(8, dpi),
                pady=ui_px(5, dpi),
                cursor="hand2",
                font=font_spec("caption_bold", dpi=dpi),
            )
            button.grid(
                row=index // 4,
                column=index % 4,
                sticky="ew",
                padx=(0 if index % 4 == 0 else ui_px(6, dpi), 0),
                pady=(0 if index < 4 else ui_px(6, dpi), 0),
            )
            self.theme_buttons[preset_id] = button
        ActionButton(
            theme_buttons,
            "随机抽取",
            self._randomize_color_preset,
            variant="soft",
            compact=True,
            dpi=dpi,
        ).grid(row=1, column=3, sticky="ew", padx=(ui_px(6, dpi), 0), pady=(ui_px(6, dpi), 0))
        for column in range(4):
            theme_buttons.grid_columnconfigure(column, weight=1, uniform="themes")

        # Card 3: Display Keys Matrix
        key_panel_wrap = RoundedPanel(
            body,
            fill=UI_SURFACE,
            outline=UI_BORDER,
            radius=ui_px(12, dpi),
            height=None,
            content_padx=ui_px(14, dpi),
            content_pady=ui_px(11, dpi),
        )
        key_panel_wrap.pack(fill="both", expand=True)
        key_panel = key_panel_wrap.content
        key_header = tk.Frame(key_panel, bg=UI_SURFACE)
        key_header.pack(fill="x", pady=(0, ui_px(8, dpi)))
        tk.Label(
            key_header,
            text="显示按键",
            bg=UI_SURFACE,
            fg=UI_ACCENT_SOFT_TEXT,
            font=font_spec("section", dpi=dpi),
        ).pack(side="left")
        self.selected_count_label = StatusPill(key_header, "", kind="neutral", dpi=dpi)
        self.selected_count_label.pack(side="right")

        presets = tk.Frame(key_panel, bg=UI_SURFACE)
        presets.pack(fill="x", pady=(0, ui_px(8, dpi)))
        self._settings_control_button(
            presets,
            "失落城堡2",
            lambda: self._apply_key_preset(LOST_CASTLE_KEYS),
            accent=True,
            dpi=dpi,
            compact=True,
        ).pack(side="left", padx=(0, ui_px(8, dpi)))
        self._settings_control_button(
            presets,
            "WASD 常用",
            lambda: self._apply_key_preset(WASD_KEYS),
            dpi=dpi,
            compact=True,
        ).pack(side="left", padx=(0, ui_px(8, dpi)))
        ActionButton(
            presets,
            "恢复默认",
            self._reset_visual_defaults,
            variant="subtle",
            compact=True,
            dpi=dpi,
        ).pack(side="left")

        keys_grid = tk.Frame(key_panel, bg=UI_SURFACE)
        keys_grid.pack(fill="both", expand=True)
        row_cursor = 0
        self.key_toggle_buttons.clear()
        key_font = font_spec("badge", dpi=dpi)
        for group_name, key_ids in KEY_GROUPS:
            tk.Label(
                keys_grid,
                text=group_name,
                bg=UI_SURFACE,
                fg=UI_MUTED,
                anchor="w",
                font=font_spec("caption_bold", dpi=dpi),
            ).grid(
                row=row_cursor,
                column=0,
                columnspan=10,
                sticky="w",
                pady=(ui_px(6, dpi), ui_px(3, dpi)),
            )
            row_cursor += 1
            for index, key_id in enumerate(key_ids):
                button = tk.Button(
                    keys_grid,
                    text=KEY_DEFINITIONS[key_id][0],
                    command=lambda current=key_id: self._toggle_key_selection(current),
                    relief="flat",
                    bd=0,
                    highlightthickness=1,
                    highlightbackground=UI_BORDER,
                    padx=ui_px(2, dpi),
                    pady=ui_px(4, dpi),
                    cursor="hand2",
                    font=key_font,
                )
                button.grid(
                    row=row_cursor + index // 10,
                    column=index % 10,
                    padx=2,
                    pady=2,
                    sticky="ew",
                )
                self.key_toggle_buttons[key_id] = button
            row_cursor += (len(key_ids) + 9) // 10
        for column in range(10):
            keys_grid.grid_columnconfigure(column, weight=1, uniform="kv_key")

        self._refresh_key_toggle_styles()
        self._refresh_theme_buttons()
        window.protocol("WM_DELETE_WINDOW", self._close_settings)
        window.bind("<Escape>", lambda _event: self._close_settings())
        window.after_idle(
            lambda: self._apply_toolwindow_style(window, click_through=False)
        )

    def _close_settings(self) -> None:
        if self.settings_window is None:
            return
        try:
            self.settings_window.destroy()
        except tk.TclError:
            pass
        self.settings_window = None
        self.settings_vars.clear()
        self.key_toggle_buttons.clear()
        self.theme_buttons.clear()

    def _on_background_opacity_change(self, value: str) -> None:
        self.background_opacity = min(1.0, max(0.0, float(value) / 100.0))
        if hasattr(self, "background_opacity_value"):
            self.background_opacity_value.configure(
                text=f"{round(self.background_opacity * 100)}%"
            )
        self._sync_background_layer()
        self._save_current_settings()

    def _on_ui_scale_change(self, value: str) -> None:
        self._set_ui_scale(float(value) / 100.0)

    def _set_color_preset(self, preset_id: str, *, save: bool = True) -> None:
        if preset_id not in COLOR_PRESETS:
            return
        self.color_preset = preset_id
        self._apply_theme_values()
        self.background_canvas.itemconfigure(
            "background-panel", fill=self.BG, outline=self.PANEL_OUTLINE
        )
        for key_id in self.key_items:
            self._set_key_visual(key_id, self.key_state.get(key_id, False))
        self._refresh_key_toggle_styles()
        self._refresh_theme_buttons()
        if save:
            self._save_current_settings()

    def _randomize_color_preset(self) -> None:
        choices = [key for key in COLOR_PRESETS if key != self.color_preset]
        self._set_color_preset(random.choice(choices or list(COLOR_PRESETS)))

    def _refresh_theme_buttons(self) -> None:
        for preset_id, button in self.theme_buttons.items():
            theme = COLOR_PRESETS[preset_id]
            selected = preset_id == self.color_preset
            button.configure(
                bg=theme["active"] if selected else theme["idle"],
                fg=theme["active_text"] if selected else theme["key_text"],
                highlightbackground=UI_ACCENT if selected else UI_BORDER,
                highlightthickness=2 if selected else 1,
            )

    def _apply_appearance_settings(self) -> None:
        if not self.settings_vars:
            return
        self.show_background = bool(self.settings_vars["show_background"].get())
        next_key_only = bool(self.settings_vars["key_only"].get())
        next_topmost = bool(self.settings_vars["always_on_top"].get())
        next_click_through = bool(self.settings_vars["click_through"].get())
        key_only_changed = next_key_only != self.key_only
        if next_topmost != self.always_on_top:
            self._set_topmost(next_topmost)
        if key_only_changed:
            self._set_clean_mode(next_key_only, save=False)
        elif next_click_through != self.click_through:
            self._set_click_through(next_click_through)
        if not key_only_changed:
            self._sync_background_layer()
        self._save_current_settings()

    def _toggle_key_selection(self, key_id: str) -> None:
        if key_id in self.selected_keys:
            if len(self.selected_keys) == 1:
                self.settings_status.configure(
                    text="至少保留一个显示按键。", fg=UI_RED
                )
                return
            self.selected_keys.remove(key_id)
        else:
            if len(self.selected_keys) >= MAX_DISPLAY_KEYS:
                self.settings_status.configure(
                    text=f"最多同时显示 {MAX_DISPLAY_KEYS} 个按键。", fg=UI_RED
                )
                return
            self.selected_keys.append(key_id)
        self.settings_status.configure(
            text="选择已实时应用；F8/F9/F10/F11 为悬浮窗快捷键。", fg=UI_MUTED
        )
        self._refresh_key_toggle_styles()
        self._apply_display_mode()

    def _apply_key_preset(self, keys: tuple[str, ...]) -> None:
        self.selected_keys = list(keys)
        self._refresh_key_toggle_styles()
        self._apply_display_mode()

    def _reset_visual_defaults(self) -> None:
        self.selected_keys = list(LOST_CASTLE_KEYS)
        self.show_background = True
        self.background_opacity = 0.88
        self.key_only = False
        self.display_mode = "keyboard"
        self._set_click_through(False)
        self._set_color_preset(DEFAULT_COLOR_PRESET, save=False)
        self._set_ui_scale(1.0, save=False)
        self.settings_vars["show_background"].set(True)
        self.settings_vars["key_only"].set(False)
        self.settings_vars["background_opacity"].set(88.0)
        self.settings_vars["ui_scale"].set(100.0)
        self._refresh_key_toggle_styles()
        self._apply_display_mode(save=False)
        self._sync_background_layer()
        self._save_current_settings()

    def _refresh_key_toggle_styles(self) -> None:
        selected = set(self.selected_keys)
        for key_id, button in self.key_toggle_buttons.items():
            active = key_id in selected
            button.configure(
                bg=UI_ACCENT if active else UI_SURFACE_ALT,
                fg=UI_ACCENT_TEXT if active else UI_TEXT,
                activebackground=UI_ACCENT_HOVER if active else UI_SIDEBAR_HOVER,
                activeforeground=UI_ACCENT_TEXT if active else UI_TEXT,
                highlightbackground=UI_ACCENT if active else UI_BORDER,
            )
        if hasattr(self, "selected_count_label"):
            self.selected_count_label.configure(
                text=f"已选择 {len(self.selected_keys)} / {MAX_DISPLAY_KEYS}"
            )

    def hide_overlay(self) -> None:
        if self.settings_window is not None:
            self._close_settings()
        self.background_window.withdraw()
        self.root.withdraw()
        self.visible = False

    def show_overlay(self) -> None:
        # This is deliberately an idempotent show operation.  Startup and
        # settings actions must never depend on a possibly stale toggle state.
        self.visible = True
        if hasattr(self, "hotkey_state"):
            self.hotkey_state = initial_hotkey_state()
        self.root.deiconify()
        self.root.update_idletasks()
        self.root.attributes("-topmost", self.always_on_top)
        self._apply_window_roles()
        self._show_native_overlay_no_activate()
        self._sync_background_layer()
        if self.always_on_top:
            self._reassert_overlay_topmost_no_activate()

    def toggle_visible(self) -> None:
        if self.is_visible_on_desktop():
            self.hide_overlay()
        else:
            self.show_overlay()

    def is_visible_on_desktop(self) -> bool:
        try:
            self.root.update_idletasks()
            hwnd = self._shell_hwnd(self.root)
            return bool(
                self.root.winfo_viewable()
                and user32.IsWindow(hwnd)
                and user32.IsWindowVisible(hwnd)
                and not user32.IsIconic(hwnd)
            )
        except tk.TclError:
            return False

    def _window_handle(self) -> int:
        return self._shell_hwnd(self.root)

    def _update_status_text(self) -> None:
        if self.click_through:
            text = "鼠标穿透已开启  ·  按 F9 解锁  ·  F8 显示/隐藏"
            color = "#FFD66B"
        else:
            topmost = "置顶中" if self.always_on_top else "自由窗口"
            text = f"拖动  ·  {topmost}  ·  F8 隐藏  ·  F9 穿透  ·  F10 设置  ·  F11 纯净"
            color = self.MUTED
        self.canvas.itemconfigure(self.status_text, text=text, fill=color)

    def _set_click_through(self, enabled: bool) -> None:
        self.click_through = bool(enabled)
        self._apply_toolwindow_style(self.root, click_through=self.click_through)
        self._apply_toolwindow_style(
            self.background_window,
            click_through=self.click_through,
            no_activate=self.click_through,
        )
        self._update_status_text()
        variable = self.settings_vars.get("click_through")
        if variable is not None:
            variable.set(self.click_through)

    def toggle_click_through(self) -> None:
        self._set_click_through(not self.click_through)

    def restore_interaction(self) -> None:
        if self.click_through:
            self._set_click_through(False)
        if self.key_only:
            self._set_clean_mode(False, save=False)
        if not self.is_visible_on_desktop():
            self.show_overlay()
        self.root.lift()
        self._sync_background_layer()
        self._save_current_settings()

    def _set_clean_mode(self, enabled: bool, *, save: bool = True) -> None:
        enabled = bool(enabled)
        if enabled == self.key_only:
            return
        self.key_only = enabled
        variable = self.settings_vars.get("key_only")
        if variable is not None:
            variable.set(self.key_only)
        self._apply_display_mode(save=save)

    def toggle_clean_mode(self) -> None:
        self._set_clean_mode(not self.key_only)

    def _apply_topmost_state(self) -> None:
        self.root.attributes("-topmost", self.always_on_top)
        self.background_window.attributes("-topmost", self.always_on_top)
        if self.settings_window is not None:
            self.settings_window.attributes("-topmost", True)
        self._sync_background_layer()

    def _update_topmost_button_visual(self) -> None:
        if not hasattr(self, "topmost_button"):
            return
        shape, text = self.topmost_button
        self.canvas.itemconfigure(
            shape,
            fill="#332A13" if self.always_on_top else "#181C22",
            outline="#8E762B" if self.always_on_top else "#343B46",
        )
        self.canvas.itemconfigure(
            text, fill="#FFE28A" if self.always_on_top else self.MUTED
        )

    def _set_topmost(self, enabled: bool) -> None:
        self.always_on_top = bool(enabled)
        self._apply_topmost_state()
        self._update_topmost_button_visual()
        self._update_status_text()
        variable = self.settings_vars.get("always_on_top")
        if variable is not None:
            variable.set(self.always_on_top)
        self._save_current_settings()

    def toggle_topmost(self) -> None:
        self._set_topmost(not self.always_on_top)

    def reset_position(self) -> None:
        screen_w = self.root.winfo_screenwidth()
        screen_h = self.root.winfo_screenheight()
        scaled_width, scaled_height = self._scaled_dimensions()
        work_area = nearest_monitor_work_area(
            self.root.winfo_x(),
            self.root.winfo_y(),
            scaled_width,
            scaled_height,
            fallback_width=screen_w,
            fallback_height=screen_h,
        )
        left, top, right, _bottom = work_area
        x = left + max(0, (right - left - scaled_width) // 2)
        x, y = clamp_window_position(
            x,
            top + 90,
            scaled_width,
            scaled_height,
            work_area,
        )
        place_tk_window(self.root, scaled_width, scaled_height, x, y)
        self._sync_background_layer()
        self._save_current_settings()

    def _save_current_settings(self) -> None:
        self.settings.update(
            {
                "x": self.root.winfo_x(),
                "y": self.root.winfo_y(),
                "background_opacity": self.background_opacity,
                "show_background": self.show_background,
                "key_only": self.key_only,
                "selected_keys": self.selected_keys,
                "input_display_mode": self.display_mode,
                "color_preset": self.color_preset,
                "ui_scale": self.ui_scale,
                "toolbox_width": self.toolbox_width,
                "toolbox_height": self.toolbox_height,
                "toolbox_ui_scale": self.toolbox_ui_scale,
                "hud_ui_scale": self.hud_ui_scale,
                "always_on_top": self.always_on_top,
            }
        )
        try:
            save_settings(self.settings)
        except OSError:
            pass

    def close(self) -> None:
        if self._on_request_close is not None:
            self._on_request_close()
            return
        self.shutdown()

    def shutdown(self) -> None:
        self._save_current_settings()
        if self._owns_macro_feature:
            self.macro_feature.close()
        if self.settings_window is not None:
            self.settings_window.destroy()
        self.background_window.destroy()
        self.root.destroy()


def _focus_existing_toolbox_window() -> bool:
    for title in (
        f"{APP_NAME}  v{APP_VERSION}",
        APP_NAME,
        os.environ.get("KEYVIEW_WINDOW_TITLE", ""),
    ):
        if not title:
            continue
        hwnd = user32.FindWindowW(None, title)
        if hwnd and user32.IsWindow(hwnd):
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
            user32.SetForegroundWindow(hwnd)
            return True
    return False


def ensure_single_instance() -> int | None:
    mutex_name = os.environ.get(
        "KEYVIEW_INSTANCE_MUTEX", "Local\\LostCastle2KeyView-SingleInstance"
    )
    ctypes.set_last_error(0)
    handle = kernel32.CreateMutexW(None, False, mutex_name)
    last_error = ctypes.get_last_error()
    if not handle:
        user32.MessageBoxW(
            None,
            f"无法创建单实例互斥锁（错误码 {last_error}），请尝试重新启动或检查系统权限。",
            APP_NAME,
            0x10,
        )
        return None
    if last_error == 183:
        if not _focus_existing_toolbox_window():
            user32.MessageBoxW(None, "失落城堡 2 工具箱已经在运行。", APP_NAME, 0x40)
        kernel32.CloseHandle(handle)
        return None
    return int(handle)


def parse_window_size(value: str) -> tuple[int, int]:
    try:
        width_text, height_text = value.lower().split("x", 1)
        width, height = int(width_text), int(height_text)
    except (ValueError, AttributeError) as exception:
        raise argparse.ArgumentTypeError("窗口尺寸必须使用 WIDTHxHEIGHT") from exception
    if width < 640 or height < 480:
        raise argparse.ArgumentTypeError("窗口尺寸至少为 640x480")
    return width, height


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=APP_NAME)
    parser.add_argument("--demo", action="store_true", help="循环演示按键高亮")
    parser.add_argument("--demo-features", action="store_true", help="演示队伍与配装样例，不连接或修改游戏")
    parser.add_argument("--show-settings", action="store_true", help="启动后打开设置")
    parser.add_argument("--show-macros", action="store_true", help="启动后打开宏设置")
    parser.add_argument("--show-keyboard", action="store_true", help="启动后同时显示按键悬浮窗")
    parser.add_argument(
        "--show-page",
        choices=("home", "team", "enhancement", "loadout", "combat", "keyboard", "macro", "mods", "settings"),
        default="home",
        help="开发验证：主窗口直接打开指定页面",
    )
    hud_startup = parser.add_mutually_exclusive_group()
    hud_startup.add_argument(
        "--show-combat-hud",
        dest="show_combat_hud",
        action="store_true",
        default=True,
        help="启动后直接打开战斗 HUD（默认）",
    )
    hud_startup.add_argument(
        "--hide-combat-hud-on-start",
        dest="show_combat_hud",
        action="store_false",
        help="启动时不自动打开战斗 HUD",
    )
    parser.add_argument(
        "--demo-large-values",
        action="store_true",
        help="开发验证：演示千万级战斗数值的字号适配",
    )
    parser.add_argument(
        "--demo-scenario",
        default="MudSwamp",
        help="开发验证：战斗演示使用的游戏 Scenario 枚举名",
    )
    parser.add_argument(
        "--demo-room-index",
        type=int,
        default=4,
        choices=range(0, 102),
        metavar="0..101",
        help="开发验证：战斗演示使用的区域序号",
    )
    parser.add_argument(
        "--demo-party-size",
        type=int,
        default=1,
        choices=range(1, 17),
        metavar="1..16",
        help="开发验证：战斗演示显示的玩家数量",
    )
    parser.add_argument(
        "--demo-local-player-slot",
        type=int,
        default=0,
        choices=range(0, 16),
        metavar="0..15",
        help="开发验证：把指定槽位标为本机玩家，用于客机 UI 验证",
    )
    parser.add_argument("--demo-degraded", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--qa-team-scroll", type=float, help=argparse.SUPPRESS)
    parser.add_argument(
        "--window-size",
        type=parse_window_size,
        help="开发验证：主窗口尺寸，例如 780x560",
    )
    parser.add_argument(
        "--tk-scaling",
        type=float,
        help="开发验证：设置 Tk 字体/控件缩放",
    )
    parser.add_argument("--start-hidden", action="store_true", help="兼容旧版；按键悬浮窗默认隐藏")
    parser.add_argument("--exit-after", type=float, default=0.0, help="若干秒后自动退出")
    parser.add_argument(
        "--qa-open-mod-import", action="store_true", help=argparse.SUPPRESS
    )
    parser.add_argument("--qa-select-mod", help=argparse.SUPPRESS)
    parser.add_argument("--qa-ui-receipt", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--qa-ui-screenshot", type=Path, help=argparse.SUPPRESS)
    parser.add_argument(
        "--qa-ui-window",
        choices=("main", "hud", "keyboard", "team-mini"),
        default="main",
        help=argparse.SUPPRESS,
    )
    parser.add_argument("--self-test", action="store_true", help="运行无界面结构检查")
    parser.add_argument("--export-diagnostics", action="store_true", help="不打开主窗口，收集支持诊断")
    parser.add_argument("--diagnostics-output", type=Path, help="支持诊断的保存目录")
    args = parser.parse_args(argv)
    if bool(args.qa_ui_receipt) != bool(args.qa_ui_screenshot):
        parser.error("--qa-ui-receipt and --qa-ui-screenshot must be used together")
    if args.demo_local_player_slot >= args.demo_party_size:
        parser.error("--demo-local-player-slot must be lower than --demo-party-size")
    if args.qa_team_scroll is not None and not 0.0 <= args.qa_team_scroll <= 1.0:
        parser.error("--qa-team-scroll must be between 0 and 1")
    return args


def self_test() -> int:
    build_profile = load_build_profile(RESOURCE_DIR)
    assert set(LOST_CASTLE_KEYS) == set(DEFAULT_KEY_LAYOUT)
    assert len({definition[1] for definition in KEY_DEFINITIONS.values()}) == len(
        KEY_DEFINITIONS
    )
    for key_only in (False, True):
        layout = layout_for_keys(LOST_CASTLE_KEYS, key_only=key_only)
        height = overlay_height(layout, key_only=key_only)
        for x, y, width, key_height in layout.values():
            assert x >= 0 and y >= 0
            assert x + width <= WINDOW_WIDTH
            assert y + key_height <= height
        pad_layout = gamepad_layout(key_only=key_only)
        pad_height = overlay_height(pad_layout, key_only=key_only)
        assert set(pad_layout) == set(GAMEPAD_LABELS)
        for x, y, width, key_height in pad_layout.values():
            assert x >= 0 and y >= 0
            assert x + width <= WINDOW_WIDTH
            assert y + key_height <= pad_height
    game_exe = resolve_game_exe(DEFAULT_GAME_EXE)
    runtime_manifest = RESOURCE_DIR / "assets" / "lc2_runtime_manifest.json"
    validate_packaged_build_profile(build_profile, runtime_manifest)
    runtime_bundle = RESOURCE_DIR / "third_party" / "lc2_runtime"
    if runtime_bundle.is_dir():
        RuntimeSetupManager(
            runtime_manifest,
            runtime_bundle,
            game_exe_provider=lambda: None,
        ).verify_bundle()
        runtime_bundle_status = "verified"
    else:
        # Third-party binaries are deliberately absent from a clean source
        # checkout. Keep CI useful without weakening packaged/local builds:
        # a partially present bundle still takes the strict branch above.
        manifest = json.loads(runtime_manifest.read_text(encoding="utf-8-sig"))
        assert manifest.get("schema_version") == 1
        assert manifest.get("runtime_file_count") == len(
            manifest.get("runtime_files") or []
        )
        assert (manifest.get("bridge") or {}).get("filename") == "LC2CombatBridge.dll"
        runtime_bundle_status = "not_present_source_checkout"
    print(
        json.dumps(
            {
                "app": APP_NAME,
                "version": APP_VERSION,
                "available_key_count": len(KEY_DEFINITIONS),
                "default_key_count": len(LOST_CASTLE_KEYS),
                "game_exe_found": game_exe is not None,
                "runtime_bundle": runtime_bundle_status,
                "build_profile": build_profile.profile_id,
                "combat_diagnostics": build_profile.combat_diagnostics_available,
                "candidate_revision": build_profile.candidate_revision,
            },
            ensure_ascii=False,
        )
    )
    return 0


def ensure_runtime_for_action(
    root: tk.Misc, runtime_setup: RuntimeSetupManager, support_exporter: SupportDiagnostics
) -> bool:
    try:
        status = runtime_setup.status()
    except (RuntimeSetupError, OSError) as error:
        messagebox.showerror(APP_NAME, f"暂时无法核对运行环境。\n\n{error}", parent=root)
        return False
    support_exporter.record_event("runtime_status", state=status.state, detail=status.detail)
    if status.ready:
        return True
    if status.state == "game_not_configured":
        messagebox.showerror(
            APP_NAME,
            "没有找到 LostCastle2.exe，请先在设置中定位游戏程序。",
            parent=root,
        )
        return False
    replace_existing = runtime_setup.needs_framework_update()
    component_update = status.state in {"bridge_update", "features_update", "needs_configuration"}
    setup_title = "更新运行环境" if replace_existing else "更新工具箱组件" if component_update else "首次初始化"
    if replace_existing:
        setup_message = (
            "检测到游戏目录中已存在其他版本的 BepInEx 运行环境。\n\n"
            "工具箱会先将原运行库完整备份至 config/runtime_backups，"
            "再更新为配套版本，并保留你已安装的全部 MOD 与插件配置。\n\n"
            "请先完全关闭游戏。是否备份并更新运行环境？"
        )
    elif component_update:
        setup_message = (
            "将更新工具箱的战斗与配装组件，保留现有 MOD 和配置。\n\n"
            "配装助手默认可查看，更换装备仍需手动确认；队伍状态默认关闭。\n\n"
            "请先完全关闭游戏。是否现在更新？"
        )
    else:
        setup_message = (
            "战斗 HUD 和 DLL MOD 需要先初始化游戏运行环境。\n\n"
            "盒子会安装配套 BepInEx、战斗 HUD Bridge 和工具箱功能组件。"
            "配装助手默认可查看，更换装备仍需手动确认；"
            "不会自动安装或启用任何社区 MOD，也会默认关闭调试控制台。\n\n"
            "是否现在一键初始化？"
        )
    if not messagebox.askyesno(
        setup_title,
        setup_message,
        parent=root,
    ):
        support_exporter.record_event("runtime_initialization_cancelled")
        return False
    progress: tk.Toplevel | None = None
    try:
        support_exporter.record_event(
            "runtime_initialization_begin", automatic_framework_update=replace_existing
        )
        setup_results: queue.Queue[Exception | None] = queue.Queue()
        progress = tk.Toplevel(root)
        progress.title(setup_title)
        progress.transient(root)
        progress.resizable(False, False)
        progress.protocol("WM_DELETE_WINDOW", lambda: None)
        tk.Label(progress, text="正在更新，请稍候…", font=("Microsoft YaHei UI", 12, "bold"), padx=24, pady=14).pack()
        tk.Label(progress, text="正在备份与核对文件，请保持游戏关闭。", font=("Microsoft YaHei UI", 9), padx=24, pady=8).pack()
        bar = ttk.Progressbar(progress, mode="indeterminate", length=300)
        bar.pack(padx=24, pady=(4, 18))
        bar.start(12)
        try:
            progress.update_idletasks()
            progress.grab_set()
        except tk.TclError:
            pass
        finished = tk.BooleanVar(root, value=False)
        def install_runtime_worker() -> None:
            try:
                runtime_setup.install(replace_existing=replace_existing)
            except Exception as error:
                setup_results.put(error)
            else:
                setup_results.put(None)
        def poll_runtime_result() -> None:
            if not setup_results.empty():
                finished.set(True)
            else:
                root.after(100, poll_runtime_result)
        threading.Thread(target=install_runtime_worker, name="LC2RuntimeUpdate", daemon=True).start()
        root.after(100, poll_runtime_result)
        root.wait_variable(finished)
        setup_error = setup_results.get_nowait()
        if setup_error is not None:
            raise setup_error
    except RuntimeSetupGameRunning as error:
        support_exporter.record_event("runtime_initialization_failed", error_type=type(error).__name__, message=str(error))
        messagebox.showerror(APP_NAME, str(error), parent=root)
        return False
    except RuntimeSetupConflict as error:
        support_exporter.record_event("runtime_initialization_failed", error_type=type(error).__name__, message=str(error))
        messagebox.showerror(
            APP_NAME,
            f"运行环境暂时无法更新。\n\n{error}",
            parent=root,
        )
        return False
    except (RuntimeSetupError, OSError) as error:
        support_exporter.record_event("runtime_initialization_failed", error_type=type(error).__name__, message=str(error))
        messagebox.showerror(
            APP_NAME,
            f"初始化失败，游戏尚未启动。\n\n{error}",
            parent=root,
        )
        return False
    finally:
        if progress is not None:
            try:
                progress.grab_release()
            except tk.TclError:
                pass
            try:
                progress.destroy()
            except tk.TclError:
                pass
    support_exporter.record_event("runtime_initialization_complete")
    messagebox.showinfo(
        "初始化完成",
        "HUD / MOD 运行环境已就绪。首次启动游戏会生成兼容文件，可能比平时稍慢。",
        parent=root,
    )
    return True


def main(argv: list[str] | None = None, *, support_exporter: SupportDiagnostics | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    if args.self_test or args.export_diagnostics:
        reconfigure = getattr(sys.stdout, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8")
    if args.self_test:
        return self_test()
    if support_exporter is None:
        support_exporter = SupportDiagnostics(APP_DIR, RESOURCE_DIR, CONFIG_DIR, app_version=APP_VERSION)
    support_exporter.game_exe_provider = lambda: resolve_game_exe(load_settings(CONFIG_FILE).get("game_path"))
    if args.diagnostics_output is not None:
        support_exporter.output_directory = args.diagnostics_output
    if args.export_diagnostics:
        result = support_exporter.export()
        if sys.stdout is not None:
            print(str(result.path))
        else:
            messagebox.showinfo("诊断已导出", f"诊断包已保存：\n{result.path}\n\n请私发维护者。")
        return 2 if result.partial else 0
    support_exporter.record_event("application_start", version=APP_VERSION, demo=bool(args.demo), frozen=bool(getattr(sys, "frozen", False)))
    build_profile = load_build_profile()
    validate_packaged_build_profile(
        build_profile,
        RESOURCE_DIR / "assets" / "lc2_runtime_manifest.json",
    )
    enable_dpi_awareness()
    enable_windows_app_identity()
    mutex = ensure_single_instance()
    if mutex is None:
        return 0
    root = tk.Tk()

    def report_callback_exception(error_type: type[BaseException], error: BaseException, tb: Any) -> None:
        support_exporter.record_event(
            "ui_callback_failed", error_type=error_type.__name__, message=str(error),
            traceback="".join(traceback.format_exception(error_type, error, tb)),
        )
        traceback.print_exception(error_type, error, tb)

    root.report_callback_exception = report_callback_exception
    apply_app_window_icon(root)
    root.withdraw()
    if args.tk_scaling is not None:
        root.tk.call("tk", "scaling", max(0.75, min(2.5, args.tk_scaling)))
    macro_feature = MacroFeature(root, CONFIG_DIR)
    keyboard_root = tk.Toplevel(root)
    keyboard_app: KeyViewApp
    keyboard_app = KeyViewApp(
        keyboard_root,
        demo=args.demo,
        macro_feature=macro_feature,
        on_request_close=lambda: keyboard_app.hide_overlay(),
    )
    keyboard_app.hide_overlay()
    keyboard_app.support_event_sink = support_exporter.record_event
    support_exporter.game_exe_provider = lambda: resolve_game_exe(keyboard_app.settings.get("game_path"))
    builtin_mod_catalog = ModCatalog.from_file(
        RESOURCE_DIR / "assets" / "mod_catalog.json"
    )
    community_mod_catalog = ModCatalog.from_file(
        RESOURCE_DIR / "assets" / "community_mod_catalog.json"
    )
    mod_inspector = ModPackageInspector(
        RESOURCE_DIR / "third_party" / "7zip" / "7z.exe"
    )
    user_mod_registry = UserModRegistry(CONFIG_DIR / "user_mods", mod_inspector)
    base_entries = builtin_mod_catalog.entries + community_mod_catalog.entries
    reserved_mod_ids = {entry.mod_id for entry in base_entries}
    user_mod_catalog = None
    user_mod_sources: dict[str, Path] = {}
    try:
        user_mod_catalog, user_mod_sources = user_mod_registry.load(
            reserved_ids=reserved_mod_ids
        )
    except Exception as error:
        warning = f"自有 MOD 目录读取异常，已跳过：{error}"
        keyboard_app.startup_warnings.append(warning)
        support_exporter.record_event(
            "user_mod_registry_load_failed",
            error_type=type(error).__name__,
            message=str(error),
        )
    for warning in getattr(user_mod_registry, "last_load_warnings", ()):
        keyboard_app.startup_warnings.append(str(warning))
        support_exporter.record_event("user_mod_registry_warning", message=str(warning))
    mod_entries = list(base_entries)
    seen_mod_ids = set(reserved_mod_ids)
    if user_mod_catalog is not None:
        for entry in user_mod_catalog.entries:
            if entry.mod_id in seen_mod_ids:
                warning = f"已跳过重复 ID 的自有 MOD：{entry.mod_id}"
                keyboard_app.startup_warnings.append(warning)
                support_exporter.record_event("user_mod_id_skipped", mod_id=entry.mod_id)
                continue
            seen_mod_ids.add(entry.mod_id)
            mod_entries.append(entry)
    mod_manager = ModManager(
        ModCatalog(tuple(mod_entries)),
        CONFIG_DIR / "managed_mods",
        RESOURCE_DIR / "third_party",
        game_exe_provider=lambda: resolve_game_exe(
            keyboard_app.settings.get("game_path")
        ),
        source_overrides=user_mod_sources,
        game_running_provider=is_exact_game_process_running,
    )
    runtime_setup = RuntimeSetupManager(
        RESOURCE_DIR / "assets" / "lc2_runtime_manifest.json",
        RESOURCE_DIR / "third_party" / "lc2_runtime",
        game_exe_provider=lambda: resolve_game_exe(
            keyboard_app.settings.get("game_path")
        ),
        game_running_provider=is_exact_game_process_running,
        backup_root=CONFIG_DIR / "runtime_backups",
    )
    runtime_doctor = RuntimeDoctor(
        runtime_setup,
        backup_root=CONFIG_DIR / "runtime_backups",
        game_running_provider=is_exact_game_process_running,
    )
    keyboard_app.runtime_doctor = runtime_doctor

    def ensure_game_runtime() -> bool:
        return ensure_runtime_for_action(root, runtime_setup, support_exporter)

    def current_game_is_running() -> bool:
        game_exe = resolve_game_exe(keyboard_app.settings.get("game_path"))
        if game_exe is None:
            return False
        return is_exact_game_process_running(game_exe)

    keyboard_app.before_game_launch = ensure_game_runtime
    registry = SourceRegistry.from_file(
        RESOURCE_DIR / "assets" / "combat_sources.json"
    )
    scenario_registry = ScenarioRegistry.from_file(
        RESOURCE_DIR / "assets" / "game_locations.json"
    )
    combat_aggregator = CombatAggregator(
        registry=registry,
        scenario_registry=scenario_registry,
    )
    combat_diagnostics: CombatDiagnosticsController | None = None
    if build_profile.combat_diagnostics_available:
        diagnostics_root = Path(
            os.environ.get(
                "KEYVIEW_DIAGNOSTICS_DIR",
                APP_DIR / "exports" / "对局诊断",
            )
        )

        def persist_diagnostics_enabled(enabled: bool) -> None:
            keyboard_app.settings["candidate_diagnostics_enabled"] = bool(enabled)
            try:
                save_settings(keyboard_app.settings)
            except OSError as exc:
                support_exporter.record_event(
                    "settings_save_failed",
                    error_type=type(exc).__name__,
                    message=str(exc),
                )

        combat_diagnostics = CombatDiagnosticsController(
            CombatMatchArchiver(
                diagnostics_root,
                app_version=APP_VERSION,
                snapshot_provider=combat_aggregator.snapshot,
            ),
            enabled=bool(keyboard_app.settings.get("candidate_diagnostics_enabled", True))
            and build_profile.default_recording_enabled,
            on_enabled_changed=persist_diagnostics_enabled,
        )
    combat_client: CombatBridgeClient | None = None
    combat_pump: CombatEventPump | None = None
    if args.demo or args.demo_large_values:
        seed_demo_combat(
            combat_aggregator,
            scale=1000 if args.demo_large_values else 1,
            scenario_id=args.demo_scenario,
            room_index=args.demo_room_index,
            party_size=args.demo_party_size,
            local_player_slot=args.demo_local_player_slot,
            diagnostic_warning=(
                "damage_snapshot_missing" if args.demo_degraded else None
            ),
        )
    else:
        combat_inbox = CombatInbox()
        combat_pump = CombatEventPump(
            combat_inbox,
            CombatEventValidator.from_file(
                RESOURCE_DIR / "contracts" / "combat_event.schema.json"
            ),
            combat_aggregator,
            event_batch_sink=combat_diagnostics.record_events
            if combat_diagnostics is not None
            else None,
            diagnostic_sink=support_exporter.record_event,
            event_batch_context=combat_diagnostics.capture_batch
            if combat_diagnostics is not None else None,
            game_running_provider=current_game_is_running,
        )
        combat_client = CombatBridgeClient(
            combat_inbox,
            game_running_provider=current_game_is_running,
        )
    shell: ToolboxShell | None = None
    closing = False

    def close_all() -> None:
        support_exporter.record_event("application_exit")
        nonlocal closing
        if closing:
            return
        closing = True
        if combat_client is not None:
            combat_client.stop()
        if combat_pump is not None:
            if combat_pump.stop():
                combat_pump.drain()
            else:
                support_exporter.record_event("combat_consumer_stop_timeout")
        if combat_diagnostics is not None:
            combat_diagnostics.checkpoint()
        if shell is not None:
            shell.close()
        keyboard_app.shutdown()
        macro_feature.close()
        try:
            root.destroy()
        except tk.TclError:
            pass

    def keyboard_preview() -> list[tuple[str, str, tuple[int, int, int, int]]]:
        return [
            (key_id, display_label(key_id), geometry)
            for key_id, geometry in keyboard_app.current_layout.items()
        ]

    support_directory = APP_DIR / "赞助与投喂"
    if not support_directory.is_dir():
        support_directory = RESOURCE_DIR / "package_assets" / "赞助与投喂"

    shell_kwargs: dict[str, Any] = {
        "keyboard": keyboard_app,
        "macro_feature": macro_feature,
        "mod_manager": mod_manager,
        "mod_inspector": mod_inspector,
        "user_mod_registry": user_mod_registry,
        "mod_inbox": Path(
            os.environ.get("KEYVIEW_MOD_INBOX_DIR", APP_DIR / "用户MOD")
        ),
        "support_directory": support_directory,
        "support_exporter": support_exporter,
        "combat_aggregator": combat_aggregator,
        "combat_event_pump": combat_pump,
        "combat_diagnostics": combat_diagnostics,
        "keyboard_preview_provider": keyboard_preview,
        "launch_game": keyboard_app.launch_game,
        "ensure_game_runtime": ensure_game_runtime,
        "choose_game_path": keyboard_app.choose_game_path,
        "close_command": close_all,
        "app_version": (
            f"{APP_VERSION}-r{build_profile.candidate_revision} 内测"
            if build_profile.candidate_revision is not None
            else APP_VERSION
        ),
        "persist_window_geometry": args.window_size is None,
        "game_features": (
            DemoGameFeatureService()
            if args.demo and args.demo_features
            else GameFeatureService(
                lambda: resolve_game_exe(keyboard_app.settings.get("game_path")),
                presets_path=CONFIG_DIR / "loadout_presets.json",
                game_running_provider=is_any_game_process_running,
            )
        ),
        "display_dpi_override": (
            round(args.tk_scaling * 72) if args.tk_scaling is not None else None
        ),
    }
    shell_params = inspect.signature(ToolboxShell.__init__).parameters
    if "runtime_doctor" in shell_params:
        shell_kwargs["runtime_doctor"] = runtime_doctor
    if "runtime_setup" in shell_params:
        shell_kwargs["runtime_setup"] = runtime_setup
    shell = ToolboxShell(root, **shell_kwargs)
    shell.runtime_doctor = runtime_doctor
    shell.runtime_setup = runtime_setup
    if combat_pump is not None:
        combat_pump.start()
    if combat_client is not None:
        combat_client.start()
    if args.window_size is not None:
        root.geometry(f"{args.window_size[0]}x{args.window_size[1]}")
    root.deiconify()
    shell.show_page(args.show_page)
    if args.qa_team_scroll is not None:
        def scroll_qa_team_panel() -> None:
            if shell.combat_team_canvas is not None:
                shell.combat_team_canvas.xview_moveto(args.qa_team_scroll)

        root.after(700, scroll_qa_team_panel)
    if args.qa_select_mod:
        def select_qa_mod() -> None:
            try:
                mod_id = shell.mod_manager.descriptor(args.qa_select_mod).mod_id
            except ModManagerError:
                return
            shell.mod_selected_id = mod_id
            shell._populate_mod_tree()

        root.after(350, select_qa_mod)
    if args.qa_open_mod_import:
        root.after(300, shell._add_user_mod)
    if args.show_settings:
        root.after(250, lambda: (shell.show_page("keyboard"), keyboard_app.open_settings()))
    if args.show_macros:
        root.after(250, lambda: (shell.show_page("macro"), macro_feature.open_window()))
    if args.show_keyboard and not args.start_hidden:
        root.after(250, keyboard_app.show_overlay)
    if args.show_combat_hud:
        root.after(250, shell.hud.show)
    if args.qa_ui_receipt is not None and args.qa_ui_screenshot is not None:
        qa_started_ns: int | None = None
        qa_state = {"attempts": 0}

        def selected_qa_window() -> tk.Misc | None:
            if args.qa_ui_window == "team-mini":
                return shell.team_mini.window
            if args.qa_ui_window == "hud":
                return shell.hud.window
            if args.qa_ui_window == "keyboard":
                return keyboard_root
            return root

        def selected_qa_window_is_ready(window: tk.Misc | None) -> bool:
            if window is None:
                return False
            if args.qa_ui_window == "keyboard":
                return keyboard_app.is_visible_on_desktop()
            return tk_window_is_visible(window)

        def emit_qa_ui_receipt_when_captured() -> None:
            if qa_started_ns is None:
                return
            qa_state["attempts"] = int(qa_state["attempts"] or 0) + 1
            window = selected_qa_window()
            labels: dict[str, tk.Misc]
            if args.qa_ui_window == "team-mini":
                mini = shell.team_mini
                labels = {key: getattr(mini, key) for key in ("status", "members", "member_slot", "resources", "inventory", "item_detail", "enable_button", "lock_button", "empty_title", "empty_detail")}
                labels.update(hp_value=mini.hp_meter.value, mp_value=mini.mp_meter.value)
            elif args.qa_ui_window == "hud":
                labels = dict(shell.hud.labels)
                for index, row in enumerate(shell.hud.teammate_labels, start=1):
                    name, damage, share, boss = row
                    labels.update(
                        {
                            f"teammate_{index}_name": name,
                            f"teammate_{index}_damage": damage,
                            f"teammate_{index}_share": share,
                            f"teammate_{index}_boss": boss,
                        }
                    )
            elif args.qa_ui_window == "keyboard":
                labels = {}
            else:
                labels = dict(shell.labels)
                if shell.feature_pages is not None:
                    labels.update(shell.feature_pages.qa_widgets())
                labels.update(
                    {
                        f"mod_{name}": widget
                        for name, widget in shell.mod_detail_labels.items()
                    }
                )
                labels.update(
                    {
                        f"mod_button_{name}": widget
                        for name, widget in shell.mod_action_buttons.items()
                    }
                )
                labels.update(
                    {
                        f"module_button_{name}": widget
                        for name, widget in shell.module_action_buttons.items()
                    }
                )
                labels.update(
                    {
                        f"support_button_{name}": widget
                        for name, widget in shell.support_entry_buttons.items()
                    }
                )

            screenshot = args.qa_ui_screenshot.resolve()
            try:
                window_ready = selected_qa_window_is_ready(window)
                stat = screenshot.stat()
                screenshot_ready = (
                    stat.st_mtime_ns >= qa_started_ns
                    and stat.st_size > 0
                )
            except (OSError, tk.TclError):
                window_ready = False
                screenshot_ready = False

            if window_ready and screenshot_ready and window is not None:
                try:
                    write_qa_ui_receipt(
                        window=window,
                        labels=labels,
                        receipt_path=args.qa_ui_receipt,
                        screenshot_path=screenshot,
                    )
                    return
                except Exception as error:
                    error_path = args.qa_ui_receipt.with_suffix(".error.json")
                    try:
                        error_path.parent.mkdir(parents=True, exist_ok=True)
                        error_path.write_text(
                            json.dumps(
                                {
                                    "error_type": type(error).__name__,
                                    "error": str(error),
                                },
                                ensure_ascii=False,
                                indent=2,
                            )
                            + "\n",
                            encoding="utf-8",
                        )
                    except OSError:
                        pass
                    return
            if qa_state["attempts"] < 480:
                root.after(250, emit_qa_ui_receipt_when_captured)

        def begin_qa_capture() -> None:
            nonlocal qa_started_ns
            window = selected_qa_window()
            try:
                window_ready = selected_qa_window_is_ready(window)
            except tk.TclError:
                window_ready = False
            if not window_ready:
                root.after(50, begin_qa_capture)
                return
            qa_started_ns = time.time_ns()
            write_qa_capture_ready_marker(args.qa_ui_receipt, qa_started_ns)
            root.after(500, emit_qa_ui_receipt_when_captured)

        root.after_idle(begin_qa_capture)
    if args.exit_after > 0:
        root.after(round(args.exit_after * 1000), close_all)
    message_timer = start_ui_message_timer()
    support_exporter.record_event("ui_message_timer", enabled=bool(message_timer), interval_ms=250)
    try:
        root.mainloop()
    finally:
        stop_ui_message_timer(message_timer)
        kernel32.CloseHandle(mutex)
    return 0


def _write_startup_crash_log(error: BaseException, trace: str, config_dir: Path = CONFIG_DIR) -> Path | None:
    try:
        config_dir.mkdir(parents=True, exist_ok=True)
        log_path = config_dir / "startup_crash.log"
        stamp = datetime.now(timezone.utc).isoformat()
        content = f"[{stamp}] {APP_NAME} v{APP_VERSION}\n{type(error).__name__}: {error}\n{trace}\n"
        with log_path.open("a", encoding="utf-8") as stream:
            stream.write(content)
        return log_path
    except OSError:
        return None


def run_entrypoint() -> int:
    exporter = SupportDiagnostics(APP_DIR, RESOURCE_DIR, CONFIG_DIR, app_version=APP_VERSION)
    try:
        return main(support_exporter=exporter)
    except Exception as error:
        trace = traceback.format_exc()
        exporter.record_event("application_failed", error_type=type(error).__name__, message=str(error), traceback=trace)
        log_path = _write_startup_crash_log(error, trace, CONFIG_DIR)
        if getattr(sys, "frozen", False) or sys.stderr is None:
            detail = f"启动遇到异常：{type(error).__name__}: {error}"
            if log_path is not None:
                detail += f"\n\n详细日志已保存至：\n{log_path}"
            try:
                user32.MessageBoxW(None, detail, f"{APP_NAME} · 启动失败", 0x10)
            except Exception:
                pass
            return 1
        raise


if __name__ == "__main__":
    raise SystemExit(run_entrypoint())
