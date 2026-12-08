from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import stat
import tempfile
import time
from typing import Any, Callable, Iterable, Mapping
import uuid

from .save_backup import (
    DEFAULT_MAX_BACKUPS,
    SaveBackupError,
    SaveBackupRecord,
    create_save_backup as _create_save_backup,
    default_save_root,
    list_save_backups as _list_save_backups,
    restore_save_backup as _restore_save_backup,
)


FEATURE_DIRECTORY = Path("BepInEx/config/LC2Toolbox")
FEATURE_PLUGIN = Path("BepInEx/plugins/LC2ToolboxFeatures/LC2ToolboxFeatures.dll")
RUNTIME_CORE_MARKER = Path("BepInEx/core/BepInEx.Unity.IL2CPP.dll")
MAX_SNAPSHOT_BYTES = 8 * 1024 * 1024
MAX_RESULT_BYTES = 64 * 1024
MAX_PRESETS_BYTES = 1 * 1024 * 1024
MAX_LOADOUT_GEMS = 10_000
MAX_LOADOUT_GEM_SKILLS = 2_000
MAX_CREATE_GEM_COUNT = 10
MAX_DELETE_GEM_IDS = 200
SNAPSHOT_TTL_MS = 5000
SNAPSHOT_FUTURE_SKEW_MS = 2000
REQUEST_TIMEOUT_MS = 30_000
SETTINGS_SCHEMA_VERSION = 2
PRESETS_SCHEMA_VERSION = 1

GEM_SLOT_LABELS: dict[int, str] = {
    1: "三角",
    2: "方形",
    3: "圆形",
    4: "六边形",
    10: "通用",
    50: "远古",
}
_GEM_KIND_TO_SLOT: dict[str, int] = {
    "triangle": 1,
    "square": 2,
    "circle": 3,
    "hexagon": 4,
    "all": 10,
    "ancient": 50,
}
GEM_RARE_LABELS: dict[int, str] = {
    0: "C",
    1: "B",
    2: "A",
    3: "S",
    10: "X",
}

_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]+")
_INTRO_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]+")
_WHITESPACE_RE = re.compile(r"\s+")

_DEFAULT_BUILTIN_MODULES: dict[str, dict[str, Any]] = {
    "enemy_hp_bars": {
        "enabled": True,
        "show_boss": True,
        "show_numbers": True,
        "size_preset": "standard",
        "color_preset": "crimson",
        "y_offset": 0.0,
    },
    "frame_boost": {
        "enabled": False,
        "target_fps": 144,
        "disable_vsync": True,
        "quality_preset": "original",
        "show_fps_pill": False,
    },
    "summon_hp_overlay": {
        "enabled": False,
        "auto_yield_hexbody": True,
    },
    "camera_zoom": {
        "enabled": False,
        "default_scale": 1.0,
        "min_scale": 1.0,
        "max_scale": 3.0,
    },
    "cinema_mode": {
        "enabled": False,
        "hotkey": "Alt+M",
        "letterbox_21_9": True,
        "hide_hud": False,
    },
}

_SIZE_PRESETS = frozenset({"compact", "standard", "large"})
_COLOR_PRESETS = frozenset({"crimson", "emerald", "amber"})
_QUALITY_PRESETS = frozenset({"original", "balanced", "performance"})


class GameFeatureError(RuntimeError):
    pass


@dataclass(frozen=True)
class FeatureSnapshot:
    state: str
    detail: str
    team: tuple[dict[str, Any], ...] = ()
    loadout: dict[str, Any] | None = None
    captured_at: int | None = None


def default_builtin_modules() -> dict[str, dict[str, Any]]:
    return deepcopy(_DEFAULT_BUILTIN_MODULES)


def default_feature_settings() -> dict[str, Any]:
    return {
        "schema_version": SETTINGS_SCHEMA_VERSION,
        "team_enabled": False,
        "team_reading_enabled": False,
        "loadout_enabled": True,
        "builtin_modules": default_builtin_modules(),
    }


def sanitize_player_name(value: str, *, limit: int = 64) -> str:
    cleaned = _CONTROL_CHARS_RE.sub(" ", value)
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip()
    return cleaned[:limit]


def feature_value(value: Any) -> str:
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return "未同步"
    return f"{value:,.0f}"


def _text(value: Any, limit: int = 160, *, required: bool = False) -> bool:
    return isinstance(value, str) and len(value) <= limit and (bool(value) or not required)


def _rows(value: Any, limit: int) -> bool:
    return isinstance(value, list) and len(value) <= limit and all(isinstance(row, dict) for row in value)


def _as_bool(value: Any, default: bool) -> bool:
    return value if isinstance(value, bool) else default


def _as_float(value: Any, default: float, low: float, high: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return default
    return float(min(high, max(low, value)))


def _as_int(value: Any, default: int, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return int(min(high, max(low, value)))


def _normalize_module_config(module_id: str, raw: object, *, strict: bool = False) -> dict[str, Any]:
    if module_id not in _DEFAULT_BUILTIN_MODULES:
        raise GameFeatureError(f"不支持的内置模块：{module_id}")
    defaults = deepcopy(_DEFAULT_BUILTIN_MODULES[module_id])
    if not isinstance(raw, Mapping):
        if strict:
            raise GameFeatureError(f"内置模块配置无效：{module_id}")
        return defaults
    if strict:
        unknown = set(raw) - set(defaults)
        if unknown:
            raise GameFeatureError(f"内置模块 {module_id} 包含未知配置项：{sorted(unknown)[0]}")

    result = dict(defaults)
    if "enabled" in raw:
        if strict and type(raw["enabled"]) is not bool:
            raise GameFeatureError("enabled 必须为布尔值")
        result["enabled"] = _as_bool(raw["enabled"], defaults["enabled"])

    if module_id == "enemy_hp_bars":
        for key in ("show_boss", "show_numbers"):
            if key in raw:
                if strict and type(raw[key]) is not bool:
                    raise GameFeatureError(f"{key} 必须为布尔值")
                result[key] = _as_bool(raw[key], defaults[key])
        if "size_preset" in raw:
            val = raw["size_preset"]
            if isinstance(val, str) and val in _SIZE_PRESETS:
                result["size_preset"] = val
            elif strict:
                raise GameFeatureError("size_preset 必须为 compact / standard / large")
        if "color_preset" in raw:
            val = raw["color_preset"]
            if isinstance(val, str) and val in _COLOR_PRESETS:
                result["color_preset"] = val
            elif strict:
                raise GameFeatureError("color_preset 必须为 crimson / emerald / amber")
        if "y_offset" in raw:
            val = raw["y_offset"]
            if strict and (isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val)):
                raise GameFeatureError("y_offset 必须为有效数值")
            result["y_offset"] = round(_as_float(val, defaults["y_offset"], -2.0, 2.0), 3)
    elif module_id == "frame_boost":
        if "target_fps" in raw:
            val = raw["target_fps"]
            if strict and (isinstance(val, bool) or not isinstance(val, int) or not (val == 0 or 30 <= val <= 360)):
                raise GameFeatureError("target_fps 必须为 0（不限）或 30–360")
            if isinstance(val, int) and not isinstance(val, bool) and (val == 0 or 30 <= val <= 360):
                result["target_fps"] = val
        for key in ("disable_vsync", "show_fps_pill"):
            if key in raw:
                if strict and type(raw[key]) is not bool:
                    raise GameFeatureError(f"{key} 必须为布尔值")
                result[key] = _as_bool(raw[key], defaults[key])
        if "quality_preset" in raw:
            val = raw["quality_preset"]
            if isinstance(val, str) and val in _QUALITY_PRESETS:
                result["quality_preset"] = val
            elif strict:
                raise GameFeatureError("quality_preset 必须为 original / balanced / performance")
    elif module_id == "summon_hp_overlay":
        if "auto_yield_hexbody" in raw:
            if strict and type(raw["auto_yield_hexbody"]) is not bool:
                raise GameFeatureError("auto_yield_hexbody 必须为布尔值")
            result["auto_yield_hexbody"] = _as_bool(raw["auto_yield_hexbody"], defaults["auto_yield_hexbody"])
    elif module_id == "camera_zoom":
        for key, low, high in (
            ("min_scale", 0.5, 2.0),
            ("max_scale", 1.0, 4.0),
            ("default_scale", 0.5, 4.0),
        ):
            if key in raw:
                val = raw[key]
                if strict and (isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val)):
                    raise GameFeatureError(f"{key} 必须为有效数值")
                result[key] = round(_as_float(val, defaults[key], low, high), 2)
        if result["min_scale"] > result["max_scale"]:
            if strict:
                raise GameFeatureError("min_scale 不能大于 max_scale")
            result["min_scale"], result["max_scale"] = 1.0, 3.0
        result["default_scale"] = round(
            min(result["max_scale"], max(result["min_scale"], result["default_scale"])), 2
        )
    elif module_id == "cinema_mode":
        if "hotkey" in raw:
            val = raw["hotkey"]
            if isinstance(val, str) and 1 <= len(val.strip()) <= 32 and not _CONTROL_CHARS_RE.search(val):
                result["hotkey"] = val.strip()
            elif strict:
                raise GameFeatureError("cinema_mode hotkey 无效")
        for key in ("letterbox_21_9", "hide_hud"):
            if key in raw:
                if strict and type(raw[key]) is not bool:
                    raise GameFeatureError(f"{key} 必须为布尔值")
                result[key] = _as_bool(raw[key], defaults[key])
    return result


