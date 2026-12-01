from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import sys
import tempfile
import zipfile


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
OUTPUT_ROOT = (PROJECT_ROOT / "third_party" / "lc2_public_runtime").resolve()
MANIFEST_PATH = (PROJECT_ROOT / "assets" / "lc2_public_runtime_manifest.json").resolve()

OFFICIAL_BUILD = 791
OFFICIAL_VERSION = "6.0.0-be.791+b782da4"
OFFICIAL_COMMIT = "b782da4ac54e1072d2857f4a2f77c80c3ef08005"
OFFICIAL_FILENAME = (
    "BepInEx-Unity.IL2CPP-win-x64-6.0.0-be.791+b782da4.zip"
)
OFFICIAL_URL = (
    "https://builds.bepinex.dev/projects/bepinex_be/791/"
    "BepInEx-Unity.IL2CPP-win-x64-6.0.0-be.791+b782da4.zip"
)
OFFICIAL_SIZE = 34_336_890
OFFICIAL_SHA256 = (
    "BB1C510909B69522733791F3A0817A487379A52DA6468A492F1C9C19B3EC6F9A"
)

BRIDGE_GUID = "io.github.seasoncake.lc2.combatbridge"
BRIDGE_FILENAME = "LC2CombatBridge.dll"
BRIDGE_TARGET = "BepInEx/plugins/LC2CombatBridge/LC2CombatBridge.dll"
DEFAULT_BRIDGE_VERSION = "2.0.0"
BRIDGE_SHA256 = (
    "CD36897B2FA5EC7518AAD602B7BF5EDB9A406E7C4230FFC7381B9EA4FE5D6083"
)

FEATURES_GUID = "cn.zidus.lc2.toolbox.features"
FEATURES_FILENAME = "LC2ToolboxFeatures.dll"
FEATURES_TARGET = "BepInEx/plugins/LC2ToolboxFeatures/LC2ToolboxFeatures.dll"
DEFAULT_FEATURES_VERSION = "2.0.0"
FEATURES_SHA256 = (
    "137C49EC6D3CC761E031EFCE97050B2F694B88555CA0763F502022776FAD2B17"
)

RUNTIME_ARCHIVE_FILENAME = "bepinex-runtime.zip"
CONFIG_PATH = "BepInEx/config/BepInEx.cfg"
UNITY_LIBRARIES_SOURCE = "https://unity.bepinex.dev/libraries/{VERSION}.zip"
REQUIRED_PATHS = (
    ".doorstop_version",
    "doorstop_config.ini",
    "winhttp.dll",
    "BepInEx/core/BepInEx.Core.dll",
    "BepInEx/core/BepInEx.Unity.IL2CPP.dll",
    "dotnet/coreclr.dll",
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Prepare the exact official LC2 public BepInEx runtime bundle."
    )
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--bridge", required=True, type=Path)
    parser.add_argument(
        "--features",
        type=Path,
        help="Include the project-owned optional feature component.",
    )
    parser.add_argument(
        "--bridge-version",
        type=str,
        default=DEFAULT_BRIDGE_VERSION,
        help="Expected LC2CombatBridge BepInPlugin version.",
    )
    parser.add_argument(
        "--features-version",
        type=str,
        default=DEFAULT_FEATURES_VERSION,
        help="Expected LC2ToolboxFeatures BepInPlugin version.",
    )
    parser.add_argument(
        "--bridge-sha256",
        type=str,
        default=None,
        help="Optional explicit SHA-256 pin for LC2CombatBridge.dll.",
    )
    parser.add_argument(
        "--features-sha256",
        type=str,
        default=None,
        help="Optional explicit SHA-256 pin for LC2ToolboxFeatures.dll.",
    )
    parser.add_argument("--output-root", type=Path, default=OUTPUT_ROOT)
    parser.add_argument("--manifest", type=Path, default=MANIFEST_PATH)
    return parser.parse_args()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def normalized_member(name: str) -> str:
    normalized = name.replace("\\", "/")
    path = PurePosixPath(normalized)
    if (
        not normalized
        or normalized.endswith("/")
        or path.is_absolute()
        or ".." in path.parts
        or ":" in normalized
    ):
        raise ValueError(f"Unsafe official runtime member: {name}")
    return path.as_posix()


