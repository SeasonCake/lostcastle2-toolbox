from __future__ import annotations

from contextlib import contextmanager
import ctypes
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import shutil
import struct
import subprocess
import threading
import time
from typing import Any, Callable, Iterable, Iterator, Mapping
import zipfile
import zlib

from .windows_input import WindowsInputError, parse_hotkey_chord


_PROCESS_LOCK_GUARD = threading.Lock()
_PROCESS_ACTIVE_LOCKS: dict[Path, tuple[int, int, str]] = {}


def _is_process_alive(pid: int) -> bool | None:
    """Return True if pid is alive, False if confirmed exited, None if unknown."""
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if os.name == "nt":
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
            kernel32.OpenProcess.restype = ctypes.c_void_p
            kernel32.GetExitCodeProcess.argtypes = [
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_uint32),
            ]
            kernel32.GetExitCodeProcess.restype = ctypes.c_int
            kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
            kernel32.CloseHandle.restype = ctypes.c_int
            handle = kernel32.OpenProcess(0x1000, False, int(pid))
            if not handle:
                err = ctypes.get_last_error()
                if err == 5:  # ERROR_ACCESS_DENIED -> exists
                    return True
                if err == 87:  # ERROR_INVALID_PARAMETER -> does not exist
                    return False
                return None
            try:
                exit_code = ctypes.c_uint32(0)
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                    return None
                return exit_code.value == 259  # STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return None
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return None


SHA256_PATTERN = re.compile(r"^[0-9A-F]{64}$")
ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
COMPAT_STATUSES = ("verified_1201", "static_ok", "needs_1201_live_test", "outdated_1201")
SUITE_ROLES = ("core", "addon")
LOCKFILE_NAME = ".lc2toolbox-mod.lock"
LOCKFILE_STALE_SECONDS = 120.0
PLUGIN_SCAN_MAX_DEPTH = 5
PLUGIN_SCAN_MAX_ENTRIES = 500
ZIP_MAX_ENTRIES = 512
ZIP_MAX_CENTRAL_DIR_BYTES = 2 * 1024 * 1024
VISIBLE_COPY_FORBIDDEN_TERMS = (
    "frida",
    "注入",
    "未签名",
    "sha-256",
    "sha256",
    "授权来源",
    "再分发",
    "无遥测",
    "无账号",
    "反调试",
    "attestation",
)


class ModManagerError(ValueError):
    """Base class for catalog and managed-copy failures."""


class ModSourceRequired(ModManagerError):
    """Raised when a catalog entry has no redistributable bundled source."""


class ModGameRunning(ModManagerError):
    """Raised when the selected game is running or its stopped state is unknown."""


class ModIntegrityError(ModManagerError):
    """Raised when a selected or installed file differs from the catalog."""

    def __init__(self, message: str, *, code: str = "integrity_mismatch", **details: Any) -> None:
        super().__init__(message)
        self.code = code
        self.details = details


class ModGamePathRequired(ModManagerError):
    """Raised when an in-game plugin has no usable Lost Castle 2 location."""


class ModConflictError(ModManagerError):
    """Raised when another installed MOD provides the same plugin payload."""

    def __init__(self, conflicts: tuple[str, ...]) -> None:
        super().__init__("Conflicting MODs are already installed.")
        self.conflicts = conflicts


class ModDependencyError(ModManagerError):
    """Raised when required prerequisite MODs are not installed."""

    def __init__(self, missing: tuple[str, ...]) -> None:
        super().__init__("Required prerequisite MODs are not installed.")
        self.missing = missing


@dataclass(frozen=True)
class HotkeyConflict:
    hotkey: str
    owners: tuple[str, ...]
    mod_ids: tuple[str, ...]
    includes_keyview: bool = False


def normalize_hotkey_label(value: str) -> str:
    text = value.strip()
    if not text:
        return ""
    try:
        return "+".join(parse_hotkey_chord(text))
    except WindowsInputError:
        parts = [part.strip().upper() for part in text.split("+") if part.strip()]
        return "+".join(parts)


def detect_hotkey_conflicts(
    descriptors: Iterable[ModDescriptor],
    *,
    extra_hotkeys: Mapping[str, str] | None = None,
) -> tuple[HotkeyConflict, ...]:
    """Detect shared hotkeys across MOD descriptors and optional toolbox/KeyView bindings."""

    by_hotkey: dict[str, list[tuple[str, str | None, bool]]] = {}
    for descriptor in descriptors:
        seen_for_mod: set[str] = set()
        raw_keys = list(descriptor.operation.hotkeys)
        if descriptor.operation.panel_hotkey:
            raw_keys.append(descriptor.operation.panel_hotkey)
        for raw in raw_keys:
            normalized = normalize_hotkey_label(raw)
            if not normalized or normalized in seen_for_mod:
                continue
            seen_for_mod.add(normalized)
            by_hotkey.setdefault(normalized, []).append(
                (descriptor.display.name, descriptor.mod_id, False)
            )
    for raw_key, owner_label in (extra_hotkeys or {}).items():
        normalized = normalize_hotkey_label(raw_key)
        label = owner_label.strip()
        if not normalized or not label:
            continue
        by_hotkey.setdefault(normalized, []).append((label, None, True))

    conflicts: list[HotkeyConflict] = []
    for hotkey, claimants in sorted(by_hotkey.items()):
        if len(claimants) < 2:
            continue
        owners = tuple(dict.fromkeys(owner for owner, _mid, _ext in claimants))
        mod_ids = tuple(
            dict.fromkeys(mid for _owner, mid, _ext in claimants if mid is not None)
        )
        includes_keyview = any(ext for _owner, _mid, ext in claimants)
        conflicts.append(
            HotkeyConflict(
                hotkey=hotkey,
                owners=owners,
                mod_ids=mod_ids,
                includes_keyview=includes_keyview,
            )
        )
    return tuple(conflicts)


@dataclass(frozen=True)
class ModDisplay:
    name: str
    version: str
    author: str
    summary: str
    usage_hint: str = ""


@dataclass(frozen=True)
class ModArchiveSource:
    expected_filename: str
    member: str
    sha256: str
    size_bytes: int


@dataclass(frozen=True)
class ModFileSpec:
    path: str
    sha256: str
    size_bytes: int


@dataclass(frozen=True)
class ModOperation:
    kind: str
    expected_filename: str
    bundled: bool
    archive_source: ModArchiveSource | None = None
    bundle_dir: str | None = None
    files: tuple[ModFileSpec, ...] = ()
    superseded_files: tuple[ModFileSpec, ...] = ()
    provides: tuple[str, ...] = ()
    hotkeys: tuple[str, ...] = ()
    panel_hotkey: str | None = None
    optional_addon_pack: bool = False
    requires: tuple[str, ...] = ()
    suite_id: str | None = None
    suite_role: str | None = None
    compat_status: str = "static_ok"
    compat_reason: str = ""

    @property
    def launchable(self) -> bool:
        return self.kind == "external_trainer"

    @property
    def requires_game_launch(self) -> bool:
        return self.kind == "bepinex_plugin"

    @property
    def is_game_plugin(self) -> bool:
        return self.kind == "bepinex_plugin"

    @property
    def has_game_panel(self) -> bool:
        return self.is_game_plugin and self.panel_hotkey is not None

    @property
    def is_outdated(self) -> bool:
        return self.compat_status == "outdated_1201"


@dataclass(frozen=True)
class ModIntegrityPolicy:
    version_note: str
    author_source: str
    author_channel: str
    sha256: str
    size_bytes: int
    signature_status: str
    risk_level: str
    capabilities: tuple[str, ...]
    redistribution_status: str


@dataclass(frozen=True)
class ModDescriptor:
    mod_id: str
    display: ModDisplay
    operation: ModOperation
    integrity_policy: ModIntegrityPolicy


@dataclass(frozen=True)
class ModStatus:
    state: str
    source_bundled: bool
    integrity_ok: bool

    @property
    def installed(self) -> bool:
        return self.state == "installed"

    @property
    def present(self) -> bool:
        return self.state in {"installed", "integrity_error"}


