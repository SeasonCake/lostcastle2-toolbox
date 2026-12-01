from __future__ import annotations

import argparse
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import sys
import zipfile


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

ALLOWED_ROOT_FILES = {".doorstop_version", "doorstop_config.ini", "winhttp.dll"}
ALLOWED_PREFIXES = ("BepInEx/core/", "BepInEx/unity-libs/", "dotnet/")
CONFIG_PATH = "BepInEx/config/BepInEx.cfg"
CONSOLE_SECTION = "Logging.Console"
UNITY_LIBRARIES_TEMPLATE = "https://unity.bepinex.dev/libraries/{VERSION}.zip"
UNITY_VERSION_ARCHIVE_RE = re.compile(r"^BepInEx/unity-libs/(\d+\.\d+\.\d+)\.zip$", re.IGNORECASE)

BRIDGE_GUID = "io.github.seasoncake.lc2.combatbridge"
FEATURES_GUID = "cn.zidus.lc2.toolbox.features"
DEFAULT_BEPINEX_VERSION = "6.0.0-be.791"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Prepare a clean, pinned LC2 BepInEx/HUD runtime bundle."
    )
    parser.add_argument(
        "--source",
        required=True,
        type=Path,
        help="A validated game root/runtime directory, or a compatible ZIP source.",
    )
    parser.add_argument("--bridge", required=True, type=Path)
    parser.add_argument(
        "--features",
        type=Path,
        default=None,
        help="Optional project-owned LC2ToolboxFeatures.dll to bundle.",
    )
    parser.add_argument("--output-root", required=True, type=Path)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument(
        "--unity-version",
        type=str,
        default=None,
        help="Target Unity Major.Minor.Patch version (auto-detected from source when omitted).",
    )
    parser.add_argument(
        "--bepinex-version",
        type=str,
        default=DEFAULT_BEPINEX_VERSION,
        help="Expected BepInEx version label for runtime_version.",
    )
    parser.add_argument(
        "--bridge-version",
        type=str,
        default=None,
        help="Expected LC2CombatBridge BepInPlugin version (verified against DLL metadata when set).",
    )
    parser.add_argument(
        "--features-version",
        type=str,
        default=None,
        help="Expected LC2ToolboxFeatures BepInPlugin version (verified against DLL metadata when set).",
    )
    return parser.parse_args()


