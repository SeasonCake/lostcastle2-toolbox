"""Fail-closed ZIP save backup & atomic transactional restore for Lost Castle 2.

Pure stdlib implementation:
- Discovers ``%LOCALAPPDATA%\\..\\LocalLow\\HunterStudio\\LostCastle2\\DataFile``
  (or accepts an explicit injectable ``save_root`` for testing).
- Streams every regular file under ``DataFile`` into a temporary ZIP with a
  UTF-8 no-BOM ``manifest.json`` (relative path, size_bytes, uppercase SHA-256),
  verifies bounded central directory + inline CRC32 + full SHA-256 readback,
  atomically renames into place, and rotates ONLY verified Toolbox-owned backups
  beyond ``max_backups``.
- Rejects symlink / Windows reparse-point children, ``os.walk`` scan errors,
  two-way backup/save folder nesting before ``mkdir``, noncanonical/Windows alias
  paths (``.``, ``..``, trailing dots/spaces, DOS device names), zip traversal,
  backslashes, encrypted members, zip symlinks, and Windows case-folded duplicate
  destinations.
- ``restore_save_backup`` REQUIRES an explicit ``game_running_provider`` returning
  ``False`` (double-checked before preflight and again before mutation), keys live,
  archive, and rollback entries by Windows case-folded destination identity,
  snapshots live saves, and retains the recovery directory on disk if rollback fails.
- ``list_save_backups`` caches lightweight manifest-only metadata keyed by
  directory entry ``(name, size, mtime_ns)`` (``verify_sha256=False`` default) so
  frequent UI refresh ticks never rehash backup ZIPs.
"""

from __future__ import annotations

from dataclasses import dataclass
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
import threading
from typing import Any, Callable
import uuid
import zipfile
import zlib