def normalize_feature_settings(raw: object) -> dict[str, Any]:
    """Normalize v1 or v2 LC2Toolbox settings.json into schema_version 2."""
    base = default_feature_settings()
    if not isinstance(raw, Mapping):
        return base
    if "team_enabled" in raw and isinstance(raw["team_enabled"], bool):
        team_on = raw["team_enabled"]
    elif "team_reading_enabled" in raw and isinstance(raw["team_reading_enabled"], bool):
        team_on = raw["team_reading_enabled"]
    else:
        team_on = False
    loadout_on = raw["loadout_enabled"] if isinstance(raw.get("loadout_enabled"), bool) else True
    raw_modules = raw.get("builtin_modules")
    modules = default_builtin_modules()
    if isinstance(raw_modules, Mapping):
        for module_id in modules:
            if module_id in raw_modules:
                modules[module_id] = _normalize_module_config(module_id, raw_modules[module_id], strict=False)
    base["team_enabled"] = team_on
    base["team_reading_enabled"] = team_on
    base["loadout_enabled"] = loadout_on
    base["builtin_modules"] = modules
    return base


def _sanitize_multiline(value: str, *, limit: int = 1000) -> str:
    cleaned = value.replace("\r\n", "\n").replace("\r", "\n")
    cleaned = _INTRO_CONTROL_CHARS_RE.sub("", cleaned)
    return cleaned.strip()[:limit]


def _normalize_gem_row(row: dict[str, Any]) -> dict[str, Any] | None:
    if any(not _text(row.get(key, "")) for key in ("main", "sub", "kind")):
        return None
    kind = str(row.get("kind") or "")
    raw_slot_type = row.get("slot_type")
    if raw_slot_type is None:
        slot_type = _GEM_KIND_TO_SLOT.get(kind.casefold(), 0)
    elif type(raw_slot_type) is int and 0 <= raw_slot_type <= 1000:
        slot_type = raw_slot_type
    else:
        return None

    for key in ("main_type", "sub_type"):
        val = row.get(key)
        if val is not None and not _text(val, 160):
            return None
    main_type = str(row.get("main_type") or "")
    sub_type = str(row.get("sub_type") or "")

    for key in ("main_level", "sub_level", "gem_level"):
        val = row.get(key)
        if val is not None and (type(val) is not int or not 0 <= val <= 99):
            return None
    main_level = row["main_level"] if row.get("main_level") is not None else 0
    sub_level = row["sub_level"] if row.get("sub_level") is not None else 0
    gem_level = row["gem_level"] if row.get("gem_level") is not None else main_level

    raw_rare = row.get("rare")
    if raw_rare is None:
        rare = 10 if slot_type == 50 else 0
    elif type(raw_rare) is int and 0 <= raw_rare <= 1000:
        rare = raw_rare
    else:
        return None

    raw_fav = row.get("is_favorite")
    if raw_fav is not None and type(raw_fav) is not bool:
        return None
    raw_eq = row.get("is_equipped")
    if raw_eq is not None and type(raw_eq) is not bool:
        return None

    normalized = dict(row)
    normalized["main"] = str(row.get("main") or "")
    normalized["sub"] = str(row.get("sub") or "")
    normalized["kind"] = kind
    normalized["slot_type"] = slot_type
    normalized["main_type"] = main_type
    normalized["main_level"] = main_level
    normalized["sub_type"] = sub_type
    normalized["sub_level"] = sub_level
    normalized["gem_level"] = gem_level
    normalized["rare"] = rare
    normalized["is_favorite"] = bool(raw_fav) if raw_fav is not None else False
    normalized["is_equipped"] = bool(raw_eq) if raw_eq is not None else False
    return normalized


def _normalize_gem_skills(raw_skills: Any) -> list[dict[str, Any]] | None:
    if raw_skills is None:
        return []
    if not _rows(raw_skills, MAX_LOADOUT_GEM_SKILLS):
        return None
    normalized: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in raw_skills:
        power_type = row.get("power_type")
        if not _text(power_type, 160, required=True):
            return None
        power_key = power_type.strip()
        if not power_key or power_key in seen:
            continue
        seen.add(power_key)

        raw_name = row.get("name")
        if raw_name is not None and not _text(raw_name, 200):
            return None
        name = sanitize_player_name(raw_name or power_key, limit=120) or power_key

        raw_intro = row.get("intro")
        if raw_intro is not None and (not isinstance(raw_intro, str) or len(raw_intro) > 2000):
            return None
        intro = _sanitize_multiline(raw_intro or "", limit=1000)

        raw_slot_type = row.get("slot_type", 0)
        if type(raw_slot_type) is not int or not 0 <= raw_slot_type <= 1000:
            return None
        raw_slot_label = row.get("slot_label")
        if raw_slot_label is not None and not _text(raw_slot_label, 40):
            return None
        slot_label = (
            sanitize_player_name(raw_slot_label, limit=40)
            if isinstance(raw_slot_label, str) and raw_slot_label.strip()
            else GEM_SLOT_LABELS.get(raw_slot_type, "其他")
        )

        raw_rare = row.get("rare", 0)
        if type(raw_rare) is not int or not 0 <= raw_rare <= 1000:
            return None
        raw_rare_label = row.get("rare_label")
        if raw_rare_label is not None and not _text(raw_rare_label, 24):
            return None
        rare_label = (
            sanitize_player_name(raw_rare_label, limit=24)
            if isinstance(raw_rare_label, str) and raw_rare_label.strip()
            else GEM_RARE_LABELS.get(raw_rare, str(raw_rare))
        )

        raw_ancient = row.get("is_ancient")
        if raw_ancient is not None and type(raw_ancient) is not bool:
            return None
        is_ancient = bool(raw_ancient) if raw_ancient is not None else (raw_slot_type == 50 or raw_rare == 10)

        raw_max_lv = row.get("max_level")
        if raw_max_lv is None:
            max_level = 1 if is_ancient else 5
        elif type(raw_max_lv) is int and 1 <= raw_max_lv <= 99:
            max_level = raw_max_lv
        else:
            return None

        raw_weapon_type = row.get("weapon_type", 0)
        if isinstance(raw_weapon_type, bool) or not isinstance(raw_weapon_type, (int, str)):
            return None
        if isinstance(raw_weapon_type, str) and len(raw_weapon_type) > 64:
            return None
        raw_weapon_label = row.get("weapon_label")
        if raw_weapon_label is not None and not _text(raw_weapon_label, 64):
            return None
        weapon_label = sanitize_player_name(raw_weapon_label or "", limit=64)

        normalized.append(
            {
                "power_type": power_key,
                "name": name,
                "intro": intro,
                "slot_type": raw_slot_type,
                "slot_label": slot_label,
                "rare": raw_rare,
                "rare_label": rare_label,
                "max_level": max_level,
                "weapon_type": raw_weapon_type,
                "weapon_label": weapon_label,
                "is_ancient": is_ancient,
            }
        )
    return normalized


def _normalize_loadout(loadout: dict[str, Any]) -> dict[str, Any] | None:
    if type(loadout.get("in_camp")) is not bool:
        return None
    normalized_gems: list[dict[str, Any]] = []
    for section, limit in (
        ("equipment", 2400),
        ("inscriptions", 128),
        ("gems", MAX_LOADOUT_GEMS),
        ("enchantments", 256),
    ):
        rows = loadout.get(section)
        if not _rows(rows, limit):
            return None
        seen = set()
        for row in rows:
            identity = row.get("id")
            valid_id = (
                _text(identity, 80, required=True)
                if section in {"equipment", "inscriptions"}
                else type(identity) is int and -(2**31) <= identity < 2**31
            )
            if not valid_id or identity in seen or not _text(row.get("name")):
                return None
            seen.add(identity)
            if section == "equipment" and row.get("kind") not in {"Weapon", "Armor"}:
                return None
            if section == "enchantments" and identity < 0:
                return None
            if section == "gems":
                gem_norm = _normalize_gem_row(row)
                if gem_norm is None:
                    return None
                normalized_gems.append(gem_norm)
            if section == "inscriptions":
                slots = row.get("slots")
                if not _rows(slots, 32):
                    return None
                indexes = set()
                for slot in slots:
                    index = slot.get("slot")
                    if (
                        type(index) is not int
                        or not 0 <= index < 32
                        or index in indexes
                        or any(not _text(slot.get(key, "")) for key in ("name", "kind"))
                    ):
                        return None
                    indexes.add(index)

    raw_total = loadout.get("gems_total_count")
    if raw_total is None:
        gems_total_count = len(normalized_gems)
    elif type(raw_total) is int and raw_total >= 0:
        gems_total_count = max(raw_total, len(normalized_gems))
    else:
        return None

    raw_truncated = loadout.get("gems_truncated")
    if raw_truncated is None:
        gems_truncated = gems_total_count > len(normalized_gems)
    elif type(raw_truncated) is bool:
        gems_truncated = raw_truncated
    else:
        return None

    gem_skills = _normalize_gem_skills(loadout.get("gem_skills"))
    if gem_skills is None:
        return None

    cleaned = dict(loadout)
    cleaned["gems"] = normalized_gems
    cleaned["gems_total_count"] = gems_total_count
    cleaned["gems_truncated"] = gems_truncated
    cleaned["gem_skills"] = gem_skills
    return cleaned