def inspect_official_archive(source: Path) -> tuple[list[dict[str, object]], int]:
    source = source.resolve()
    if not source.is_file():
        raise ValueError("Official BepInEx archive is missing.")
    if source.name != OFFICIAL_FILENAME:
        raise ValueError("Official BepInEx archive filename is unexpected.")
    if source.stat().st_size != OFFICIAL_SIZE or sha256_file(source) != OFFICIAL_SHA256:
        raise ValueError(
            f"Official BepInEx archive identity does not match build {OFFICIAL_BUILD}."
        )

    specs: list[dict[str, object]] = []
    seen: set[str] = set()
    uncompressed_bytes = 0
    with zipfile.ZipFile(source) as archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            member = normalized_member(info.filename)
            folded = member.casefold()
            if folded in seen:
                raise ValueError(
                    f"Duplicate official runtime member after normalization: {member}"
                )
            content = archive.read(info)
            if len(content) != info.file_size:
                raise ValueError(
                    f"Official runtime member size changed while reading: {member}"
                )
            seen.add(folded)
            uncompressed_bytes += len(content)
            specs.append(
                {
                    "path": member,
                    "size_bytes": len(content),
                    "sha256": hashlib.sha256(content).hexdigest().upper(),
                }
            )

    missing = [path for path in REQUIRED_PATHS if path.casefold() not in seen]
    if missing:
        raise ValueError(f"Official BepInEx archive is missing required members: {missing}")
    specs.sort(key=lambda item: str(item["path"]).casefold())
    return specs, uncompressed_bytes


def verify_public_bridge(
    bridge: Path,
    *,
    expected_version: str = DEFAULT_BRIDGE_VERSION,
    expected_sha256: str | None = None,
) -> tuple[str, int, str]:
    import re
    from toolbox.mod_inspector import _bepin_plugin_metadata
    from tools.verify_lc2_bridge_profile import user_strings

    bridge = bridge.resolve()
    if not bridge.is_file() or bridge.name != BRIDGE_FILENAME:
        raise ValueError("LC2CombatBridge public candidate identity is unexpected.")
    raw = bridge.read_bytes()
    metadata = _bepin_plugin_metadata(raw)
    if metadata is None or metadata[0] != BRIDGE_GUID:
        raise ValueError("LC2CombatBridge public candidate identity is unexpected.")
    version = metadata[2]
    if expected_version and version != expected_version:
        raise ValueError(
            f"LC2CombatBridge public candidate version mismatch: expected {expected_version}, got {version}."
        )
    try:
        strings = user_strings(bridge)
    except Exception as exc:
        raise ValueError(
            f"LC2CombatBridge public candidate profile verification failed: {exc}"
        ) from exc
    if "profile=" not in strings or "distribution" not in strings or "diagnostic" in strings:
        raise ValueError(
            "LC2CombatBridge public candidate must be a clean distribution profile build."
        )
    ascii_paths = re.findall(rb"(?i)(?:[a-z]:[\\/]|\\\\)[\x20-\x7e]{4,240}", raw)
    utf16_paths = re.findall(
        r"(?i)(?:[a-z]:[\\/]|\\\\)[^\x00\r\n]{4,240}",
        raw.decode("utf-16-le", errors="ignore"),
    )
    if ascii_paths or utf16_paths or b".pdb" in raw.lower():
        raise ValueError("LC2CombatBridge public candidate contains a machine-local path or PDB reference.")
    actual_sha = hashlib.sha256(raw).hexdigest().upper()
    if expected_sha256 and actual_sha != expected_sha256.upper():
        raise ValueError("LC2CombatBridge public candidate SHA-256 mismatch.")
    return version, len(raw), actual_sha


def verify_public_features(
    features: Path,
    *,
    expected_version: str = DEFAULT_FEATURES_VERSION,
    expected_sha256: str | None = None,
) -> tuple[str, int, str]:
    from toolbox.mod_inspector import _bepin_plugin_metadata

    features = features.resolve()
    if not features.is_file() or features.name != FEATURES_FILENAME:
        raise ValueError("Project-owned feature component is missing.")
    raw = features.read_bytes()
    metadata = _bepin_plugin_metadata(raw)
    if metadata is None or metadata[0] != FEATURES_GUID:
        raise ValueError("Project-owned feature component identity is unexpected.")
    version = metadata[2]
    if expected_version and version != expected_version:
        raise ValueError(
            f"Project-owned feature component version mismatch: expected {expected_version}, got {version}."
        )
    actual_sha = hashlib.sha256(raw).hexdigest().upper()
    if expected_sha256 and actual_sha != expected_sha256.upper():
        raise ValueError("Project-owned feature component SHA-256 mismatch.")
    return version, len(raw), actual_sha