def sha256_bytes(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest().upper()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def normalize_member(name: str) -> str:
    normalized = name.replace("\\", "/").lstrip("/")
    path = PurePosixPath(normalized)
    if not normalized or normalized.endswith("/"):
        return ""
    if path.is_absolute() or ".." in path.parts or ":" in normalized:
        raise ValueError(f"Unsafe runtime archive member: {name}")
    return path.as_posix()


def update_ini_value(text: str, section: str, key: str, value: str) -> str:
    lines = text.splitlines()
    section_pattern = re.compile(r"^\s*\[([^]]+)\]\s*$")
    key_pattern = re.compile(rf"^(\s*{re.escape(key)}\s*=\s*).*$", re.IGNORECASE)
    current_section = ""
    section_index: int | None = None
    for index, line in enumerate(lines):
        section_match = section_pattern.match(line)
        if section_match:
            current_section = section_match.group(1).strip()
            if current_section.casefold() == section.casefold():
                section_index = index
            continue
        if current_section.casefold() != section.casefold():
            continue
        key_match = key_pattern.match(line)
        if key_match:
            lines[index] = f"{key_match.group(1)}{value}"
            return "\n".join(lines) + "\n"
    if section_index is not None:
        lines.insert(section_index + 1, f"{key} = {value}")
    else:
        if lines and lines[-1]:
            lines.append("")
        lines.append(f"[{section}]")
        lines.append(f"{key} = {value}")
    return "\n".join(lines) + "\n"


def clean_bepinex_config(content: bytes) -> bytes:
    text = content.decode("utf-8-sig")
    text = update_ini_value(text, CONSOLE_SECTION, "Enabled", "false")
    text = update_ini_value(text, "IL2CPP", "UpdateInteropAssemblies", "true")
    text = update_ini_value(
        text, "IL2CPP", "UnityBaseLibrariesSource", UNITY_LIBRARIES_TEMPLATE
    )
    return text.encode("utf-8")


def member_is_allowed(normalized: str) -> bool:
    return (
        normalized in ALLOWED_ROOT_FILES
        or normalized.startswith(ALLOWED_PREFIXES)
        or normalized == CONFIG_PATH
    )


def detect_source_unity_version(
    source: Path, members: dict[str, bytes], explicit_version: str | None = None
) -> str:
    if explicit_version:
        cleaned = explicit_version.strip()
        if not re.fullmatch(r"\d+\.\d+\.\d+", cleaned):
            raise ValueError(f"Invalid --unity-version format: {explicit_version}")
        return cleaned

    if source.is_dir():
        try:
            from toolbox.runtime_doctor import detect_unity_version

            for candidate in (source / "LostCastle2.exe", source / "UnityPlayer.dll"):
                if candidate.is_file():
                    detected = detect_unity_version(candidate)
                    if detected:
                        return detected
        except Exception:
            pass

    archive_versions: list[str] = []
    for path in members:
        match = UNITY_VERSION_ARCHIVE_RE.match(path)
        if match:
            archive_versions.append(match.group(1))
    if len(archive_versions) == 1:
        return archive_versions[0]
    if len(archive_versions) > 1:
        archive_versions.sort(key=lambda v: tuple(int(part) for part in v.split(".")))
        return archive_versions[-1]
    raise ValueError(
        "Unable to detect Unity version from source; pass --unity-version or include BepInEx/unity-libs/<ver>.zip."
    )


def prune_stale_unity_lib_zips(members: dict[str, bytes], unity_version: str) -> None:
    expected_zip = f"BepInEx/unity-libs/{unity_version}.zip"
    stale_keys = [
        path
        for path in members
        if UNITY_VERSION_ARCHIVE_RE.match(path) and path.casefold() != expected_zip.casefold()
    ]
    for key in stale_keys:
        del members[key]


def verify_unity_lib_zip(members: dict[str, bytes], unity_version: str) -> str:
    expected_zip = f"BepInEx/unity-libs/{unity_version}.zip"
    payload = members.get(expected_zip)
    if payload is None:
        raise ValueError(f"Verified Unity base library archive is missing: {expected_zip}")
    try:
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            bad = archive.testzip()
            if bad is not None:
                raise ValueError(f"Corrupt member {bad} in {expected_zip}")
            if not archive.namelist():
                raise ValueError(f"Unity base library archive is empty: {expected_zip}")
    except zipfile.BadZipFile as exc:
        raise ValueError(f"Invalid Unity base library ZIP: {expected_zip}") from exc
    return expected_zip


def verify_plugin_dll(
    path: Path, expected_guid: str, expected_version: str | None, label: str
) -> tuple[str, str, str]:
    from toolbox.mod_inspector import _bepin_plugin_metadata

    if not path.is_file():
        raise ValueError(f"{label} is missing: {path}")
    metadata = _bepin_plugin_metadata(path.read_bytes())
    if metadata is None:
        raise ValueError(f"{label} does not contain valid BepInPlugin metadata: {path}")
    guid, name, version = metadata
    if guid != expected_guid:
        raise ValueError(
            f"{label} GUID mismatch: expected {expected_guid}, got {guid}"
        )
    if expected_version and version != expected_version:
        raise ValueError(
            f"{label} version mismatch: expected {expected_version}, got {version}"
        )
    return guid, name, version


def selected_archive_members(
    source_archive: Path, unity_version_override: str | None = None
) -> tuple[dict[str, bytes], str]:
    selected: dict[str, bytes] = {}
    source_names: dict[str, str] = {}
    with zipfile.ZipFile(source_archive) as archive:
        for info in archive.infolist():
            normalized = normalize_member(info.filename)
            if not normalized:
                continue
            if not member_is_allowed(normalized):
                continue
            folded = normalized.casefold()
            if folded in source_names:
                raise ValueError(
                    f"Duplicate runtime member after normalization: {normalized}"
                )
            content = archive.read(info)
            if normalized == CONFIG_PATH:
                content = clean_bepinex_config(content)
            source_names[folded] = normalized
            selected[normalized] = content
    unity_version = detect_source_unity_version(
        source_archive, selected, unity_version_override
    )
    prune_stale_unity_lib_zips(selected, unity_version)
    validate_selected_members(selected, unity_version)
    return selected, unity_version


def selected_directory_members(
    source_root: Path, unity_version_override: str | None = None
) -> tuple[dict[str, bytes], str]:
    selected: dict[str, bytes] = {}
    seen_folded: set[str] = set()
    resolved_root = source_root.resolve()
    for item in source_root.rglob("*"):
        if not item.is_file() or item.is_symlink():
            continue
        resolved = item.resolve()
        try:
            relative = resolved.relative_to(resolved_root).as_posix()
        except ValueError as exception:
            raise ValueError("Runtime source escaped its root.") from exception
        normalized = normalize_member(relative)
        if not member_is_allowed(normalized):
            continue
        folded = normalized.casefold()
        if folded in seen_folded:
            raise ValueError(
                f"Duplicate runtime member after normalization: {normalized}"
            )
        content = resolved.read_bytes()
        if normalized == CONFIG_PATH:
            content = clean_bepinex_config(content)
        seen_folded.add(folded)
        selected[normalized] = content
    unity_version = detect_source_unity_version(
        source_root, selected, unity_version_override
    )
    prune_stale_unity_lib_zips(selected, unity_version)
    validate_selected_members(selected, unity_version)
    return selected, unity_version


def validate_selected_members(selected: dict[str, bytes], unity_version: str) -> None:
    unity_lib_zip = verify_unity_lib_zip(selected, unity_version)
    required = {
        ".doorstop_version",
        "doorstop_config.ini",
        "winhttp.dll",
        "BepInEx/core/BepInEx.Core.dll",
        "BepInEx/core/BepInEx.Unity.IL2CPP.dll",
        unity_lib_zip,
        "dotnet/coreclr.dll",
        CONFIG_PATH,
    }
    missing = sorted(required - selected.keys())
    if missing:
        raise ValueError(f"Runtime source is missing required members: {missing}")
    forbidden = [
        path
        for path in selected
        if path.startswith(("BepInEx/plugins/", "BepInEx/cache/", "BepInEx/interop/"))
    ]
    if forbidden:
        raise ValueError(f"Prepared runtime unexpectedly contains plugins/cache: {forbidden}")


def source_tree_sha256(members: dict[str, bytes]) -> str:
    digest = hashlib.sha256()
    for relative, content in sorted(members.items(), key=lambda item: item[0].casefold()):
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(len(content).to_bytes(8, "little"))
        digest.update(content)
    return digest.hexdigest().upper()


def prepare(args: argparse.Namespace) -> dict[str, object]:
    source = args.source.resolve()
    bridge = args.bridge.resolve()
    features = args.features.resolve() if args.features is not None else None
    if not source.exists() or not bridge.is_file():
        raise ValueError("Runtime source and Bridge DLL must exist.")
    output_root = args.output_root.resolve()
    expected_root = (PROJECT_ROOT / "third_party" / "lc2_runtime").resolve()
    if output_root != expected_root:
        raise ValueError("Refusing to replace an unexpected runtime output root.")

    _, _, bridge_version = verify_plugin_dll(
        bridge, BRIDGE_GUID, args.bridge_version, "LC2CombatBridge"
    )
    features_version: str | None = None
    if features is not None:
        _, _, features_version = verify_plugin_dll(
            features, FEATURES_GUID, args.features_version, "LC2ToolboxFeatures"
        )

    if source.is_dir():
        members, unity_version = selected_directory_members(source, args.unity_version)
        source_identity = {
            "kind": "validated_game_runtime",
            "unity_version": unity_version,
            "file_count": len(members),
            "uncompressed_bytes": sum(len(content) for content in members.values()),
            "tree_sha256": source_tree_sha256(members),
        }
    elif source.is_file() and source.suffix.casefold() == ".zip":
        members, unity_version = selected_archive_members(source, args.unity_version)
        source_identity = {
            "kind": "zip_archive",
            "unity_version": unity_version,
            "filename": source.name,
            "size_bytes": source.stat().st_size,
            "sha256": sha256_file(source),
        }
    else:
        raise ValueError("Runtime source must be a directory or ZIP archive.")

    if output_root.exists():
        shutil.rmtree(output_root)
    output_root.mkdir(parents=True)

    runtime_zip = output_root / "bepinex-runtime.zip"
    with zipfile.ZipFile(
        runtime_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9
    ) as archive:
        for relative, content in sorted(members.items(), key=lambda item: item[0].casefold()):
            info = zipfile.ZipInfo(relative, date_time=(2026, 12, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, content)

    bridge_target = output_root / "LC2CombatBridge.dll"
    shutil.copyfile(bridge, bridge_target)

    unity_lib_seed = f"BepInEx/unity-libs/{unity_version}.zip"
    specs = [
        {
            "path": relative,
            "size_bytes": len(content),
            "sha256": sha256_bytes(content),
        }
        for relative, content in sorted(members.items(), key=lambda item: item[0].casefold())
    ]
    runtime_version = f"BepInEx {args.bepinex_version} + LC2CombatBridge {bridge_version}"
    manifest: dict[str, object] = {
        "schema_version": 1,
        "runtime_version": runtime_version,
        "unity_version": unity_version,
        "unity_libs_seed": unity_lib_seed,
        "source_identity": source_identity,
        "runtime_archive": {
            "filename": runtime_zip.name,
            "size_bytes": runtime_zip.stat().st_size,
            "sha256": sha256_file(runtime_zip),
        },
        "runtime_files": specs,
        "required_paths": [
            ".doorstop_version",
            "doorstop_config.ini",
            "winhttp.dll",
            "BepInEx/core/BepInEx.Core.dll",
            "BepInEx/core/BepInEx.Unity.IL2CPP.dll",
            unity_lib_seed,
            "dotnet/coreclr.dll",
            CONFIG_PATH,
        ],
        "bridge": {
            "filename": bridge_target.name,
            "target": "BepInEx/plugins/LC2CombatBridge/LC2CombatBridge.dll",
            "version": bridge_version,
            "size_bytes": bridge_target.stat().st_size,
            "sha256": sha256_file(bridge_target),
        },
        "excluded_source_prefixes": [
            "BepInEx/plugins/",
            "BepInEx/cache/",
            "BepInEx/interop/",
        ],
        "runtime_file_count": len(specs),
        "runtime_uncompressed_bytes": sum(len(content) for content in members.values()),
    }
    if features is not None and features_version is not None:
        features_target = output_root / "LC2ToolboxFeatures.dll"
        shutil.copyfile(features, features_target)
        manifest["runtime_version"] = (
            f"{runtime_version} + LC2ToolboxFeatures {features_version}"
        )
        manifest["features"] = {
            "filename": features_target.name,
            "target": "BepInEx/plugins/LC2ToolboxFeatures/LC2ToolboxFeatures.dll",
            "version": features_version,
            "size_bytes": features_target.stat().st_size,
            "sha256": sha256_file(features_target),
            "team_enabled_default": False,
            "loadout_viewing_default": True,
            "gameplay_changes": "manual_camp_requests_only",
        }
    args.manifest.parent.mkdir(parents=True, exist_ok=True)
    args.manifest.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return manifest


def main() -> int:
    manifest = prepare(parse_args())
    sys.stdout.buffer.write(
        (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