class ModCatalog:
    def __init__(self, entries: tuple[ModDescriptor, ...]) -> None:
        if not entries:
            raise ModManagerError("MOD catalog cannot be empty.")
        by_id = {entry.mod_id: entry for entry in entries}
        if len(by_id) != len(entries):
            raise ModManagerError("MOD catalog ids must be unique.")
        self.entries = entries
        self._by_id = by_id

    @classmethod
    def from_file(cls, path: Path) -> ModCatalog:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
        return cls.from_payload(payload)

    @classmethod
    def from_payload(cls, payload: Any) -> ModCatalog:
        if not isinstance(payload, dict) or payload.get("schema_version") != 2:
            raise ModManagerError("Unsupported MOD catalog version.")
        raw_entries = payload.get("entries")
        if not isinstance(raw_entries, list):
            raise ModManagerError("MOD catalog entries must be a list.")
        return cls(tuple(cls._parse_entry(raw) for raw in raw_entries))

    @staticmethod
    def _parse_entry(raw: Any) -> ModDescriptor:
        if not isinstance(raw, dict):
            raise ModManagerError("Invalid MOD catalog entry.")
        display_raw = raw.get("display")
        operation_raw = raw.get("operation")
        policy_raw = raw.get("integrity_policy")
        if not isinstance(display_raw, dict):
            raise ModManagerError("MOD catalog display must be an object.")
        if not isinstance(operation_raw, dict):
            raise ModManagerError("MOD catalog operation must be an object.")
        if not isinstance(policy_raw, dict):
            raise ModManagerError("MOD catalog integrity_policy must be an object.")

        mod_id = ModCatalog._required_string(raw, "id", "entry")
        usage_hint = display_raw.get("usage_hint", "")
        if not isinstance(usage_hint, str):
            raise ModManagerError("MOD catalog display usage_hint must be a string.")
        display = ModDisplay(
            name=ModCatalog._required_string(display_raw, "name", "display"),
            version=ModCatalog._required_string(display_raw, "version", "display"),
            author=ModCatalog._required_string(display_raw, "author", "display"),
            summary=ModCatalog._required_string(display_raw, "summary", "display"),
            usage_hint=usage_hint.strip(),
        )
        ModCatalog._validate_visible_copy(display)

        expected_filename = ModCatalog._required_string(
            operation_raw, "expected_filename", "operation"
        )
        bundled = operation_raw.get("bundled")
        operation_kind = ModCatalog._required_string(operation_raw, "kind", "operation")
        if operation_kind not in {"external_trainer", "bepinex_plugin"}:
            raise ModManagerError("Unsupported MOD operation kind.")
        archive_source = ModCatalog._parse_archive_source(
            operation_raw.get("archive_source")
        )
        bundle_dir = ModCatalog._optional_relative_path(
            operation_raw.get("bundle_dir"), "operation.bundle_dir"
        )
        files = ModCatalog._parse_file_specs(
            operation_raw.get("files"), "operation.files"
        )
        superseded_files = ModCatalog._parse_file_specs(
            operation_raw.get("superseded_files"),
            "operation.superseded_files",
            allow_path_versions=True,
        )
        provides = ModCatalog._parse_string_list(
            operation_raw.get("provides", []), "operation.provides"
        )
        hotkeys = ModCatalog._parse_string_list(
            operation_raw.get("hotkeys", []), "operation.hotkeys"
        )
        panel_hotkey = ModCatalog._parse_panel_hotkey(
            operation_raw.get("panel_hotkey"), hotkeys
        )
        optional_addon_raw = operation_raw.get("optional_addon_pack", False)
        if optional_addon_raw is None:
            optional_addon_pack = False
        elif type(optional_addon_raw) is bool:
            optional_addon_pack = optional_addon_raw
        else:
            raise ModManagerError("MOD optional_addon_pack flag must be boolean.")
        requires_raw = operation_raw.get("requires")
        requires = (
            ModCatalog._parse_string_list(requires_raw, "operation.requires")
            if requires_raw is not None
            else ()
        )
        for req_id in requires:
            if not ID_PATTERN.fullmatch(req_id) or req_id == mod_id:
                raise ModManagerError("Invalid MOD operation.requires id.")
        suite_id_raw = operation_raw.get("suite_id")
        if suite_id_raw is None:
            suite_id = None
        elif isinstance(suite_id_raw, str) and ID_PATTERN.fullmatch(suite_id_raw.strip()):
            suite_id = suite_id_raw.strip()
        else:
            raise ModManagerError("Invalid MOD operation.suite_id.")
        suite_role_raw = operation_raw.get("suite_role")
        if suite_role_raw is None:
            suite_role = None
        elif isinstance(suite_role_raw, str) and suite_role_raw.strip() in SUITE_ROLES:
            suite_role = suite_role_raw.strip()
        else:
            raise ModManagerError("Invalid MOD operation.suite_role.")
        compat_status_raw = operation_raw.get("compat_status", "static_ok")
        if compat_status_raw is None:
            compat_status = "static_ok"
        elif isinstance(compat_status_raw, str) and compat_status_raw.strip() in COMPAT_STATUSES:
            compat_status = compat_status_raw.strip()
        else:
            raise ModManagerError("Invalid MOD operation.compat_status.")
        compat_reason_raw = operation_raw.get("compat_reason", "")
        if compat_reason_raw is None:
            compat_reason = ""
        elif isinstance(compat_reason_raw, str):
            compat_reason = compat_reason_raw.strip()
        else:
            raise ModManagerError("MOD operation.compat_reason must be a string.")
        if compat_reason:
            folded_reason = compat_reason.casefold()
            reason_matches = [
                term for term in VISIBLE_COPY_FORBIDDEN_TERMS if term in folded_reason
            ]
            if reason_matches:
                raise ModManagerError(
                    "MOD compat_reason contains internal policy terms: "
                    + ", ".join(reason_matches)
                )
        operation = ModOperation(
            kind=operation_kind,
            expected_filename=expected_filename,
            bundled=bundled if type(bundled) is bool else False,
            archive_source=archive_source,
            bundle_dir=bundle_dir,
            files=files,
            superseded_files=superseded_files,
            provides=provides,
            hotkeys=hotkeys,
            panel_hotkey=panel_hotkey,
            optional_addon_pack=optional_addon_pack,
            requires=requires,
            suite_id=suite_id,
            suite_role=suite_role,
            compat_status=compat_status,
            compat_reason=compat_reason,
        )

        size_bytes = policy_raw.get("size_bytes")
        capabilities = policy_raw.get("capabilities")
        sha256 = ModCatalog._required_string(
            policy_raw, "sha256", "integrity_policy"
        ).upper()
        if not ID_PATTERN.fullmatch(mod_id):
            raise ModManagerError("Invalid MOD catalog id.")
        if Path(expected_filename).name != expected_filename:
            raise ModManagerError("MOD filename must not contain a path.")
        if not SHA256_PATTERN.fullmatch(sha256):
            raise ModManagerError("Invalid MOD SHA-256.")
        if type(size_bytes) is not int or size_bytes <= 0:
            raise ModManagerError("Invalid MOD file size.")
        if (
            not isinstance(capabilities, list)
            or not capabilities
            or not all(isinstance(item, str) and item.strip() for item in capabilities)
        ):
            raise ModManagerError("MOD capabilities must be a non-empty string list.")
        if type(bundled) is not bool:
            raise ModManagerError("MOD bundled flag must be boolean.")
        if files:
            if operation_kind != "bepinex_plugin":
                raise ModManagerError("Multi-file MODs must be BepInEx plugins.")
            matching_primary = [
                spec
                for spec in files
                if PurePosixPath(spec.path).name.casefold()
                == expected_filename.casefold()
            ]
            if len(matching_primary) != 1:
                raise ModManagerError(
                    "Multi-file MOD expected_filename must identify one payload file."
                )
            primary = matching_primary[0]
            if primary.sha256 != sha256 or primary.size_bytes != size_bytes:
                raise ModManagerError(
                    "Multi-file MOD primary integrity must match integrity_policy."
                )
            if bundled and bundle_dir is None:
                raise ModManagerError("Bundled multi-file MODs require bundle_dir.")
        active_identities = {spec.path.casefold(): spec.sha256 for spec in files} or {
            expected_filename.casefold(): sha256
        }
        if any(active_identities.get(spec.path.casefold()) == spec.sha256 for spec in superseded_files):
            raise ModManagerError(
                "Superseded MOD payload bytes must differ from current payload bytes."
            )
        integrity_policy = ModIntegrityPolicy(
            version_note=ModCatalog._required_string(
                policy_raw, "version_note", "integrity_policy"
            ),
            author_source=ModCatalog._required_string(
                policy_raw, "author_source", "integrity_policy"
            ),
            author_channel=ModCatalog._required_string(
                policy_raw, "author_channel", "integrity_policy"
            ),
            sha256=sha256,
            size_bytes=size_bytes,
            signature_status=ModCatalog._required_string(
                policy_raw, "signature_status", "integrity_policy"
            ),
            risk_level=ModCatalog._required_string(
                policy_raw, "risk_level", "integrity_policy"
            ),
            capabilities=tuple(item.strip() for item in capabilities),
            redistribution_status=ModCatalog._required_string(
                policy_raw, "redistribution_status", "integrity_policy"
            ),
        )
        return ModDescriptor(
            mod_id=mod_id,
            display=display,
            operation=operation,
            integrity_policy=integrity_policy,
        )

    @staticmethod
    def _parse_archive_source(raw: Any) -> ModArchiveSource | None:
        if raw is None:
            return None
        if not isinstance(raw, dict):
            raise ModManagerError("MOD archive_source must be an object.")
        expected_filename = ModCatalog._required_string(
            raw, "expected_filename", "archive_source"
        )
        member = ModCatalog._required_string(raw, "member", "archive_source")
        sha256 = ModCatalog._required_string(
            raw, "sha256", "archive_source"
        ).upper()
        size_bytes = raw.get("size_bytes")
        if Path(expected_filename).name != expected_filename:
            raise ModManagerError("MOD archive filename must not contain a path.")
        if Path(member).name != member:
            raise ModManagerError("MOD archive member must be a single filename.")
        if not SHA256_PATTERN.fullmatch(sha256):
            raise ModManagerError("Invalid MOD archive SHA-256.")
        if type(size_bytes) is not int or size_bytes <= 0:
            raise ModManagerError("Invalid MOD archive size.")
        return ModArchiveSource(
            expected_filename=expected_filename,
            member=member,
            sha256=sha256,
            size_bytes=size_bytes,
        )

    @staticmethod
    def _parse_file_specs(
        raw: Any, section: str, *, allow_path_versions: bool = False
    ) -> tuple[ModFileSpec, ...]:
        if raw is None or (isinstance(raw, list) and not raw and section == "operation.superseded_files"):
            return ()
        if not isinstance(raw, list) or not raw:
            raise ModManagerError(f"MOD {section} must be a non-empty array.")
        specs: list[ModFileSpec] = []
        identities: set[tuple[str, str]] = set()
        for item in raw:
            if not isinstance(item, dict):
                raise ModManagerError(f"MOD {section} entries must be objects.")
            path = ModCatalog._required_string(item, "path", section)
            path = ModCatalog._validate_relative_path(path, f"{section}.path")
            sha256 = ModCatalog._required_string(
                item, "sha256", section
            ).upper()
            size_bytes = item.get("size_bytes")
            if not SHA256_PATTERN.fullmatch(sha256):
                raise ModManagerError("Invalid MOD payload SHA-256.")
            if type(size_bytes) is not int or size_bytes <= 0:
                raise ModManagerError("Invalid MOD payload size.")
            identity = (path.casefold(), sha256 if allow_path_versions else "")
            if identity in identities:
                raise ModManagerError(f"Duplicate MOD payload identity in {section}.")
            identities.add(identity)
            specs.append(ModFileSpec(path, sha256, size_bytes))
        return tuple(specs)

    @staticmethod
    def _parse_string_list(raw: Any, section: str) -> tuple[str, ...]:
        if not isinstance(raw, list) or not all(
            isinstance(item, str) and item.strip() for item in raw
        ):
            raise ModManagerError(f"MOD catalog {section} must be a string array.")
        return tuple(dict.fromkeys(item.strip() for item in raw))

    @staticmethod
    def _parse_panel_hotkey(
        raw: Any, hotkeys: tuple[str, ...]
    ) -> str | None:
        if raw is None:
            return None
        if not isinstance(raw, str) or not raw.strip():
            raise ModManagerError("MOD catalog operation.panel_hotkey must be a hotkey string.")
        try:
            normalized = "+".join(parse_hotkey_chord(raw))
        except WindowsInputError as exception:
            raise ModManagerError("Unsupported MOD panel hotkey.") from exception
        normalized_hotkeys: set[str] = set()
        for item in hotkeys:
            try:
                normalized_hotkeys.add("+".join(parse_hotkey_chord(item)))
            except WindowsInputError:
                continue
        if normalized not in normalized_hotkeys:
            raise ModManagerError("MOD panel_hotkey must also be listed in operation.hotkeys.")
        return normalized

    @staticmethod
    def _optional_relative_path(raw: Any, section: str) -> str | None:
        if raw is None:
            return None
        if not isinstance(raw, str) or not raw.strip():
            raise ModManagerError(f"MOD catalog {section} must be a relative path.")
        return ModCatalog._validate_relative_path(raw.strip(), section)

    @staticmethod
    def _validate_relative_path(value: str, section: str) -> str:
        normalized = value.replace("\\", "/")
        path = PurePosixPath(normalized)
        if (
            not normalized
            or normalized.startswith("/")
            or normalized.endswith("/")
            or path.is_absolute()
            or any(
                part in {"", ".", ".."} or ":" in part
                for part in normalized.split("/")
            )
        ):
            raise ModManagerError(f"MOD catalog {section} contains an unsafe path.")
        return path.as_posix()

    @staticmethod
    def _required_string(raw: dict[str, Any], key: str, section: str) -> str:
        value = raw.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ModManagerError(
                f"MOD catalog {section} field {key!r} must be non-empty."
            )
        return value.strip()

    @staticmethod
    def _validate_visible_copy(display: ModDisplay) -> None:
        visible = "\n".join(
            (
                display.name,
                display.version,
                display.author,
                display.summary,
                display.usage_hint,
            )
        )
        folded = visible.casefold()
        matches = [term for term in VISIBLE_COPY_FORBIDDEN_TERMS if term in folded]
        if matches:
            raise ModManagerError(
                "MOD display contains internal implementation or policy terms: "
                + ", ".join(matches)
            )

    def get(self, mod_id: str) -> ModDescriptor:
        try:
            return self._by_id[mod_id]
        except KeyError as exception:
            raise ModManagerError(f"Unknown MOD id: {mod_id!r}") from exception