def _valid_loadout(loadout: dict[str, Any]) -> bool:
    return _normalize_loadout(loadout) is not None


def parse_feature_snapshot(raw: object, game_pid: int, now_ms: int) -> FeatureSnapshot:
    if not isinstance(raw, dict) or raw.get("schema_version") != 1:
        return FeatureSnapshot("invalid", "状态数据暂不可读")
    if type(raw.get("game_pid")) is not int or raw["game_pid"] != game_pid:
        return FeatureSnapshot("waiting", "等待本次游戏连接")
    captured_at = raw.get("captured_at")
    if (
        type(captured_at) is not int
        or not -SNAPSHOT_FUTURE_SKEW_MS <= now_ms - captured_at <= SNAPSHOT_TTL_MS
    ):
        return FeatureSnapshot("stale", "数据暂未更新，请在游戏中检查连接")
    if raw.get("state") == "disabled":
        return FeatureSnapshot("disabled", "功能已关闭")
    if raw.get("state") != "ready":
        return FeatureSnapshot("waiting", "进入游戏并等待角色就绪")
    team = raw.get("team")
    if not isinstance(team, list) or len(team) > 16:
        return FeatureSnapshot("invalid", "队伍数据暂不可读")
    slots: set[int] = set()
    cleaned = []
    for player in team:
        if not isinstance(player, dict) or type(player.get("slot")) is not int or not 0 <= player["slot"] < 16 or player["slot"] in slots:
            return FeatureSnapshot("invalid", "队伍身份尚未就绪")
        if not isinstance(player.get("name"), str) or len(player["name"]) > 128:
            return FeatureSnapshot("invalid", "队伍数据暂不可读")
        slots.add(player["slot"])
        row = dict(player)
        row["name"] = sanitize_player_name(player["name"])
        raw_equip = row.get("equipment")
        if isinstance(raw_equip, dict):
            weapon = sanitize_player_name(raw_equip["weapon"], limit=80) if isinstance(raw_equip.get("weapon"), str) else ""
            armor = sanitize_player_name(raw_equip["armor"], limit=80) if isinstance(raw_equip.get("armor"), str) else ""
        else:
            weapon, armor = "", ""
        row["equipment"] = {"weapon": weapon, "armor": armor}
        if not isinstance(row.get("resources"), dict):
            row["resources"] = {}
        if row.get("resources_state") != "ready":
            row["resources"] = {key: None for key in ("gold", "crystal", "iron", "coins")}
        for section in ("items", "inscriptions"):
            if not _rows(row.get(section), 256):
                return FeatureSnapshot("invalid", "背包数据暂不可读")
        for item in row["items"]:
            if not _text(item.get("name")) or not _text(item.get("kind")):
                return FeatureSnapshot("invalid", "背包数据暂不可读")
        for inscription in row["inscriptions"]:
            gems = inscription.get("gems")
            if not _text(inscription.get("name")) or not _rows(gems, 32) or any(any(not _text(gem.get(key, "")) for key in ("name", "main", "sub")) for gem in gems):
                return FeatureSnapshot("invalid", "刻印数据暂不可读")
        cleaned.append(row)
    loadout = raw.get("loadout")
    if loadout is not None:
        if not isinstance(loadout, dict):
            return FeatureSnapshot("invalid", "配装数据暂不可读")
        loadout = _normalize_loadout(loadout)
        if loadout is None:
            return FeatureSnapshot("invalid", "配装目录暂不可读")
    return FeatureSnapshot("ready", "已连接游戏 · 自动刷新", tuple(sorted(cleaned, key=lambda p: p["slot"])), loadout, captured_at)


# ---------------------------------------------------------------------------
# Loadout Presets Storage (config/loadout_presets.json, utf-8-sig, corrupt-safe)
# ---------------------------------------------------------------------------

def _atomic_write_json(path: Path, data: object, *, pretty: bool = True) -> None:
    if path.is_symlink():
        raise GameFeatureError("配置文件是链接，拒绝写入")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", delete=False
        ) as stream:
            if pretty:
                json.dump(data, stream, ensure_ascii=False, indent=2)
            else:
                json.dump(data, stream, ensure_ascii=False, separators=(",", ":"))
            stream.write("\n")
            temporary = Path(stream.name)
        os.replace(temporary, path)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def _normalize_preset(raw: object) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    preset_id = raw.get("id")
    name = raw.get("name")
    if not isinstance(preset_id, str) or not preset_id.strip() or len(preset_id) > 64:
        return None
    if not isinstance(name, str) or not sanitize_player_name(name, limit=80):
        return None
    clean_name = sanitize_player_name(name, limit=80)
    notes = sanitize_player_name(str(raw.get("notes") or ""), limit=240)
    gems_clean: list[dict[str, Any]] = []
    raw_gems = raw.get("gems")
    if isinstance(raw_gems, list):
        for gem in raw_gems[:32]:
            if not isinstance(gem, Mapping):
                continue
            slot = gem.get("slot")
            gem_id = gem.get("gem_id")
            if type(slot) is not int or not 0 <= slot < 32:
                continue
            if type(gem_id) is not int or not -(2**31) <= gem_id < 2**31:
                continue
            gems_clean.append(
                {
                    "slot": slot,
                    "gem_id": gem_id,
                    "name": sanitize_player_name(str(gem.get("name") or ""), limit=80),
                    "main": sanitize_player_name(str(gem.get("main") or ""), limit=120),
                    "sub": sanitize_player_name(str(gem.get("sub") or ""), limit=120),
                }
            )
    enchant_id = raw.get("enchantment_id")
    if enchant_id is not None and (type(enchant_id) is not int or enchant_id < 0):
        enchant_id = None
    return {
        "schema_version": PRESETS_SCHEMA_VERSION,
        "id": preset_id.strip(),
        "name": clean_name,
        "notes": notes,
        "updated_at": str(raw.get("updated_at") or datetime.now(timezone.utc).isoformat()),
        "weapon_id": str(raw["weapon_id"]).strip()[:80] if isinstance(raw.get("weapon_id"), str) and raw["weapon_id"].strip() else None,
        "weapon_name": sanitize_player_name(str(raw.get("weapon_name") or ""), limit=80),
        "armor_id": str(raw["armor_id"]).strip()[:80] if isinstance(raw.get("armor_id"), str) and raw["armor_id"].strip() else None,
        "armor_name": sanitize_player_name(str(raw.get("armor_name") or ""), limit=80),
        "enchantment_id": enchant_id,
        "enchantment_name": sanitize_player_name(str(raw.get("enchantment_name") or ""), limit=80),
        "inscription_id": str(raw["inscription_id"]).strip()[:80] if isinstance(raw.get("inscription_id"), str) and raw["inscription_id"].strip() else None,
        "inscription_name": sanitize_player_name(str(raw.get("inscription_name") or ""), limit=80),
        "gems": gems_clean,
    }


def list_loadout_presets(path: Path) -> list[dict[str, Any]]:
    """Read loadout presets from JSON (utf-8-sig, corrupt-safe)."""
    if path.is_symlink() or not path.is_file():
        return []
    try:
        if path.stat().st_size > MAX_PRESETS_BYTES:
            return []
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return []
    if not isinstance(payload, Mapping):
        return []
    raw_items = payload.get("presets")
    if not isinstance(raw_items, list):
        return []
    results: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for item in raw_items[:200]:
        normalized = _normalize_preset(item)
        if normalized is not None and normalized["id"] not in seen_ids:
            seen_ids.add(normalized["id"])
            results.append(normalized)
    return results


def _write_loadout_presets(path: Path, presets: list[dict[str, Any]]) -> None:
    payload = {
        "schema_version": PRESETS_SCHEMA_VERSION,
        "presets": presets,
    }
    _atomic_write_json(path, payload, pretty=True)


