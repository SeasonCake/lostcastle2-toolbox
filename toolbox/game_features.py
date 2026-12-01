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
from typing import Any, Callable, Mapping
import uuid


FEATURE_DIRECTORY = Path("BepInEx/config/LC2Toolbox")
FEATURE_PLUGIN = Path("BepInEx/plugins/LC2ToolboxFeatures/LC2ToolboxFeatures.dll")
RUNTIME_CORE_MARKER = Path("BepInEx/core/BepInEx.Unity.IL2CPP.dll")
MAX_SNAPSHOT_BYTES = 2 * 1024 * 1024
MAX_PRESETS_BYTES = 1 * 1024 * 1024
SNAPSHOT_TTL_MS = 5000
SNAPSHOT_FUTURE_SKEW_MS = 2000
REQUEST_TIMEOUT_MS = 30_000
SETTINGS_SCHEMA_VERSION = 2
PRESETS_SCHEMA_VERSION = 1

_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]+")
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


def _valid_loadout(loadout: dict[str, Any]) -> bool:
    if type(loadout.get("in_camp")) is not bool:
        return False
    for section, limit in (("equipment", 2400), ("inscriptions", 128), ("gems", 2000), ("enchantments", 256)):
        rows = loadout.get(section)
        if not _rows(rows, limit):
            return False
        seen = set()
        for row in rows:
            identity = row.get("id")
            valid_id = _text(identity, 80, required=True) if section in {"equipment", "inscriptions"} else type(identity) is int and -(2**31) <= identity < 2**31
            if not valid_id or identity in seen or not _text(row.get("name")):
                return False
            seen.add(identity)
            if section == "equipment" and row.get("kind") not in {"Weapon", "Armor"}:
                return False
            if section == "enchantments" and identity < 0:
                return False
            if section == "gems" and any(not _text(row.get(key, "")) for key in ("main", "sub", "kind")):
                return False
            if section == "inscriptions":
                slots = row.get("slots")
                if not _rows(slots, 32):
                    return False
                indexes = set()
                for slot in slots:
                    index = slot.get("slot")
                    if type(index) is not int or not 0 <= index < 32 or index in indexes or any(not _text(slot.get(key, "")) for key in ("name", "kind")):
                        return False
                    indexes.add(index)
    return True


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
        if not _valid_loadout(loadout):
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