class ModManager:
    """Manage exact catalog-owned copies and reversible BepInEx plugin installs."""

    def __init__(
        self,
        catalog: ModCatalog,
        managed_root: Path,
        bundled_root: Path,
        game_exe_provider: Callable[[], Path | None] | None = None,
        source_overrides: dict[str, Path] | None = None,
        game_running_provider: Callable[[Path], bool] | None = None,
    ) -> None:
        self.catalog = catalog
        self._raw_managed_root = managed_root
        self.managed_root = managed_root.resolve()
        self.bundled_root = bundled_root.resolve()
        self.game_exe_provider = game_exe_provider
        self.game_running_provider = game_running_provider
        self._source_overrides = {
            mod_id: path.resolve()
            for mod_id, path in (source_overrides or {}).items()
        }
        self._hash_cache: dict[Path, tuple[int, int, str]] = {}
        self._guid_cache: dict[Path, tuple[int, int, str | None]] = {}

    def descriptor(self, mod_id: str) -> ModDescriptor:
        return self.catalog.get(mod_id)

    def status_reader(self, game_exe: Path | None) -> ModManager:
        """Freeze catalog, sources and game path for a background status scan."""
        reader = ModManager(
            self.catalog, self._raw_managed_root, self.bundled_root,
            game_exe_provider=lambda: game_exe,
            source_overrides=self._source_overrides.copy(),
            game_running_provider=self.game_running_provider,
        )
        reader._hash_cache = self._hash_cache.copy()
        return reader

    def add_descriptor(self, descriptor: ModDescriptor, source: Path) -> None:
        if any(entry.mod_id == descriptor.mod_id for entry in self.catalog.entries):
            raise ModManagerError("MOD id already exists.")
        source = source.resolve()
        if descriptor.operation.files and not source.is_dir():
            raise ModManagerError("Registered MOD payload directory is missing.")
        if not descriptor.operation.files and not source.is_file():
            raise ModManagerError("Registered MOD payload file is missing.")
        self.catalog = ModCatalog(self.catalog.entries + (descriptor,))
        self._source_overrides[descriptor.mod_id] = source

    def bundled_source(self, mod_id: str) -> Path | None:
        descriptor = self.descriptor(mod_id)
        if not descriptor.operation.bundled:
            return None
        override = self._source_overrides.get(mod_id)
        if override is not None:
            expected_type = override.is_dir() if descriptor.operation.files else override.is_file()
            return override if expected_type else None
        if descriptor.operation.files:
            if descriptor.operation.bundle_dir is None:
                return None
            candidate = self._join_relative(
                self.bundled_root, descriptor.operation.bundle_dir
            ).resolve()
        else:
            candidate = (
                self.bundled_root / descriptor.operation.expected_filename
            ).resolve()
        self._ensure_contained(candidate, self.bundled_root)
        expected_type = candidate.is_dir() if descriptor.operation.files else candidate.is_file()
        return candidate if expected_type else None

    def installed_path(self, mod_id: str) -> Path:
        descriptor = self.descriptor(mod_id)
        directory = self._installed_directory(descriptor)
        primary_spec = self._primary_spec(descriptor)
        target = self._join_relative(directory, primary_spec.path).resolve()
        self._ensure_contained(target, directory)
        return target

    def status(self, mod_id: str) -> ModStatus:
        descriptor = self.descriptor(mod_id)
        source_bundled = self.bundled_source(mod_id) is not None
        try:
            directory = self._installed_directory(descriptor)
        except ModGamePathRequired:
            return ModStatus("game_not_configured", source_bundled, False)
        except ModIntegrityError:
            return ModStatus("integrity_error", source_bundled, False)
        specs = self._file_specs(descriptor)
        targets = [self._join_relative(directory, spec.path) for spec in specs]
        superseded_targets = [
            self._join_relative(directory, spec.path)
            for spec in descriptor.operation.superseded_files
            if spec.path.casefold() not in {active.path.casefold() for active in specs}
        ]
        superseded_present = any(
            target.exists() or target.is_symlink() for target in superseded_targets
        )
        existing = [target.exists() for target in targets]
        if not any(existing):
            return ModStatus(
                "integrity_error" if superseded_present else "not_installed",
                source_bundled,
                False,
            )
        integrity_ok = all(
            target.is_file()
            and target.stat().st_size == spec.size_bytes
            and self._sha256(target) == spec.sha256
            for target, spec in zip(targets, specs, strict=True)
        ) and not superseded_present
        return ModStatus(
            "installed" if integrity_ok else "integrity_error",
            source_bundled,
            integrity_ok,
        )

    def installed_mtime_ns(self, mod_id: str) -> int | None:
        """Return the newest managed payload write time for load-order checks."""

        descriptor = self.descriptor(mod_id)
        try:
            directory = self._installed_directory(descriptor)
        except (ModGamePathRequired, ModIntegrityError):
            return None
        targets = [
            self._join_relative(directory, spec.path)
            for spec in self._file_specs(descriptor)
        ]
        if not targets or not all(target.is_file() for target in targets):
            return None
        return max(target.stat().st_mtime_ns for target in targets)

    def missing_dependencies(self, mod_id: str) -> tuple[ModDescriptor, ...]:
        """Return catalog prerequisites for mod_id that are not yet installed."""

        descriptor = self.descriptor(mod_id)
        missing: list[ModDescriptor] = []
        seen: set[str] = {mod_id}
        stack = list(descriptor.operation.requires)
        while stack:
            req_id = stack.pop(0)
            if req_id in seen:
                continue
            seen.add(req_id)
            try:
                req = self.descriptor(req_id)
            except ModManagerError:
                continue
            for nested in req.operation.requires:
                if nested not in seen:
                    stack.append(nested)
            if not self.status(req_id).installed:
                missing.append(req)
        return tuple(missing)

    def installed_dependents(self, mod_id: str) -> tuple[ModDescriptor, ...]:
        """Return currently present MODs that declare mod_id in operation.requires."""

        dependents: list[ModDescriptor] = []
        for other in self.catalog.entries:
            if other.mod_id == mod_id:
                continue
            if mod_id in other.operation.requires and self.status(other.mod_id).present:
                dependents.append(other)
        return tuple(dependents)

    def suite_members(self, suite_id: str) -> tuple[ModDescriptor, ...]:
        """Return all MODs sharing suite_id ordered core-first then addons."""

        members = [
            entry
            for entry in self.catalog.entries
            if entry.operation.suite_id == suite_id
        ]
        members.sort(key=lambda entry: (entry.operation.suite_role != "core", entry.mod_id))
        return tuple(members)

    def install_plan(self, mod_id: str) -> tuple[ModDescriptor, ...]:
        """Return ordered install plan (missing prerequisites first, then target)."""

        ordered: list[ModDescriptor] = []
        visited: set[str] = set()

        def visit(current_id: str) -> None:
            if current_id in visited:
                return
            visited.add(current_id)
            entry = self.descriptor(current_id)
            for req_id in entry.operation.requires:
                if req_id in self.catalog._by_id:
                    visit(req_id)
            if current_id == mod_id or not self.status(current_id).installed:
                ordered.append(entry)

        visit(mod_id)
        return tuple(ordered)

    def uninstall_warnings(self, mod_id: str) -> tuple[str, ...]:
        """Return user-facing warnings before uninstalling a core MOD with active addons."""

        dependents = self.installed_dependents(mod_id)
        if not dependents:
            return ()
        names = "、".join(item.display.name for item in dependents)
        return (
            f"以下已安装的附属模组依赖本模组：{names}。卸载主模组后，这些附属将无法正常工作。",
        )

    def hotkey_conflicts(
        self,
        *,
        installed_only: bool = True,
        candidate_mod_id: str | None = None,
        extra_hotkeys: Mapping[str, str] | None = None,
    ) -> tuple[HotkeyConflict, ...]:
        """Detect hotkey collisions among installed (or all) MODs plus optional candidate/KeyView keys."""

        selected: list[ModDescriptor] = []
        seen_ids: set[str] = set()
        for entry in self.catalog.entries:
            if not installed_only or self.status(entry.mod_id).present:
                selected.append(entry)
                seen_ids.add(entry.mod_id)
        if candidate_mod_id is not None and candidate_mod_id not in seen_ids:
            selected.append(self.descriptor(candidate_mod_id))
        return detect_hotkey_conflicts(selected, extra_hotkeys=extra_hotkeys)

    def scan_duplicate_plugin_guids(self) -> dict[str, tuple[Path, ...]]:
        """Scan BepInEx/plugins for duplicate BepInPlugin GUIDs without loading DLLs."""

        from .mod_inspector import _bepin_plugin_metadata

        game_exe = self.game_exe_provider() if self.game_exe_provider else None
        if game_exe is None:
            return {}
        plugins_root = game_exe.resolve().parent / "BepInEx" / "plugins"
        if not plugins_root.is_dir():
            return {}
        if plugins_root.is_symlink() or getattr(plugins_root, "is_junction", lambda: False)():
            return {}

        by_guid: dict[str, list[Path]] = {}
        pending: list[tuple[Path, int]] = [(plugins_root, 0)]
        visited = 0
        while pending:
            folder, depth = pending.pop()
            if depth > PLUGIN_SCAN_MAX_DEPTH:
                continue
            try:
                entries: list[os.DirEntry[str]] = []
                with os.scandir(folder) as iterator:
                    for entry in iterator:
                        visited += 1
                        if visited > PLUGIN_SCAN_MAX_ENTRIES:
                            break
                        entries.append(entry)
            except OSError:
                continue
            for entry in entries:
                path = Path(entry.path)
                if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    if depth + 1 <= PLUGIN_SCAN_MAX_DEPTH:
                        pending.append((path, depth + 1))
                elif entry.is_file(follow_symlinks=False) and path.suffix.casefold() == ".dll":
                    try:
                        stat = entry.stat(follow_symlinks=False)
                        identity = (stat.st_mtime_ns, stat.st_size)
                        cached = self._guid_cache.get(path)
                        if cached is not None and cached[:2] == identity:
                            guid = cached[2]
                        else:
                            meta = _bepin_plugin_metadata(path.read_bytes()) if stat.st_size <= 16 * 1024 * 1024 else None
                            guid = meta[0].casefold() if meta is not None else None
                            self._guid_cache[path] = (identity[0], identity[1], guid)
                    except OSError:
                        continue
                    if guid:
                        by_guid.setdefault(guid, []).append(path)
        return {
            guid: tuple(sorted(paths))
            for guid, paths in sorted(by_guid.items())
            if len(paths) > 1
        }

    def find_guid_conflicts_for_mod(self, mod_id: str) -> tuple[tuple[str, Path], ...]:
        """Return (guid, external_dll_path) pairs outside mod_id's managed folder sharing a GUID."""

        from .mod_inspector import _bepin_plugin_metadata

        descriptor = self.descriptor(mod_id)
        if not descriptor.operation.is_game_plugin:
            return ()
        source = self.bundled_source(mod_id)
        if source is None:
            return ()
        try:
            managed_dir = self._installed_directory(descriptor).resolve()
        except (ModGamePathRequired, ModIntegrityError):
            return ()
        target_guids: set[str] = set()
        for spec in self._file_specs(descriptor):
            if not spec.path.casefold().endswith(".dll"):
                continue
            payload = (source / Path(*PurePosixPath(spec.path).parts)) if source.is_dir() else source
            if not payload.is_file():
                continue
            try:
                meta = _bepin_plugin_metadata(payload.read_bytes())
            except OSError:
                continue
            if meta is not None:
                target_guids.add(meta[0].casefold())
        if not target_guids:
            return ()

        game_exe = self.game_exe_provider() if self.game_exe_provider else None
        if game_exe is None:
            return ()
        plugins_root = game_exe.resolve().parent / "BepInEx" / "plugins"
        if not plugins_root.is_dir():
            return ()

        conflicts: list[tuple[str, Path]] = []
        pending: list[tuple[Path, int]] = [(plugins_root, 0)]
        visited = 0
        while pending:
            folder, depth = pending.pop()
            if depth > PLUGIN_SCAN_MAX_DEPTH:
                continue
            try:
                entries: list[os.DirEntry[str]] = []
                with os.scandir(folder) as iterator:
                    for entry in iterator:
                        visited += 1
                        if visited > PLUGIN_SCAN_MAX_ENTRIES:
                            break
                        entries.append(entry)
            except OSError:
                continue
            for entry in entries:
                path = Path(entry.path)
                if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    if depth + 1 <= PLUGIN_SCAN_MAX_DEPTH:
                        pending.append((path, depth + 1))
                elif entry.is_file(follow_symlinks=False) and path.suffix.casefold() == ".dll":
                    try:
                        resolved = path.resolve()
                        try:
                            resolved.relative_to(managed_dir)
                            continue
                        except ValueError:
                            pass
                        stat = entry.stat(follow_symlinks=False)
                        if stat.st_size > 16 * 1024 * 1024:
                            continue
                        meta = _bepin_plugin_metadata(path.read_bytes())
                    except OSError:
                        continue
                    if meta is not None and meta[0].casefold() in target_guids:
                        conflicts.append((meta[0], path))
        return tuple(conflicts)

    @staticmethod
    def _is_reparse_link(path: Path) -> bool:
        try:
            if path.is_symlink():
                return True
        except OSError:
            return True
        is_junction = getattr(path, "is_junction", None)
        if callable(is_junction):
            try:
                if is_junction():
                    return True
            except OSError:
                return True
        return False

    @classmethod
    def _parse_lock_metadata(cls, lock_path: Path) -> tuple[int | None, str | None, bool]:
        if cls._is_reparse_link(lock_path):
            return (None, None, False)
        try:
            raw = lock_path.read_bytes()
        except OSError:
            return (None, None, False)
        if not raw.strip():
            return (None, None, True)
        if len(raw) > 4096:
            return (None, None, False)
        text = raw.decode("utf-8", errors="ignore").strip()
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            first_line = text.splitlines()[0].strip() if text else ""
            if first_line.isdigit():
                return (int(first_line), None, False)
            return (None, None, False)
        if isinstance(payload, dict):
            pid_raw = payload.get("pid")
            token_raw = payload.get("token")
            pid = pid_raw if type(pid_raw) is int and pid_raw > 0 else None
            token = token_raw if isinstance(token_raw, str) and token_raw else None
            return (pid, token, False)
        if type(payload) is int and payload > 0:
            return (payload, None, False)
        return (None, None, False)

    @contextmanager
    def _operation_lock(self, descriptor: ModDescriptor) -> Iterator[None]:
        lock_dir = self._lock_directory(descriptor)
        if lock_dir is None:
            yield
            return
        if self._is_reparse_link(lock_dir):
            raise ModIntegrityError(
                "MOD lock directory is a link.",
                code="target_modified",
                path=lock_dir.name,
            )
        try:
            lock_dir.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            raise ModManagerError("无法创建 MOD 操作锁目录，已中止修改。") from error
        if self._is_reparse_link(lock_dir):
            raise ModIntegrityError(
                "MOD lock directory is a link.",
                code="target_modified",
                path=lock_dir.name,
            )
        lock_path = lock_dir / LOCKFILE_NAME
        lock_key = lock_dir.resolve() / LOCKFILE_NAME
        current_tid = threading.get_ident()
        token = secrets.token_hex(12)
        reentered = False

        with _PROCESS_LOCK_GUARD:
            existing = _PROCESS_ACTIVE_LOCKS.get(lock_key)
            if existing is not None:
                owner_tid, depth, owner_token = existing
                if owner_tid != current_tid:
                    raise ModManagerError("另一个工具箱 MOD 操作正在进行中，请稍后再试。")
                _PROCESS_ACTIVE_LOCKS[lock_key] = (owner_tid, depth + 1, owner_token)
                reentered = True
            else:
                _PROCESS_ACTIVE_LOCKS[lock_key] = (current_tid, 1, token)

        if reentered:
            try:
                yield
            finally:
                with _PROCESS_LOCK_GUARD:
                    cur = _PROCESS_ACTIVE_LOCKS.get(lock_key)
                    if cur is not None and cur[0] == current_tid:
                        if cur[1] <= 1:
                            _PROCESS_ACTIVE_LOCKS.pop(lock_key, None)
                        else:
                            _PROCESS_ACTIVE_LOCKS[lock_key] = (cur[0], cur[1] - 1, cur[2])
            return

        acquired = False
        open_flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
        if hasattr(os, "O_NOFOLLOW"):
            open_flags |= os.O_NOFOLLOW
        try:
            for _attempt in range(2):
                if self._is_reparse_link(lock_path):
                    raise ModManagerError("MOD 操作锁文件存在异常链接，已中止修改。")
                try:
                    fd = os.open(str(lock_path), open_flags, 0o600)
                    wrote_ok = False
                    try:
                        payload = json.dumps(
                            {
                                "pid": os.getpid(),
                                "tid": current_tid,
                                "token": token,
                                "created_at": round(time.time(), 3),
                            }
                        ).encode("ascii")
                        written = 0
                        while written < len(payload):
                            count = os.write(fd, payload[written:])
                            if count <= 0:
                                raise OSError("Short write while writing MOD lockfile.")
                            written += count
                        os.fsync(fd)
                        wrote_ok = True
                    finally:
                        os.close(fd)
                        if not wrote_ok and not self._is_reparse_link(lock_path):
                            try:
                                lock_path.unlink()
                            except OSError:
                                pass
                    acquired = True
                    break
                except FileExistsError:
                    if self._clear_stale_lock(lock_path):
                        continue
                    raise ModManagerError("另一个工具箱 MOD 操作正在进行中，请稍后再试。")
                except OSError as error:
                    raise ModManagerError("无法创建 MOD 操作锁文件，已中止修改。") from error
            if not acquired:
                raise ModManagerError("另一个工具箱 MOD 操作正在进行中，请稍后再试。")
        except BaseException:
            with _PROCESS_LOCK_GUARD:
                cur = _PROCESS_ACTIVE_LOCKS.get(lock_key)
                if cur is not None and cur[0] == current_tid and cur[2] == token:
                    _PROCESS_ACTIVE_LOCKS.pop(lock_key, None)
            raise

        try:
            yield
        finally:
            try:
                if acquired and not self._is_reparse_link(lock_path):
                    _pid, file_token, _empty = self._parse_lock_metadata(lock_path)
                    if file_token == token:
                        try:
                            lock_path.unlink()
                        except OSError:
                            pass
            finally:
                with _PROCESS_LOCK_GUARD:
                    cur = _PROCESS_ACTIVE_LOCKS.get(lock_key)
                    if cur is not None and cur[0] == current_tid and cur[2] == token:
                        _PROCESS_ACTIVE_LOCKS.pop(lock_key, None)

    def _lock_directory(self, descriptor: ModDescriptor) -> Path | None:
        if descriptor.operation.is_game_plugin:
            game_exe = self.game_exe_provider() if self.game_exe_provider else None
            if game_exe is None:
                return None
            bepinex_root = game_exe.resolve().parent / "BepInEx"
            if self._is_reparse_link(bepinex_root):
                raise ModIntegrityError(
                    "MOD target directory is a link.",
                    code="target_modified",
                    path="BepInEx",
                )
            if not bepinex_root.is_dir():
                return None
            return bepinex_root
        if self._is_reparse_link(self._raw_managed_root):
            raise ModIntegrityError(
                "MOD lock directory is a link.",
                code="target_modified",
                path=self._raw_managed_root.name,
            )
        return self.managed_root

    @classmethod
    def _clear_stale_lock(cls, lock_path: Path) -> bool:
        if cls._is_reparse_link(lock_path):
            return False
        try:
            stat = lock_path.lstat()
        except FileNotFoundError:
            return True
        except OSError:
            return False
        age = time.time() - stat.st_mtime
        if age < LOCKFILE_STALE_SECONDS:
            return False
        pid, _token, is_empty = cls._parse_lock_metadata(lock_path)
        if not is_empty:
            if pid is None:
                return False
            alive = _is_process_alive(pid)
            if alive is not False:
                return False
        try:
            if cls._is_reparse_link(lock_path):
                return False
            lock_path.unlink()
            return True
        except FileNotFoundError:
            return True
        except OSError:
            return False

    def _ensure_safe_relative_path(self, directory: Path, relative: str) -> Path:
        if self._is_reparse_link(directory):
            raise ModIntegrityError(
                "MOD target directory is a link.",
                code="target_modified",
                path=directory.name,
            )
        current = directory
        for part in PurePosixPath(relative).parts:
            current = current / part
            if self._is_reparse_link(current):
                raise ModIntegrityError(
                    "MOD target is a link.",
                    code="target_modified",
                    path=relative,
                )
        resolved_dir = directory.resolve()
        resolved_target = current.resolve()
        self._ensure_contained(resolved_target, resolved_dir)
        return current

    def _ensure_safe_parent_dir(
        self,
        directory: Path,
        relative: str,
        *,
        created_dirs: list[Path] | None = None,
    ) -> Path:
        if self._is_reparse_link(directory):
            raise ModIntegrityError(
                "MOD target directory is a link.",
                code="target_modified",
                path=directory.name,
            )
        if not directory.exists():
            directory.mkdir(parents=True, exist_ok=True)
            if created_dirs is not None:
                created_dirs.append(directory)
        if self._is_reparse_link(directory) or not directory.is_dir():
            raise ModIntegrityError(
                "MOD target directory is invalid.",
                code="target_modified",
                path=directory.name,
            )
        current = directory
        for part in PurePosixPath(relative).parts[:-1]:
            current = current / part
            if self._is_reparse_link(current):
                raise ModIntegrityError(
                    "MOD target is a link.",
                    code="target_modified",
                    path=relative,
                )
            if current.exists():
                if not current.is_dir():
                    raise ModIntegrityError(
                        "MOD target parent is not a directory.",
                        code="target_modified",
                        path=relative,
                    )
            else:
                current.mkdir(exist_ok=False)
                if created_dirs is not None:
                    created_dirs.append(current)
            if self._is_reparse_link(current) or not current.is_dir():
                raise ModIntegrityError(
                    "MOD target is a link.",
                    code="target_modified",
                    path=relative,
                )
        self._ensure_contained(current.resolve(), directory.resolve())
        return current

    def _open_exclusive_staging(self, parent: Path, base_name: str) -> tuple[int, Path]:
        if self._is_reparse_link(parent) or not parent.is_dir():
            raise ModIntegrityError(
                "MOD staging directory is invalid.",
                code="target_modified",
                path=base_name,
            )
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
        if hasattr(os, "O_BINARY"):
            flags |= os.O_BINARY
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        for _ in range(16):
            candidate = parent / f".{base_name}.{secrets.token_hex(8)}.lc2tmp"
            try:
                fd = os.open(str(candidate), flags, 0o600)
                return fd, candidate
            except FileExistsError:
                continue
        raise ModManagerError("Unable to allocate a unique staging file for MOD install.")

    def _stage_bytes_exclusive(self, parent: Path, base_name: str, data: bytes) -> Path:
        fd, candidate = self._open_exclusive_staging(parent, base_name)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
        except BaseException:
            self._safe_unlink_temp(candidate)
            raise
        return candidate

    def _stage_file_copy_exclusive(self, parent: Path, base_name: str, source: Path) -> Path:
        fd, candidate = self._open_exclusive_staging(parent, base_name)
        try:
            with os.fdopen(fd, "wb") as dst, source.open("rb") as src:
                shutil.copyfileobj(src, dst, length=1024 * 1024)
                dst.flush()
                os.fsync(dst.fileno())
        except BaseException:
            self._safe_unlink_temp(candidate)
            raise
        return candidate

    def _safe_unlink_temp(self, path: Path | None) -> None:
        if path is None:
            return
        self._hash_cache.pop(path, None)
        if self._is_reparse_link(path):
            return
        try:
            path.unlink()
        except OSError:
            pass

    def _cleanup_created_dirs(self, created_dirs: list[Path], root: Path) -> None:
        resolved_root = root.resolve()
        for folder in reversed(created_dirs):
            if self._is_reparse_link(folder):
                continue
            try:
                self._ensure_contained(folder.resolve(), resolved_root)
                folder.rmdir()
            except (ModManagerError, OSError):
                continue

    @staticmethod
    def _ensure_not_retired_trainer(descriptor: ModDescriptor, action: str) -> None:
        if descriptor.operation.launchable and descriptor.operation.is_outdated:
            reason = descriptor.operation.compat_reason or "该旧版外部工具已停用，请改用工具箱内置功能。"
            raise ModManagerError(f"已停用旧版工具，禁止{action}：{reason}")

    def install(
        self,
        mod_id: str,
        source_path: Path | None = None,
        *,
        require_dependencies: bool = False,
        install_dependencies: bool = False,
        dependency_sources: Mapping[str, Path] | None = None,
    ) -> Path:
        descriptor = self.descriptor(mod_id)
        self._ensure_not_retired_trainer(descriptor, "安装")
        with self._operation_lock(descriptor):
            self._ensure_game_stopped(descriptor)
            unknown_deps = tuple(
                req_id
                for req_id in descriptor.operation.requires
                if req_id not in self.catalog._by_id
            )
            missing_deps = self.missing_dependencies(mod_id)
            if unknown_deps and (require_dependencies or install_dependencies):
                raise ModDependencyError(
                    unknown_deps + tuple(item.mod_id for item in missing_deps)
                )
            if missing_deps and not install_dependencies and require_dependencies:
                raise ModDependencyError(tuple(item.mod_id for item in missing_deps))

            conflicts = self.installed_conflicts(mod_id)
            if conflicts:
                raise ModConflictError(conflicts)
            source = source_path.resolve() if source_path is not None else self.bundled_source(mod_id)
            if source is None:
                raise ModSourceRequired("A matching user-supplied source file is required.")

            if missing_deps and install_dependencies:
                plan = [
                    dep
                    for dep in self.install_plan(mod_id)
                    if dep.mod_id != mod_id and not self.status(dep.mod_id).installed
                ]
                dep_sources: dict[str, Path] = {}
                for dep in plan:
                    explicit = (
                        dependency_sources[dep.mod_id].resolve()
                        if dependency_sources and dep.mod_id in dependency_sources
                        else None
                    )
                    dep_source = explicit if explicit is not None else self.bundled_source(dep.mod_id)
                    if dep_source is None:
                        raise ModSourceRequired(
                            f"前置 MOD「{dep.display.name}」需要匹配的本地源文件。"
                        )
                    dep_sources[dep.mod_id] = dep_source
                for dep in plan:
                    if not self.status(dep.mod_id).installed:
                        self.install(
                            dep.mod_id,
                            dep_sources[dep.mod_id],
                            require_dependencies=True,
                            install_dependencies=True,
                            dependency_sources=dependency_sources,
                        )
                remaining_deps = self.missing_dependencies(mod_id)
                if remaining_deps:
                    raise ModDependencyError(tuple(item.mod_id for item in remaining_deps))
                # Re-check conflicts after prerequisites are installed
                conflicts = self.installed_conflicts(mod_id)
                if conflicts:
                    raise ModConflictError(conflicts)

            if descriptor.operation.files:
                return self._install_package(descriptor, source)

            directory = self._installed_directory(descriptor)
            relative_path = descriptor.operation.expected_filename
            target = self._ensure_safe_relative_path(directory, relative_path)
            if target.exists() and source == target.resolve():
                self._validate_file(source, descriptor)
                self._remove_exact_superseded_files(descriptor, directory=directory)
                return target
            self._validate_write_targets(descriptor)
            self._ensure_game_stopped(descriptor)

            created_dirs: list[Path] = []
            staging: Path | None = None
            backup: Path | None = None
            superseded_removed: list[tuple[Path, Path]] = []
            preserved_backups: set[Path] = set()
            replaced = False
            try:
                parent = self._ensure_safe_parent_dir(
                    directory, relative_path, created_dirs=created_dirs
                )
                target = self._ensure_safe_relative_path(directory, relative_path)
                if self._is_archive_source(source, descriptor):
                    self._validate_archive(source, descriptor.operation.archive_source)
                    content = self._extract_archive_member(
                        source, descriptor.operation.archive_source.member
                    )
                    staging = self._stage_bytes_exclusive(parent, target.name, content)
                elif self._is_single_file_zip_source(source, descriptor):
                    staging = self._stage_zip_member_exclusive(
                        parent, target.name, source, descriptor
                    )
                else:
                    self._validate_file(source, descriptor)
                    staging = self._stage_file_copy_exclusive(parent, target.name, source)
                self._hash_cache.pop(staging, None)
                self._validate_file(staging, descriptor)
                if self._is_reparse_link(target):
                    raise ModIntegrityError(
                        "MOD target is a link.",
                        code="target_modified",
                        path=relative_path,
                    )
                if target.exists():
                    backup = self._stage_file_copy_exclusive(parent, target.name + ".bak", target)
                os.replace(staging, target)
                staging = None
                replaced = True
                self._hash_cache.pop(target, None)
                self._validate_file(target, descriptor)
                self._remove_exact_superseded_files(
                    descriptor,
                    directory=directory,
                    backup_collector=superseded_removed,
                )
            except BaseException:
                for old_path, old_backup in reversed(superseded_removed):
                    self._hash_cache.pop(old_path, None)
                    if old_backup.exists() and not self._is_reparse_link(old_backup):
                        try:
                            old_path.parent.mkdir(parents=True, exist_ok=True)
                            os.replace(old_backup, old_path)
                        except OSError:
                            preserved_backups.add(old_backup)
                if replaced:
                    self._hash_cache.pop(target, None)
                    if backup is not None and backup.exists() and not self._is_reparse_link(backup):
                        try:
                            os.replace(backup, target)
                            backup = None
                        except OSError:
                            preserved_backups.add(backup)
                    elif backup is None:
                        self._safe_unlink_temp(target)
                self._cleanup_created_dirs(created_dirs, directory)
                raise
            finally:
                self._safe_unlink_temp(staging)
                if backup is not None and backup not in preserved_backups:
                    self._safe_unlink_temp(backup)
                for _old_path, old_backup in superseded_removed:
                    if old_backup not in preserved_backups:
                        self._safe_unlink_temp(old_backup)
            return target

    def installed_conflicts(self, mod_id: str) -> tuple[str, ...]:
        descriptor = self.descriptor(mod_id)
        provided = {item.casefold() for item in descriptor.operation.provides}
        if not provided:
            return ()
        conflicts: list[str] = []
        for other in self.catalog.entries:
            if other.mod_id == mod_id:
                continue
            other_provided = {item.casefold() for item in other.operation.provides}
            if not provided.intersection(other_provided):
                continue
            if self.status(other.mod_id).present:
                conflicts.append(other.display.name)
        return tuple(conflicts)

    def uninstall(self, mod_id: str) -> bool:
        descriptor = self.descriptor(mod_id)
        with self._operation_lock(descriptor):
            directory = self._installed_directory(descriptor)
            resolved_dir = directory.resolve()
            self._ensure_game_stopped(descriptor)
            specs = self._file_specs(descriptor)
            targets = [self._join_relative(directory, spec.path) for spec in specs]
            for spec in specs:
                self._ensure_safe_relative_path(directory, spec.path)
            removed = False
            for target, spec in zip(targets, specs, strict=True):
                if not target.exists():
                    continue
                if not target.is_file():
                    raise ModManagerError("Managed MOD target is not a removable file.")
                resolved_target = target.resolve()
                self._ensure_contained(resolved_target, resolved_dir)
                if descriptor.operation.kind == "bepinex_plugin":
                    identities = tuple(
                        s
                        for s in specs + descriptor.operation.superseded_files
                        if s.path.casefold() == spec.path.casefold()
                    )
                    size = target.stat().st_size
                    digest = self._sha256(target, use_cache=False)
                    if not any(s.size_bytes == size and s.sha256 == digest for s in identities):
                        continue
                target.unlink()
                removed = True
                self._hash_cache.pop(target, None)
            if self._remove_exact_superseded_files(descriptor, directory=directory):
                removed = True
            parents = sorted(
                {target.parent for target in targets},
                key=lambda path: len(path.parts),
                reverse=True,
            )
            for parent in parents:
                current = parent
                while current != directory.parent:
                    if self._is_reparse_link(current):
                        break
                    try:
                        self._ensure_contained(current.resolve(), resolved_dir)
                    except ModManagerError:
                        break
                    try:
                        current.rmdir()
                    except OSError:
                        break
                    if current == directory:
                        break
                    current = current.parent
            return removed

    def launch(self, mod_id: str) -> subprocess.Popen[bytes]:
        descriptor = self.descriptor(mod_id)
        if not descriptor.operation.launchable:
            raise ModManagerError("This MOD is loaded by the game and cannot be launched.")
        self._ensure_not_retired_trainer(descriptor, "启动")
        status = self.status(mod_id)
        if not status.installed:
            raise ModIntegrityError("Managed MOD copy is missing or does not match the catalog.")
        target = self.installed_path(mod_id)
        return subprocess.Popen([str(target)], cwd=str(target.parent), close_fds=True)

    def _install_package(self, descriptor: ModDescriptor, source: Path) -> Path:
        contents = self._read_package_source(descriptor, source)
        directory = self._installed_directory(descriptor)
        specs = self._file_specs(descriptor)
        self._validate_write_targets(descriptor)
        self._ensure_game_stopped(descriptor)

        created_dirs: list[Path] = []
        staged: list[tuple[ModFileSpec, Path, Path]] = []
        backups: dict[Path, Path] = {}
        committed: list[tuple[Path, Path | None]] = []
        superseded_removed: list[tuple[Path, Path]] = []
        preserved_backups: set[Path] = set()
        try:
            # Phase 1: stage & verify every package member before mutating any live target.
            for spec in specs:
                parent = self._ensure_safe_parent_dir(
                    directory, spec.path, created_dirs=created_dirs
                )
                target = self._ensure_safe_relative_path(directory, spec.path)
                staging = self._stage_bytes_exclusive(parent, target.name, contents[spec.path])
                staged.append((spec, target, staging))
                self._hash_cache.pop(staging, None)
                self._validate_spec_file(staging, spec)

            # Phase 2: back up overwritten live targets, commit, and clean superseded files inside rollback boundary.
            for spec, target, staging in staged:
                if self._is_reparse_link(target):
                    raise ModIntegrityError(
                        "MOD target is a link.",
                        code="target_modified",
                        path=spec.path,
                    )
                backup_path: Path | None = None
                if target.exists():
                    backup_path = self._stage_file_copy_exclusive(
                        target.parent, target.name + ".bak", target
                    )
                    backups[target] = backup_path
                os.replace(staging, target)
                committed.append((target, backup_path))
                self._hash_cache.pop(target, None)
                self._validate_spec_file(target, spec)

            self._remove_exact_superseded_files(
                descriptor,
                directory=directory,
                backup_collector=superseded_removed,
            )
        except BaseException:
            for old_path, old_backup in reversed(superseded_removed):
                self._hash_cache.pop(old_path, None)
                if old_backup.exists() and not self._is_reparse_link(old_backup):
                    try:
                        old_path.parent.mkdir(parents=True, exist_ok=True)
                        os.replace(old_backup, old_path)
                    except OSError:
                        preserved_backups.add(old_backup)
            for target, backup_path in reversed(committed):
                self._hash_cache.pop(target, None)
                if backup_path is not None and backup_path.exists() and not self._is_reparse_link(backup_path):
                    try:
                        os.replace(backup_path, target)
                        backups.pop(target, None)
                    except OSError:
                        preserved_backups.add(backup_path)
                        backups.pop(target, None)
                elif backup_path is None:
                    self._safe_unlink_temp(target)
            for _spec, _target, staging in staged:
                self._safe_unlink_temp(staging)
            for backup_path in list(backups.values()):
                if backup_path not in preserved_backups:
                    self._safe_unlink_temp(backup_path)
            self._cleanup_created_dirs(created_dirs, directory)
            raise
        finally:
            for _spec, _target, staging in staged:
                self._safe_unlink_temp(staging)
            for backup_path in list(backups.values()):
                if backup_path not in preserved_backups:
                    self._safe_unlink_temp(backup_path)
            for _old_path, old_backup in superseded_removed:
                if old_backup not in preserved_backups:
                    self._safe_unlink_temp(old_backup)

        return self.installed_path(descriptor.mod_id)

    def _ensure_game_stopped(self, descriptor: ModDescriptor) -> None:
        if descriptor.operation.kind != "bepinex_plugin" or self.game_running_provider is None:
            return
        game = self.game_exe_provider() if self.game_exe_provider is not None else None
        if game is None:
            raise ModGamePathRequired("请先定位 LostCastle2.exe。")
        for _ in range(2):
            try:
                stopped = self.game_running_provider(game) is False
            except Exception as error:
                raise ModGameRunning("暂时无法确认游戏已退出，请退出游戏后重试。") from error
            if not stopped:
                raise ModGameRunning("请先退出失落城堡 2，再安装、更新或卸载 MOD。")

    def _validate_write_targets(self, descriptor: ModDescriptor) -> None:
        directory = self._installed_directory(descriptor)
        known = self._file_specs(descriptor) + descriptor.operation.superseded_files
        for spec in self._file_specs(descriptor):
            target = self._ensure_safe_relative_path(directory, spec.path)
            if not target.exists():
                continue
            if target.is_file():
                actual_size = target.stat().st_size
                actual_sha = self._sha256(target, use_cache=False)
                if any(
                    old.path.casefold() == spec.path.casefold()
                    and old.size_bytes == actual_size and old.sha256 == actual_sha
                    for old in known
                ):
                    continue
            raise ModIntegrityError(
                "Existing MOD target is not a registered version; retained unchanged.",
                code="target_modified", path=spec.path,
            )

    def _read_package_source(self, descriptor: ModDescriptor, source: Path) -> dict[str, bytes]:
        """Read only hash-bound payloads; never unpack a source tree into the game."""
        from .mod_inspector import ModInspectionError, ModPackageInspector, PackageMember

        specs = self._file_specs(descriptor)
        if not source.exists():
            raise ModIntegrityError("Selected MOD source is missing.", code="source_missing", path=source.name)
        if sum(spec.size_bytes for spec in specs) > 128 * 1024 * 1024:
            raise ModIntegrityError("Selected MOD payload is too large.", code="source_limit")

        if source.is_file() and source.suffix.casefold() == ".dll":
            if len(specs) != 1:
                raise ModIntegrityError(
                    "This MOD requires the whole source package.", code="source_requires_package",
                    required_files=[spec.path for spec in specs],
                )
            spec = specs[0]
            self._validate_spec_file(source, spec)
            content = source.read_bytes()
            self._validate_spec_content(content, spec)
            return {spec.path: content}

        try:
            if source.is_dir():
                # User folders can have wrappers. Bound traversal and do not follow links.
                members: list[PackageMember] = []
                pending = [(source, 0)]
                visited = 0
                while pending:
                    folder, depth = pending.pop()
                    with os.scandir(folder) as entries:
                        for entry in entries:
                            visited += 1
                            if visited > 512 or depth > 8:
                                raise ModInspectionError("MOD 来源目录过大或层级过深。")
                            path = Path(entry.path)
                            if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
                                continue
                            if entry.is_dir(follow_symlinks=False):
                                pending.append((path, depth + 1))
                            elif entry.is_file(follow_symlinks=False):
                                members.append(PackageMember(path.relative_to(source).as_posix(), entry.stat().st_size))

                def read_member(relative: str) -> bytes:
                    path = self._join_relative(source, relative)
                    current = source
                    for part in PurePosixPath(relative).parts:
                        current /= part
                        if current.is_symlink() or getattr(current, "is_junction", lambda: False)():
                            raise ModInspectionError("MOD 来源包含链接。")
                    self._ensure_contained(path.resolve(), source)
                    if path.stat().st_size > 128 * 1024 * 1024:
                        raise ModInspectionError("MOD 来源文件过大。")
                    return path.read_bytes()
            elif source.suffix.casefold() in {".zip", ".7z", ".rar"}:
                inspector = ModPackageInspector(self.bundled_root / "7zip" / "7z.exe")
                archive_members, read_member, _kind = inspector._open_source(source)
                if len(archive_members) > 512:
                    raise ModInspectionError("MOD 压缩包成员过多。")
                members = [member for member in archive_members if not member.is_directory]
            else:
                raise ModIntegrityError(
                    "Selected MOD source type is unsupported.", code="source_type_unsupported", path=source.name,
                )

            contents: dict[str, bytes] = {}
            scanned_bytes = 0
            for spec in specs:
                named_candidates = [
                    member for member in members
                    if PurePosixPath(member.path).name.casefold() == PurePosixPath(spec.path).name.casefold()
                ]
                # Curated sources may rename a DLL or repair a mojibake filename.
                # Content identity remains authoritative in an original archive too.
                candidates = named_candidates + [
                    member for member in members if member not in named_candidates
                    and member.size_bytes == spec.size_bytes
                    and PurePosixPath(member.path).suffix.casefold() == PurePosixPath(spec.path).suffix.casefold()
                ]
                if not candidates:
                    raise ModIntegrityError(
                        "Selected MOD source is missing a required member.",
                        code="source_member_missing", path=spec.path,
                    )
                candidates.sort(key=lambda member: (member not in named_candidates, member.path.casefold() != spec.path.casefold(), member.path))
                first_error: ModIntegrityError | None = None
                for member in candidates:
                    try:
                        if member.size_bytes != spec.size_bytes:
                            raise ModIntegrityError(
                                "Selected MOD payload size mismatch.", code="source_size_mismatch",
                                path=spec.path, expected=spec.size_bytes, actual=member.size_bytes,
                            )
                        scanned_bytes += member.size_bytes
                        if scanned_bytes > 128 * 1024 * 1024:
                            raise ModInspectionError("MOD 来源匹配读取量过大。")
                        content = read_member(member.path)
                        self._validate_spec_content(content, spec)
                    except ModIntegrityError as error:
                        first_error = first_error or error
                        continue
                    contents[spec.path] = content
                    break
                else:
                    if not named_candidates:
                        raise ModIntegrityError(
                            "Selected MOD source has no matching registered payload.",
                            code="source_member_missing", path=spec.path,
                        )
                    assert first_error is not None
                    raise first_error
            return contents
        except ModInspectionError as error:
            raise ModIntegrityError(
                "Unable to read the selected MOD source.", code="source_unreadable", reason=str(error),
            ) from error

    @staticmethod
    def _validate_spec_content(content: bytes, spec: ModFileSpec) -> None:
        if len(content) != spec.size_bytes:
            raise ModIntegrityError(
                "Selected MOD payload size mismatch.", code="source_size_mismatch",
                path=spec.path, expected=spec.size_bytes, actual=len(content),
            )
        actual = hashlib.sha256(content).hexdigest().upper()
        if actual != spec.sha256:
            raise ModIntegrityError(
                "Selected MOD payload SHA-256 mismatch.", code="source_hash_mismatch",
                path=spec.path, expected=spec.sha256, actual=actual,
            )

    def _remove_exact_superseded_files(
        self,
        descriptor: ModDescriptor,
        *,
        directory: Path | None = None,
        backup_collector: list[tuple[Path, Path]] | None = None,
    ) -> bool:
        """Remove only hash-bound historical payloads owned by this catalog entry."""

        if not descriptor.operation.superseded_files:
            return False
        directory = directory or self._installed_directory(descriptor)
        resolved_dir = directory.resolve()
        removed = False
        for spec in descriptor.operation.superseded_files:
            target = self._join_relative(directory, spec.path)
            current = directory
            unsafe_link = False
            for part in PurePosixPath(spec.path).parts:
                current /= part
                if self._is_reparse_link(current):
                    unsafe_link = True
                    break
            if unsafe_link:
                continue
            resolved = target.resolve()
            try:
                self._ensure_contained(resolved, resolved_dir)
            except ModManagerError:
                continue
            if not resolved.is_file():
                continue
            if (
                resolved.stat().st_size != spec.size_bytes
                or self._sha256(resolved, use_cache=False) != spec.sha256
            ):
                continue
            superseded_backup: Path | None = None
            if backup_collector is not None:
                superseded_backup = self._stage_file_copy_exclusive(
                    resolved_dir, resolved.name + ".bak", resolved
                )
            try:
                resolved.unlink()
            except BaseException:
                self._safe_unlink_temp(superseded_backup)
                raise
            if backup_collector is not None and superseded_backup is not None:
                backup_collector.append((resolved, superseded_backup))
            self._hash_cache.pop(resolved, None)
            removed = True
            current = resolved.parent
            while current != resolved_dir:
                if self._is_reparse_link(current):
                    break
                try:
                    self._ensure_contained(current.resolve(), resolved_dir)
                except ModManagerError:
                    break
                try:
                    current.rmdir()
                except OSError:
                    break
                current = current.parent
        return removed

    def _installed_directory(self, descriptor: ModDescriptor) -> Path:
        if descriptor.operation.is_game_plugin:
            game_exe = self.game_exe_provider() if self.game_exe_provider else None
            if game_exe is None:
                raise ModGamePathRequired("Lost Castle 2 executable is not configured.")
            game_exe = game_exe.resolve()
            if not game_exe.is_file():
                raise ModGamePathRequired("Lost Castle 2 executable does not exist.")
            current = game_exe.parent
            for part in ("BepInEx", "plugins", descriptor.mod_id):
                current /= part
                if self._is_reparse_link(current):
                    raise ModIntegrityError("MOD target directory is a link.", code="target_modified", path=part)
            plugins_root = (game_exe.parent / "BepInEx" / "plugins").resolve()
            bepinex_root = (game_exe.parent / "BepInEx").resolve()
            if not bepinex_root.is_dir():
                raise ModGamePathRequired("BepInEx is not installed for the configured game.")
            self._ensure_contained(plugins_root, game_exe.parent.resolve())
            directory = (plugins_root / descriptor.mod_id).resolve()
            self._ensure_contained(directory, plugins_root)
            return directory
        if self._is_reparse_link(self._raw_managed_root) or self._is_reparse_link(self.managed_root):
            raise ModIntegrityError("MOD target directory is a link.", code="target_modified", path=self._raw_managed_root.name)
        mod_dir = self.managed_root / descriptor.mod_id
        if self._is_reparse_link(mod_dir):
            raise ModIntegrityError("MOD target directory is a link.", code="target_modified", path=descriptor.mod_id)
        directory = mod_dir.resolve()
        self._ensure_contained(directory, self.managed_root)
        return directory

    @staticmethod
    def _file_specs(descriptor: ModDescriptor) -> tuple[ModFileSpec, ...]:
        if descriptor.operation.files:
            return descriptor.operation.files
        policy = descriptor.integrity_policy
        return (
            ModFileSpec(
                descriptor.operation.expected_filename,
                policy.sha256,
                policy.size_bytes,
            ),
        )

    @staticmethod
    def _primary_spec(descriptor: ModDescriptor) -> ModFileSpec:
        matches = [
            spec
            for spec in ModManager._file_specs(descriptor)
            if PurePosixPath(spec.path).name.casefold()
            == descriptor.operation.expected_filename.casefold()
        ]
        if len(matches) != 1:
            raise ModManagerError("MOD primary payload is ambiguous.")
        return matches[0]

    @staticmethod
    def _join_relative(root: Path, relative: str) -> Path:
        return root.joinpath(*PurePosixPath(relative).parts)

    def _validate_spec_file(self, path: Path, spec: ModFileSpec) -> None:
        if not path.is_file():
            raise ModIntegrityError("MOD payload file is missing.", code="source_member_missing", path=spec.path)
        if path.stat().st_size != spec.size_bytes:
            raise ModIntegrityError(
                "MOD payload size mismatch.", code="source_size_mismatch", path=spec.path,
                expected=spec.size_bytes, actual=path.stat().st_size,
            )
        actual = self._sha256(path, use_cache=False)
        if actual != spec.sha256:
            raise ModIntegrityError(
                "MOD payload SHA-256 mismatch.", code="source_hash_mismatch", path=spec.path,
                expected=spec.sha256, actual=actual,
            )

    @staticmethod
    def _is_archive_source(path: Path, descriptor: ModDescriptor) -> bool:
        archive = descriptor.operation.archive_source
        return archive is not None and path.suffix.casefold() in {".7z", ".zip", ".rar"}

    @staticmethod
    def _is_single_file_zip_source(path: Path, descriptor: ModDescriptor) -> bool:
        return (
            descriptor.operation.archive_source is None
            and descriptor.operation.launchable
            and path.suffix.casefold() == ".zip"
        )

    @staticmethod
    def _decode_zip_member_name(info: zipfile.ZipInfo) -> str:
        if info.flag_bits & 0x800:
            return info.filename
        raw = info.filename.encode("cp437", errors="surrogateescape")
        for encoding in ("utf-8", "gb18030", "cp437"):
            try:
                return raw.decode(encoding)
            except UnicodeDecodeError:
                continue
        return info.filename

    @staticmethod
    def _preflight_zip_central_directory(
        source: Path,
        *,
        max_entries: int = ZIP_MAX_ENTRIES,
        max_cd_bytes: int = ZIP_MAX_CENTRAL_DIR_BYTES,
        max_archive_bytes: int = 256 * 1024 * 1024,
    ) -> None:
        """Bound ZIP archive size, entry count, and central directory size before ZipFile parses metadata."""
        try:
            file_size = source.stat().st_size
        except OSError as error:
            raise ModIntegrityError(
                "Unable to read the selected MOD archive.",
                code="source_unreadable",
                path=source.name,
            ) from error
        if file_size < 22:
            raise ModIntegrityError(
                "Unable to read the selected MOD archive.",
                code="source_unreadable",
                path=source.name,
            )
        if file_size > max_archive_bytes:
            raise ModIntegrityError(
                "Selected MOD archive is too large.",
                code="source_unreadable",
                path=source.name,
            )
        try:
            with source.open("rb") as stream:
                tail_size = min(file_size, 22 + 65535)
                tail_offset = file_size - tail_size
                stream.seek(tail_offset)
                tail = stream.read(tail_size)
                pos = tail.rfind(b"PK\x05\x06")
                while pos >= 0:
                    if pos + 22 <= len(tail):
                        comment_len = struct.unpack_from("<H", tail, pos + 20)[0]
                        if pos + 22 + comment_len == len(tail):
                            break
                    pos = tail.rfind(b"PK\x05\x06", 0, pos)
                if pos < 0:
                    raise ModIntegrityError(
                        "Unable to read the selected MOD archive.",
                        code="source_unreadable",
                        path=source.name,
                    )
                disk_no, cd_disk, disk_entries, total_entries, cd_size, cd_offset = (
                    struct.unpack_from("<HHHHII", tail, pos + 4)
                )
                if (
                    total_entries == 0xFFFF
                    or disk_entries == 0xFFFF
                    or cd_size == 0xFFFFFFFF
                    or cd_offset == 0xFFFFFFFF
                    or disk_no == 0xFFFF
                    or cd_disk == 0xFFFF
                ):
                    eocd_abs = tail_offset + pos
                    loc_abs = eocd_abs - 20
                    if loc_abs < 0:
                        raise ModIntegrityError(
                            "Unable to read the selected MOD archive.",
                            code="source_unreadable",
                            path=source.name,
                        )
                    stream.seek(loc_abs)
                    loc = stream.read(20)
                    if len(loc) != 20 or loc[:4] != b"PK\x06\x07":
                        raise ModIntegrityError(
                            "Unable to read the selected MOD archive.",
                            code="source_unreadable",
                            path=source.name,
                        )
                    z64_disk, z64_offset, total_disks = struct.unpack_from("<IQI", loc, 4)
                    if z64_disk != 0 or total_disks > 1 or z64_offset > loc_abs - 56:
                        raise ModIntegrityError(
                            "Unable to read the selected MOD archive.",
                            code="source_unreadable",
                            path=source.name,
                        )
                    stream.seek(z64_offset)
                    z64 = stream.read(56)
                    if len(z64) != 56 or z64[:4] != b"PK\x06\x06":
                        raise ModIntegrityError(
                            "Unable to read the selected MOD archive.",
                            code="source_unreadable",
                            path=source.name,
                        )
                    z64_disk_no, z64_cd_disk, disk_entries, total_entries, cd_size, cd_offset = (
                        struct.unpack_from("<IIQQQQ", z64, 16)
                    )
                    if z64_disk_no != 0 or z64_cd_disk != 0:
                        raise ModIntegrityError(
                            "Unable to read the selected MOD archive.",
                            code="source_unreadable",
                            path=source.name,
                        )
                elif disk_no != 0 or cd_disk != 0:
                    raise ModIntegrityError(
                        "Unable to read the selected MOD archive.",
                        code="source_unreadable",
                        path=source.name,
                    )
        except OSError as error:
            raise ModIntegrityError(
                "Unable to read the selected MOD archive.",
                code="source_unreadable",
                path=source.name,
            ) from error
        if total_entries > max_entries or disk_entries > max_entries:
            raise ModIntegrityError(
                "Selected MOD archive contains too many members.",
                code="source_unreadable",
                path=source.name,
            )
        if cd_size > max_cd_bytes or cd_offset + cd_size > file_size:
            raise ModIntegrityError(
                "Selected MOD archive central directory is too large.",
                code="source_unreadable",
                path=source.name,
            )

    def _stage_zip_member_exclusive(
        self,
        parent: Path,
        target_name: str,
        source: Path,
        descriptor: ModDescriptor,
    ) -> Path:
        """Stream-extract and hash-verify a single-file launchable tool from a .zip archive."""
        if not source.is_file():
            raise ModIntegrityError(
                "Selected MOD source is missing.",
                code="source_missing",
                path=source.name,
            )
        policy = descriptor.integrity_policy
        expected_filename = descriptor.operation.expected_filename
        expected_name = PurePosixPath(expected_filename).name.casefold()
        expected_suffix = PurePosixPath(expected_filename).suffix.casefold()
        expected_size = policy.size_bytes
        expected_sha = policy.sha256
        max_scan_bytes = max(256 * 1024 * 1024, expected_size * 4)

        self._preflight_zip_central_directory(
            source,
            max_entries=ZIP_MAX_ENTRIES,
            max_cd_bytes=ZIP_MAX_CENTRAL_DIR_BYTES,
            max_archive_bytes=max_scan_bytes,
        )

        try:
            with zipfile.ZipFile(source, "r") as archive:
                infos = archive.infolist()
                if len(infos) > ZIP_MAX_ENTRIES:
                    raise ModIntegrityError(
                        "Selected MOD archive contains too many members.",
                        code="source_unreadable",
                        path=source.name,
                    )
                file_entries: list[tuple[str, zipfile.ZipInfo]] = []
                seen_files: set[str] = set()
                for info in infos:
                    if info.flag_bits & 0x1:
                        raise ModIntegrityError(
                            "Selected MOD archive is encrypted.",
                            code="source_unreadable",
                            path=source.name,
                        )
                    mode = (info.external_attr >> 16) & 0o170000
                    if mode == 0o120000:
                        raise ModIntegrityError(
                            "Selected MOD archive contains a link.",
                            code="source_unreadable",
                            path=source.name,
                        )
                    decoded = self._decode_zip_member_name(info)
                    if "\x00" in decoded:
                        raise ModIntegrityError(
                            "Selected MOD archive contains an unsafe member path.",
                            code="source_unreadable",
                            path=source.name,
                        )
                    normalized = decoded.replace("\\", "/")
                    is_dir = info.is_dir() or normalized.endswith("/")
                    trimmed = normalized.rstrip("/") if is_dir else normalized
                    if not trimmed:
                        if is_dir:
                            continue
                        raise ModIntegrityError(
                            "Selected MOD archive contains an unsafe member path.",
                            code="source_unreadable",
                            path=source.name,
                        )
                    parts = trimmed.split("/")
                    if normalized.startswith("/") or any(
                        part in {"", ".", ".."} or ":" in part for part in parts
                    ):
                        raise ModIntegrityError(
                            "Selected MOD archive contains an unsafe member path.",
                            code="source_unreadable",
                            path=source.name,
                        )
                    if is_dir:
                        continue
                    folded = trimmed.casefold()
                    if folded in seen_files:
                        raise ModIntegrityError(
                            "Selected MOD archive contains duplicate member paths.",
                            code="source_unreadable",
                            path=source.name,
                        )
                    seen_files.add(folded)
                    file_entries.append((trimmed, info))

                named_candidates = [
                    (member_path, info)
                    for member_path, info in file_entries
                    if PurePosixPath(member_path).name.casefold() == expected_name
                ]
                sized_candidates = [
                    (member_path, info)
                    for member_path, info in file_entries
                    if (member_path, info) not in named_candidates
                    and info.file_size == expected_size
                    and PurePosixPath(member_path).suffix.casefold() == expected_suffix
                ]
                candidates = sorted(
                    named_candidates,
                    key=lambda item: (
                        item[0].casefold() != expected_name,
                        item[0].casefold()
                        != f"_internal/third_party/{expected_name}",
                        item[0].casefold(),
                    ),
                ) + sorted(sized_candidates, key=lambda item: item[0].casefold())

                if not candidates:
                    raise ModIntegrityError(
                        "Selected MOD archive does not contain the expected file.",
                        code="source_member_missing",
                        path=expected_filename,
                    )

                max_scan_bytes = max(256 * 1024 * 1024, expected_size * 4)
                scanned_bytes = 0
                first_error: ModIntegrityError | None = None
                for _member_path, info in candidates:
                    if info.file_size != expected_size:
                        first_error = first_error or ModIntegrityError(
                            "Selected MOD payload size mismatch.",
                            code="source_size_mismatch",
                            path=expected_filename,
                            expected=expected_size,
                            actual=info.file_size,
                        )
                        continue
                    scanned_bytes += expected_size
                    if scanned_bytes > max_scan_bytes:
                        raise ModIntegrityError(
                            "Selected MOD archive exceeded safe scan limit.",
                            code="source_unreadable",
                            path=source.name,
                        )
                    fd, candidate_path = self._open_exclusive_staging(parent, target_name)
                    matched = False
                    try:
                        hasher = hashlib.sha256()
                        total_read = 0
                        exceeded = False
                        with os.fdopen(fd, "wb") as dst, archive.open(info, "r") as src:
                            while True:
                                chunk = src.read(1024 * 1024)
                                if not chunk:
                                    break
                                total_read += len(chunk)
                                if total_read > expected_size:
                                    exceeded = True
                                    break
                                hasher.update(chunk)
                                dst.write(chunk)
                            if not exceeded:
                                dst.flush()
                                os.fsync(dst.fileno())
                        if exceeded or total_read != expected_size:
                            first_error = first_error or ModIntegrityError(
                                "Selected MOD payload size mismatch.",
                                code="source_size_mismatch",
                                path=expected_filename,
                                expected=expected_size,
                                actual=total_read,
                            )
                            continue
                        actual_sha = hasher.hexdigest().upper()
                        if actual_sha != expected_sha:
                            first_error = first_error or ModIntegrityError(
                                "Selected MOD payload SHA-256 mismatch.",
                                code="source_hash_mismatch",
                                path=expected_filename,
                                expected=expected_sha,
                                actual=actual_sha,
                            )
                            continue
                        matched = True
                        return candidate_path
                    finally:
                        if not matched:
                            self._safe_unlink_temp(candidate_path)

                if not named_candidates:
                    raise ModIntegrityError(
                        "Selected MOD archive has no matching registered payload.",
                        code="source_member_missing",
                        path=expected_filename,
                    )
                assert first_error is not None
                raise first_error
        except (zipfile.BadZipFile, RuntimeError, zlib.error, OSError) as error:
            raise ModIntegrityError(
                "Unable to read the selected MOD archive.",
                code="source_unreadable",
                path=source.name,
            ) from error

    def _validate_archive(
        self, path: Path, archive: ModArchiveSource | None
    ) -> None:
        if archive is None or not path.is_file():
            raise ModIntegrityError("Selected MOD archive is not a file.")
        if path.stat().st_size != archive.size_bytes:
            raise ModIntegrityError("Selected MOD archive has an unexpected size.")
        if self._sha256(path, use_cache=False) != archive.sha256:
            raise ModIntegrityError("Selected MOD archive failed SHA-256 verification.")

    def _extract_archive_member(self, path: Path, member: str) -> bytes:
        from .mod_inspector import ModInspectionError, ModPackageInspector

        inspector = ModPackageInspector(self.bundled_root / "7zip" / "7z.exe")
        try:
            archive_members, read_member, _kind = inspector._open_source(path)
            target_folded = member.replace("\\", "/").casefold()
            target_name = PurePosixPath(member.replace("\\", "/")).name.casefold()
            matched = next(
                (
                    entry
                    for entry in archive_members
                    if not entry.is_directory
                    and (
                        entry.path.casefold() == target_folded
                        or PurePosixPath(entry.path).name.casefold() == target_name
                    )
                ),
                None,
            )
            if matched is None:
                raise ModIntegrityError(
                    "The selected MOD archive did not contain the expected file."
                )
            content = read_member(matched.path)
        except ModInspectionError as exception:
            raise ModIntegrityError("Unable to read the selected MOD archive.") from exception
        if not content:
            raise ModIntegrityError("The selected MOD archive did not contain the expected file.")
        return content

    def _validate_file(self, path: Path, descriptor: ModDescriptor) -> None:
        policy = descriptor.integrity_policy
        if not path.is_file():
            raise ModIntegrityError("Selected MOD source is not a file.")
        if path.stat().st_size != policy.size_bytes:
            raise ModIntegrityError("Selected MOD source has an unexpected size.")
        if self._sha256(path, use_cache=False) != policy.sha256:
            raise ModIntegrityError("Selected MOD source failed SHA-256 verification.")

    def _sha256(self, path: Path, *, use_cache: bool = True) -> str:
        stat = path.stat()
        cached = self._hash_cache.get(path) if use_cache else None
        identity = (stat.st_mtime_ns, stat.st_size)
        if cached is not None and cached[:2] == identity:
            return cached[2]
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        value = digest.hexdigest().upper()
        if use_cache:
            self._hash_cache[path] = (identity[0], identity[1], value)
        return value

    @staticmethod
    def _ensure_contained(path: Path, root: Path) -> None:
        try:
            path.relative_to(root)
        except ValueError as exception:
            raise ModManagerError("Managed MOD path escaped its configured root.") from exception