def save_loadout_preset(
    path: Path,
    name: str,
    loadout: Mapping[str, Any],
    *,
    preset_id: str | None = None,
    notes: str = "",
) -> dict[str, Any]:
    clean_name = sanitize_player_name(name, limit=80)
    if not clean_name:
        raise GameFeatureError("配装方案名称不能为空")
    existing = list_loadout_presets(path)
    target_id = (preset_id or "").strip() or uuid.uuid4().hex[:12]
    candidate = _normalize_preset(
        {
            **dict(loadout),
            "id": target_id,
            "name": clean_name,
            "notes": notes,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
    )
    if candidate is None:
        raise GameFeatureError("配装方案内容无效")
    updated = [row for row in existing if row["id"] != target_id]
    updated.insert(0, candidate)
    _write_loadout_presets(path, updated[:200])
    return candidate


def delete_loadout_preset(path: Path, preset_id: str) -> bool:
    existing = list_loadout_presets(path)
    filtered = [row for row in existing if row["id"] != preset_id]
    if len(filtered) == len(existing):
        return False
    _write_loadout_presets(path, filtered)
    return True


def export_loadout_preset(path: Path, preset_id: str, export_path: Path) -> Path:
    presets = list_loadout_presets(path)
    target = next((row for row in presets if row["id"] == preset_id), None)
    if target is None:
        raise GameFeatureError("未找到要导出的配装方案")
    payload = {"schema_version": PRESETS_SCHEMA_VERSION, "preset": target}
    _atomic_write_json(export_path, payload, pretty=True)
    return export_path


def import_loadout_preset(path: Path, import_path: Path) -> dict[str, Any]:
    if import_path.is_symlink() or not import_path.is_file():
        raise GameFeatureError("导入的配装方案文件不存在")
    if import_path.stat().st_size > MAX_PRESETS_BYTES:
        raise GameFeatureError("导入的配装方案文件过大")
    try:
        raw = json.loads(import_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise GameFeatureError("配装方案文件无法解析") from exc
    if not isinstance(raw, Mapping):
        raise GameFeatureError("配装方案文件格式不正确")
    body = raw.get("preset") if isinstance(raw.get("preset"), Mapping) else raw
    existing_ids = {row["id"] for row in list_loadout_presets(path)}
    incoming_id = str(body.get("id") or "").strip()
    if not incoming_id or incoming_id in existing_ids:
        incoming_id = uuid.uuid4().hex[:12]
    name = str(body.get("name") or "")
    notes = str(body.get("notes") or "")
    return save_loadout_preset(path, name, body, preset_id=incoming_id, notes=notes)


def _extract_protected_gem_ids(snapshot: FeatureSnapshot | Mapping[str, Any] | None) -> set[int]:
    if snapshot is None:
        return set()
    loadout: Mapping[str, Any] | None
    if isinstance(snapshot, FeatureSnapshot):
        loadout = snapshot.loadout
    elif isinstance(snapshot, Mapping):
        raw_loadout = snapshot.get("loadout")
        loadout = raw_loadout if isinstance(raw_loadout, Mapping) else snapshot
    else:
        return set()
    if not isinstance(loadout, Mapping):
        return set()
    gems = loadout.get("gems")
    if not isinstance(gems, list):
        return set()
    protected: set[int] = set()
    for row in gems:
        if not isinstance(row, Mapping):
            continue
        gid = row.get("id")
        if type(gid) is int and (row.get("is_equipped") is True or row.get("is_favorite") is True):
            protected.add(gid)
    return protected


def _validate_create_gem_args(
    main_power_type: str,
    main_level: int,
    sub_power_type: str,
    sub_level: int,
    count: int,
) -> tuple[str, int, str, int, int]:
    if not isinstance(main_power_type, str) or not main_power_type.strip() or len(main_power_type.strip()) > 160:
        raise ValueError("主词条标识不能为空")
    main_clean = main_power_type.strip()
    if type(main_level) is not int or not 1 <= main_level <= 5:
        raise ValueError("主词条等级必须为 1–5 的整数")
    if not isinstance(sub_power_type, str) or len(sub_power_type.strip()) > 160:
        raise ValueError("副词条标识无效")
    sub_clean = sub_power_type.strip()
    if type(sub_level) is not int or not 0 <= sub_level <= 5:
        raise ValueError("副词条等级必须为 0–5 的整数")
    if sub_clean:
        if sub_level < 1:
            raise ValueError("选择副词条时，副词条等级必须为 1–5")
    else:
        sub_level = 0
    if type(count) is not int or not 1 <= count <= MAX_CREATE_GEM_COUNT:
        raise ValueError(f"单次生成数量必须为 1–{MAX_CREATE_GEM_COUNT} 的整数")
    return main_clean, main_level, sub_clean, sub_level, count


def _validate_gem_ids_for_delete(gem_ids: Iterable[int]) -> list[int]:
    unique: list[int] = []
    seen: set[int] = set()
    for gid in gem_ids:
        if type(gid) is not int or not -(2**31) <= gid < 2**31:
            raise ValueError("灵魂石 ID 必须为有效 32 位整数")
        if gid not in seen:
            seen.add(gid)
            unique.append(gid)
        if len(unique) > MAX_DELETE_GEM_IDS:
            raise ValueError(f"单次最多清理 {MAX_DELETE_GEM_IDS} 颗灵魂石")
    if not unique:
        raise ValueError("请至少选择一颗要清理的灵魂石")
    return unique


class GameFeatureService:
    def __init__(
        self,
        game_exe_provider: Callable[[], Path | None],
        *,
        presets_path: Path | None = None,
        save_backup_root: Path | None = None,
        save_root: Path | None = None,
        game_running_provider: Callable[[], bool | None] | None = None,
    ) -> None:
        self.game_exe_provider = game_exe_provider
        self.presets_path = presets_path.resolve() if presets_path is not None else None
        self._save_backup_root = save_backup_root.resolve() if save_backup_root is not None else None
        self._save_root = Path(save_root) if save_root is not None else None
        self._game_running_provider = game_running_provider
        self._session_save_backup: SaveBackupRecord | None = None
        self._last_game_pid: int | None = None
        self._last_snapshot_dir: str | None = None
        self.last_request_id: str | None = None
        self.last_request_time = 0
        self.last_request_pid: int | None = None
        self.last_request_game_root: str | None = None
        self._snapshot_identity: tuple[str, int, int, int] | None = None
        self._snapshot_payload: object = None

    def _game_root(self) -> Path:
        game = self.game_exe_provider()
        if game is None or game.name.casefold() != "lostcastle2.exe" or not game.is_file():
            raise GameFeatureError("请先在设置中定位 LostCastle2.exe")
        return game.resolve().parent

    def _directory(self) -> Path:
        game_root = self._game_root()
        target = game_root / FEATURE_DIRECTORY
        for path in (target, *target.parents):
            if path == game_root:
                break
            if path.exists() or path.is_symlink():
                attrs = getattr(path.lstat(), "st_file_attributes", 0)
                if path.is_symlink() or attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                    raise GameFeatureError("功能配置目录是链接，请先恢复普通目录")
        return target

    def runtime_installed(self) -> bool:
        try:
            game_root = self._game_root()
        except GameFeatureError:
            return False
        marker = game_root / RUNTIME_CORE_MARKER
        return marker.is_file() and not marker.is_symlink()

    def _require_runtime(self) -> Path:
        directory = self._directory()
        if not self.runtime_installed():
            raise GameFeatureError("请先初始化游戏运行环境（BepInEx），再启用游戏内功能。")
        return directory

    @staticmethod
    def _read(path: Path, limit: int) -> object:
        if path.is_symlink() or not path.is_file():
            return None
        if path.stat().st_size > limit:
            raise GameFeatureError("功能数据文件过大，暂不可读")
        with path.open("r", encoding="utf-8-sig") as stream:
            return json.load(stream)

    @staticmethod
    def _write(path: Path, data: object) -> None:
        _atomic_write_json(path, data, pretty=False)

    def full_settings(self) -> dict[str, Any]:
        try:
            raw = self._read(self._directory() / "settings.json", 64 * 1024)
            return normalize_feature_settings(raw)
        except (GameFeatureError, OSError, ValueError):
            return default_feature_settings()

    def settings(self) -> dict[str, bool]:
        full = self.full_settings()
        return {
            "team_enabled": bool(full["team_enabled"]),
            "loadout_enabled": bool(full["loadout_enabled"]),
        }

    def builtin_modules(self) -> dict[str, dict[str, Any]]:
        return deepcopy(self.full_settings()["builtin_modules"])

    def save_full_settings(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        directory = self._require_runtime()
        normalized = normalize_feature_settings(payload)
        self._write(directory / "settings.json", normalized)
        return normalized

    def set_enabled(self, key: str, enabled: bool) -> None:
        if key not in {"team_enabled", "team_reading_enabled", "loadout_enabled"} or type(enabled) is not bool:
            raise GameFeatureError("不支持的功能开关")
        directory = self._require_runtime()
        full = self.full_settings()
        if key in {"team_enabled", "team_reading_enabled"}:
            full["team_enabled"] = enabled
            full["team_reading_enabled"] = enabled
        else:
            full["loadout_enabled"] = enabled
        full["schema_version"] = SETTINGS_SCHEMA_VERSION
        self._write(directory / "settings.json", full)

    def set_builtin_module(self, module_id: str, **updates: Any) -> dict[str, Any]:
        directory = self._require_runtime()
        full = self.full_settings()
        current = full["builtin_modules"].get(module_id)
        if current is None:
            raise GameFeatureError(f"不支持的内置模块：{module_id}")
        merged = {**current, **updates}
        validated = _normalize_module_config(module_id, merged, strict=True)
        full["builtin_modules"][module_id] = validated
        full["schema_version"] = SETTINGS_SCHEMA_VERSION
        self._write(directory / "settings.json", full)
        return deepcopy(validated)

    def snapshot(self, game_pid: int | None, *, now_ms: int | None = None) -> FeatureSnapshot:
        if game_pid is None:
            self._last_game_pid = None
            self._last_snapshot_dir = None
            return FeatureSnapshot("waiting", "游戏未运行，请从顶部启动游戏")
        try:
            directory = self._directory()
            self._last_game_pid = game_pid
            self._last_snapshot_dir = str(directory.resolve()).casefold()
            path = directory / "snapshot.json"
            if not path.is_file():
                return FeatureSnapshot("waiting", "等待游戏连接；新安装组件后请重启游戏")
            identity = (str(path), path.stat().st_size, path.stat().st_mtime_ns, game_pid)
            if identity != self._snapshot_identity:
                self._snapshot_payload = self._read(path, MAX_SNAPSHOT_BYTES)
                self._snapshot_identity = identity
            return parse_feature_snapshot(self._snapshot_payload, game_pid, now_ms if now_ms is not None else round(time.time() * 1000))
        except (GameFeatureError, OSError, ValueError):
            return FeatureSnapshot("invalid", "状态数据暂不可读，等待下一次刷新")

    def save_backup_dir(self) -> Path:
        if self._save_backup_root is not None:
            return self._save_backup_root
        if self.presets_path is not None:
            return self.presets_path.parent / "save_backups"
        return (Path("config") / "save_backups").resolve()

    def _effective_save_root(self) -> Path:
        return self._save_root if self._save_root is not None else default_save_root()

    def ensure_session_save_backup(
        self,
        reason: str = "soulstone_workshop",
        *,
        max_backups: int = DEFAULT_MAX_BACKUPS,
    ) -> SaveBackupRecord:
        if self._session_save_backup is not None and self._session_save_backup.path.is_file():
            return self._session_save_backup
        target_save = self._effective_save_root()
        if not target_save.is_dir():
            raise GameFeatureError(
                f"未找到游戏存档目录（{target_save}），无法完成首次写入前自动备份，已中止修改。"
            )
        try:
            record = _create_save_backup(
                self.save_backup_dir(),
                save_root=target_save,
                reason=reason,
                max_backups=max_backups,
            )
        except SaveBackupError as exc:
            raise GameFeatureError(f"存档自动备份失败，已中止写入：{exc}") from exc
        self._session_save_backup = record
        return record

    def create_manual_save_backup(
        self,
        reason: str = "manual",
        *,
        max_backups: int = DEFAULT_MAX_BACKUPS,
    ) -> SaveBackupRecord:
        try:
            record = _create_save_backup(
                self.save_backup_dir(),
                save_root=self._effective_save_root(),
                reason=reason,
                max_backups=max_backups,
            )
        except SaveBackupError as exc:
            raise GameFeatureError(str(exc)) from exc
        self._session_save_backup = record
        return record

    def list_save_backups(self, *, verify_sha256: bool = False) -> list[SaveBackupRecord]:
        return _list_save_backups(self.save_backup_dir(), verify_sha256=verify_sha256)

    def restore_save_backup(
        self,
        zip_path: Path,
        *,
        game_running_provider: Callable[[], bool | None] | None = None,
    ) -> SaveBackupRecord:
        provider = game_running_provider if game_running_provider is not None else self._game_running_provider
        try:
            return _restore_save_backup(
                zip_path,
                save_root=self._effective_save_root(),
                game_running_provider=provider,
            )
        except SaveBackupError as exc:
            raise GameFeatureError(str(exc)) from exc

    def _resolve_request_pid(self, game_pid: int | None) -> int:
        if game_pid is not None:
            pid = game_pid
        else:
            current_dir = str(self._directory().resolve()).casefold()
            if self._last_snapshot_dir != current_dir:
                raise GameFeatureError("游戏目录已变化，请刷新后再执行操作")
            pid = self._last_game_pid
        if type(pid) is not int or pid <= 0:
            raise GameFeatureError("请先启动游戏并进入营地，再执行操作")
        return pid

    def _begin_camp_request(self, game_pid: int) -> tuple[Path, FeatureSnapshot]:
        if not self.settings()["loadout_enabled"]:
            raise GameFeatureError("请先启用配装助手")
        directory = self._require_runtime()
        snapshot = self.snapshot(game_pid)
        if snapshot.state != "ready" or snapshot.loadout is None or snapshot.loadout.get("in_camp") is not True:
            raise GameFeatureError("请在营地、角色就绪后使用配装助手")
        return directory, snapshot

    def _has_pending_request(self, directory: Path, game_pid: int) -> bool:
        if self.last_request_id is None:
            return False
        dir_key = str(directory.resolve()).casefold()
        if self.last_request_pid is not None and self.last_request_pid != game_pid:
            return False
        if self.last_request_game_root is not None and self.last_request_game_root != dir_key:
            return False
        if round(time.time() * 1000) - self.last_request_time >= REQUEST_TIMEOUT_MS:
            return False
        return self.result(game_pid) is None

    def _commit_request(self, directory: Path, game_pid: int, action: str, payload: Mapping[str, Any]) -> str:
        if self._has_pending_request(directory, game_pid):
            raise GameFeatureError("上一个配装请求仍在处理，请稍候")
        request_id = uuid.uuid4().hex
        now = round(time.time() * 1000)
        self._write(
            directory / "request.json",
            {
                "schema_version": 1,
                "request_id": request_id,
                "created_at": now,
                "game_pid": game_pid,
                "action": action,
                **dict(payload),
            },
        )
        self.last_request_id = request_id
        self.last_request_time = now
        self.last_request_pid = game_pid
        self.last_request_game_root = str(directory.resolve()).casefold()
        return request_id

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
        main_clean, main_lv, sub_clean, sub_lv, qty = _validate_create_gem_args(
            main_power_type, main_level, sub_power_type, sub_level, count
        )
        pid = self._resolve_request_pid(game_pid)
        directory, snapshot = self._begin_camp_request(pid)
        assert snapshot.loadout is not None
        skills = snapshot.loadout.get("gem_skills") or []
        if skills:
            by_type = {row["power_type"]: row for row in skills}
            main_skill = by_type.get(main_clean)
            if main_skill is None:
                raise GameFeatureError(f"主词条不在当前游戏词条目录中：{main_clean}")
            if main_skill.get("is_ancient") and sub_clean:
                raise ValueError("远古灵魂石不支持副词条")
            if main_lv > int(main_skill.get("max_level", 5)):
                raise ValueError(f"主词条等级超过上限（最高 Lv.{main_skill['max_level']}）")
            if sub_clean:
                sub_skill = by_type.get(sub_clean)
                if sub_skill is None:
                    raise GameFeatureError(f"副词条不在当前游戏词条目录中：{sub_clean}")
                if sub_lv > int(sub_skill.get("max_level", 5)):
                    raise ValueError(f"副词条等级超过上限（最高 Lv.{sub_skill['max_level']}）")
        if self._has_pending_request(directory, pid):
            raise GameFeatureError("上一个配装请求仍在处理，请稍候")
        if auto_backup:
            self.ensure_session_save_backup(reason="soulstone_create")
        return self._commit_request(
            directory,
            pid,
            "create_gem",
            {
                "main_power_type": main_clean,
                "main_level": main_lv,
                "sub_power_type": sub_clean,
                "sub_level": sub_lv,
                "count": qty,
            },
        )

    def request_delete_gems(
        self,
        gem_ids: Iterable[int],
        *,
        snapshot: FeatureSnapshot | Mapping[str, Any] | None = None,
        auto_backup: bool = True,
        game_pid: int | None = None,
    ) -> str:
        requested = _validate_gem_ids_for_delete(gem_ids)
        protected = _extract_protected_gem_ids(snapshot)
        eligible = [gid for gid in requested if gid not in protected]
        if not eligible:
            raise ValueError("所选灵魂石均处于已装备或已收藏保护状态，未执行清理。")
        pid = self._resolve_request_pid(game_pid)
        directory, live_snap = self._begin_camp_request(pid)
        live_protected = _extract_protected_gem_ids(live_snap)
        eligible = [gid for gid in eligible if gid not in live_protected]
        if not eligible:
            raise ValueError("所选灵魂石均处于已装备或已收藏保护状态，未执行清理。")
        if self._has_pending_request(directory, pid):
            raise GameFeatureError("上一个配装请求仍在处理，请稍候")
        if auto_backup:
            self.ensure_session_save_backup(reason="soulstone_delete")
        return self._commit_request(directory, pid, "delete_gems", {"gem_ids": eligible})

    def request_set_gem_favorite(
        self,
        gem_id: int,
        favorite: bool,
        *,
        auto_backup: bool = True,
        game_pid: int | None = None,
    ) -> str:
        if type(gem_id) is not int or not -(2**31) <= gem_id < 2**31:
            raise ValueError("灵魂石 ID 必须为有效 32 位整数")
        if type(favorite) is not bool:
            raise ValueError("favorite 必须为布尔值")
        pid = self._resolve_request_pid(game_pid)
        directory, _snapshot = self._begin_camp_request(pid)
        if self._has_pending_request(directory, pid):
            raise GameFeatureError("上一个配装请求仍在处理，请稍候")
        if auto_backup:
            self.ensure_session_save_backup(reason="soulstone_favorite")
        return self._commit_request(
            directory,
            pid,
            "set_gem_favorite",
            {"gem_id": gem_id, "favorite": favorite},
        )

    def request(self, action: str, game_pid: int, **selection: Any) -> str:
        if action == "create_gem":
            return self.request_create_gem(
                selection.get("main_power_type", ""),
                selection.get("main_level", 0),
                sub_power_type=selection.get("sub_power_type", ""),
                sub_level=selection.get("sub_level", 0),
                count=selection.get("count", 1),
                auto_backup=bool(selection.get("auto_backup", True)),
                game_pid=game_pid,
            )
        if action == "delete_gems":
            return self.request_delete_gems(
                selection.get("gem_ids", ()),
                snapshot=selection.get("snapshot"),
                auto_backup=bool(selection.get("auto_backup", True)),
                game_pid=game_pid,
            )
        if action == "set_gem_favorite":
            return self.request_set_gem_favorite(
                selection.get("gem_id"),
                selection.get("favorite"),
                auto_backup=bool(selection.get("auto_backup", True)),
                game_pid=game_pid,
            )
        directory, snapshot = self._begin_camp_request(game_pid)
        expected = {"equipment": {"item_id"}, "gem": {"inscription_id", "gem_id", "slot"}, "enchantment": {"enchantment_id"}}
        if action not in expected or set(selection) != expected[action]:
            raise GameFeatureError("请选择有效的配装项目")
        rows = snapshot.loadout
        assert rows is not None
        valid = False
        if action == "equipment":
            valid = any(row["id"] == selection["item_id"] for row in rows["equipment"])
        elif action == "enchantment":
            valid = type(selection["enchantment_id"]) is int and any(row["id"] == selection["enchantment_id"] for row in rows["enchantments"])
        elif type(selection["slot"]) is int and type(selection["gem_id"]) is int:
            valid = any(row["id"] == selection["gem_id"] for row in rows["gems"]) and any(row["id"] == selection["inscription_id"] and any(slot["slot"] == selection["slot"] for slot in row["slots"]) for row in rows["inscriptions"])
        if not valid:
            raise GameFeatureError("所选项目已不在当前目录，请刷新后重新选择")
        return self._commit_request(directory, game_pid, action, selection)

    def result(self, game_pid: int) -> dict[str, Any] | None:
        if self.last_request_id is None:
            return None
        if self.last_request_pid is not None and self.last_request_pid != game_pid:
            return None
        try:
            directory = self._directory()
            if (
                self.last_request_game_root is not None
                and str(directory.resolve()).casefold() != self.last_request_game_root
            ):
                return None
            result = self._read(directory / "result.json", MAX_RESULT_BYTES)
            if (
                isinstance(result, dict)
                and result.get("request_id") == self.last_request_id
                and result.get("game_pid") == game_pid
                and _text(result.get("message", ""), 400)
            ):
                state = result.get("state")
                if state in {"complete", "error"}:
                    return result
                if state == "pending":
                    # Frame-paced batch still running on Unity main thread; stay nonterminal.
                    return None
                if state is None and type(result.get("ok")) is bool:
                    normalized = dict(result)
                    normalized["state"] = "complete" if result["ok"] else "error"
                    return normalized
        except (GameFeatureError, OSError, ValueError):
            pass
        if self.last_request_time > 0 and round(time.time() * 1000) - self.last_request_time >= REQUEST_TIMEOUT_MS:
            return {"request_id": self.last_request_id, "game_pid": game_pid, "state": "error", "ok": False, "message": "尚未收到游戏确认，请先在游戏中核对结果；工具箱不会自动重复执行。"}
        return None

    def _require_presets_path(self) -> Path:
        if self.presets_path is None:
            raise GameFeatureError("未配置配装方案保存路径")
        return self.presets_path

    def list_presets(self) -> list[dict[str, Any]]:
        if self.presets_path is None:
            return []
        return list_loadout_presets(self.presets_path)

    def save_preset(self, name: str, loadout: Mapping[str, Any], *, preset_id: str | None = None, notes: str = "") -> dict[str, Any]:
        return save_loadout_preset(self._require_presets_path(), name, loadout, preset_id=preset_id, notes=notes)

    def delete_preset(self, preset_id: str) -> bool:
        return delete_loadout_preset(self._require_presets_path(), preset_id)

    def export_preset(self, preset_id: str, export_path: Path) -> Path:
        return export_loadout_preset(self._require_presets_path(), preset_id, export_path)

    def import_preset(self, import_path: Path) -> dict[str, Any]:
        return import_loadout_preset(self._require_presets_path(), import_path)


_DEMO_GEM_SKILLS: tuple[dict[str, Any], ...] = (
    {"power_type": "Gem_AtkUp", "name": "攻击力提升", "intro": "基础攻击力提高，随词条等级线性增长（每级 +6）。", "slot_type": 1, "slot_label": "三角", "rare": 0, "rare_label": "C", "max_level": 5, "weapon_type": 0, "weapon_label": "全武器", "is_ancient": False},
    {"power_type": "Gem_THW_Charge", "name": "蓄力重斩强化", "intro": "双手武器蓄力攻击伤害提高 12%–36%，并缩短蓄力时间。", "slot_type": 1, "slot_label": "三角", "rare": 2, "rare_label": "A", "max_level": 5, "weapon_type": 1, "weapon_label": "双手武器", "is_ancient": False},
    {"power_type": "Gem_CritRate", "name": "暴击率提升", "intro": "角色暴击率提升 4%–16%。", "slot_type": 2, "slot_label": "方形", "rare": 1, "rare_label": "B", "max_level": 5, "weapon_type": 0, "weapon_label": "全武器", "is_ancient": False},
    {"power_type": "Gem_CritDmg", "name": "暴击伤害精通", "intro": "暴击造成的额外伤害提高 15%–45%。", "slot_type": 2, "slot_label": "方形", "rare": 3, "rare_label": "S", "max_level": 5, "weapon_type": 0, "weapon_label": "全武器", "is_ancient": False},
    {"power_type": "Gem_MaxHp", "name": "生命上限提升", "intro": "最大生命值提升 25–100 点。", "slot_type": 3, "slot_label": "圆形", "rare": 0, "rare_label": "C", "max_level": 5, "weapon_type": 0, "weapon_label": "全武器", "is_ancient": False},
    {"power_type": "Gem_ShieldGuard", "name": "坚盾壁垒", "intro": "剑盾格挡成功时回复少量护盾值并反弹部分伤害。", "slot_type": 3, "slot_label": "圆形", "rare": 2, "rare_label": "A", "max_level": 5, "weapon_type": 2, "weapon_label": "剑盾", "is_ancient": False},
    {"power_type": "Gem_ManaRegen", "name": "魔力涌流", "intro": "每秒自然魔力回复加快，法杖技能冷却缩短 6%–18%。", "slot_type": 4, "slot_label": "六边形", "rare": 1, "rare_label": "B", "max_level": 5, "weapon_type": 3, "weapon_label": "法杖", "is_ancient": False},
    {"power_type": "Gem_ElementBurst", "name": "元素共鸣", "intro": "触发元素异常状态时引发范围脉冲伤害。", "slot_type": 4, "slot_label": "六边形", "rare": 3, "rare_label": "S", "max_level": 5, "weapon_type": 0, "weapon_label": "全武器", "is_ancient": False},
    {"power_type": "Gem_DualFlurry", "name": "疾风连刃", "intro": "双刀连击命中叠加攻速，最高提升 25%。", "slot_type": 1, "slot_label": "三角", "rare": 2, "rare_label": "A", "max_level": 5, "weapon_type": 4, "weapon_label": "双刀", "is_ancient": False},
    {"power_type": "Gem_AllGoldFind", "name": "寻宝直觉", "intro": "击败怪物掉落金币与魂晶数量提升 8%–24%（可镶嵌任意普通槽）。", "slot_type": 10, "slot_label": "通用", "rare": 1, "rare_label": "B", "max_level": 5, "weapon_type": 0, "weapon_label": "全武器", "is_ancient": False},
    {"power_type": "Gem_AllBossSlayer", "name": "领主克星", "intro": "对首领敌人造成的最终伤害提升 6%–20%（通用槽位）。", "slot_type": 10, "slot_label": "通用", "rare": 3, "rare_label": "S", "max_level": 5, "weapon_type": 0, "weapon_label": "全武器", "is_ancient": False},
    {"power_type": "Gem_X_AncientEcho", "name": "远古回响", "intro": "远古灵魂石（固定 Lv.1，无副词条）：释放武器技能时召唤残影复刻一次斩击。", "slot_type": 50, "slot_label": "远古", "rare": 10, "rare_label": "X", "max_level": 1, "weapon_type": 0, "weapon_label": "全武器", "is_ancient": True},
)

_SLOT_TO_KIND: dict[int, str] = {
    1: "Triangle",
    2: "Square",
    3: "Circle",
    4: "Hexagon",
    10: "All",
    50: "Ancient",
}


def _initial_demo_gems() -> list[dict[str, Any]]:
    return [
        {"id": 1, "name": "三角灵魂石", "main": "攻击力提升", "sub": "生命上限提升", "kind": "Triangle", "slot_type": 1, "main_type": "Gem_AtkUp", "main_level": 5, "sub_type": "Gem_MaxHp", "sub_level": 3, "gem_level": 5, "rare": 0, "is_favorite": True, "is_equipped": True},
        {"id": 2, "name": "方形灵魂石", "main": "暴击率提升", "sub": "", "kind": "Square", "slot_type": 2, "main_type": "Gem_CritRate", "main_level": 4, "sub_type": "", "sub_level": 0, "gem_level": 4, "rare": 1, "is_favorite": False, "is_equipped": True},
        {"id": 3, "name": "方形灵魂石", "main": "暴击伤害精通", "sub": "暴击率提升", "kind": "Square", "slot_type": 2, "main_type": "Gem_CritDmg", "main_level": 5, "sub_type": "Gem_CritRate", "sub_level": 4, "gem_level": 5, "rare": 3, "is_favorite": True, "is_equipped": False},
        {"id": 4, "name": "远古灵魂石", "main": "远古回响", "sub": "", "kind": "Ancient", "slot_type": 50, "main_type": "Gem_X_AncientEcho", "main_level": 1, "sub_type": "", "sub_level": 0, "gem_level": 1, "rare": 10, "is_favorite": True, "is_equipped": False},
        {"id": 5, "name": "三角灵魂石", "main": "蓄力重斩强化", "sub": "攻击力提升", "kind": "Triangle", "slot_type": 1, "main_type": "Gem_THW_Charge", "main_level": 3, "sub_type": "Gem_AtkUp", "sub_level": 2, "gem_level": 3, "rare": 2, "is_favorite": False, "is_equipped": False},
        {"id": 6, "name": "圆形灵魂石", "main": "生命上限提升", "sub": "", "kind": "Circle", "slot_type": 3, "main_type": "Gem_MaxHp", "main_level": 1, "sub_type": "", "sub_level": 0, "gem_level": 1, "rare": 0, "is_favorite": False, "is_equipped": False},
        {"id": 7, "name": "六边形灵魂石", "main": "魔力涌流", "sub": "寻宝直觉", "kind": "Hexagon", "slot_type": 4, "main_type": "Gem_ManaRegen", "main_level": 2, "sub_type": "Gem_AllGoldFind", "sub_level": 1, "gem_level": 2, "rare": 1, "is_favorite": False, "is_equipped": False},
        {"id": 8, "name": "通用灵魂石", "main": "寻宝直觉", "sub": "", "kind": "All", "slot_type": 10, "main_type": "Gem_AllGoldFind", "main_level": 2, "sub_type": "", "sub_level": 0, "gem_level": 2, "rare": 1, "is_favorite": False, "is_equipped": False},
    ]


class DemoGameFeatureService:
    """Explicit development demo; no game files, native calls or saved settings."""
    is_demo = True
    demo_pid = 42

    def __init__(self) -> None:
        self._full = default_feature_settings()
        self.last_request_id: str | None = None
        self.last_request_time = 0
        self._result: dict[str, Any] | None = None
        self._weapon = "终极大剑"
        self._presets: list[dict[str, Any]] = []
        self._demo_gem_skills: list[dict[str, Any]] = [dict(row) for row in _DEMO_GEM_SKILLS]
        self._demo_gems: list[dict[str, Any]] = _initial_demo_gems()
        self._next_gem_id = 100
        self._demo_backups: list[SaveBackupRecord] = []

    def runtime_installed(self) -> bool:
        return True

    def full_settings(self) -> dict[str, Any]:
        return deepcopy(self._full)

    def settings(self) -> dict[str, bool]:
        return {
            "team_enabled": bool(self._full["team_enabled"]),
            "loadout_enabled": bool(self._full["loadout_enabled"]),
        }

    def builtin_modules(self) -> dict[str, dict[str, Any]]:
        return deepcopy(self._full["builtin_modules"])

    def set_enabled(self, key: str, enabled: bool) -> None:
        if key not in {"team_enabled", "team_reading_enabled", "loadout_enabled"} or type(enabled) is not bool:
            raise GameFeatureError("不支持的功能开关")
        if key in {"team_enabled", "team_reading_enabled"}:
            self._full["team_enabled"] = enabled
            self._full["team_reading_enabled"] = enabled
        else:
            self._full["loadout_enabled"] = enabled

    def set_builtin_module(self, module_id: str, **updates: Any) -> dict[str, Any]:
        current = self._full["builtin_modules"].get(module_id)
        if current is None:
            raise GameFeatureError(f"不支持的内置模块：{module_id}")
        validated = _normalize_module_config(module_id, {**current, **updates}, strict=True)
        self._full["builtin_modules"][module_id] = validated
        return deepcopy(validated)

    def save_backup_dir(self) -> Path:
        return (Path("config") / "save_backups").resolve()

    def ensure_session_save_backup(self, reason: str = "soulstone_workshop") -> SaveBackupRecord | None:
        if not self._demo_backups:
            return self.create_manual_save_backup(reason=reason)
        return self._demo_backups[0]

    def create_manual_save_backup(self, reason: str = "manual") -> SaveBackupRecord:
        now = datetime.now(timezone.utc)
        stamp = now.astimezone().strftime("%Y%m%d_%H%M%S")
        record = SaveBackupRecord(
            path=self.save_backup_dir() / f"lc2_save_{stamp}_{reason}.zip",
            created_at=now.isoformat(),
            reason=reason,
            file_count=3,
            total_bytes=4096,
            zip_size_bytes=1536,
            zip_sha256="0" * 64,
            save_root=str(default_save_root()),
        )
        self._demo_backups.insert(0, record)
        return record

    def list_save_backups(self, *, verify_sha256: bool = False) -> list[SaveBackupRecord]:
        return list(self._demo_backups)

    def snapshot(self, game_pid: int | None, **_kwargs: Any) -> FeatureSnapshot:
        shared_items = [{"kind": "PassiveProps", "name": "孽者之石", "id": "demo-stone", "count": 1}, {"kind": "PassiveProps", "name": "被封印的冰灵", "id": "demo-ice", "count": 2}]
        local = {"slot": 0, "name": "我的角色", "is_local": True, "is_host": True, "hp": 256, "max_hp": 320, "mp": 40, "max_mp": 75, "resources_state": "ready", "resources": {"gold": 0, "crystal": 1250, "iron": 8, "coins": 3}, "inventory_state": "ready", "equipment": {"weapon": self._weapon, "armor": "兽面吞头连环铠"}, "items": shared_items, "inscriptions": [{"id": "demo-inscription", "name": "力量刻印", "gems": [{"name": "三角灵魂石", "main": "攻击力提升", "sub": "生命上限提升", "slot": 0}]}]}
        teammate = {"slot": 1, "name": "队友 · 一位很长名字的冒险者", "is_local": False, "is_host": False, "hp": 95, "max_hp": 200, "mp": 0, "max_mp": 80, "resources_state": "not_synced", "resources": {"gold": None, "crystal": None, "iron": None, "coins": None}, "inventory_state": "ready", "equipment": {"weapon": "雷霆双刀", "armor": "风行皮甲"}, "items": shared_items + [{"kind": "AlchemyMix", "name": "已经同步的炼金效果", "count": 1}], "inscriptions": []}
        gems_copy = [dict(row) for row in self._demo_gems]
        loadout = {
            "in_camp": True,
            "equipment": [{"id": "demo-sword", "name": "终极大剑", "kind": "Weapon"}, {"id": "demo-staff", "name": "冰封魔杖", "kind": "Weapon"}, {"id": "demo-armor", "name": "兽面吞头连环铠", "kind": "Armor"}],
            "enchantments": [{"id": 0, "name": "攻击力提升"}, {"id": 1, "name": "生命上限提升"}],
            "inscriptions": [{"id": "demo-inscription", "name": "力量刻印", "weapon_type": "THW", "slots": [{"slot": 0, "kind": "Triangle", "name": "三角灵魂石"}, {"slot": 1, "kind": "Square", "name": "空槽"}]}],
            "gems": gems_copy,
            "gems_total_count": len(gems_copy),
            "gems_truncated": False,
            "gem_skills": [dict(row) for row in self._demo_gem_skills],
        }
        team = (local, teammate) if self._full["team_enabled"] else (local,)
        return FeatureSnapshot("ready", "演示数据 · 不连接或修改游戏", team, loadout if self._full["loadout_enabled"] else None, round(time.time() * 1000))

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
        if not self._full["loadout_enabled"]:
            raise GameFeatureError("请先启用配装助手")
        main_clean, main_lv, sub_clean, sub_lv, qty = _validate_create_gem_args(
            main_power_type, main_level, sub_power_type, sub_level, count
        )
        by_type = {row["power_type"]: row for row in self._demo_gem_skills}
        main_skill = by_type.get(main_clean)
        if main_skill is None:
            raise GameFeatureError(f"主词条不在当前演示目录中：{main_clean}")
        if main_skill["is_ancient"] and sub_clean:
            raise ValueError("远古灵魂石不支持副词条")
        if main_lv > int(main_skill["max_level"]):
            raise ValueError(f"主词条等级超过上限（最高 Lv.{main_skill['max_level']}）")
        sub_skill = None
        if sub_clean:
            sub_skill = by_type.get(sub_clean)
            if sub_skill is None:
                raise GameFeatureError(f"副词条不在当前演示目录中：{sub_clean}")
            if sub_lv > int(sub_skill["max_level"]):
                raise ValueError(f"副词条等级超过上限（最高 Lv.{sub_skill['max_level']}）")
        if auto_backup:
            self.ensure_session_save_backup(reason="soulstone_create")
        created_ids: list[int] = []
        slot_type = int(main_skill["slot_type"])
        kind = _SLOT_TO_KIND.get(slot_type, "Triangle")
        slot_label = str(main_skill["slot_label"])
        for _ in range(qty):
            gid = self._next_gem_id
            self._next_gem_id += 1
            self._demo_gems.append(
                {
                    "id": gid,
                    "name": f"{slot_label}灵魂石",
                    "main": main_skill["name"],
                    "sub": sub_skill["name"] if sub_skill is not None else "",
                    "kind": kind,
                    "slot_type": slot_type,
                    "main_type": main_clean,
                    "main_level": main_lv,
                    "sub_type": sub_clean,
                    "sub_level": sub_lv,
                    "gem_level": main_lv,
                    "rare": int(main_skill["rare"]),
                    "is_favorite": False,
                    "is_equipped": False,
                }
            )
            created_ids.append(gid)
        self.last_request_id = uuid.uuid4().hex
        self.last_request_time = round(time.time() * 1000)
        self._result = {
            "request_id": self.last_request_id,
            "game_pid": game_pid if game_pid is not None else self.demo_pid,
            "state": "complete",
            "ok": True,
            "created_ids": created_ids,
            "created_count": len(created_ids),
            "message": f"演示生成完成：已生成 {len(created_ids)} 颗「{main_skill['name']} Lv.{main_lv}」（未修改真实存档）。",
        }
        return self.last_request_id

    def request_delete_gems(
        self,
        gem_ids: Iterable[int],
        *,
        snapshot: FeatureSnapshot | Mapping[str, Any] | None = None,
        auto_backup: bool = True,
        game_pid: int | None = None,
    ) -> str:
        if not self._full["loadout_enabled"]:
            raise GameFeatureError("请先启用配装助手")
        requested = _validate_gem_ids_for_delete(gem_ids)
        snap_protected = _extract_protected_gem_ids(snapshot)
        by_id = {row["id"]: row for row in self._demo_gems}
        deleted_ids: list[int] = []
        skipped_protected: list[int] = []
        missing_ids: list[int] = []
        for gid in requested:
            row = by_id.get(gid)
            if gid in snap_protected or (row is not None and (row["is_equipped"] or row["is_favorite"])):
                skipped_protected.append(gid)
            elif row is None:
                missing_ids.append(gid)
            else:
                deleted_ids.append(gid)
        if not deleted_ids and skipped_protected and not missing_ids:
            raise ValueError("所选灵魂石均处于已装备或已收藏保护状态，未执行清理。")
        if auto_backup and deleted_ids:
            self.ensure_session_save_backup(reason="soulstone_delete")
        deleted_set = set(deleted_ids)
        self._demo_gems = [row for row in self._demo_gems if row["id"] not in deleted_set]
        self.last_request_id = uuid.uuid4().hex
        self.last_request_time = round(time.time() * 1000)
        self._result = {
            "request_id": self.last_request_id,
            "game_pid": game_pid if game_pid is not None else self.demo_pid,
            "state": "complete",
            "ok": True,
            "deleted_count": len(deleted_ids),
            "deleted_ids": deleted_ids,
            "skipped_protected_ids": skipped_protected,
            "missing_ids": missing_ids,
            "message": f"演示清理完成：已清理 {len(deleted_ids)} 颗，保护跳过 {len(skipped_protected)} 颗（未修改真实存档）。",
        }
        return self.last_request_id

    def request_set_gem_favorite(
        self,
        gem_id: int,
        favorite: bool,
        *,
        auto_backup: bool = True,
        game_pid: int | None = None,
    ) -> str:
        if not self._full["loadout_enabled"]:
            raise GameFeatureError("请先启用配装助手")
        if type(gem_id) is not int or not -(2**31) <= gem_id < 2**31:
            raise ValueError("灵魂石 ID 必须为有效 32 位整数")
        if type(favorite) is not bool:
            raise ValueError("favorite 必须为布尔值")
        target = next((row for row in self._demo_gems if row["id"] == gem_id), None)
        if target is None:
            raise GameFeatureError(f"未找到灵魂石 ID：{gem_id}")
        if auto_backup:
            self.ensure_session_save_backup(reason="soulstone_favorite")
        target["is_favorite"] = favorite
        self.last_request_id = uuid.uuid4().hex
        self.last_request_time = round(time.time() * 1000)
        self._result = {
            "request_id": self.last_request_id,
            "game_pid": game_pid if game_pid is not None else self.demo_pid,
            "state": "complete",
            "ok": True,
            "gem_id": gem_id,
            "favorite": favorite,
            "message": "演示已收藏该灵魂石。" if favorite else "演示已取消收藏。",
        }
        return self.last_request_id

    def request(self, action: str, game_pid: int, **selection: Any) -> str:
        if action == "create_gem":
            return self.request_create_gem(
                selection.get("main_power_type", ""),
                selection.get("main_level", 0),
                sub_power_type=selection.get("sub_power_type", ""),
                sub_level=selection.get("sub_level", 0),
                count=selection.get("count", 1),
                auto_backup=bool(selection.get("auto_backup", True)),
                game_pid=game_pid,
            )
        if action == "delete_gems":
            return self.request_delete_gems(
                selection.get("gem_ids", ()),
                snapshot=selection.get("snapshot"),
                auto_backup=bool(selection.get("auto_backup", True)),
                game_pid=game_pid,
            )
        if action == "set_gem_favorite":
            return self.request_set_gem_favorite(
                selection.get("gem_id"),
                selection.get("favorite"),
                auto_backup=bool(selection.get("auto_backup", True)),
                game_pid=game_pid,
            )
        if not self._full["loadout_enabled"]:
            raise GameFeatureError("请先启用配装助手")
        self.last_request_id = uuid.uuid4().hex
        if action == "equipment":
            self._weapon = "冰封魔杖" if selection.get("item_id") == "demo-staff" else "终极大剑"
        self._result = {"request_id": self.last_request_id, "game_pid": self.demo_pid, "state": "complete", "ok": True, "message": "演示操作已完成；实际游戏未被修改。"}
        return self.last_request_id

    def result(self, game_pid: int) -> dict[str, Any] | None:
        return self._result

    def list_presets(self) -> list[dict[str, Any]]:
        return deepcopy(self._presets)

    def save_preset(self, name: str, loadout: Mapping[str, Any], *, preset_id: str | None = None, notes: str = "") -> dict[str, Any]:
        target_id = (preset_id or "").strip() or uuid.uuid4().hex[:12]
        entry = _normalize_preset({**dict(loadout), "id": target_id, "name": name, "notes": notes})
        if entry is None:
            raise GameFeatureError("配装方案内容无效")
        self._presets = [row for row in self._presets if row["id"] != target_id]
        self._presets.insert(0, entry)
        return deepcopy(entry)

    def delete_preset(self, preset_id: str) -> bool:
        before = len(self._presets)
        self._presets = [row for row in self._presets if row["id"] != preset_id]
        return len(self._presets) != before