MANIFEST_FILENAME = "manifest.json"
MANIFEST_KIND = "lc2_toolbox_save_backup"
DATA_PREFIX = "data/"
BACKUP_PREFIX = "lc2_save_"
DEFAULT_MAX_BACKUPS = 15
MAX_BACKUP_FILES = 5_000
MAX_ZIP_ENTRIES = MAX_BACKUP_FILES + 64
MAX_BACKUP_MEMBER_BYTES = 128 * 1024 * 1024
MAX_BACKUP_TOTAL_BYTES = 512 * 1024 * 1024
MAX_CENTRAL_DIR_BYTES = 16 * 1024 * 1024
MAX_MANIFEST_BYTES = 16 * 1024 * 1024
_STREAM_CHUNK_BYTES = 1024 * 1024
_SAFE_REASON_RE = re.compile(r"[^0-9A-Za-z_-]+")
_SHA256_HEX_RE = re.compile(r"^[0-9A-Fa-f]{64}$")
_WIN_INVALID_CHARS = frozenset('<>:"|?*')
_WIN_RESERVED_NAMES = frozenset(
    {
        "CON", "PRN", "AUX", "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)
_FILE_ATTRIBUTE_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)

_LIST_CACHE_LOCK = threading.Lock()
_LIST_CACHE: dict[
    tuple[str, bool],
    tuple[tuple[tuple[str, int, int], ...], tuple[SaveBackupRecord, ...]],
] = {}


class SaveBackupError(RuntimeError):
    """Raised when a save backup or restore cannot complete safely."""

    def __init__(self, message: str, *, recovery_dir: Path | None = None) -> None:
        super().__init__(message)
        self.recovery_dir = recovery_dir


class SaveBackupGameRunning(SaveBackupError):
    """Raised when save restoration is attempted while the game is running or unknown."""


@dataclass(frozen=True)
class SaveBackupRecord:
    path: Path
    created_at: str
    reason: str
    file_count: int
    total_bytes: int
    zip_size_bytes: int
    zip_sha256: str
    save_root: str


def default_save_root() -> Path:
    """Return the default Windows LocalLow Lost Castle 2 DataFile directory."""
    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app_data:
        return Path(local_app_data).parent / "LocalLow" / "HunterStudio" / "LostCastle2" / "DataFile"
    return Path.home() / "AppData" / "LocalLow" / "HunterStudio" / "LostCastle2" / "DataFile"


def _is_reparse_or_symlink(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
        st = path.lstat()
    except OSError:
        return False
    attrs = getattr(st, "st_file_attributes", 0)
    return bool(attrs & _FILE_ATTRIBUTE_REPARSE_POINT)


def _check_existing_ancestors_not_reparse(path: Path) -> None:
    for candidate in (path, *path.parents):
        if _is_reparse_or_symlink(candidate):
            raise SaveBackupError(f"路径包含符号链接或联接，已拒绝操作：{candidate}")


def _sanitize_reason(reason: str) -> str:
    cleaned = _SAFE_REASON_RE.sub("_", str(reason or "").strip()).strip("_-")
    return cleaned[:32] or "manual"


def _normalize_rel_posix(raw: str) -> str:
    """Validate canonical relative POSIX path, rejecting Windows aliases & DOS device names."""
    if not isinstance(raw, str) or not raw or "\x00" in raw or "\\" in raw or ":" in raw:
        raise SaveBackupError(f"存档清单包含不安全路径：{raw!r}")
    if raw.startswith("/") or raw.endswith("/"):
        raise SaveBackupError(f"存档清单包含不安全路径：{raw!r}")
    raw_segments = raw.split("/")
    for segment in raw_segments:
        if segment in {"", ".", ".."}:
            raise SaveBackupError(f"存档清单包含非规范或越界路径：{raw!r}")
        if segment.endswith(".") or segment.endswith(" "):
            raise SaveBackupError(f"存档清单包含 Windows 尾随点/空格别名路径：{raw!r}")
        if any(ord(ch) < 0x20 or ch in _WIN_INVALID_CHARS for ch in segment):
            raise SaveBackupError(f"存档清单包含非法字符：{raw!r}")
        stem = segment.split(".", 1)[0].rstrip(" ").upper()
        if stem in _WIN_RESERVED_NAMES:
            raise SaveBackupError(f"存档清单包含 Windows 保留设备名：{raw!r}")
    posix = PurePosixPath(*raw_segments)
    if posix.is_absolute():
        raise SaveBackupError(f"存档清单包含绝对路径：{raw!r}")
    canonical = "/".join(raw_segments)
    if canonical != raw:
        raise SaveBackupError(f"存档清单包含非规范路径：{raw!r}")
    return canonical


def _win_path_key(rel_posix: str) -> str:
    return _normalize_rel_posix(rel_posix).casefold()


def _checked_child(root: Path, rel_posix: str) -> Path:
    normalized = _normalize_rel_posix(rel_posix)
    resolved_root = root.resolve()
    current = root
    for part in normalized.split("/"):
        current = current / part
        if _is_reparse_or_symlink(current):
            raise SaveBackupError(f"存档目录包含符号链接，已拒绝操作：{normalized}")
    try:
        resolved_target = current.resolve()
    except OSError as exc:
        raise SaveBackupError(f"无法解析存档文件路径：{normalized}") from exc
    if not resolved_target.is_relative_to(resolved_root):
        raise SaveBackupError(f"存档路径越界：{normalized}")
    return current


def _sha256_file(path: Path) -> tuple[int, str]:
    digest = hashlib.sha256()
    total = 0
    with path.open("rb") as stream:
        while True:
            chunk = stream.read(_STREAM_CHUNK_BYTES)
            if not chunk:
                break
            digest.update(chunk)
            total += len(chunk)
    return total, digest.hexdigest().upper()


def _atomic_write_from_file(source: Path, target: Path) -> None:
    if _is_reparse_or_symlink(target):
        raise SaveBackupError(f"目标路径是符号链接，拒绝写入：{target.name}")
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=target.parent,
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as dst_stream:
            tmp_path = Path(dst_stream.name)
            with source.open("rb") as src_stream:
                while True:
                    chunk = src_stream.read(_STREAM_CHUNK_BYTES)
                    if not chunk:
                        break
                    dst_stream.write(chunk)
            dst_stream.flush()
            os.fsync(dst_stream.fileno())
        os.replace(tmp_path, target)
    finally:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def _is_zip_symlink(info: zipfile.ZipInfo) -> bool:
    mode = (info.external_attr >> 16) & 0o170000
    return mode == 0o120000


def _check_zip_central_directory_bounds(zip_path: Path) -> None:
    """Bound EOCD/ZIP64 central-directory metadata size & entry count BEFORE parsing."""
    file_size = zip_path.stat().st_size
    max_archive_bytes = MAX_BACKUP_TOTAL_BYTES + MAX_CENTRAL_DIR_BYTES + MAX_MANIFEST_BYTES
    if file_size > max_archive_bytes:
        raise SaveBackupError("备份压缩包体积超过安全上限")
    if file_size < 22:
        raise SaveBackupError("备份压缩包已损坏（缺少目录尾记录）")
    tail_len = min(file_size, 65557 + 20)
    with zip_path.open("rb") as stream:
        stream.seek(file_size - tail_len)
        tail = stream.read(tail_len)
        eocd_idx = tail.rfind(b"PK\x05\x06")
        if eocd_idx < 0 or eocd_idx + 22 > len(tail):
            raise SaveBackupError("备份压缩包已损坏（无法找到 EOCD 记录）")
        (
            _sig,
            _disk,
            _cd_disk,
            _disk_entries,
            total_entries,
            cd_size,
            _cd_offset,
            _comment_len,
        ) = struct.unpack_from("<4sHHHHIIH", tail, eocd_idx)
        # Handle ZIP64 locator immediately preceding EOCD when sentinel values are set
        if total_entries == 0xFFFF or cd_size == 0xFFFFFFFF:
            loc_idx = eocd_idx - 20
            if loc_idx >= 0 and tail[loc_idx : loc_idx + 4] == b"PK\x06\x07":
                _lsig, _ldisk, z64_offset, _total_disks = struct.unpack_from("<4sIQI", tail, loc_idx)
                if 0 <= z64_offset <= file_size - 56:
                    stream.seek(z64_offset)
                    z64_hdr = stream.read(56)
                    if len(z64_hdr) == 56 and z64_hdr[:4] == b"PK\x06\x06":
                        total_entries = struct.unpack_from("<Q", z64_hdr, 32)[0]
                        cd_size = struct.unpack_from("<Q", z64_hdr, 40)[0]
        if total_entries > MAX_ZIP_ENTRIES:
            raise SaveBackupError(f"备份压缩包条目数量超过安全上限（{MAX_ZIP_ENTRIES}）")
        if cd_size > MAX_CENTRAL_DIR_BYTES:
            raise SaveBackupError("备份压缩包中央目录过大，已拒绝解析")


def _collect_live_files(save_root: Path) -> list[tuple[str, Path]]:
    """Walk ``save_root`` without following symlinks; fail closed on scan errors or reparse points."""
    resolved_root = save_root.resolve()
    collected: list[tuple[str, Path]] = []
    seen_folded: set[str] = set()

    def _on_walk_error(err: OSError) -> None:
        raise SaveBackupError(f"无法读取存档目录（权限不足或文件被占用）：{err}") from err

    for dirpath, dirnames, filenames in os.walk(save_root, followlinks=False, onerror=_on_walk_error):
        base = Path(dirpath)
        dirnames.sort()
        filenames.sort()
        for dname in dirnames:
            dpath = base / dname
            if _is_reparse_or_symlink(dpath):
                rel = dpath.relative_to(save_root).as_posix()
                raise SaveBackupError(f"存档目录包含符号链接目录，已拒绝操作：{rel}")
        for fname in filenames:
            fpath = base / fname
            if _is_reparse_or_symlink(fpath):
                rel = fpath.relative_to(save_root).as_posix()
                raise SaveBackupError(f"存档目录包含符号链接文件，已拒绝操作：{rel}")
            if not fpath.is_file():
                continue
            rel = _normalize_rel_posix(fpath.relative_to(save_root).as_posix())
            if not fpath.resolve().is_relative_to(resolved_root):
                raise SaveBackupError(f"存档文件路径越界：{rel}")
            folded = rel.casefold()
            if folded in seen_folded:
                raise SaveBackupError(f"存档目录存在大小写冲突文件：{rel}")
            seen_folded.add(folded)
            collected.append((rel, fpath))
            if len(collected) > MAX_BACKUP_FILES:
                raise SaveBackupError(f"存档文件数量超过安全上限（{MAX_BACKUP_FILES}）")
    return collected


def _is_valid_toolbox_manifest(manifest: object) -> bool:
    if not isinstance(manifest, dict) or manifest.get("schema_version") != 1:
        return False
    kind = manifest.get("kind")
    if kind is not None and kind != MANIFEST_KIND:
        return False
    files_list = manifest.get("files")
    if not isinstance(files_list, list) or not files_list or len(files_list) > MAX_BACKUP_FILES:
        return False
    file_count = manifest.get("file_count")
    total_bytes = manifest.get("total_bytes")
    if type(file_count) is not int or file_count != len(files_list):
        return False
    if type(total_bytes) is not int or total_bytes < 0 or total_bytes > MAX_BACKUP_TOTAL_BYTES:
        return False
    if not isinstance(manifest.get("created_at"), str) or not manifest["created_at"].strip():
        return False
    if not isinstance(manifest.get("save_root"), str) or not manifest["save_root"].strip():
        return False
    if not isinstance(manifest.get("reason"), str):
        return False
    for row in files_list:
        if not isinstance(row, dict):
            return False
        path_val = row.get("path")
        size_val = row.get("size_bytes")
        sha_val = row.get("sha256")
        if not isinstance(path_val, str) or not path_val:
            return False
        if type(size_val) is not int or size_val < 0 or size_val > MAX_BACKUP_MEMBER_BYTES:
            return False
        if not isinstance(sha_val, str) or not _SHA256_HEX_RE.match(sha_val):
            return False
    return True


def _read_bounded_member_bytes(zf: zipfile.ZipFile, info: zipfile.ZipInfo, max_bytes: int) -> bytes:
    """Read a ZIP member with strict streaming byte cap and inline CRC32 verification."""
    if info.file_size > max_bytes:
        raise SaveBackupError(f"备份条目过大：{info.filename}")
    chunks: list[bytes] = []
    total = 0
    crc = 0
    with zf.open(info, "r") as stream:
        while True:
            chunk = stream.read(min(_STREAM_CHUNK_BYTES, max_bytes - total + 1))
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise SaveBackupError(f"备份条目解压大小超出安全上限：{info.filename}")
            crc = zlib.crc32(chunk, crc)
            chunks.append(chunk)
    if (crc & 0xFFFFFFFF) != (info.CRC & 0xFFFFFFFF):
        raise SaveBackupError(f"备份条目 CRC 校验失败：{info.filename}")
    return b"".join(chunks)


def _verify_backup_zip_readback(zip_path: Path) -> dict[str, Any]:
    """Enforce bounds BEFORE decompression, then verify inline CRC32 + exact SHA-256."""
    _check_zip_central_directory_bounds(zip_path)
    with zipfile.ZipFile(zip_path, "r") as zf:
        infos = zf.infolist()
        if len(infos) > MAX_ZIP_ENTRIES:
            raise SaveBackupError(f"备份压缩包条目数量超过安全上限（{MAX_ZIP_ENTRIES}）")

        seen_keys: set[str] = set()
        data_members: dict[str, tuple[str, zipfile.ZipInfo]] = {}
        manifest_info: zipfile.ZipInfo | None = None
        declared_total = 0
        for info in infos:
            if info.flag_bits & 0x1:
                raise SaveBackupError(f"备份压缩包包含加密条目：{info.filename}")
            if _is_zip_symlink(info):
                raise SaveBackupError(f"备份压缩包包含符号链接条目：{info.filename}")
            if "\\" in info.filename or "\x00" in info.filename:
                raise SaveBackupError(f"备份压缩包包含非法路径分隔符：{info.filename}")
            if info.is_dir():
                dir_raw = info.filename.rstrip("/")
                if dir_raw and dir_raw != DATA_PREFIX.rstrip("/"):
                    if not dir_raw.startswith(DATA_PREFIX):
                        raise SaveBackupError(f"备份压缩包包含未登记目录：{info.filename}")
                    _normalize_rel_posix(dir_raw[len(DATA_PREFIX):])
                continue
            if info.filename == MANIFEST_FILENAME:
                if manifest_info is not None:
                    raise SaveBackupError("备份压缩包包含重复 manifest.json")
                if info.file_size > MAX_MANIFEST_BYTES:
                    raise SaveBackupError("备份清单文件过大")
                manifest_info = info
                continue
            if info.filename.casefold() == MANIFEST_FILENAME.casefold():
                raise SaveBackupError(f"备份压缩包包含重复清单别名：{info.filename}")
            if not info.filename.startswith(DATA_PREFIX):
                raise SaveBackupError(f"备份压缩包包含未登记条目：{info.filename}")
            rel = _normalize_rel_posix(info.filename[len(DATA_PREFIX):])
            key = rel.casefold()
            if key in seen_keys:
                raise SaveBackupError(f"备份压缩包包含 Windows 大小写冲突或重复条目：{info.filename}")
            seen_keys.add(key)
            if info.file_size > MAX_BACKUP_MEMBER_BYTES:
                raise SaveBackupError(f"备份条目大小超过安全上限：{rel}")
            declared_total += info.file_size
            if declared_total > MAX_BACKUP_TOTAL_BYTES:
                raise SaveBackupError("备份压缩包总解压大小超过安全上限")
            data_members[key] = (rel, info)

        if manifest_info is None:
            raise SaveBackupError("备份压缩包缺少 manifest.json 清单")
        if len(data_members) > MAX_BACKUP_FILES:
            raise SaveBackupError(f"备份压缩包文件数量超过安全上限（{MAX_BACKUP_FILES}）")

        try:
            manifest_bytes = _read_bounded_member_bytes(zf, manifest_info, MAX_MANIFEST_BYTES)
            manifest = json.loads(manifest_bytes.decode("utf-8"))
        except SaveBackupError:
            raise
        except (UnicodeError, ValueError) as exc:
            raise SaveBackupError("备份清单 manifest.json 无法解析") from exc
        if not _is_valid_toolbox_manifest(manifest):
            raise SaveBackupError("备份清单格式无效或版本不受支持")

        expected_keys: set[str] = set()
        actual_total = 0
        for row in manifest["files"]:
            rel = _normalize_rel_posix(str(row["path"]))
            key = rel.casefold()
            expected_size = row["size_bytes"]
            expected_sha = row["sha256"].upper()
            if key in expected_keys:
                raise SaveBackupError(f"备份清单存在重复或大小写冲突路径：{rel}")
            expected_keys.add(key)
            found = data_members.get(key)
            if found is None:
                raise SaveBackupError(f"备份压缩包缺少清单登记文件：{rel}")
            member_rel, member = found
            if member_rel != rel:
                raise SaveBackupError(f"备份清单路径与压缩包条目大小写不一致：{rel}")
            digest = hashlib.sha256()
            crc = 0
            actual_size = 0
            with zf.open(member, "r") as stream:
                while True:
                    chunk = stream.read(_STREAM_CHUNK_BYTES)
                    if not chunk:
                        break
                    actual_size += len(chunk)
                    if actual_size > expected_size or actual_size > MAX_BACKUP_MEMBER_BYTES:
                        raise SaveBackupError(f"备份条目解压大小超出清单声明：{rel}")
                    if actual_total + actual_size > MAX_BACKUP_TOTAL_BYTES:
                        raise SaveBackupError(f"备份总解压大小超出安全上限：{rel}")
                    crc = zlib.crc32(chunk, crc)
                    digest.update(chunk)
            if (crc & 0xFFFFFFFF) != (member.CRC & 0xFFFFFFFF):
                raise SaveBackupError(f"备份文件 CRC 校验失败：{rel}")
            if actual_size != expected_size or digest.hexdigest().upper() != expected_sha:
                raise SaveBackupError(f"备份文件回读校验失败：{rel}")
            actual_total += actual_size

        extra = set(data_members) - expected_keys
        if extra:
            first_key = sorted(extra)[0]
            raise SaveBackupError(f"备份压缩包包含未登记的多余文件：{data_members[first_key][0]}")
        return manifest


def _record_from_zip(zip_path: Path, *, compute_zip_hash: bool = False) -> SaveBackupRecord | None:
    if _is_reparse_or_symlink(zip_path) or not zip_path.is_file():
        return None
    try:
        _check_zip_central_directory_bounds(zip_path)
        with zipfile.ZipFile(zip_path, "r") as zf:
            info = zf.getinfo(MANIFEST_FILENAME)
            if info.flag_bits & 0x1 or _is_zip_symlink(info):
                return None
            manifest_bytes = _read_bounded_member_bytes(zf, info, MAX_MANIFEST_BYTES)
            manifest = json.loads(manifest_bytes.decode("utf-8"))
        if not _is_valid_toolbox_manifest(manifest):
            return None
        if compute_zip_hash:
            zip_size, zip_sha = _sha256_file(zip_path)
        else:
            zip_size, zip_sha = zip_path.stat().st_size, ""
        return SaveBackupRecord(
            path=zip_path.resolve(),
            created_at=str(manifest["created_at"]),
            reason=str(manifest["reason"]),
            file_count=int(manifest["file_count"]),
            total_bytes=int(manifest["total_bytes"]),
            zip_size_bytes=zip_size,
            zip_sha256=zip_sha,
            save_root=str(manifest["save_root"]),
        )
    except (SaveBackupError, OSError, KeyError, ValueError, zipfile.BadZipFile):
        return None


def _invalidate_list_cache(backup_root: Path) -> None:
    try:
        prefix = str(backup_root.resolve()).casefold()
    except OSError:
        prefix = str(backup_root).casefold()
    with _LIST_CACHE_LOCK:
        for key in list(_LIST_CACHE):
            if key[0] == prefix:
                _LIST_CACHE.pop(key, None)


def _rotate_backups(backup_root: Path, *, keep: int, protected: Path) -> None:
    """Rotate ONLY verified Toolbox-owned backup archives; never unlink unrelated ZIPs."""
    resolved_protected = protected.resolve()
    candidates: list[tuple[str, int, str, Path]] = []
    try:
        for item in backup_root.iterdir():
            if not item.name.startswith(BACKUP_PREFIX) or not item.name.endswith(".zip"):
                continue
            if _is_reparse_or_symlink(item) or not item.is_file():
                continue
            rec = _record_from_zip(item, compute_zip_hash=False)
            # P0: Never touch unrecognized, corrupt, or non-Toolbox lc2_save_*.zip files!
            if rec is None:
                continue
            try:
                mtime_ns = item.stat().st_mtime_ns
            except OSError:
                continue
            candidates.append((rec.created_at, mtime_ns, item.name, item))
    except OSError:
        return
    candidates.sort(key=lambda row: (row[0], row[1], row[2]), reverse=True)
    for _created, _mtime_ns, _name, item in candidates[keep:]:
        try:
            if item.resolve() == resolved_protected:
                continue
            item.unlink(missing_ok=True)
        except OSError:
            pass
    _invalidate_list_cache(backup_root)


def create_save_backup(
    backup_root: Path,
    *,
    save_root: Path | None = None,
    reason: str = "soulstone_write",
    max_backups: int = DEFAULT_MAX_BACKUPS,
) -> SaveBackupRecord:
    """Create, SHA-256 verify, atomically commit, and rotate a full DataFile ZIP backup."""
    if type(max_backups) is not int or max_backups < 1:
        raise ValueError("max_backups must be a positive integer")
    raw_save = Path(save_root) if save_root is not None else default_save_root()
    if _is_reparse_or_symlink(raw_save):
        raise SaveBackupError("存档根目录是符号链接，已拒绝备份。")
    if not raw_save.is_dir():
        raise SaveBackupError(f"未找到存档目录：{raw_save}")
    resolved_save = raw_save.resolve()

    raw_backup_root = Path(backup_root)
    if _is_reparse_or_symlink(raw_backup_root):
        raise SaveBackupError("备份目录是符号链接，已拒绝写入。")
    # P2: Validate two-way overlap/nesting BEFORE calling mkdir().
    resolved_backup_candidate = raw_backup_root.resolve(strict=False)
    if (
        resolved_backup_candidate == resolved_save
        or resolved_backup_candidate.is_relative_to(resolved_save)
        or resolved_save.is_relative_to(resolved_backup_candidate)
    ):
        raise SaveBackupError("存档备份目录不能与游戏存档目录相同或互相嵌套。")
    if raw_backup_root.exists() and not raw_backup_root.is_dir():
        raise SaveBackupError(f"备份目录路径被普通文件占用：{raw_backup_root}")

    live_files = _collect_live_files(raw_save)
    if not live_files:
        raise SaveBackupError("存档目录为空，未找到可备份的存档文件。")

    raw_backup_root.mkdir(parents=True, exist_ok=True)
    if _is_reparse_or_symlink(raw_backup_root):
        raise SaveBackupError("备份目录是符号链接，已拒绝写入。")
    resolved_backup_root = raw_backup_root.resolve()
    if (
        resolved_backup_root == resolved_save
        or resolved_backup_root.is_relative_to(resolved_save)
        or resolved_save.is_relative_to(resolved_backup_root)
    ):
        raise SaveBackupError("存档备份目录不能与游戏存档目录相同或互相嵌套。")

    now_dt = datetime.now(timezone.utc)
    created_at = now_dt.isoformat()
    safe_reason = _sanitize_reason(reason)
    stamp = now_dt.astimezone().strftime("%Y%m%d_%H%M%S")
    final_zip = resolved_backup_root / f"{BACKUP_PREFIX}{stamp}_{safe_reason}.zip"
    if final_zip.exists():
        final_zip = resolved_backup_root / f"{BACKUP_PREFIX}{stamp}_{safe_reason}_{uuid.uuid4().hex[:6]}.zip"

    manifest_files: list[dict[str, Any]] = []
    total_bytes = 0
    tmp_zip: Path | None = None
    try:
        fd, tmp_name = tempfile.mkstemp(
            prefix=".lc2_save_tmp_",
            suffix=".zip",
            dir=resolved_backup_root,
        )
        os.close(fd)
        tmp_zip = Path(tmp_name)
        with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for rel, fpath in live_files:
                digest = hashlib.sha256()
                written = 0
                arcname = f"{DATA_PREFIX}{rel}"
                with fpath.open("rb") as src, zf.open(arcname, "w") as dst:
                    while True:
                        chunk = src.read(_STREAM_CHUNK_BYTES)
                        if not chunk:
                            break
                        written += len(chunk)
                        if written > MAX_BACKUP_MEMBER_BYTES or total_bytes + written > MAX_BACKUP_TOTAL_BYTES:
                            raise SaveBackupError(f"存档文件大小超过安全上限：{rel}")
                        dst.write(chunk)
                        digest.update(chunk)
                total_bytes += written
                manifest_files.append(
                    {
                        "path": rel,
                        "size_bytes": written,
                        "sha256": digest.hexdigest().upper(),
                    }
                )
            manifest = {
                "schema_version": 1,
                "kind": MANIFEST_KIND,
                "created_at": created_at,
                "reason": safe_reason,
                "save_root": str(resolved_save),
                "file_count": len(manifest_files),
                "total_bytes": total_bytes,
                "files": manifest_files,
            }
            zf.writestr(
                MANIFEST_FILENAME,
                json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"),
            )

        # Full bounded CRC32 & SHA-256 readback verification BEFORE atomic commit
        _verify_backup_zip_readback(tmp_zip)
        zip_size, zip_sha = _sha256_file(tmp_zip)
        os.replace(tmp_zip, final_zip)
        tmp_zip = None
    except SaveBackupError:
        raise
    except (OSError, zipfile.BadZipFile) as exc:
        raise SaveBackupError(f"创建存档备份失败：{exc}") from exc
    finally:
        if tmp_zip is not None and tmp_zip.exists():
            try:
                tmp_zip.unlink()
            except OSError:
                pass

    _rotate_backups(resolved_backup_root, keep=max_backups, protected=final_zip)
    _invalidate_list_cache(resolved_backup_root)
    return SaveBackupRecord(
        path=final_zip.resolve(),
        created_at=created_at,
        reason=safe_reason,
        file_count=len(manifest_files),
        total_bytes=total_bytes,
        zip_size_bytes=zip_size,
        zip_sha256=zip_sha,
        save_root=str(resolved_save),
    )


def list_save_backups(backup_root: Path, *, verify_sha256: bool = False) -> list[SaveBackupRecord]:
    """List verified-manifest save backups sorted newest-first, cached by dir stat signature.

    Defaults to ``verify_sha256=False`` so frequent UI refresh ticks read tiny manifest
    metadata only (and hit the stat-validated cache) instead of hashing entire backup ZIPs.
    """
    raw_root = Path(backup_root)
    if _is_reparse_or_symlink(raw_root) or not raw_root.is_dir():
        return []
    try:
        resolved_root = raw_root.resolve()
        entries_sig: list[tuple[str, int, int]] = []
        zip_paths: list[tuple[str, int, Path]] = []
        with os.scandir(resolved_root) as it:
            for entry in it:
                name = entry.name
                if not name.startswith(BACKUP_PREFIX) or not name.endswith(".zip"):
                    continue
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if not stat.S_ISREG(st.st_mode):
                    continue
                attrs = getattr(st, "st_file_attributes", 0)
                if attrs & _FILE_ATTRIBUTE_REPARSE_POINT:
                    continue
                entries_sig.append((name, int(st.st_size), int(st.st_mtime_ns)))
                zip_paths.append((name, int(st.st_mtime_ns), Path(entry.path)))
    except OSError:
        return []

    entries_sig.sort()
    sig_tuple = tuple(entries_sig)
    cache_key = (str(resolved_root).casefold(), bool(verify_sha256))
    with _LIST_CACHE_LOCK:
        cached = _LIST_CACHE.get(cache_key)
        if cached is not None and cached[0] == sig_tuple:
            return list(cached[1])

    rows: list[tuple[str, int, str, SaveBackupRecord]] = []
    for name, mtime_ns, path in zip_paths:
        record = _record_from_zip(path, compute_zip_hash=verify_sha256)
        if record is None:
            continue
        rows.append((record.created_at, mtime_ns, name, record))
    rows.sort(key=lambda row: (row[0], row[1], row[2]), reverse=True)
    result_tuple = tuple(row[3] for row in rows)
    with _LIST_CACHE_LOCK:
        _LIST_CACHE[cache_key] = (sig_tuple, result_tuple)
    return list(result_tuple)


def _check_game_stopped(game_running_provider: Callable[[], bool | None] | None) -> None:
    """Fail-closed double check requiring affirmative game-stopped confirmation."""
    if game_running_provider is None:
        raise SaveBackupGameRunning(
            "无法确认《失落城堡2》是否已关闭（缺少进程检测），已拒绝还原存档。"
        )
    for _ in range(2):
        try:
            running = game_running_provider()
        except Exception as exc:
            raise SaveBackupGameRunning(
                "无法确认游戏进程状态，请先完全关闭《失落城堡2》后再还原存档。"
            ) from exc
        if running is not False:
            raise SaveBackupGameRunning("请先完全关闭《失落城堡2》，再还原存档备份。")


def _create_recovery_snapshot_dir(preferred_parent: Path) -> Path:
    stamp = datetime.now(timezone.utc).astimezone().strftime("%Y%m%d_%H%M%S")
    prefix = f".lc2_save_recovery_{stamp}_"
    try:
        if preferred_parent.is_dir() and not _is_reparse_or_symlink(preferred_parent):
            return Path(tempfile.mkdtemp(prefix=prefix, dir=preferred_parent))
    except OSError:
        pass
    return Path(tempfile.mkdtemp(prefix=prefix))


def restore_save_backup(
    zip_path: Path,
    *,
    save_root: Path | None = None,
    game_running_provider: Callable[[], bool | None] | None = None,
) -> SaveBackupRecord:
    """Preflight-verified transactional restore with case-safe Windows keys & retained recovery copy."""
    _check_game_stopped(game_running_provider)
    archive = Path(zip_path)
    if _is_reparse_or_symlink(archive) or not archive.is_file():
        raise SaveBackupError(f"存档备份文件不存在或无效：{archive}")

    raw_save = Path(save_root) if save_root is not None else default_save_root()
    if _is_reparse_or_symlink(raw_save):
        raise SaveBackupError("存档根目录是符号链接，已拒绝还原。")
    if raw_save.exists() and not raw_save.is_dir():
        raise SaveBackupError(f"存档目标路径被普通文件占用：{raw_save}")

    # Phase 1: Bounded preflight verify (no decompression before limits; inline CRC32 + SHA-256)
    try:
        manifest = _verify_backup_zip_readback(archive)
        zip_size, zip_sha = _sha256_file(archive)
    except SaveBackupError:
        raise
    except (OSError, zipfile.BadZipFile) as exc:
        raise SaveBackupError(f"无法读取存档备份：{exc}") from exc

    existing_live: list[tuple[str, Path]] = []
    if raw_save.is_dir():
        existing_live = _collect_live_files(raw_save)

    # P0: Key live, archive, and rollback entries by Windows case-folded destination identity!
    existing_by_key: dict[str, tuple[str, Path]] = {
        _win_path_key(rel): (rel, path) for rel, path in existing_live
    }
    expected_by_key: dict[str, tuple[str, int, str]] = {}
    for row in manifest["files"]:
        rel = _normalize_rel_posix(row["path"])
        expected_by_key[rel.casefold()] = (rel, int(row["size_bytes"]), str(row["sha256"]).upper())

    snap_root = _create_recovery_snapshot_dir(archive.parent)
    keep_recovery_dir = False
    try:
        with tempfile.TemporaryDirectory(prefix="lc2-save-stage-") as stage_dir_str:
            stage_root = Path(stage_dir_str)
            staged_by_key: dict[str, tuple[str, Path]] = {}

            # Extract verified members into staging directory with inline SHA-256 + CRC32 recheck
            try:
                with zipfile.ZipFile(archive, "r") as zf:
                    for key, (rel, expected_size, expected_sha) in sorted(expected_by_key.items()):
                        info = zf.getinfo(f"{DATA_PREFIX}{rel}")
                        out_file = stage_root / PurePosixPath(rel)
                        out_file.parent.mkdir(parents=True, exist_ok=True)
                        digest = hashlib.sha256()
                        crc = 0
                        written = 0
                        with zf.open(info, "r") as src, out_file.open("wb") as dst:
                            while True:
                                chunk = src.read(_STREAM_CHUNK_BYTES)
                                if not chunk:
                                    break
                                written += len(chunk)
                                if written > expected_size:
                                    raise SaveBackupError(f"备份条目大小异常：{rel}")
                                crc = zlib.crc32(chunk, crc)
                                dst.write(chunk)
                                digest.update(chunk)
                        if (crc & 0xFFFFFFFF) != (info.CRC & 0xFFFFFFFF):
                            raise SaveBackupError(f"备份暂存 CRC 校验失败：{rel}")
                        if written != expected_size or digest.hexdigest().upper() != expected_sha:
                            raise SaveBackupError(f"备份暂存校验失败：{rel}")
                        staged_by_key[key] = (rel, out_file)
            except SaveBackupError:
                raise
            except (OSError, KeyError, zipfile.BadZipFile) as exc:
                raise SaveBackupError(f"解压存档备份到暂存区失败：{exc}") from exc

            # Phase 2: Snapshot live save tree before mutating anything (retaining original spelling + hash!)
            snapshot_by_key: dict[str, tuple[str, Path, int, str]] = {}
            try:
                for key, (orig_rel, live_path) in sorted(existing_by_key.items()):
                    snap_file = snap_root / PurePosixPath(orig_rel)
                    snap_file.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(live_path, snap_file)
                    snap_size, snap_sha = _sha256_file(snap_file)
                    snapshot_by_key[key] = (orig_rel, snap_file, snap_size, snap_sha)
            except OSError as exc:
                raise SaveBackupError(f"创建还原前存档快照失败（未修改任何存档）：{exc}") from exc

            # Re-check game stopped immediately before mutating live save
            _check_game_stopped(game_running_provider)

            # Phase 3: Atomic apply + readback with immediate case-safe self-rollback on any error
            created_root = not raw_save.exists()
            touched_keys: list[tuple[str, str]] = []  # (win_key, archive_rel)
            removed_extra_keys: list[str] = []
            try:
                raw_save.mkdir(parents=True, exist_ok=True)
                for key, (archive_rel, staged_path) in sorted(staged_by_key.items()):
                    target = _checked_child(raw_save, archive_rel)
                    if target.exists() and not target.is_file():
                        raise SaveBackupError(f"存档目标路径被目录占用：{archive_rel}")
                    touched_keys.append((key, archive_rel))
                    _atomic_write_from_file(staged_path, target)

                # Only unlink files whose Windows case-folded identity is truly absent from the backup!
                extra_keys = sorted(set(existing_by_key) - set(expected_by_key))
                for key in extra_keys:
                    orig_rel, _old_path = existing_by_key[key]
                    target = _checked_child(raw_save, orig_rel)
                    if target.is_file():
                        removed_extra_keys.append(key)
                        target.unlink()

                # Full post-restore readback verification
                for key, (archive_rel, expected_size, expected_sha) in sorted(expected_by_key.items()):
                    target = _checked_child(raw_save, archive_rel)
                    if not target.is_file():
                        raise SaveBackupError(f"还原后存档文件缺失：{archive_rel}")
                    actual_size, actual_sha = _sha256_file(target)
                    if actual_size != expected_size or actual_sha != expected_sha:
                        raise SaveBackupError(f"还原后存档文件回读校验失败：{archive_rel}")
                for key in extra_keys:
                    orig_rel, _old_path = existing_by_key[key]
                    if _checked_child(raw_save, orig_rel).exists():
                        raise SaveBackupError(f"还原后残留多余文件：{orig_rel}")
            except Exception as exc:
                rollback_errors: list[str] = []
                # First restore any removed extras using their original live spelling
                for key in reversed(removed_extra_keys):
                    snap_info = snapshot_by_key.get(key)
                    if snap_info is None:
                        continue
                    orig_rel, snap_file, snap_size, snap_sha = snap_info
                    try:
                        target = _checked_child(raw_save, orig_rel)
                        _atomic_write_from_file(snap_file, target)
                        rb_size, rb_sha = _sha256_file(target)
                        if rb_size != snap_size or rb_sha != snap_sha:
                            raise SaveBackupError("回滚文件回读校验失败")
                    except Exception as rb_exc:
                        rollback_errors.append(f"{orig_rel}: {rb_exc}")

                # Next unwind every touched archive key using case-folded identity lookup!
                for key, archive_rel in reversed(touched_keys):
                    snap_info = snapshot_by_key.get(key)
                    try:
                        if snap_info is None:
                            # Truly did not exist under ANY casing before restore -> safe to unlink
                            target = _checked_child(raw_save, archive_rel)
                            if target.is_file():
                                target.unlink()
                        else:
                            orig_rel, snap_file, snap_size, snap_sha = snap_info
                            target = _checked_child(raw_save, orig_rel)
                            _atomic_write_from_file(snap_file, target)
                            # On case-sensitive filesystems where casing differed, remove the stray archive-case file
                            if orig_rel != archive_rel:
                                alt = _checked_child(raw_save, archive_rel)
                                try:
                                    if alt.is_file() and not alt.samefile(target):
                                        alt.unlink()
                                except OSError:
                                    pass
                            rb_size, rb_sha = _sha256_file(target)
                            if rb_size != snap_size or rb_sha != snap_sha:
                                raise SaveBackupError("回滚文件回读校验失败")
                    except Exception as rb_exc:
                        label = snap_info[0] if snap_info is not None else archive_rel
                        rollback_errors.append(f"{label}: {rb_exc}")

                if created_root and not rollback_errors and raw_save.is_dir():
                    try:
                        if not any(raw_save.rglob("*")):
                            shutil.rmtree(raw_save)
                    except OSError:
                        pass

                if rollback_errors:
                    # P0: NEVER delete the pre-restore recovery snapshot when rollback fails!
                    keep_recovery_dir = True
                    raise SaveBackupError(
                        f"存档还原失败且部分回滚失败：{exc}（{'; '.join(rollback_errors[:3])}）；"
                        f"还原前存档快照已保留于：{snap_root}",
                        recovery_dir=snap_root,
                    ) from exc
                raise SaveBackupError(f"存档还原失败，已自动回滚至还原前状态：{exc}") from exc
    finally:
        if not keep_recovery_dir and snap_root.exists():
            shutil.rmtree(snap_root, ignore_errors=True)

    return SaveBackupRecord(
        path=archive.resolve(),
        created_at=str(manifest["created_at"]),
        reason=str(manifest["reason"]),
        file_count=len(expected_by_key),
        total_bytes=sum(size for _rel, size, _sha in expected_by_key.values()),
        zip_size_bytes=zip_size,
        zip_sha256=zip_sha,
        save_root=str(raw_save.resolve()),
    )
