"""Read-only BepInEx/IL2CPP environment diagnostics and transactional auto-repair."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import struct
import tempfile
import time
from typing import Any, Callable, Iterable
import uuid
import zipfile

from .runtime_setup import (
    OPERATION_LOCK_FILENAME,
    RuntimeFileSpec,
    RuntimeOperationLock,
    RuntimeSetupConflict,
    RuntimeSetupError,
    RuntimeSetupGameRunning,
    RuntimeSetupManager,
    _ACTIVE_LOCKS,
    _LOCK_GUARD,
    _pid_is_alive,
    console_is_enabled,
    disable_console,
    file_sha256,
    get_ini_value,
    normalized_relative_path,
    set_ini_value,
)


RESTORE_MANIFEST_FILENAME = "restore_manifest.json"
DEFAULT_UNITY_LIBS_URL = "https://unity.bepinex.dev/libraries/{VERSION}.zip"
COMPETING_PROXY_DLLS = (
    "version.dll",
    "dxgi.dll",
    "d3d11.dll",
    "opengl32.dll",
    "dobby.dll",
)
MONO_CONTAMINATION_FILES = (
    "BepInEx/core/BepInEx.dll",
    "BepInEx/core/BepInEx.Unity.Mono.dll",
    "BepInEx/core/BepInEx.Preloader.dll",
    "BepInEx/core/BepInEx.Harmony.dll",
)
LOG_FATAL_MARKERS = (
    ("End of Central Directory", "unity_libs_zip_corrupt"),
    ("Failed to generate Il2Cpp interop", "interop_generation_failed"),
    ("Unable to execute IL2CPP chainloader", "chainloader_failed"),
    ("TypeLoadException", "plugin_type_load_error"),
    ("MissingMethodException", "plugin_missing_method"),
    ("DobbyHook", "dobby_hook_error"),
)
MAX_PLUGIN_SCAN_FILES = 256
MAX_PLUGIN_SCAN_BYTES = 16 * 1024 * 1024
MAX_LOG_TAIL_BYTES = 128 * 1024
UNITY_VERSION_RE = re.compile(r"\b(\d{4}\.\d+\.\d+)(?:f\d+|p\d+|b\d+)?\b")


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest().upper()


def _canonical_exe_key(path: Path) -> str:
    return str(path.resolve()).casefold()


def _receipt_matches_game_exe(receipt: dict[str, Any], game_exe: Path) -> bool:
    raw = receipt.get("game_exe")
    if not isinstance(raw, str) or not raw.strip():
        return False
    try:
        return _canonical_exe_key(Path(raw)) == _canonical_exe_key(game_exe)
    except OSError:
        return raw.strip().casefold() == str(game_exe).casefold()


def _lock_state_for_diagnosis(lock_file: Path) -> str:
    """Return 'none' | 'own_thread' | 'active_other' | 'stale'."""
    if not lock_file.exists() and not lock_file.is_symlink():
        return "none"
    try:
        key = str(lock_file.resolve()).casefold()
    except OSError:
        key = str(lock_file).casefold()
    import threading
    with _LOCK_GUARD:
        active = _ACTIVE_LOCKS.get(key)
        if active is not None:
            return "own_thread" if active[0] == threading.get_ident() else "active_other"
    if lock_file.is_symlink():
        return "active_other"
    try:
        raw = json.loads(lock_file.read_text(encoding="utf-8-sig"))
        pid = raw.get("pid") if isinstance(raw, dict) else None
        if isinstance(pid, int):
            if pid == os.getpid() or _pid_is_alive(pid):
                return "active_other"
            return "stale"
    except (OSError, ValueError):
        pass
    try:
        if time.time() - lock_file.stat().st_mtime > 300:
            return "stale"
    except OSError:
        return "none"
    return "active_other"


def _read_pe_fixed_file_version(path: Path) -> tuple[int, int, int, int] | None:
    """Extract VS_FIXEDFILEINFO FileVersion from a Windows PE binary without spawning subprocesses."""
    try:
        if not path.is_file() or path.stat().st_size > 64 * 1024 * 1024:
            return None
        data = path.read_bytes()
    except OSError:
        return None
    # VS_FIXEDFILEINFO signature 0xFEEF04BD (little-endian: BD 04 EF FE)
    sig = b"\xbd\x04\xef\xfe"
    offset = 0
    while True:
        idx = data.find(sig, offset)
        if idx < 0 or idx + 20 > len(data):
            break
        _sig, struc_ver, ms, ls = struct.unpack_from("<4I", data, idx)
        if struc_ver == 0x00010000:
            major = (ms >> 16) & 0xFFFF
            minor = ms & 0xFFFF
            patch = (ls >> 16) & 0xFFFF
            build = ls & 0xFFFF
            if major > 0:
                return (major, minor, patch, build)
        offset = idx + 4
    # Fallback: scan UTF-16LE / ASCII Unity ProductVersion string (e.g. 6000.3.23f1)
    for encoding in ("utf-16le", "ascii"):
        try:
            text = data.decode(encoding, errors="ignore")
        except Exception:
            continue
        match = UNITY_VERSION_RE.search(text)
        if match:
            parts = tuple(int(part) for part in match.group(1).split("."))
            return (parts[0], parts[1], parts[2], 0)
    return None


def detect_unity_version(game_exe: Path) -> str | None:
    """Return 'Major.Minor.Patch' (e.g. '6000.3.23') from LostCastle2.exe or UnityPlayer.dll."""
    candidates = (game_exe, game_exe.parent / "UnityPlayer.dll")
    for candidate in candidates:
        version = _read_pe_fixed_file_version(candidate)
        if version is not None and version[0] >= 2019:
            return f"{version[0]}.{version[1]}.{version[2]}"
    # Secondary fallback: inspect LostCastle2_Data/globalgamemanagers header
    ggm = game_exe.parent / "LostCastle2_Data" / "globalgamemanagers"
    try:
        if ggm.is_file():
            head = ggm.read_bytes()[:4096].decode("ascii", errors="ignore")
            match = UNITY_VERSION_RE.search(head)
            if match:
                return match.group(1)
    except OSError:
        pass
    return None


def _extract_metadata_symbols(meta_path: Path) -> set[str] | None:
    try:
        if not meta_path.is_file() or meta_path.stat().st_size > 128 * 1024 * 1024:
            return None
        data = meta_path.read_bytes()
    except OSError:
        return None
    if len(data) < 8 or struct.unpack_from("<I", data, 0)[0] != 0xFAB11BAF:
        return None
    return {
        match.decode("ascii")
        for match in re.findall(
            rb"(?<=\x00)[A-Za-z_<>][A-Za-z0-9_.`+<>-]{1,120}(?=\x00)", data
        )
    }


def _read_assembly_version(dll_path: Path) -> str | None:
    try:
        import dnfile

        data = dll_path.read_bytes()
        image = dnfile.dnPE(data=data)
        try:
            if image.net is None or not image.net.mdtables:
                return None
            # Prefer AssemblyInformationalVersionAttribute if readable, else Assembly version
            info_match = re.search(
                rb"6\.0\.0-be\.\d+(?:\+[0-9a-fA-F]+)?", data
            )
            if info_match:
                return info_match.group(0).decode("ascii", errors="ignore")
            asm = image.net.mdtables.Assembly
            if asm and asm.rows:
                row = asm.rows[0]
                return (
                    f"{row.MajorVersion}.{row.MinorVersion}."
                    f"{row.BuildNumber}.{row.RevisionNumber}"
                )
        finally:
            image.close()
    except Exception:
        return None
    return None


def _inspect_plugin_dll(
    dll_path: Path, metadata_symbols: set[str] | None
) -> dict[str, Any]:
    """Static dnfile inspection of a plugin DLL without loading or executing it."""
    result: dict[str, Any] = {
        "path": str(dll_path),
        "is_managed": False,
        "is_mono": False,
        "is_il2cpp": False,
        "guid": None,
        "name": None,
        "version": None,
        "missing_symbols": [],
    }
    try:
        if dll_path.stat().st_size > MAX_PLUGIN_SCAN_BYTES:
            result["skipped"] = "too_large"
            return result
        data = dll_path.read_bytes()
    except OSError as exc:
        result["error"] = str(exc)
        return result

    try:
        import dnfile
        from .mod_inspector import _bepin_plugin_metadata

        image = dnfile.dnPE(data=data)
        try:
            if image.net is None or not image.net.mdtables:
                return result
            result["is_managed"] = True
            plugin_meta = _bepin_plugin_metadata(data)
            if plugin_meta:
                result["guid"], result["name"], result["version"] = plugin_meta
            asm_refs: set[str] = set()
            if image.net.mdtables.AssemblyRef:
                for row in image.net.mdtables.AssemblyRef:
                    asm_refs.add(str(row.Name))
            is_il2cpp = (
                "BepInEx.Unity.IL2CPP" in asm_refs
                or "Il2CppInterop.Runtime" in asm_refs
            )
            is_mono = "BepInEx.Unity.Mono" in asm_refs or (
                "BepInEx" in asm_refs and not is_il2cpp
            )
            result["is_il2cpp"] = is_il2cpp
            result["is_mono"] = is_mono

            if metadata_symbols and is_il2cpp:
                game_scopes = {
                    name
                    for name in asm_refs
                    if name.startswith(("LC2", "Assembly-CSharp", "Hunter"))
                }
                missing: set[str] = set()
                if image.net.mdtables.MemberRef:
                    for row in image.net.mdtables.MemberRef:
                        if not row.Class or not row.Class.row:
                            continue
                        prow = row.Class.row
                        p_ns = str(getattr(prow, "TypeNamespace", "") or "")
                        p_name = str(
                            getattr(prow, "TypeName", getattr(prow, "Name", "")) or ""
                        )
                        rs = getattr(prow, "ResolutionScope", None)
                        p_scope = (
                            str(getattr(rs.row, "Name", ""))
                            if rs and rs.row
                            else ""
                        )
                        if not (p_scope in game_scopes or p_ns.startswith("LC2")):
                            continue
                        mname = str(row.Name or "")
                        if mname in {
                            ".ctor",
                            ".cctor",
                            "Finalize",
                            "ToString",
                            "Equals",
                            "GetHashCode",
                            "GetType",
                            "op_Equality",
                            "op_Inequality",
                            "op_Implicit",
                        }:
                            continue
                        bare = mname[4:] if mname.startswith(("get_", "set_")) else mname
                        # Skip Il2CppInterop backing fields & explicit interface manglings
                        if bare.endswith("_k__BackingField") or bare.startswith("LC2_"):
                            continue
                        clean = bare.split("`")[0]
                        if (
                            mname not in metadata_symbols
                            and bare not in metadata_symbols
                            and clean not in metadata_symbols
                        ):
                            missing.add(f"{p_name}.{mname}")
                result["missing_symbols"] = sorted(missing)
        finally:
            image.close()
    except Exception as exc:
        result["error"] = type(exc).__name__
    return result


@dataclass(frozen=True)
class DiagnosticFinding:
    code: str
    severity: str  # "ok" | "warn" | "error"
    title: str
    detail: str
    repairable: bool = False
    action_id: str | None = None
    affected_paths: tuple[str, ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class EnvironmentDiagnosis:
    status: str  # "ready" | "needs_attention" | "error"
    summary: str
    game_exe: Path | None
    unity_version: str | None
    bepinex_version: str | None
    findings: tuple[DiagnosticFinding, ...]
    repairable_actions: tuple[str, ...]
    interrupted_transaction: Path | None = None
    latest_backup: Path | None = None
    checked_at: str = field(default_factory=_utc_now)

    @property
    def ready(self) -> bool:
        return self.status == "ready"

    @property
    def has_errors(self) -> bool:
        return any(item.severity == "error" for item in self.findings)

    @property
    def has_warnings(self) -> bool:
        return any(item.severity == "warn" for item in self.findings)

    @property
    def needs_repair(self) -> bool:
        return bool(self.repairable_actions)

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "summary": self.summary,
            "game_exe": str(self.game_exe) if self.game_exe else None,
            "unity_version": self.unity_version,
            "bepinex_version": self.bepinex_version,
            "findings": [item.to_dict() for item in self.findings],
            "repairable_actions": list(self.repairable_actions),
            "interrupted_transaction": (
                str(self.interrupted_transaction)
                if self.interrupted_transaction
                else None
            ),
            "latest_backup": str(self.latest_backup) if self.latest_backup else None,
            "checked_at": self.checked_at,
        }


@dataclass(frozen=True)
class RepairPlan:
    game_exe: Path
    actions: tuple[str, ...]
    descriptions: tuple[str, ...]
    will_replace_existing_bepinex: bool
    quarantine_plugins: tuple[str, ...] = ()
    affected_paths: tuple[str, ...] = ()

    @property
    def empty(self) -> bool:
        return not self.actions and not self.quarantine_plugins


@dataclass(frozen=True)
class RepairResult:
    ok: bool
    rolled_back: bool
    summary: str
    backup_path: Path | None
    diagnosis_after: EnvironmentDiagnosis | None
    actions_applied: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()


_OperationLock = RuntimeOperationLock


class RuntimeDoctor:
    """Pure read-only diagnostics + transactional reversible auto-repair engine."""

    def __init__(
        self,
        runtime_manager: RuntimeSetupManager,
        *,
        backup_root: Path | None = None,
        game_running_provider: Callable[[Path], bool | None] | None = None,
        unity_libs_seed_dir: Path | None = None,
    ) -> None:
        self.runtime_manager = runtime_manager
        self._backup_root_override = backup_root.resolve() if backup_root else None
        self.game_running_provider = (
            game_running_provider or runtime_manager.game_running_provider
        )
        self.unity_libs_seed_dir = (
            unity_libs_seed_dir.resolve() if unity_libs_seed_dir else None
        )

    def _resolve_game_exe(self, game_exe: Path | None = None) -> Path | None:
        candidate = game_exe if game_exe is not None else self.runtime_manager.game_exe_provider()
        if candidate is None:
            return None
        path = Path(candidate).resolve()
        if path.name.casefold() != "lostcastle2.exe" or not path.is_file():
            return None
        return path

    def _backup_base(self, game_root: Path) -> Path:
        if self._backup_root_override is not None:
            return self._backup_root_override
        if self.runtime_manager.backup_root is not None:
            return self.runtime_manager.backup_root
        return game_root / "LC2ToolboxBackups" / "runtime"

    def _find_backups(self, game_exe: Path) -> tuple[Path | None, Path | None]:
        """Return (latest_restorable_backup, interrupted_transaction_backup) for this exact game_exe."""
        base = self._backup_base(game_exe.parent)
        if not base.is_dir():
            return None, None
        candidates: list[tuple[float, Path, dict[str, Any]]] = []
        try:
            for entry in base.iterdir():
                if not entry.is_dir() or entry.is_symlink():
                    continue
                for receipt_name in (RESTORE_MANIFEST_FILENAME, "manifest.json"):
                    receipt = entry / receipt_name
                    if receipt.is_file() and not receipt.is_symlink():
                        try:
                            data = json.loads(receipt.read_text(encoding="utf-8-sig"))
                            if isinstance(data, dict) and _receipt_matches_game_exe(data, game_exe):
                                candidates.append(
                                    (receipt.stat().st_mtime, entry, data)
                                )
                        except (OSError, ValueError):
                            pass
                        break
        except OSError:
            return None, None
        candidates.sort(key=lambda item: item[0], reverse=True)
        latest: Path | None = None
        interrupted: Path | None = None
        for _mtime, entry, data in candidates:
            state = str(data.get("state") or "")
            if interrupted is None and state in {
                "preparing",
                "prepared",
                "applying",
                "rollback_failed",
            }:
                interrupted = entry
            if latest is None and state in {"complete", "prepared", "applying", "rollback_failed"}:
                latest = entry
        return latest, interrupted

    @staticmethod
    def _checked_child(game_root: Path, relative: str) -> Path:
        return RuntimeSetupManager._checked_target(game_root, relative)

    def diagnose(self, game_exe: Path | None = None) -> EnvironmentDiagnosis:
        """Pure read-only multi-point diagnosis of the Lost Castle 2 BepInEx environment."""
        resolved_exe = self._resolve_game_exe(game_exe)
        if resolved_exe is None:
            finding = DiagnosticFinding(
                code="game_not_configured",
                severity="error",
                title="未定位游戏程序",
                detail="请在设置中指定有效的 LostCastle2.exe 路径。",
                repairable=False,
            )
            return EnvironmentDiagnosis(
                status="error",
                summary="未定位 LostCastle2.exe",
                game_exe=None,
                unity_version=None,
                bepinex_version=None,
                findings=(finding,),
                repairable_actions=(),
            )

        game_root = resolved_exe.parent
        findings: list[DiagnosticFinding] = []
        unity_version = detect_unity_version(resolved_exe)
        bepinex_core = game_root / "BepInEx" / "core" / "BepInEx.Core.dll"
        bepinex_version = (
            _read_assembly_version(bepinex_core) if bepinex_core.is_file() else None
        )
        latest_backup, interrupted = self._find_backups(resolved_exe)

        # 1. Process lock check
        running = self.game_running_provider(resolved_exe)
        if running is True:
            findings.append(
                DiagnosticFinding(
                    code="game_running",
                    severity="warn",
                    title="游戏正在运行",
                    detail="检测到 LostCastle2.exe 正在运行，修复运行环境前请先关闭游戏。",
                    repairable=False,
                )
            )
        elif running is None:
            findings.append(
                DiagnosticFinding(
                    code="game_process_unknown",
                    severity="warn",
                    title="无法确认游戏是否已关闭",
                    detail="未能读取进程列表，请在执行修复前手动确认已关闭游戏。",
                    repairable=False,
                )
            )
        else:
            findings.append(
                DiagnosticFinding(
                    code="game_process_stopped",
                    severity="ok",
                    title="游戏未运行",
                    detail="当前可安全检查和修复运行环境。",
                )
            )

        # 2. Path writability & child-only reparse check
        reparse_conflicts: list[str] = []
        for probe_rel in ("winhttp.dll", "doorstop_config.ini", "BepInEx/core", "BepInEx/config", "BepInEx/plugins", "dotnet"):
            try:
                self._checked_child(game_root, probe_rel)
            except RuntimeSetupConflict:
                reparse_conflicts.append(probe_rel)
        if reparse_conflicts:
            findings.append(
                DiagnosticFinding(
                    code="child_reparse_point",
                    severity="error",
                    title="游戏目录内包含符号链接或联接",
                    detail=f"为防止误改外部文件，请先恢复普通目录：{', '.join(reparse_conflicts)}",
                    repairable=False,
                    affected_paths=tuple(reparse_conflicts),
                )
            )
        elif not os.access(game_root, os.W_OK):
            findings.append(
                DiagnosticFinding(
                    code="game_path_not_writable",
                    severity="error",
                    title="游戏目录不可写入",
                    detail=f"当前账户对 {game_root} 无写权限，请检查文件夹权限或管理员权限。",
                    repairable=False,
                )
            )
        else:
            findings.append(
                DiagnosticFinding(
                    code="game_path_ok",
                    severity="ok",
                    title="游戏目录与引擎识别正常",
                    detail=f"Unity 版本：{unity_version or '未检测到（测试/非标准文件）'}",
                    metadata={"unity_version": unity_version},
                )
            )

        # 3. Interrupted transaction / stale lockfile detection
        lock_file = game_root / OPERATION_LOCK_FILENAME
        lock_state = _lock_state_for_diagnosis(lock_file)
        if interrupted is not None:
            findings.append(
                DiagnosticFinding(
                    code="interrupted_transaction",
                    severity="error",
                    title="检测到上次运行环境修复意外中断",
                    detail=f"发现未完成的事务备份：{interrupted.name}，建议先一键还原备份或重新修复。",
                    repairable=True,
                    action_id="recover_transaction",
                    affected_paths=(str(interrupted),),
                )
            )
        elif lock_state == "stale":
            findings.append(
                DiagnosticFinding(
                    code="stale_operation_lock",
                    severity="warn",
                    title="发现残留的维护锁文件",
                    detail=f"存在 {OPERATION_LOCK_FILENAME}，如无其他工具箱实例运行，可在修复时自动清理。",
                    repairable=True,
                    action_id="clear_stale_lock",
                    affected_paths=(OPERATION_LOCK_FILENAME,),
                )
            )
        elif lock_state == "active_other":
            findings.append(
                DiagnosticFinding(
                    code="active_operation_lock",
                    severity="warn",
                    title="检测到正在进行的运行环境维护",
                    detail=f"另一个工具箱任务正在操作运行环境（{OPERATION_LOCK_FILENAME}），请等待完成。",
                    repairable=False,
                    affected_paths=(OPERATION_LOCK_FILENAME,),
                )
            )

        # 4. Doorstop, competing proxies & orphan <GameRoot>\core\ trap
        doorstop_issues: list[str] = []
        doorstop_paths: list[str] = []
        for rel in (".doorstop_version", "doorstop_config.ini", "winhttp.dll"):
            spec = self.runtime_manager._spec_by_path.get(rel.casefold())
            if spec is None:
                continue
            target = game_root / PurePosixPath(rel)
            if not target.exists():
                doorstop_issues.append(f"缺少 {rel}")
                doorstop_paths.append(rel)
            elif not self.runtime_manager._matches(target, spec):
                doorstop_issues.append(f"{rel} 版本不一致或已损坏")
                doorstop_paths.append(rel)
        doorstop_ini = game_root / "doorstop_config.ini"
        if doorstop_ini.is_file():
            try:
                ini_text = doorstop_ini.read_text(encoding="utf-8-sig")
                enabled = get_ini_value(ini_text, "General", "enabled")
                target_asm = get_ini_value(ini_text, "General", "target_assembly") or ""
                if enabled is not None and enabled.casefold() not in {"true", "1", "yes"}:
                    doorstop_issues.append("doorstop_config.ini 中 enabled 未开启")
                    if "doorstop_config.ini" not in doorstop_paths:
                        doorstop_paths.append("doorstop_config.ini")
                if target_asm and "mono" in target_asm.casefold():
                    doorstop_issues.append(f"doorstop 指向 Mono 目标：{target_asm}")
                    if "doorstop_config.ini" not in doorstop_paths:
                        doorstop_paths.append("doorstop_config.ini")
            except (OSError, UnicodeError):
                doorstop_issues.append("doorstop_config.ini 无法读取")
                if "doorstop_config.ini" not in doorstop_paths:
                    doorstop_paths.append("doorstop_config.ini")
        if doorstop_issues:
            findings.append(
                DiagnosticFinding(
                    code="doorstop_invalid",
                    severity="error",
                    title="Doorstop 引导组件缺失或不匹配",
                    detail="；".join(doorstop_issues),
                    repairable=True,
                    action_id="repair_framework",
                    affected_paths=tuple(doorstop_paths),
                )
            )

        orphan_core_dir = game_root / "core"
        orphan_core_files: list[str] = []
        if orphan_core_dir.is_dir() and not orphan_core_dir.is_symlink():
            for child in orphan_core_dir.iterdir():
                if child.is_file() and child.name.casefold().startswith(("bepinex", "0harmony", "il2cppinterop", "dobby", "cpp2il")):
                    orphan_core_files.append(f"core/{child.name}")
        if orphan_core_files:
            findings.append(
                DiagnosticFinding(
                    code="orphan_root_core",
                    severity="error",
                    title="检测到误解压到游戏根目录的 core/ 文件夹",
                    detail=f"发现 {len(orphan_core_files)} 个位于根目录 core/ 下的 BepInEx 文件（常见于旧替换包直接解压到根目录），建议备份清理。",
                    repairable=True,
                    action_id="clean_orphan_core",
                    affected_paths=tuple(sorted(orphan_core_files)),
                )
            )

        competing_proxies = [
            name
            for name in COMPETING_PROXY_DLLS
            if (game_root / name).is_file()
        ]
        if competing_proxies:
            findings.append(
                DiagnosticFinding(
                    code="competing_proxy_dlls",
                    severity="warn",
                    title="游戏根目录存在其他注入/代理 DLL",
                    detail=f"检测到 {', '.join(competing_proxies)}；若与 BepInEx 冲突请确认是否为 ReShade/其他工具，工具箱不会擅自删除。",
                    repairable=False,
                    affected_paths=tuple(competing_proxies),
                )
            )

        # 5. BepInEx core + dotnet completeness & Mono contamination
        mono_leftovers = [
            rel
            for rel in MONO_CONTAMINATION_FILES
            if (game_root / PurePosixPath(rel)).is_file()
        ]
        if mono_leftovers:
            findings.append(
                DiagnosticFinding(
                    code="mono_contamination",
                    severity="error",
                    title="检测到混入的 BepInEx 5 / Mono 文件",
                    detail=f"《失落城堡2》为 IL2CPP 游戏，混入 Mono 文件会导致启动失败：{', '.join(mono_leftovers)}",
                    repairable=True,
                    action_id="repair_framework",
                    affected_paths=tuple(mono_leftovers),
                )
            )

        missing_core: list[str] = []
        mismatched_core: list[str] = []
        for spec in self.runtime_manager.runtime_files:
            low = spec.path.casefold()
            if (
                low.endswith("bepinex.cfg")
                or self.runtime_manager._is_generated_unity_library(spec)
                or low.startswith("bepinex/unity-libs/")
            ):
                continue
            if low in {".doorstop_version", "doorstop_config.ini", "winhttp.dll"}:
                continue
            target = game_root / PurePosixPath(spec.path)
            if not target.exists():
                missing_core.append(spec.path)
            elif not self.runtime_manager._matches(target, spec):
                mismatched_core.append(spec.path)
        if missing_core or mismatched_core:
            parts = []
            if missing_core:
                parts.append(f"缺少 {len(missing_core)} 个运行库文件（如 {missing_core[0]}）")
            if mismatched_core:
                parts.append(f"{len(mismatched_core)} 个文件与配套版本不一致（如 {mismatched_core[0]}）")
            findings.append(
                DiagnosticFinding(
                    code="bepinex_core_mismatch" if mismatched_core else "bepinex_core_missing",
                    severity="error",
                    title="BepInEx 核心运行库不完整或版本不匹配",
                    detail="；".join(parts),
                    repairable=True,
                    action_id="repair_framework",
                    affected_paths=tuple((missing_core + mismatched_core)[:20]),
                    metadata={
                        "missing_count": len(missing_core),
                        "mismatched_count": len(mismatched_core),
                        "installed_version": bepinex_version,
                    },
                )
            )
        elif not doorstop_issues and not mono_leftovers:
            findings.append(
                DiagnosticFinding(
                    code="bepinex_core_ok",
                    severity="ok",
                    title="BepInEx 核心与 .NET 运行库完整",
                    detail=f"已安装版本：{bepinex_version or self.runtime_manager.runtime_version or '已校验'}",
                )
            )

        # 6. BepInEx.cfg [IL2CPP] & Console health
        cfg_rel = "BepInEx/config/BepInEx.cfg"
        cfg_path = game_root / PurePosixPath(cfg_rel)
        cfg_issues: list[str] = []
        cfg_unreadable = False
        if not cfg_path.is_file():
            cfg_issues.append("缺少 BepInEx.cfg")
        else:
            try:
                cfg_text = cfg_path.read_text(encoding="utf-8-sig")
                if console_is_enabled(cfg_text):
                    cfg_issues.append("调试控制台（Logging.Console）已开启")
                update_interop = get_ini_value(cfg_text, "IL2CPP", "UpdateInteropAssemblies")
                if update_interop is not None and update_interop.casefold() in {"false", "0", "no", "off"}:
                    cfg_issues.append("IL2CPP.UpdateInteropAssemblies 被禁用，游戏更新后无法自动刷新适配层")
                libs_src = get_ini_value(cfg_text, "IL2CPP", "UnityBaseLibrariesSource")
                if libs_src is not None:
                    stripped_src = libs_src.strip()
                    if not stripped_src:
                        cfg_issues.append("IL2CPP.UnityBaseLibrariesSource 为空")
                    elif unity_version and stripped_src.casefold().endswith(".zip") and "{version}" not in stripped_src.casefold():
                        if unity_version not in stripped_src:
                            cfg_issues.append(
                                f"UnityBaseLibrariesSource 指向旧版本 {stripped_src}（当前游戏为 Unity {unity_version}）"
                            )
            except (OSError, UnicodeError):
                cfg_unreadable = True
        if cfg_unreadable:
            findings.append(
                DiagnosticFinding(
                    code="bepinex_cfg_unreadable",
                    severity="error",
                    title="BepInEx.cfg 编码无法安全读取",
                    detail="现有 BepInEx.cfg 不是有效的 UTF-8 文本，为保护自定义配置不会自动覆盖，请先手动备份并检查编码。",
                    repairable=False,
                    affected_paths=(cfg_rel,),
                )
            )
        elif cfg_issues:
            findings.append(
                DiagnosticFinding(
                    code="bepinex_cfg_unhealthy",
                    severity="warn" if cfg_path.is_file() else "error",
                    title="BepInEx 配置需要修复",
                    detail="；".join(cfg_issues),
                    repairable=True,
                    action_id="repair_bepinex_cfg",
                    affected_paths=(cfg_rel,),
                )
            )

        # 7. unity-libs/*.zip EOCD/CRC integrity & outdated Unity zip cleanup
        unity_libs_dir = game_root / "BepInEx" / "unity-libs"
        corrupt_zips: list[str] = []
        stale_unity_zips: list[str] = []
        valid_current_zip = False
        if unity_libs_dir.is_dir() and not unity_libs_dir.is_symlink():
            for item in sorted(unity_libs_dir.glob("*.zip")):
                rel = f"BepInEx/unity-libs/{item.name}"
                try:
                    with zipfile.ZipFile(item, "r") as zf:
                        bad_member = zf.testzip()
                        if bad_member is not None or not zf.namelist():
                            corrupt_zips.append(rel)
                            continue
                except (zipfile.BadZipFile, OSError, RuntimeError):
                    corrupt_zips.append(rel)
                    continue
                if unity_version:
                    if item.stem == unity_version:
                        valid_current_zip = True
                    elif UNITY_VERSION_RE.fullmatch(item.stem):
                        stale_unity_zips.append(rel)
        if corrupt_zips:
            findings.append(
                DiagnosticFinding(
                    code="unity_libs_zip_corrupt",
                    severity="error",
                    title="Unity 基础库压缩包损坏（EOCD/CRC 错误）",
                    detail=f"损坏文件：{', '.join(corrupt_zips)}，会导致 BepInEx 启动失败，一键修复可自动清理重下或回填。",
                    repairable=True,
                    action_id="repair_unity_libs",
                    affected_paths=tuple(corrupt_zips),
                )
            )
        if stale_unity_zips:
            findings.append(
                DiagnosticFinding(
                    code="unity_libs_stale_version",
                    severity="warn",
                    title="存在旧版 Unity 基础库缓存",
                    detail=f"当前游戏为 Unity {unity_version}，残留旧包：{', '.join(stale_unity_zips)}。",
                    repairable=True,
                    action_id="repair_unity_libs",
                    affected_paths=tuple(stale_unity_zips),
                    metadata={"valid_current_zip": valid_current_zip},
                )
            )

        # 8. Interop freshness vs GameAssembly.dll + global-metadata.dat + LogOutput.log scan
        game_assembly = game_root / "GameAssembly.dll"
        metadata_dat = (
            game_root / "LostCastle2_Data" / "il2cpp_data" / "Metadata" / "global-metadata.dat"
        )
        interop_dir = game_root / "BepInEx" / "interop"
        interop_hash = interop_dir / "assembly-hash.txt"
        interop_core = interop_dir / "LC2.Core.dll"
        game_mtimes = [
            p.stat().st_mtime for p in (game_assembly, metadata_dat) if p.is_file()
        ]
        if game_mtimes and interop_dir.is_dir() and any(interop_dir.iterdir()):
            newest_game_mtime = max(game_mtimes)
            interop_markers = [
                p.stat().st_mtime for p in (interop_hash, interop_core) if p.is_file()
            ]
            if not interop_markers or min(interop_markers) + 1.0 < newest_game_mtime:
                findings.append(
                    DiagnosticFinding(
                        code="interop_stale",
                        severity="warn",
                        title="游戏已更新，BepInEx/interop 适配层已过期",
                        detail="检测到 GameAssembly.dll / global-metadata.dat 更新时间晚于 BepInEx/interop，一键清理缓存后下次进游戏将自动重建（首次约需 15–30 秒）。",
                        repairable=True,
                        action_id="clear_stale_interop",
                        affected_paths=("BepInEx/interop", "BepInEx/cache"),
                    )
                )

        log_path = game_root / "BepInEx" / "LogOutput.log"
        if log_path.is_file() and not log_path.is_symlink():
            try:
                with log_path.open("rb") as stream:
                    size = log_path.stat().st_size
                    if size > MAX_LOG_TAIL_BYTES:
                        stream.seek(size - MAX_LOG_TAIL_BYTES)
                    tail = stream.read(MAX_LOG_TAIL_BYTES).decode("utf-8-sig", errors="replace")
                matched_log_codes = [
                    code for marker, code in LOG_FATAL_MARKERS if marker in tail
                ]
                if matched_log_codes:
                    findings.append(
                        DiagnosticFinding(
                            code="bepinex_log_errors",
                            severity="warn",
                            title="上次 BepInEx 启动日志包含异常记录",
                            detail=f"日志命中：{', '.join(matched_log_codes)}（旧日志仅作参考，清理缓存后重启游戏可重新验证）。",
                            repairable="interop_generation_failed" in matched_log_codes
                            or "unity_libs_zip_corrupt" in matched_log_codes,
                            action_id=(
                                "clear_stale_interop"
                                if "interop_generation_failed" in matched_log_codes
                                else None
                            ),
                            affected_paths=("BepInEx/LogOutput.log",),
                            metadata={"matched_codes": matched_log_codes},
                        )
                    )
            except OSError:
                pass

        # 9. Toolbox plugins integrity (LC2CombatBridge + LC2ToolboxFeatures) & stale .pdb
        plugin_specs: list[tuple[str, RuntimeFileSpec]] = [
            ("LC2CombatBridge", self.runtime_manager.bridge)
        ]
        if self.runtime_manager.features is not None:
            plugin_specs.append(("LC2ToolboxFeatures", self.runtime_manager.features))
        toolbox_plugin_issues: list[str] = []
        toolbox_plugin_paths: list[str] = []
        stale_pdbs: list[str] = []
        for label, spec in plugin_specs:
            target = game_root / PurePosixPath(spec.path)
            if not target.exists():
                toolbox_plugin_issues.append(f"缺少 {label}")
                toolbox_plugin_paths.append(spec.path)
            elif not self.runtime_manager._matches(target, spec):
                toolbox_plugin_issues.append(f"{label} 需要更新")
                toolbox_plugin_paths.append(spec.path)
            pdb = target.with_suffix(".pdb")
            if pdb.is_file() and target.is_file():
                if abs(pdb.stat().st_mtime - target.stat().st_mtime) > 60:
                    stale_pdbs.append(pdb.relative_to(game_root).as_posix())
        if toolbox_plugin_issues:
            findings.append(
                DiagnosticFinding(
                    code="toolbox_plugins_mismatch",
                    severity="error",
                    title="工具箱内置插件缺失或版本落后",
                    detail="；".join(toolbox_plugin_issues),
                    repairable=True,
                    action_id="repair_toolbox_plugins",
                    affected_paths=tuple(toolbox_plugin_paths),
                )
            )
        if stale_pdbs:
            findings.append(
                DiagnosticFinding(
                    code="stale_plugin_pdb",
                    severity="warn",
                    title="检测到过期的调试符号文件（.pdb）",
                    detail=f"残留旧版符号：{', '.join(stale_pdbs)}，一键修复可安全清理。",
                    repairable=True,
                    action_id="clean_stale_pdb",
                    affected_paths=tuple(stale_pdbs),
                )
            )

        # 10. Third-party plugin dnfile scan (Mono / duplicate GUIDs / missing LC2.Core symbols)
        plugins_dir = game_root / "BepInEx" / "plugins"
        if plugins_dir.is_dir() and not plugins_dir.is_symlink():
            metadata_symbols = (
                _extract_metadata_symbols(metadata_dat) if metadata_dat.is_file() else None
            )
            mono_plugins: list[str] = []
            broken_symbol_plugins: list[dict[str, Any]] = []
            guids: dict[str, list[str]] = {}
            scanned = 0
            for root_dir, _dirs, filenames in os.walk(plugins_dir, followlinks=False):
                base_dir = Path(root_dir)
                for fname in filenames:
                    if not fname.casefold().endswith(".dll"):
                        continue
                    if scanned >= MAX_PLUGIN_SCAN_FILES:
                        break
                    dll_file = base_dir / fname
                    if dll_file.is_symlink():
                        continue
                    scanned += 1
                    rel = dll_file.relative_to(game_root).as_posix()
                    info = _inspect_plugin_dll(dll_file, metadata_symbols)
                    if info.get("is_mono") and not info.get("is_il2cpp"):
                        mono_plugins.append(rel)
                    guid = info.get("guid")
                    if guid:
                        guids.setdefault(str(guid), []).append(rel)
                    if info.get("missing_symbols"):
                        broken_symbol_plugins.append(
                            {"path": rel, "missing_symbols": info["missing_symbols"][:8]}
                        )
                if scanned >= MAX_PLUGIN_SCAN_FILES:
                    break
            if mono_plugins:
                findings.append(
                    DiagnosticFinding(
                        code="mono_third_party_plugins",
                        severity="warn",
                        title="发现不兼容的 Mono（BepInEx 5）插件",
                        detail=f"以下插件面向 Mono 架构，无法在《失落城堡2》IL2CPP 运行：{', '.join(mono_plugins)}（可勾选隔离）。",
                        repairable=False,
                        action_id="quarantine_plugins",
                        affected_paths=tuple(mono_plugins),
                    )
                )
            dup_guids = {g: paths for g, paths in guids.items() if len(paths) > 1}
            if dup_guids:
                dup_paths = tuple(sorted({p for paths in dup_guids.values() for p in paths}))
                findings.append(
                    DiagnosticFinding(
                        code="duplicate_plugin_guids",
                        severity="warn",
                        title="发现重复的插件 GUID（重复安装或新旧共存）",
                        detail=f"冲突 GUID：{', '.join(sorted(dup_guids))}，建议保留新版并隔离旧副本。",
                        repairable=False,
                        action_id="quarantine_plugins",
                        affected_paths=dup_paths,
                        metadata={"duplicates": dup_guids},
                    )
                )
            if broken_symbol_plugins:
                broken_paths = tuple(item["path"] for item in broken_symbol_plugins)
                findings.append(
                    DiagnosticFinding(
                        code="incompatible_plugin_symbols",
                        severity="warn",
                        title="部分已安装 MOD 引用了新版游戏已移除的接口",
                        detail=f"共 {len(broken_symbol_plugins)} 个插件可能与当前游戏版本不兼容：{', '.join(broken_paths[:5])}（可勾选隔离到 plugins_disabled）。",
                        repairable=False,
                        action_id="quarantine_plugins",
                        affected_paths=broken_paths,
                        metadata={"plugins": broken_symbol_plugins},
                    )
                )

        # Aggregate overall status & deduplicated repairable actions
        repairable_actions = tuple(
            dict.fromkeys(
                item.action_id
                for item in findings
                if item.repairable and item.action_id
            )
        )
        has_error = any(item.severity == "error" for item in findings)
        has_warn = any(item.severity == "warn" for item in findings)
        if has_error:
            status = "error"
            summary = f"发现 {sum(1 for f in findings if f.severity == 'error')} 项运行环境异常，建议一键修复"
        elif has_warn:
            status = "needs_attention"
            summary = f"运行环境基本可用，有 {sum(1 for f in findings if f.severity == 'warn')} 项建议处理"
        else:
            status = "ready"
            summary = "HUD / MOD 运行环境健康就绪"

        return EnvironmentDiagnosis(
            status=status,
            summary=summary,
            game_exe=resolved_exe,
            unity_version=unity_version,
            bepinex_version=bepinex_version,
            findings=tuple(findings),
            repairable_actions=repairable_actions,
            interrupted_transaction=interrupted,
            latest_backup=latest_backup,
        )

    def build_repair_plan(
        self,
        diagnosis: EnvironmentDiagnosis | None = None,
        *,
        quarantine_plugins: Iterable[str] = (),
    ) -> RepairPlan:
        diag = diagnosis if diagnosis is not None else self.diagnose()
        if diag.game_exe is None:
            raise RuntimeSetupError("请先在设置中定位 LostCastle2.exe。")
        actions = list(diag.repairable_actions)
        descriptions: list[str] = []
        affected: list[str] = []
        label_map = {
            "recover_transaction": "恢复或清理上次未完成的运行环境修复事务",
            "clear_stale_lock": "清理残留的维护锁文件",
            "repair_framework": "备份并安装/更新配套 BepInEx IL2CPP 框架（保留全部用户 MOD 与配置）",
            "clean_orphan_core": "备份并清理误解压到游戏根目录的 core/ 文件",
            "repair_bepinex_cfg": "修复 BepInEx.cfg 中的 IL2CPP 与控制台配置（保留自定义项）",
            "repair_unity_libs": "清理损坏或旧版 unity-libs 压缩包并准备当前 Unity 版本基础库",
            "clear_stale_interop": "备份并清理过期 BepInEx/interop 与 cache 缓存（下次启动游戏自动重建）",
            "repair_toolbox_plugins": "安装/更新工具箱配套插件（LC2CombatBridge / LC2ToolboxFeatures）",
            "clean_stale_pdb": "清理过期的插件调试符号 (.pdb)",
        }
        for action in actions:
            descriptions.append(label_map.get(action, action))
        for item in diag.findings:
            if item.repairable:
                affected.extend(item.affected_paths)

        normalized_quarantine = tuple(
            dict.fromkeys(normalized_relative_path(p) for p in quarantine_plugins if p)
        )
        if normalized_quarantine:
            descriptions.append(
                f"将选中的 {len(normalized_quarantine)} 个冲突/不兼容插件安全隔离至 BepInEx/plugins_disabled/"
            )
            affected.extend(normalized_quarantine)

        will_replace = (
            "repair_framework" in actions
            and self.runtime_manager.has_existing_bepinex(diag.game_exe)
        )
        return RepairPlan(
            game_exe=diag.game_exe,
            actions=tuple(actions),
            descriptions=tuple(descriptions),
            will_replace_existing_bepinex=will_replace,
            quarantine_plugins=normalized_quarantine,
            affected_paths=tuple(dict.fromkeys(affected)),
        )

    def _check_game_stopped(self, game_exe: Path) -> None:
        for _ in range(2):
            if self.game_running_provider(game_exe) is not False:
                raise RuntimeSetupGameRunning("请先完全关闭《失落城堡2》，再执行运行环境修复。")

    @staticmethod
    def _write_atomic(target: Path, content: bytes) -> None:
        RuntimeSetupManager._write_atomic(target, content)

    def repair(
        self,
        plan: RepairPlan | None = None,
        *,
        confirm_replace_existing: bool = False,
        quarantine_plugins: Iterable[str] = (),
    ) -> RepairResult:
        """Execute a transactional, reversible repair with lockfile, backup, readback & auto-rollback."""
        if plan is not None:
            game_exe = self._resolve_game_exe(plan.game_exe)
            if game_exe is None:
                raise RuntimeSetupError("请先在设置中定位 LostCastle2.exe。")
        else:
            game_exe = self._resolve_game_exe()
            if game_exe is None:
                raise RuntimeSetupError("请先在设置中定位 LostCastle2.exe。")

        game_root = game_exe.parent
        if not os.access(game_root, os.W_OK):
            raise RuntimeSetupError(f"游戏目录不可写入：{game_root}")
        self._check_game_stopped(game_exe)

        failure_result: RepairResult | None = None
        early_result: RepairResult | None = None
        backup_dir: Path | None = None
        applied_actions: list[str] = []

        with RuntimeOperationLock(game_root):
            self._check_game_stopped(game_exe)
            diag_before = self.diagnose(game_exe)

            # P1-2: Recover any interrupted transaction back to true pre-repair state
            # BEFORE computing new diffs or creating a new backup receipt.
            recovered_interrupted_dir: Path | None = None
            if diag_before.interrupted_transaction is not None:
                recovered_interrupted_dir = self._recover_interrupted_transaction_locked(
                    game_exe, diag_before.interrupted_transaction
                )
                applied_actions.append("recover_transaction")
                diag_before = self.diagnose(game_exe)

            if plan is None:
                active_plan = self.build_repair_plan(
                    diag_before, quarantine_plugins=quarantine_plugins
                )
            else:
                # P1-1: Never trust stale pre-preview replacement consent; recompute under lock.
                filtered_actions = tuple(
                    action
                    for action in plan.actions
                    if not (
                        recovered_interrupted_dir is not None
                        and action == "recover_transaction"
                    )
                )
                will_replace_now = (
                    "repair_framework" in filtered_actions
                    and self.runtime_manager.has_existing_bepinex(game_exe)
                )
                active_plan = RepairPlan(
                    game_exe=game_exe,
                    actions=filtered_actions,
                    descriptions=plan.descriptions,
                    will_replace_existing_bepinex=will_replace_now,
                    quarantine_plugins=plan.quarantine_plugins,
                    affected_paths=plan.affected_paths,
                )

            if active_plan.empty:
                if recovered_interrupted_dir is not None:
                    early_result = RepairResult(
                        ok=True,
                        rolled_back=True,
                        summary="已自动回滚并恢复上次中断的运行环境修复事务。",
                        backup_path=recovered_interrupted_dir,
                        diagnosis_after=None,
                        actions_applied=tuple(applied_actions),
                    )
                else:
                    early_result = RepairResult(
                        ok=True,
                        rolled_back=False,
                        summary="运行环境当前无需修复。",
                        backup_path=diag_before.latest_backup,
                        diagnosis_after=None,
                    )
            else:
                if active_plan.will_replace_existing_bepinex and not confirm_replace_existing:
                    raise RuntimeSetupConflict(
                        "检测到已有 BepInEx 运行环境，需要用户确认后再备份并替换为配套版本。"
                    )

                # Pre-validate bundle before mutating disk
                bundle_contents: dict[str, bytes] = {}
                bridge_bytes: bytes | None = None
                features_bytes: bytes | None = None
                if any(a in active_plan.actions for a in ("repair_framework", "repair_toolbox_plugins")):
                    archive_path = self.runtime_manager._bundle_file(self.runtime_manager.runtime_archive)
                    bundle_contents = self.runtime_manager._read_runtime_contents(archive_path)
                    bridge_bytes = self.runtime_manager._bundle_file(
                        self.runtime_manager._bridge_bundle_spec()
                    ).read_bytes()
                    if self.runtime_manager.features is not None:
                        features_bytes = self.runtime_manager._bundle_file(
                            RuntimeFileSpec(
                                self.runtime_manager.features.path.split("/")[-1],
                                self.runtime_manager.features.size_bytes,
                                self.runtime_manager.features.sha256,
                            )
                        ).read_bytes()

                # Compute exact file-level mutation table: relative -> new_bytes (or None for delete)
                changes: dict[str, bytes | None] = {}
                quarantine_moves: list[tuple[str, str]] = []  # (orig_rel, disabled_rel)
                unity_version = diag_before.unity_version

                if "repair_framework" in active_plan.actions:
                    applied_actions.append("repair_framework")
                    for rel, content in bundle_contents.items():
                        low_rel = rel.casefold()
                        if low_rel.endswith("bepinex.cfg"):
                            continue
                        if (
                            unity_version
                            and low_rel.startswith("bepinex/unity-libs/")
                            and low_rel.endswith(".zip")
                            and Path(rel).stem != unity_version
                        ):
                            continue
                        changes[rel] = content
                    # Clean Mono contamination + obsolete files in BepInEx/core and dotnet
                    desired_folded = {r.casefold() for r in bundle_contents}
                    for rel in MONO_CONTAMINATION_FILES:
                        if (game_root / PurePosixPath(rel)).is_file():
                            changes[rel] = None
                    for clean_root in ("BepInEx/core", "dotnet"):
                        root_path = self._checked_child(game_root, clean_root)
                        if root_path.is_dir():
                            for dirpath, _dirs, filenames in os.walk(root_path, followlinks=False):
                                base = Path(dirpath)
                                for fname in filenames:
                                    rel = (base / fname).relative_to(game_root).as_posix()
                                    if rel.casefold() not in desired_folded:
                                        changes[rel] = None

                if "repair_framework" in active_plan.actions or "repair_toolbox_plugins" in active_plan.actions:
                    if "repair_toolbox_plugins" in active_plan.actions:
                        applied_actions.append("repair_toolbox_plugins")
                    if bridge_bytes is not None:
                        changes[self.runtime_manager.bridge.path] = bridge_bytes
                    if self.runtime_manager.features is not None and features_bytes is not None:
                        changes[self.runtime_manager.features.path] = features_bytes

                if "clean_orphan_core" in active_plan.actions:
                    applied_actions.append("clean_orphan_core")
                    orphan_dir = game_root / "core"
                    if orphan_dir.is_dir() and not orphan_dir.is_symlink():
                        for item in orphan_dir.rglob("*"):
                            if item.is_file() and not item.is_symlink():
                                changes[item.relative_to(game_root).as_posix()] = None

                if "clean_stale_pdb" in active_plan.actions:
                    applied_actions.append("clean_stale_pdb")
                    for finding in diag_before.findings:
                        if finding.code == "stale_plugin_pdb":
                            for rel in finding.affected_paths:
                                if (game_root / PurePosixPath(rel)).is_file():
                                    changes[rel] = None

                if "repair_bepinex_cfg" in active_plan.actions or "repair_framework" in active_plan.actions:
                    if "repair_bepinex_cfg" in active_plan.actions:
                        applied_actions.append("repair_bepinex_cfg")
                    cfg_rel = "BepInEx/config/BepInEx.cfg"
                    cfg_target = self._checked_child(game_root, cfg_rel)
                    if cfg_target.is_file():
                        try:
                            cfg_text = cfg_target.read_text(encoding="utf-8-sig")
                        except (OSError, UnicodeError) as exc:
                            # P1-3: Never replace an unreadable/non-UTF-8 custom BepInEx.cfg.
                            raise RuntimeSetupConflict(
                                "现有 BepInEx.cfg 不是有效的 UTF-8 文本，为保护自定义配置未自动覆盖，请先手动备份并检查该文件。"
                            ) from exc
                    elif self.runtime_manager.generated_config is not None:
                        cfg_text = self.runtime_manager.generated_config[1]
                    elif cfg_rel in bundle_contents:
                        cfg_text = bundle_contents[cfg_rel].decode("utf-8-sig")
                    else:
                        cfg_text = ""
                    repaired_cfg = disable_console(cfg_text)
                    repaired_cfg = set_ini_value(
                        repaired_cfg, "IL2CPP", "UpdateInteropAssemblies", "true"
                    )
                    current_src = (
                        get_ini_value(repaired_cfg, "IL2CPP", "UnityBaseLibrariesSource") or ""
                    ).strip()
                    needs_src_fix = (
                        not current_src
                        or (
                            unity_version is not None
                            and current_src.casefold().endswith(".zip")
                            and "{version}" not in current_src.casefold()
                            and unity_version not in current_src
                        )
                    )
                    if needs_src_fix:
                        repaired_cfg = set_ini_value(
                            repaired_cfg,
                            "IL2CPP",
                            "UnityBaseLibrariesSource",
                            DEFAULT_UNITY_LIBS_URL,
                        )
                    changes[cfg_rel] = repaired_cfg.encode("utf-8")

                if "repair_unity_libs" in active_plan.actions:
                    applied_actions.append("repair_unity_libs")
                    for finding in diag_before.findings:
                        if finding.code in {"unity_libs_zip_corrupt", "unity_libs_stale_version"}:
                            for rel in finding.affected_paths:
                                if (game_root / PurePosixPath(rel)).is_file():
                                    changes[rel] = None
                    if unity_version and self.unity_libs_seed_dir is not None:
                        seed_zip = self.unity_libs_seed_dir / f"{unity_version}.zip"
                        if seed_zip.is_file():
                            try:
                                with zipfile.ZipFile(seed_zip, "r") as zf:
                                    if zf.testzip() is None and zf.namelist():
                                        changes[f"BepInEx/unity-libs/{unity_version}.zip"] = (
                                            seed_zip.read_bytes()
                                        )
                            except (zipfile.BadZipFile, OSError):
                                pass

                if "clear_stale_interop" in active_plan.actions or "repair_framework" in active_plan.actions:
                    if "clear_stale_interop" in active_plan.actions:
                        applied_actions.append("clear_stale_interop")
                    for cache_root in ("BepInEx/interop", "BepInEx/cache", "BepInEx/unhollowed"):
                        cpath = self._checked_child(game_root, cache_root)
                        if cpath.is_dir():
                            for dirpath, _dirs, filenames in os.walk(cpath, followlinks=False):
                                base = Path(dirpath)
                                for fname in filenames:
                                    rel = (base / fname).relative_to(game_root).as_posix()
                                    changes[rel] = None

                if active_plan.quarantine_plugins:
                    applied_actions.append("quarantine_plugins")
                    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
                    for rel in active_plan.quarantine_plugins:
                        src = self._checked_child(game_root, rel)
                        if src.is_file() and rel.casefold().startswith("bepinex/plugins/"):
                            sub = rel[len("BepInEx/plugins/") :]
                            dst_rel = f"BepInEx/plugins_disabled/{stamp}/{sub}"
                            quarantine_moves.append((rel, dst_rel))

                if "clear_stale_lock" in active_plan.actions:
                    applied_actions.append("clear_stale_lock")

                # Deduplicate no-op replacements (identical bytes already on disk)
                effective_changes: dict[str, bytes | None] = {}
                originals: dict[str, dict[str, Any] | None] = {}
                for rel, replacement in sorted(changes.items()):
                    target = self._checked_child(game_root, rel)
                    if target.exists() and not target.is_file():
                        raise RuntimeSetupConflict(f"目标路径被目录占用：{rel}")
                    if target.is_file():
                        old_size = target.stat().st_size
                        old_sha = file_sha256(target)
                        if replacement is not None and old_size == len(replacement) and old_sha == _sha256_bytes(replacement):
                            continue
                        originals[rel] = {"size_bytes": old_size, "sha256": old_sha}
                        effective_changes[rel] = replacement
                    elif replacement is not None:
                        originals[rel] = None
                        effective_changes[rel] = replacement

                # Create backup transaction folder & receipt
                backup_base = self._backup_base(game_root)
                backup_dir = backup_base / (
                    "bepinex_repair_"
                    + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
                    + "-"
                    + uuid.uuid4().hex[:8]
                )
                backup_dir.mkdir(parents=True, exist_ok=False)
                receipt_path = backup_dir / RESTORE_MANIFEST_FILENAME
                receipt: dict[str, Any] = {
                    "schema_version": 2,
                    "kind": "runtime_doctor_repair",
                    "created_at": _utc_now(),
                    "game_exe": str(game_exe),
                    "actions": applied_actions,
                    "state": "preparing",
                    "originals": originals,
                    "replacements": {
                        rel: None
                        if content is None
                        else {"size_bytes": len(content), "sha256": _sha256_bytes(content)}
                        for rel, content in effective_changes.items()
                    },
                    "quarantine_moves": [
                        {"original": src, "quarantined": dst}
                        for src, dst in quarantine_moves
                    ],
                }
                if recovered_interrupted_dir is not None:
                    receipt["recovered_from"] = recovered_interrupted_dir.name
                self._write_atomic(
                    receipt_path, json.dumps(receipt, ensure_ascii=False, indent=2).encode("utf-8")
                )

                # Back up every existing original file & verify readback SHA-256
                for rel, identity in originals.items():
                    if identity is None:
                        continue
                    src = self._checked_child(game_root, rel)
                    saved = backup_dir / "original" / PurePosixPath(rel)
                    saved.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, saved)
                    if saved.stat().st_size != identity["size_bytes"] or file_sha256(saved) != identity["sha256"]:
                        raise RuntimeSetupError(f"修复前备份校验失败：{rel}")
                receipt["state"] = "prepared"
                self._write_atomic(
                    receipt_path, json.dumps(receipt, ensure_ascii=False, indent=2).encode("utf-8")
                )

                # Final process check immediately before mutating
                self._check_game_stopped(game_exe)
                receipt["state"] = "applying"
                self._write_atomic(
                    receipt_path, json.dumps(receipt, ensure_ascii=False, indent=2).encode("utf-8")
                )

                touched: list[str] = []
                moved_quarantines: list[tuple[str, str]] = []
                try:
                    for rel, content in effective_changes.items():
                        target = self._checked_child(game_root, rel)
                        touched.append(rel)
                        if content is None:
                            if target.is_file():
                                target.unlink()
                        else:
                            self._write_atomic(target, content)

                    for src_rel, dst_rel in quarantine_moves:
                        src = self._checked_child(game_root, src_rel)
                        dst = self._checked_child(game_root, dst_rel)
                        dst.parent.mkdir(parents=True, exist_ok=True)
                        shutil.move(str(src), str(dst))
                        moved_quarantines.append((src_rel, dst_rel))

                    # Prune empty orphan root core/ and cleared interop/cache dirs
                    for prune_rel in ("core", "BepInEx/interop", "BepInEx/cache", "BepInEx/unhollowed"):
                        prune_dir = game_root / PurePosixPath(prune_rel)
                        if prune_dir.is_dir() and not prune_dir.is_symlink():
                            try:
                                if not any(prune_dir.rglob("*")):
                                    shutil.rmtree(prune_dir)
                            except OSError:
                                pass

                    # Post-write readback verification (catches AV real-time deletion of winhttp.dll etc.!)
                    for rel, content in effective_changes.items():
                        if content is None:
                            continue
                        target = self._checked_child(game_root, rel)
                        if (
                            not target.is_file()
                            or target.stat().st_size != len(content)
                            or file_sha256(target) != _sha256_bytes(content)
                        ):
                            raise RuntimeSetupError(
                                f"修复后文件回读失败（可能被杀毒软件拦截或删除）：{rel}"
                            )

                    receipt["state"] = "complete"
                    self._write_atomic(
                        receipt_path, json.dumps(receipt, ensure_ascii=False, indent=2).encode("utf-8")
                    )
                    self.runtime_manager.last_backup_path = backup_dir
                except Exception as exc:
                    rollback_errors = self._rollback_transaction(
                        game_root, backup_dir, originals, touched, moved_quarantines
                    )
                    receipt["state"] = "rollback_failed" if rollback_errors else "rolled_back"
                    receipt["error"] = str(exc)
                    receipt["rollback_errors"] = rollback_errors
                    self._write_atomic(
                        receipt_path, json.dumps(receipt, ensure_ascii=False, indent=2).encode("utf-8")
                    )
                    failure_result = RepairResult(
                        ok=False,
                        rolled_back=not rollback_errors,
                        summary=(
                            f"修复失败，已自动回滚原文件：{exc}"
                            if not rollback_errors
                            else f"修复失败且部分回滚失败，请参考备份目录：{backup_dir}"
                        ),
                        backup_path=backup_dir,
                        diagnosis_after=None,
                        actions_applied=tuple(applied_actions),
                        errors=(str(exc), *rollback_errors),
                    )

        diag_after = self.diagnose(game_exe)
        if early_result is not None:
            return RepairResult(
                ok=early_result.ok,
                rolled_back=early_result.rolled_back,
                summary=early_result.summary,
                backup_path=early_result.backup_path,
                diagnosis_after=diag_after,
                actions_applied=early_result.actions_applied,
                errors=early_result.errors,
            )
        if failure_result is not None:
            return RepairResult(
                ok=failure_result.ok,
                rolled_back=failure_result.rolled_back,
                summary=failure_result.summary,
                backup_path=failure_result.backup_path,
                diagnosis_after=diag_after,
                actions_applied=failure_result.actions_applied,
                errors=failure_result.errors,
            )
        return RepairResult(
            ok=not diag_after.has_errors,
            rolled_back=False,
            summary=(
                "运行环境已自动修复并通过回读校验。"
                if not diag_after.has_errors
                else f"已完成修复操作，但仍有待处理项：{diag_after.summary}"
            ),
            backup_path=backup_dir,
            diagnosis_after=diag_after,
            actions_applied=tuple(applied_actions),
        )

    @staticmethod
    def _receipt_path_for(backup_dir: Path) -> Path | None:
        for name in (RESTORE_MANIFEST_FILENAME, "manifest.json"):
            candidate = backup_dir / name
            if candidate.is_file() and not candidate.is_symlink():
                return candidate
        return None

    def _recover_interrupted_transaction_locked(
        self,
        game_exe: Path,
        interrupted_dir: Path,
    ) -> Path:
        """Roll back an interrupted repair back to its true pre-repair state before retrying."""
        receipt_path = self._receipt_path_for(interrupted_dir)
        if receipt_path is None:
            raise RuntimeSetupError(f"中断的备份缺少清单文件，无法自动恢复：{interrupted_dir.name}")
        try:
            receipt = json.loads(receipt_path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            raise RuntimeSetupError(f"无法读取中断事务清单：{interrupted_dir.name}") from exc
        if not isinstance(receipt, dict):
            raise RuntimeSetupError(f"中断事务清单格式无效：{interrupted_dir.name}")
        if not _receipt_matches_game_exe(receipt, game_exe):
            raise RuntimeSetupConflict("中断的修复备份不属于当前游戏目录，已拒绝自动恢复。")

        state = str(receipt.get("state") or "")
        originals = receipt.get("originals")
        if not isinstance(originals, dict):
            raise RuntimeSetupError(f"中断事务清单缺少原文件记录：{interrupted_dir.name}")
        quarantine_moves = [
            (str(row["original"]), str(row["quarantined"]))
            for row in receipt.get("quarantine_moves", [])
            if isinstance(row, dict) and row.get("original") and row.get("quarantined")
        ]

        def finalize_recovered() -> None:
            receipt["state"] = "recovered"
            receipt["recovered_at"] = _utc_now()
            self._write_atomic(
                receipt_path, json.dumps(receipt, ensure_ascii=False, indent=2).encode("utf-8")
            )

        if state in {"prepared", "applying", "rollback_failed"} and (originals or quarantine_moves):
            _preflight_ok, _rolled_back, errors = self._restore_from_receipt_locked(
                game_exe.parent,
                interrupted_dir,
                originals,
                list(originals.keys()),
                quarantine_moves,
                strict_quarantine=False,
                enable_self_rollback=True,
                on_before_commit=finalize_recovered,
            )
            if errors:
                raise RuntimeSetupError(
                    f"无法安全回滚上次中断的修复事务（原备份已完整保留）：{'; '.join(errors[:3])}"
                )
        else:
            finalize_recovered()
        return interrupted_dir

    def _preflight_restore_locked(
        self,
        game_root: Path,
        backup_dir: Path,
        originals: dict[str, dict[str, Any] | None],
        touched: list[str],
        quarantine_moves: list[tuple[str, str]],
        *,
        strict_quarantine: bool,
    ) -> dict[str, bytes]:
        """Validate every backup file SHA-256 and quarantined DLL BEFORE touching any live file."""
        orig_root = (backup_dir / "original").resolve()
        for src_rel, dst_rel in quarantine_moves:
            src = self._checked_child(game_root, src_rel)
            dst = self._checked_child(game_root, dst_rel)
            if src.is_symlink() or dst.is_symlink():
                raise RuntimeSetupConflict(f"隔离插件路径包含符号链接：{src_rel}")
            if dst.is_file():
                if src.exists():
                    raise RuntimeSetupConflict(f"原插件路径已存在文件，无法还原隔离插件：{src_rel}")
            elif strict_quarantine or not src.is_file():
                raise RuntimeSetupError(f"隔离目录缺少待还原插件：{dst_rel}")

        verified_payloads: dict[str, bytes] = {}
        for rel in touched:
            target = self._checked_child(game_root, rel)
            if target.exists() and not target.is_file():
                raise RuntimeSetupConflict(f"目标路径被目录占用：{rel}")
            original = originals.get(rel)
            if original is None:
                continue
            if (
                not isinstance(original, dict)
                or not isinstance(original.get("sha256"), str)
                or not isinstance(original.get("size_bytes"), int)
            ):
                raise RuntimeSetupError(f"备份清单中文件记录无效：{rel}")
            saved = (backup_dir / "original" / PurePosixPath(rel))
            if saved.is_symlink():
                raise RuntimeSetupConflict(f"备份目录包含不安全的符号链接：{rel}")
            try:
                saved_resolved = saved.resolve()
                if not saved_resolved.is_relative_to(orig_root):
                    raise RuntimeSetupConflict(f"备份文件路径越界：{rel}")
            except OSError as exc:
                raise RuntimeSetupError(f"无法定位备份文件：{rel}") from exc
            if not saved.is_file():
                raise RuntimeSetupError(f"备份缺少原文件：{rel}")
            payload = saved.read_bytes()
            if (
                len(payload) != original["size_bytes"]
                or _sha256_bytes(payload) != original["sha256"].upper()
            ):
                raise RuntimeSetupError(f"备份原文件校验失败（未修改游戏目录）：{rel}")
            verified_payloads[rel] = payload
        return verified_payloads

    def _restore_from_receipt_locked(
        self,
        game_root: Path,
        backup_dir: Path,
        originals: dict[str, dict[str, Any] | None],
        touched: list[str],
        quarantine_moves: list[tuple[str, str]],
        *,
        strict_quarantine: bool,
        enable_self_rollback: bool,
        on_before_commit: Callable[[], None] | None = None,
    ) -> tuple[bool, bool, list[str]]:
        """Transactional restore: preflight SHA-256 -> pre-restore snapshot -> atomic apply -> readback.

        Returns (preflight_ok, self_rolled_back, errors).
        """
        try:
            verified_payloads = self._preflight_restore_locked(
                game_root,
                backup_dir,
                originals,
                touched,
                quarantine_moves,
                strict_quarantine=strict_quarantine,
            )
        except Exception as exc:
            return False, False, [str(exc)]

        applied_files: list[str] = []
        moved_back: list[tuple[str, str]] = []
        with tempfile.TemporaryDirectory(prefix="lc2-pre-restore-") as snap_dir_str:
            snap_root = Path(snap_dir_str)
            pre_snapshot: dict[str, Path | None] = {}
            if enable_self_rollback:
                try:
                    for rel in touched:
                        target = self._checked_child(game_root, rel)
                        if target.is_file():
                            snap_file = snap_root / PurePosixPath(rel)
                            snap_file.parent.mkdir(parents=True, exist_ok=True)
                            shutil.copy2(target, snap_file)
                            pre_snapshot[rel] = snap_file
                        else:
                            pre_snapshot[rel] = None
                except Exception as exc:
                    return False, False, [f"建立还原前快照失败：{exc}"]

            try:
                for src_rel, dst_rel in reversed(quarantine_moves):
                    src = self._checked_child(game_root, src_rel)
                    dst = self._checked_child(game_root, dst_rel)
                    if dst.is_file():
                        src.parent.mkdir(parents=True, exist_ok=True)
                        shutil.move(str(dst), str(src))
                        moved_back.append((src_rel, dst_rel))

                for rel in reversed(touched):
                    target = self._checked_child(game_root, rel)
                    original = originals.get(rel)
                    applied_files.append(rel)
                    if original is None:
                        if target.is_file():
                            target.unlink()
                    else:
                        self._write_atomic(target, verified_payloads[rel])

                # Full post-restore readback verification
                for rel in touched:
                    target = self._checked_child(game_root, rel)
                    original = originals.get(rel)
                    if original is None:
                        if target.exists():
                            raise RuntimeSetupError(f"还原后残留新增文件：{rel}")
                    else:
                        if (
                            not target.is_file()
                            or target.stat().st_size != original["size_bytes"]
                            or file_sha256(target) != original["sha256"].upper()
                        ):
                            raise RuntimeSetupError(f"还原文件回读校验失败：{rel}")
                for src_rel, _dst_rel in quarantine_moves:
                    if not self._checked_child(game_root, src_rel).is_file():
                        raise RuntimeSetupError(f"隔离插件还原后缺失：{src_rel}")
                if on_before_commit is not None:
                    on_before_commit()
                return True, False, []
            except Exception as exc:
                errors = [str(exc)]
                if not enable_self_rollback:
                    return True, False, errors
                rollback_errors: list[str] = []
                for rel in reversed(applied_files):
                    try:
                        target = self._checked_child(game_root, rel)
                        snap_file = pre_snapshot.get(rel)
                        if snap_file is None:
                            if target.is_file():
                                target.unlink()
                        else:
                            self._write_atomic(target, snap_file.read_bytes())
                    except Exception as rb_err:
                        rollback_errors.append(f"self_rollback {rel}: {rb_err}")
                for src_rel, dst_rel in reversed(moved_back):
                    try:
                        src = self._checked_child(game_root, src_rel)
                        dst = self._checked_child(game_root, dst_rel)
                        if src.is_file():
                            dst.parent.mkdir(parents=True, exist_ok=True)
                            shutil.move(str(src), str(dst))
                    except Exception as rb_err:
                        rollback_errors.append(f"self_rollback_quarantine {src_rel}: {rb_err}")
                return True, not rollback_errors, [*errors, *rollback_errors]

    def _rollback_transaction(
        self,
        game_root: Path,
        backup_dir: Path,
        originals: dict[str, dict[str, Any] | None],
        touched: list[str],
        moved_quarantines: list[tuple[str, str]],
    ) -> list[str]:
        """Unwind an aborted repair, verifying every saved backup SHA-256 BEFORE writing live files."""
        errors: list[str] = []
        for src_rel, dst_rel in reversed(moved_quarantines):
            try:
                src = self._checked_child(game_root, src_rel)
                dst = self._checked_child(game_root, dst_rel)
                if not dst.is_file():
                    raise RuntimeSetupError(f"隔离目录缺少待还原插件：{dst_rel}")
                src.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(dst), str(src))
            except Exception as err:
                errors.append(f"restore_quarantine {src_rel}: {err}")
        for rel in reversed(touched):
            try:
                target = self._checked_child(game_root, rel)
                original = originals.get(rel)
                if original is None:
                    if target.is_file():
                        target.unlink()
                else:
                    saved = backup_dir / "original" / PurePosixPath(rel)
                    if not saved.is_file() or saved.is_symlink():
                        raise RuntimeSetupError(f"备份原文件缺失：{rel}")
                    payload = saved.read_bytes()
                    if (
                        len(payload) != original["size_bytes"]
                        or _sha256_bytes(payload) != original["sha256"].upper()
                    ):
                        raise RuntimeSetupError(f"备份原文件哈希校验失败，未覆盖游戏文件：{rel}")
                    self._write_atomic(target, payload)
                    if file_sha256(target) != original["sha256"].upper():
                        raise RuntimeSetupError("恢复文件哈希不一致")
            except Exception as err:
                errors.append(f"restore {rel}: {err}")
        return errors

    def restore_last_backup(
        self,
        game_exe: Path | None = None,
        *,
        backup_path: Path | None = None,
    ) -> RepairResult:
        """One-click manual rollback of the latest (or specified) backup transaction."""
        resolved_exe = self._resolve_game_exe(game_exe)
        if resolved_exe is None:
            raise RuntimeSetupError("请先在设置中定位 LostCastle2.exe。")
        game_root = resolved_exe.parent
        self._check_game_stopped(resolved_exe)

        with RuntimeOperationLock(game_root):
            self._check_game_stopped(resolved_exe)
            target_backup = (
                backup_path.resolve()
                if backup_path is not None
                else self._find_backups(resolved_exe)[0]
            )
            if target_backup is None or not target_backup.is_dir():
                raise RuntimeSetupError("未找到属于当前游戏目录的可还原运行环境备份。")

            receipt_path = self._receipt_path_for(target_backup)
            if receipt_path is None:
                raise RuntimeSetupError("备份缺少清单文件，无法安全还原。")
            try:
                receipt = json.loads(receipt_path.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError) as exc:
                raise RuntimeSetupError("备份清单文件已损坏，无法安全还原。") from exc
            if not isinstance(receipt, dict):
                raise RuntimeSetupError("备份清单格式无效。")
            # P0-1: Refuse to apply a backup belonging to a different game installation.
            if not _receipt_matches_game_exe(receipt, resolved_exe):
                raise RuntimeSetupConflict("该备份属于其他游戏目录，无法还原到当前游戏。")

            originals = receipt.get("originals")
            if not isinstance(originals, dict):
                raise RuntimeSetupError("备份清单格式无效。")
            quarantine_moves = [
                (str(row["original"]), str(row["quarantined"]))
                for row in receipt.get("quarantine_moves", [])
                if isinstance(row, dict) and row.get("original") and row.get("quarantined")
            ]
            receipt_state = str(receipt.get("state") or "")
            strict_quarantine = receipt_state not in {"preparing", "prepared", "applying"}

            def finalize_restored() -> None:
                receipt["state"] = "restored"
                receipt["restored_at"] = _utc_now()
                self._write_atomic(
                    receipt_path, json.dumps(receipt, ensure_ascii=False, indent=2).encode("utf-8")
                )

            preflight_ok, self_rolled_back, errors = self._restore_from_receipt_locked(
                game_root,
                target_backup,
                originals,
                list(originals.keys()),
                quarantine_moves,
                strict_quarantine=strict_quarantine,
                enable_self_rollback=True,
                on_before_commit=finalize_restored,
            )
            if errors:
                if not preflight_ok or self_rolled_back:
                    receipt["last_restore_error"] = "; ".join(errors[:3])
                    try:
                        self._write_atomic(
                            receipt_path, json.dumps(receipt, ensure_ascii=False, indent=2).encode("utf-8")
                        )
                    except OSError:
                        pass
                else:
                    receipt["state"] = "restore_failed"
                    receipt["restored_at"] = _utc_now()
                    receipt["restore_errors"] = errors
                    try:
                        self._write_atomic(
                            receipt_path, json.dumps(receipt, ensure_ascii=False, indent=2).encode("utf-8")
                        )
                    except OSError:
                        pass

        diag_after = self.diagnose(resolved_exe)
        if not errors:
            summary = f"已从备份还原运行环境：{target_backup.name}"
            rolled_back_flag = True
        elif not preflight_ok:
            summary = f"备份还原前校验失败（未修改游戏目录）：{'; '.join(errors[:3])}"
            rolled_back_flag = False
        elif self_rolled_back:
            summary = f"备份还原失败，已恢复至还原前状态：{'; '.join(errors[:3])}"
            rolled_back_flag = True
        else:
            summary = f"备份还原存在错误：{'; '.join(errors[:3])}"
            rolled_back_flag = False
        return RepairResult(
            ok=not errors,
            rolled_back=rolled_back_flag,
            summary=summary,
            backup_path=target_backup,
            diagnosis_after=diag_after,
            actions_applied=("restore_backup",),
            errors=tuple(errors),
        )