def build_manifest(
    source: Path,
    bridge: Path,
    features: Path | None = None,
    *,
    bridge_version: str = DEFAULT_BRIDGE_VERSION,
    features_version: str = DEFAULT_FEATURES_VERSION,
    bridge_sha256: str | None = None,
    features_sha256: str | None = None,
) -> dict[str, object]:
    actual_bridge_version, bridge_size, actual_bridge_sha = verify_public_bridge(
        bridge,
        expected_version=bridge_version,
        expected_sha256=bridge_sha256,
    )
    specs, uncompressed_bytes = inspect_official_archive(source)
    manifest: dict[str, object] = {
        "schema_version": 1,
        "build_profile": "distribution",
        "runtime_version": (
            f"Official BepInEx 6.0.0-be.{OFFICIAL_BUILD} + LC2CombatBridge {actual_bridge_version}"
        ),
        "source_identity": {
            "kind": "official_bepinex_build",
            "project": "bepinex_be",
            "build": OFFICIAL_BUILD,
            "version": OFFICIAL_VERSION,
            "commit": OFFICIAL_COMMIT,
            "url": OFFICIAL_URL,
            "filename": OFFICIAL_FILENAME,
            "size_bytes": OFFICIAL_SIZE,
            "sha256": OFFICIAL_SHA256,
        },
        "runtime_archive": {
            "filename": RUNTIME_ARCHIVE_FILENAME,
            "size_bytes": OFFICIAL_SIZE,
            "sha256": OFFICIAL_SHA256,
        },
        "runtime_files": specs,
        "required_paths": list(REQUIRED_PATHS),
        "configuration": {
            "path": CONFIG_PATH,
            "fresh_console_enabled": False,
            "fresh_unity_base_libraries_source": UNITY_LIBRARIES_SOURCE,
        },
        "bridge": {
            "filename": BRIDGE_FILENAME,
            "target": BRIDGE_TARGET,
            "version": actual_bridge_version,
            "size_bytes": bridge_size,
            "sha256": actual_bridge_sha,
            "diagnostics_enabled": False,
        },
        "runtime_file_count": len(specs),
        "runtime_uncompressed_bytes": uncompressed_bytes,
    }
    if features is not None:
        actual_features_version, features_size, actual_features_sha = (
            verify_public_features(
                features,
                expected_version=features_version,
                expected_sha256=features_sha256,
            )
        )
        manifest["features"] = {
            "filename": FEATURES_FILENAME,
            "target": FEATURES_TARGET,
            "version": actual_features_version,
            "size_bytes": features_size,
            "sha256": actual_features_sha,
            "team_enabled_default": False,
            "loadout_viewing_default": True,
            "gameplay_changes": "manual_camp_requests_only",
        }
        manifest["runtime_version"] = (
            f"{manifest['runtime_version']} + LC2ToolboxFeatures {actual_features_version}"
        )
    return manifest


def copy_atomic(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            prefix=f".{target.name}.", suffix=".tmp", dir=target.parent, delete=False
        ) as stream:
            temporary = Path(stream.name)
        shutil.copyfile(source, temporary)
        os.replace(temporary, target)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def prepare(args: argparse.Namespace) -> dict[str, object]:
    source = args.source.resolve()
    bridge = args.bridge.resolve()
    output_root = args.output_root.resolve()
    manifest_path = args.manifest.resolve()
    if output_root != OUTPUT_ROOT:
        raise ValueError("Refusing to replace an unexpected public runtime output root.")
    if manifest_path != MANIFEST_PATH:
        raise ValueError("Refusing to replace an unexpected public runtime manifest.")

    features = getattr(args, "features", None)
    manifest = build_manifest(
        source,
        bridge,
        features,
        bridge_version=getattr(args, "bridge_version", DEFAULT_BRIDGE_VERSION),
        features_version=getattr(args, "features_version", DEFAULT_FEATURES_VERSION),
        bridge_sha256=getattr(args, "bridge_sha256", None),
        features_sha256=getattr(args, "features_sha256", None),
    )
    output_root.mkdir(parents=True, exist_ok=True)
    allowed_outputs = {RUNTIME_ARCHIVE_FILENAME, BRIDGE_FILENAME}
    if features is not None:
        allowed_outputs.add(FEATURES_FILENAME)
    unexpected = sorted(
        item.name for item in output_root.iterdir() if item.name not in allowed_outputs
    )
    if unexpected:
        raise ValueError(
            f"Public runtime output root contains unexpected files: {unexpected}"
        )

    runtime_target = output_root / RUNTIME_ARCHIVE_FILENAME
    bridge_target = output_root / BRIDGE_FILENAME
    copy_atomic(source, runtime_target)
    copy_atomic(bridge, bridge_target)
    if features is not None:
        features_target = output_root / FEATURES_FILENAME
        copy_atomic(features, features_target)
        if sha256_file(features_target) != manifest["features"]["sha256"]:
            raise ValueError("Copied project-owned feature component identity changed.")
    if (
        runtime_target.stat().st_size != OFFICIAL_SIZE
        or sha256_file(runtime_target) != OFFICIAL_SHA256
    ):
        raise ValueError("Copied public runtime is not byte-identical to the official ZIP.")
    if (
        bridge_target.stat().st_size != manifest["bridge"]["size_bytes"]
        or sha256_file(bridge_target) != manifest["bridge"]["sha256"]
    ):
        raise ValueError("Copied public Bridge identity is unexpected.")

    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return manifest


def main() -> int:
    manifest = prepare(parse_args())
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