class GameFeatureService:
    def __init__(
        self,
        game_exe_provider: Callable[[], Path | None],
        *,
        presets_path: Path | None = None,
    ) -> None:
        self.game_exe_provider = game_exe_provider
        self.presets_path = presets_path.resolve() if presets_path is not None else None
        self.last_request_id: str | None = None
        self.last_request_time = 0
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
            return FeatureSnapshot("waiting", "游戏未运行，请从顶部启动游戏")
        try:
            path = self._directory() / "snapshot.json"
            if not path.is_file():
                return FeatureSnapshot("waiting", "等待游戏连接；新安装组件后请重启游戏")
            identity = (str(path), path.stat().st_size, path.stat().st_mtime_ns, game_pid)
            if identity != self._snapshot_identity:
                self._snapshot_payload = self._read(path, MAX_SNAPSHOT_BYTES)
                self._snapshot_identity = identity
            return parse_feature_snapshot(self._snapshot_payload, game_pid, now_ms if now_ms is not None else round(time.time() * 1000))
        except (GameFeatureError, OSError, ValueError):
            return FeatureSnapshot("invalid", "状态数据暂不可读，等待下一次刷新")

    def request(self, action: str, game_pid: int, **selection: Any) -> str:
        if not self.settings()["loadout_enabled"]:
            raise GameFeatureError("请先启用配装助手")
        directory = self._require_runtime()
        snapshot = self.snapshot(game_pid)
        if snapshot.state != "ready" or snapshot.loadout is None or snapshot.loadout.get("in_camp") is not True:
            raise GameFeatureError("请在营地、角色就绪后使用配装助手")
        expected = {"equipment": {"item_id"}, "gem": {"inscription_id", "gem_id", "slot"}, "enchantment": {"enchantment_id"}}
        if action not in expected or set(selection) != expected[action]:
            raise GameFeatureError("请选择有效的配装项目")
        rows = snapshot.loadout
        valid = False
        if action == "equipment":
            valid = any(row["id"] == selection["item_id"] for row in rows["equipment"])
        elif action == "enchantment":
            valid = type(selection["enchantment_id"]) is int and any(row["id"] == selection["enchantment_id"] for row in rows["enchantments"])
        elif type(selection["slot"]) is int and type(selection["gem_id"]) is int:
            valid = any(row["id"] == selection["gem_id"] for row in rows["gems"]) and any(row["id"] == selection["inscription_id"] and any(slot["slot"] == selection["slot"] for slot in row["slots"]) for row in rows["inscriptions"])
        if not valid:
            raise GameFeatureError("所选项目已不在当前目录，请刷新后重新选择")
        if self.last_request_id is not None and round(time.time() * 1000) - self.last_request_time < REQUEST_TIMEOUT_MS and self.result(game_pid) is None:
            raise GameFeatureError("上一个配装请求仍在处理，请稍候")
        request_id = uuid.uuid4().hex
        now = round(time.time() * 1000)
        self._write(directory / "request.json", {"schema_version": 1, "request_id": request_id, "created_at": now, "game_pid": game_pid, "action": action, **selection})
        self.last_request_id = request_id
        self.last_request_time = now
        return request_id

    def result(self, game_pid: int) -> dict[str, Any] | None:
        if self.last_request_id is None:
            return None
        try:
            result = self._read(self._directory() / "result.json", 16 * 1024)
            if isinstance(result, dict) and result.get("request_id") == self.last_request_id and result.get("game_pid") == game_pid and result.get("state") in {"complete", "error"} and _text(result.get("message", ""), 240):
                return result
        except (GameFeatureError, OSError, ValueError):
            pass
        if self.last_request_time > 0 and round(time.time() * 1000) - self.last_request_time >= REQUEST_TIMEOUT_MS:
            return {"request_id": self.last_request_id, "game_pid": game_pid, "state": "error", "message": "尚未收到游戏确认，请先在游戏中核对结果；工具箱不会自动重复执行。"}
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

    def snapshot(self, game_pid: int | None, **_kwargs: Any) -> FeatureSnapshot:
        shared_items = [{"kind": "PassiveProps", "name": "孽者之石", "id": "demo-stone", "count": 1}, {"kind": "PassiveProps", "name": "被封印的冰灵", "id": "demo-ice", "count": 2}]
        local = {"slot": 0, "name": "我的角色", "is_local": True, "is_host": True, "hp": 256, "max_hp": 320, "mp": 40, "max_mp": 75, "resources_state": "ready", "resources": {"gold": 0, "crystal": 1250, "iron": 8, "coins": 3}, "inventory_state": "ready", "equipment": {"weapon": self._weapon, "armor": "兽面吞头连环铠"}, "items": shared_items, "inscriptions": [{"id": "demo-inscription", "name": "力量刻印", "gems": [{"name": "三角灵魂石", "main": "攻击力提升", "sub": "生命上限提升", "slot": 0}]}]}
        teammate = {"slot": 1, "name": "队友 · 一位很长名字的冒险者", "is_local": False, "is_host": False, "hp": 95, "max_hp": 200, "mp": 0, "max_mp": 80, "resources_state": "not_synced", "resources": {"gold": None, "crystal": None, "iron": None, "coins": None}, "inventory_state": "ready", "equipment": {"weapon": "雷霆双刀", "armor": "风行皮甲"}, "items": shared_items + [{"kind": "AlchemyMix", "name": "已经同步的炼金效果", "count": 1}], "inscriptions": []}
        loadout = {"in_camp": True, "equipment": [{"id": "demo-sword", "name": "终极大剑", "kind": "Weapon"}, {"id": "demo-staff", "name": "冰封魔杖", "kind": "Weapon"}, {"id": "demo-armor", "name": "兽面吞头连环铠", "kind": "Armor"}], "enchantments": [{"id": 0, "name": "攻击力提升"}, {"id": 1, "name": "生命上限提升"}], "inscriptions": [{"id": "demo-inscription", "name": "力量刻印", "weapon_type": "THW", "slots": [{"slot": 0, "kind": "Triangle", "name": "三角灵魂石"}, {"slot": 1, "kind": "Square", "name": "空槽"}]}], "gems": [{"id": 1, "name": "三角灵魂石", "main": "攻击力提升", "sub": "生命上限提升", "kind": "Triangle"}, {"id": 2, "name": "方形灵魂石", "main": "暴击率提升", "sub": "", "kind": "Square"}]}
        team = (local, teammate) if self._full["team_enabled"] else (local,)
        return FeatureSnapshot("ready", "演示数据 · 不连接或修改游戏", team, loadout if self._full["loadout_enabled"] else None, round(time.time() * 1000))

    def request(self, action: str, game_pid: int, **selection: Any) -> str:
        if not self._full["loadout_enabled"]:
            raise GameFeatureError("请先启用配装助手")
        self.last_request_id = uuid.uuid4().hex
        if action == "equipment":
            self._weapon = "冰封魔杖" if selection.get("item_id") == "demo-staff" else "终极大剑"
        self._result = {"request_id": self.last_request_id, "game_pid": self.demo_pid, "state": "complete", "message": "演示操作已完成；实际游戏未被修改。"}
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
