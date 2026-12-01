#!/usr/bin/env python3
"""Zero-switch SeasonCake GitHub release publisher for Lost Castle 2 Toolbox.

Safety invariants:
- Defaults to --dry-run. Mutating steps (push, create-draft, publish) require --execute.
- NEVER calls `gh auth switch` and NEVER mutates `hosts.yml` or global git config.
- Verifies that the default active GitHub account (`baristapaper`) stays active before
  and after every invocation.
- Retrieves SeasonCake's keyring token strictly in-memory via `gh auth token --user SeasonCake`
  and passes it ONLY to child subprocesses via `GH_TOKEN` (never logged, printed, or written).
- Strips tracing/debug env vars, redacts secret material and credential-bearing URLs, and
  returns allowlisted status fields (never raw child stdout/stderr) in errors, stdout, and receipts.
- Verifies the approved frozen `public-core` manifest, every ZIP member digest, and the target
  release commit's public-core contract BEFORE uploading or publishing any release asset.
"""

from __future__ import annotations

import argparse
import base64
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import subprocess
import sys
import time
from typing import Any, Iterable
import urllib.parse
import urllib.request
import zipfile


PROJECT_ROOT = Path(__file__).resolve().parents[1]
REPO_SLUG = "SeasonCake/lostcastle2-toolbox"
EXPECTED_REMOTE_URL = f"https://github.com/{REPO_SLUG}.git"
EXPECTED_RELEASE_ACCOUNT = "SeasonCake"
EXPECTED_DEFAULT_ACTIVE_ACCOUNT = "baristapaper"
EXPECTED_AUTHOR_NAME = "SeasonCake"
EXPECTED_AUTHOR_EMAIL = "qilindage@gmail.com"
WORKFLOW_NAME = "tests"

# Documented pre-existing local repository modifications/notes that are intentionally
# preserved untouched outside release commits (must NEVER be staged).
ALLOWED_PREEXISTING_DIRTY_TRACKED = frozenset(
    {
        "AGENTS.md",
        "docs/LC2_1.9.1_RELEASE_NOTES.zh-CN.md",
    }
)
ALLOWED_PREEXISTING_UNTRACKED = frozenset(
    {
        "artifacts/release/2026-09-13-v179/source-before/README.zh-CN.md",
        "docs/LC2_1.9.0_COLLABORATION.zh-CN.md",
        "docs/LC2_1.9.0_PLAN.zh-CN.md",
        "docs/LC2_SIMPLIFICATION_PLAN_2026-10-31.zh-CN.md",
        "docs/agent_guides/REVIEW_AND_DECISIONS.zh-CN.md",
    }
)

KNOWN_FORBIDDEN_PAYLOAD_HASHES = frozenset(
    {
        # Soul Stone Trainer v1.2
        "025FB6CD01E79F9F2D8018BA9BF4FF592DE43EF2A7EDFD2E7A22F3C1842DF645",
        # LC2GoldFree.dll
        "BB6FF96AA4AF9BB3521ED93C3A5582E48D5D9CB8C7BAAF5291FA4C3E57647B56",
        # Legacy prepared BepInEx runtime & legacy be.785 archive
        "0B617BC439F53E39680444F1EFD84C2B31A96D144D3267EE06EBEA05B59738A8",
        "2A7CBF74D26ABE4765C3E662DB1721B923BAC39849EBFEF2CA5DC7DE7E2D9B7F",
    }
)

SENSITIVE_ENV_PREFIXES = (
    "GIT_TRACE",
    "GIT_CURL_",
    "GH_DEBUG",
    "HTTP_TRACE",
    "CURL_VERBOSE",
)
SENSITIVE_ENV_EXACT = frozenset(
    {
        "DEBUG",
        "GIT_SSH_COMMAND",
        "GIT_ASKPASS",
        "SSH_ASKPASS",
    }
)
TOKEN_ENV_KEYS = frozenset(
    {
        "GH_TOKEN",
        "GITHUB_TOKEN",
        "GH_ENTERPRISE_TOKEN",
        "GITHUB_ENTERPRISE_TOKEN",
    }
)

_HEX64_RE = re.compile(r"^[0-9A-Fa-f]{64}$")
_HEX40_RE = re.compile(r"^[0-9a-f]{40}$")
_HEX64_FIND_RE = re.compile(r"(?i)\b[0-9a-f]{64}\b")
_URL_CRED_RE = re.compile(r"(?i)\b((?:https?|git|ssh)://)[^/\s@]+@")
_GH_TOKEN_RE = re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9_]{10,}|github_pat_[A-Za-z0-9_]{10,})\b")
_AUTH_HEADER_RE = re.compile(r"(?i)\b(authorization\s*:\s*(?:bearer|token|basic)\s+)\S+")
_KV_SECRET_RE = re.compile(
    r"(?i)\b(password|passwd|token|secret|access_token|gh_token|github_token|api_key)\s*([=:])\s*\S+"
)
_LOG_FILE_RE = re.compile(r"(?i)(^|/)(LogOutput|output_log|player)\.log$")
_CAPTURE_DIR_RE = re.compile(r"(?i)(^|/)(screenshots?|runtime-captures?)(/|$)")


class ReleaseGuardError(RuntimeError):
    """Fail-closed guard error raised when a release invariant is violated."""


def _expand_secret_variants(secrets: Iterable[str]) -> list[str]:
    variants: set[str] = set()
    for raw in secrets:
        secret = (raw or "").strip()
        if len(secret) < 6:
            continue
        variants.add(secret)
        quoted = urllib.parse.quote(secret, safe="")
        if len(quoted) >= 6:
            variants.add(quoted)
        for prefix in ("", ":", "x-access-token:", f"{EXPECTED_RELEASE_ACCOUNT}:"):
            encoded = base64.b64encode((prefix + secret).encode("utf-8")).decode("ascii")
            if len(encoded) >= 8:
                variants.add(encoded)
    return sorted(variants, key=len, reverse=True)


def _redact_secrets(text: str, secrets: Iterable[str] = ()) -> str:
    redacted = str(text)
    for variant in _expand_secret_variants(secrets):
        if variant in redacted:
            redacted = redacted.replace(variant, "<redacted>")
    redacted = _URL_CRED_RE.sub(r"\1<redacted>@", redacted)
    redacted = _GH_TOKEN_RE.sub("<redacted-gh-token>", redacted)
    redacted = _AUTH_HEADER_RE.sub(r"\1<redacted>", redacted)
    redacted = _KV_SECRET_RE.sub(r"\1\2<redacted>", redacted)
    return redacted


def _sanitize_remote_url(url: str, secrets: Iterable[str] = ()) -> str:
    cleaned = (url or "").strip()
    if not cleaned:
        return "<empty>"
    try:
        parsed = urllib.parse.urlsplit(cleaned)
    except ValueError:
        return _redact_secrets("<invalid-remote-url>", secrets)
    if parsed.scheme and parsed.netloc:
        netloc = parsed.netloc
        if "@" in netloc:
            host_part = netloc.rsplit("@", 1)[1]
            netloc = f"<redacted>@{host_part}"
        try:
            rebuilt = urllib.parse.urlunsplit((parsed.scheme, netloc, parsed.path, "", ""))
        except ValueError:
            return _redact_secrets("<invalid-remote-url>", secrets)
        return _redact_secrets(rebuilt, secrets)
    if "@" in cleaned and ":" in cleaned:
        _, right = cleaned.rsplit("@", 1)
        return _redact_secrets(f"<redacted>@{right}", secrets)
    return _redact_secrets(cleaned, secrets)


def _sanitized_base_env(*, strip_tokens: bool) -> dict[str, str]:
    env: dict[str, str] = {}
    for key, value in os.environ.items():
        upper = key.upper()
        if upper in SENSITIVE_ENV_EXACT or any(upper.startswith(p) for p in SENSITIVE_ENV_PREFIXES):
            continue
        if strip_tokens and upper in TOKEN_ENV_KEYS:
            continue
        env[key] = value
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GH_PROMPT_DISABLED"] = "1"
    return env


def _child_env_with_token(token: str) -> dict[str, str]:
    env = _sanitized_base_env(strip_tokens=True)
    env["GH_TOKEN"] = token
    return env


def _find_gh() -> str:
    default_win = Path(r"C:\Program Files\GitHub CLI\gh.exe")
    if default_win.is_file():
        return str(default_win)
    found = shutil.which("gh")
    if found:
        return found
    raise ReleaseGuardError("GitHub CLI (`gh`) was not found on PATH or standard install path.")


def _find_git() -> str:
    found = shutil.which("git")
    if found:
        return found
    raise ReleaseGuardError("`git` executable was not found on PATH.")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _parse_active_gh_account(status_output: str) -> str | None:
    current_account: str | None = None
    for raw_line in status_output.splitlines():
        line = raw_line.strip()
        acct_match = re.search(r"Logged in to github\.com account\s+([^\s(]+)", line)
        if acct_match:
            current_account = acct_match.group(1)
            continue
        if current_account and re.search(r"Active account:\s*true\b", line, re.I):
            return current_account
    return None


def _run(
    argv: list[str],
    *,
    cwd: Path = PROJECT_ROOT,
    env: dict[str, str] | None = None,
    input_text: str | None = None,
    check: bool = True,
    timeout: int = 120,
    label: str | None = None,
    secrets: Iterable[str] = (),
) -> subprocess.CompletedProcess[str]:
    effective_env = env if env is not None else _sanitized_base_env(strip_tokens=True)
    completed = subprocess.run(
        argv,
        cwd=str(cwd),
        env=effective_env,
        input=input_text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )
    if check and completed.returncode != 0:
        # Never forward raw child stdout/stderr into exceptions, stdout, or receipts.
        safe_label = label or (
            f"{Path(argv[0]).name} {argv[1]}" if len(argv) > 1 else Path(argv[0]).name
        )
        raise ReleaseGuardError(
            _redact_secrets(
                f"Command failed ({safe_label}; exit code {completed.returncode}).",
                secrets,
            )
        )
    return completed


def _parse_json_stdout(raw: str, label: str) -> Any:
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        # Never include raw child output in JSON parse error messages.
        raise ReleaseGuardError(f"Malformed JSON output from {label}.") from None


def _run_bytes(
    argv: list[str],
    *,
    cwd: Path = PROJECT_ROOT,
    env: dict[str, str] | None = None,
    timeout: int = 120,
    label: str,
    secrets: Iterable[str] = (),
) -> bytes:
    effective_env = env if env is not None else _sanitized_base_env(strip_tokens=True)
    completed = subprocess.run(
        argv,
        cwd=str(cwd),
        env=effective_env,
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    if completed.returncode != 0:
        raise ReleaseGuardError(
            _redact_secrets(
                f"Command failed ({label}; exit code {completed.returncode}).",
                secrets,
            )
        )
    return completed.stdout


def _verify_default_active_account(gh_exe: str, expected_active: str) -> str:
    # Run with clean environment (no GH_TOKEN) so `gh auth status` inspects hosts.yml directly.
    clean_env = _sanitized_base_env(strip_tokens=True)
    res = _run([gh_exe, "auth", "status"], env=clean_env, check=False, label="gh auth status")
    combined = (res.stdout or "") + "\n" + (res.stderr or "")
    active = _parse_active_gh_account(combined)
    if active != expected_active:
        raise ReleaseGuardError(
            f"Active default gh account invariant violated: expected '{expected_active}', observed '{active}'."
        )
    return active


def _get_seasoncake_token(gh_exe: str, user: str) -> str:
    clean_env = _sanitized_base_env(strip_tokens=True)
    res = _run(
        [gh_exe, "auth", "token", "--hostname", "github.com", "--user", user],
        env=clean_env,
        check=True,
        label="gh auth token",
    )
    token = res.stdout.strip()
    if not token:
        raise ReleaseGuardError(f"Failed to retrieve keyring token for GitHub user '{user}'.")
    return token


def _expected_asset_names(version: str) -> tuple[str, str]:
    return (
        f"LostCastle2Toolbox-v{version}-public-core-windows-x64.zip",
        "SHA256SUMS.txt",
    )


def _expected_package_dir(version: str) -> str:
    return f"失落城堡2工具箱{version}-public-core"


def _assert_safe_relative_path(path: str, label: str) -> str:
    if not isinstance(path, str) or not path:
        raise ReleaseGuardError(f"{label} is empty or non-string.")
    if "\\" in path:
        raise ReleaseGuardError(f"{label} contains backslash: {path!r}")
    if path.startswith("/") or path.endswith("/"):
        raise ReleaseGuardError(f"{label} has leading or trailing slash: {path!r}")
    if re.match(r"^[A-Za-z]:", path):
        raise ReleaseGuardError(f"{label} contains drive prefix: {path!r}")
    parts = path.split("/")
    for part in parts:
        if part in {"", ".", ".."} or ":" in part:
            raise ReleaseGuardError(f"{label} contains unsafe path segment: {path!r}")
    return path


def _assert_allowed_zip_member_path(rel_path: str) -> None:
    lowered = rel_path.lower()
    if lowered.startswith("_internal/third_party/community_mods/"):
        raise ReleaseGuardError(f"Forbidden community MOD path inside public-core ZIP: {rel_path}")
    if "lostcastle2soulstonetrainer" in lowered:
        raise ReleaseGuardError(f"Forbidden trainer binary inside public-core ZIP: {rel_path}")
    if lowered == "_internal/third_party/lc2goldfree.dll" or lowered.endswith("/lc2goldfree.dll"):
        raise ReleaseGuardError(f"Forbidden gold editor DLL inside public-core ZIP: {rel_path}")
    if lowered.startswith("config/"):
        raise ReleaseGuardError(f"Non-empty config file inside public-core ZIP: {rel_path}")
    if lowered.startswith(("exports/", "artifacts/")):
        raise ReleaseGuardError(f"Forbidden generated directory inside public-core ZIP: {rel_path}")
    if _LOG_FILE_RE.search(rel_path):
        raise ReleaseGuardError(f"Runtime log entered public-core ZIP: {rel_path}")
    if _CAPTURE_DIR_RE.search(rel_path):
        raise ReleaseGuardError(f"Screenshot/capture entered public-core ZIP: {rel_path}")


def _parse_frozen_manifest(
    frozen_manifest: Path,
    *,
    version: str,
    commit_sha: str,
) -> dict[str, Any]:
    if not frozen_manifest.is_file():
        raise ReleaseGuardError(f"Missing required frozen public-core manifest: {frozen_manifest}")
    try:
        payload = json.loads(frozen_manifest.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ReleaseGuardError(f"Frozen manifest is unreadable or invalid JSON: {type(exc).__name__}") from exc
    if not isinstance(payload, dict):
        raise ReleaseGuardError("Frozen manifest must be a JSON object.")

    expected_pkg_dir = _expected_package_dir(version)
    raw_pkg_name = payload.get("package_name")
    raw_pkg_path = payload.get("package")
    derived_name = ""
    if isinstance(raw_pkg_name, str) and raw_pkg_name.strip():
        derived_name = raw_pkg_name.strip()
    elif isinstance(raw_pkg_path, str) and raw_pkg_path.strip():
        derived_name = PureWindowsPath(raw_pkg_path.strip().replace("/", "\\")).name
    if derived_name != expected_pkg_dir:
        raise ReleaseGuardError(
            f"Frozen manifest package name mismatch: got {derived_name!r}, expected {expected_pkg_dir!r}."
        )
    if isinstance(raw_pkg_path, str) and raw_pkg_path.strip():
        path_leaf = PureWindowsPath(raw_pkg_path.strip().replace("/", "\\")).name
        if path_leaf != expected_pkg_dir:
            raise ReleaseGuardError(
                f"Frozen manifest package path leaf mismatch: got {path_leaf!r}, expected {expected_pkg_dir!r}."
            )

    app_version = payload.get("app_version")
    if app_version != version:
        raise ReleaseGuardError(
            f"Frozen manifest app_version mismatch: got {app_version!r}, expected {version!r}."
        )
    build_profile = payload.get("build_profile")
    if build_profile != "public-core":
        raise ReleaseGuardError(
            f"Frozen manifest build_profile must be 'public-core', got {build_profile!r}."
        )

    source_commit = payload.get("source_commit")
    if not isinstance(source_commit, str) or not _HEX40_RE.match(source_commit.lower()):
        raise ReleaseGuardError("Frozen manifest is missing a valid 40-hex `source_commit`.")
    if source_commit.lower() != commit_sha.lower():
        raise ReleaseGuardError(
            f"Frozen manifest source_commit {source_commit.lower()} does not match target release commit {commit_sha.lower()}."
        )

    exe_sha = payload.get("exe_sha256")
    if not isinstance(exe_sha, str) or not _HEX64_RE.match(exe_sha):
        raise ReleaseGuardError("Frozen manifest is missing a valid 64-hex `exe_sha256`.")

    raw_files = payload.get("files")
    files_map: dict[str, dict[str, Any]] = {}
    seen_folded: set[str] = set()
    if isinstance(raw_files, list):
        for idx, row in enumerate(raw_files):
            if not isinstance(row, dict):
                raise ReleaseGuardError(f"Frozen manifest files[{idx}] is not an object.")
            rel = _assert_safe_relative_path(row.get("path", ""), f"frozen manifest files[{idx}].path")
            folded = rel.replace("\\", "/").casefold()
            if rel in files_map or folded in seen_folded:
                raise ReleaseGuardError(f"Duplicate Windows case-folded file path in frozen manifest: {rel}")
            seen_folded.add(folded)
            size = row.get("bytes")
            sha = row.get("sha256")
            if not isinstance(size, int) or isinstance(size, bool) or size < 0:
                raise ReleaseGuardError(f"Invalid byte size in frozen manifest for {rel}.")
            if not isinstance(sha, str) or not _HEX64_RE.match(sha):
                raise ReleaseGuardError(f"Invalid SHA-256 in frozen manifest for {rel}.")
            files_map[rel] = {"bytes": size, "sha256": sha.lower()}
    elif isinstance(raw_files, dict):
        for raw_rel, meta in raw_files.items():
            rel = _assert_safe_relative_path(raw_rel, "frozen manifest file key")
            folded = rel.replace("\\", "/").casefold()
            if rel in files_map or folded in seen_folded:
                raise ReleaseGuardError(f"Duplicate Windows case-folded file path in frozen manifest: {rel}")
            seen_folded.add(folded)
            if not isinstance(meta, dict):
                raise ReleaseGuardError(f"Frozen manifest entry for {rel} is not an object.")
            size = meta.get("bytes")
            sha = meta.get("sha256")
            if not isinstance(size, int) or isinstance(size, bool) or size < 0:
                raise ReleaseGuardError(f"Invalid byte size in frozen manifest for {rel}.")
            if not isinstance(sha, str) or not _HEX64_RE.match(sha):
                raise ReleaseGuardError(f"Invalid SHA-256 in frozen manifest for {rel}.")
            files_map[rel] = {"bytes": size, "sha256": sha.lower()}
    else:
        raise ReleaseGuardError("Frozen manifest `files` must be a non-empty list or mapping.")

    if not files_map:
        raise ReleaseGuardError("Frozen manifest `files` list is empty.")

    exe_entry = files_map.get("失落城堡2工具箱.exe")
    if exe_entry is None or exe_entry["sha256"] != exe_sha.lower():
        raise ReleaseGuardError("Frozen manifest `exe_sha256` does not match packaged executable entry.")

    declared_count = payload.get("file_count")
    if declared_count is not None and declared_count != len(files_map):
        raise ReleaseGuardError(
            f"Frozen manifest file_count mismatch: declared {declared_count}, actual {len(files_map)}."
        )
    actual_total_bytes = sum(item["bytes"] for item in files_map.values())
    declared_total_bytes = payload.get("total_bytes")
    if declared_total_bytes is not None and declared_total_bytes != actual_total_bytes:
        raise ReleaseGuardError(
            f"Frozen manifest total_bytes mismatch: declared {declared_total_bytes}, actual {actual_total_bytes}."
        )

    zip_name_opt = payload.get("zip_name")
    zip_sha_opt = payload.get("zip_sha256")
    zip_bytes_opt = payload.get("zip_bytes")
    if zip_sha_opt is not None and (not isinstance(zip_sha_opt, str) or not _HEX64_RE.match(zip_sha_opt)):
        raise ReleaseGuardError("Frozen manifest has invalid `zip_sha256`.")
    if zip_bytes_opt is not None and (not isinstance(zip_bytes_opt, int) or isinstance(zip_bytes_opt, bool) or zip_bytes_opt <= 0):
        raise ReleaseGuardError("Frozen manifest has invalid `zip_bytes`.")

    return {
        "package_name": expected_pkg_dir,
        "app_version": version,
        "source_commit": commit_sha.lower(),
        "exe_sha256": exe_sha.lower(),
        "files": files_map,
        "file_count": len(files_map),
        "total_bytes": actual_total_bytes,
        "zip_name": zip_name_opt,
        "zip_sha256": zip_sha_opt.lower() if isinstance(zip_sha_opt, str) else None,
        "zip_bytes": zip_bytes_opt,
        "manifest_sha256": _sha256_file(frozen_manifest),
    }


def _read_git_blob(git_exe: str, repo_root: Path, commit_sha: str, rel_path: str) -> bytes:
    return _run_bytes(
        [git_exe, "-C", str(repo_root), "show", f"{commit_sha}:{rel_path}"],
        cwd=repo_root,
        label=f"git show {rel_path}",
    )


def _load_commit_public_core_contract(
    *,
    git_exe: str,
    repo_root: Path,
    commit_sha: str,
) -> dict[str, Any]:
    exact_repo_to_zip = {
        "assets/mod_catalog.public.json": "_internal/assets/mod_catalog.json",
        "assets/community_mod_catalog.public.json": "_internal/assets/community_mod_catalog.json",
        "assets/lc2_public_runtime_manifest.json": "_internal/assets/lc2_runtime_manifest.json",
        "assets/build_profiles/distribution/build_profile.json": "_internal/assets/build_profile.json",
        "third_party/7zip/7z.exe": "_internal/third_party/7zip/7z.exe",
        "third_party/7zip/7z.dll": "_internal/third_party/7zip/7z.dll",
    }
    text_repo_to_zip = {
        "PUBLIC_CORE_THIRD_PARTY_NOTICES.md": "THIRD_PARTY_NOTICES.md",
        "LICENSE": "LICENSE",
        "package_assets/public-core.README.txt": "使用说明.txt",
        "third_party/7zip/License.txt": "_internal/third_party/7zip/License.txt",
    }

    exact_hashes: dict[str, str] = {}
    blobs: dict[str, bytes] = {}
    for repo_path, zip_rel in exact_repo_to_zip.items():
        data = _read_git_blob(git_exe, repo_root, commit_sha, repo_path)
        blobs[repo_path] = data
        exact_hashes[zip_rel] = hashlib.sha256(data).hexdigest().lower()

    normalized_text_hashes: dict[str, str] = {}
    for repo_path, zip_rel in text_repo_to_zip.items():
        data = _read_git_blob(git_exe, repo_root, commit_sha, repo_path)
        normalized = data.replace(b"\r\n", b"\n")
        normalized_text_hashes[zip_rel] = hashlib.sha256(normalized).hexdigest().lower()

    forbidden_hashes = set(KNOWN_FORBIDDEN_PAYLOAD_HASHES)
    for catalog_path in ("assets/mod_catalog.public.json", "assets/community_mod_catalog.public.json"):
        raw_text = blobs[catalog_path].decode("utf-8")
        try:
            catalog_obj = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise ReleaseGuardError(f"Committed {catalog_path} at {commit_sha} is invalid JSON.") from exc
        for entry in catalog_obj.get("entries") or []:
            op = entry.get("operation") or {}
            if op.get("bundled") is not False:
                raise ReleaseGuardError(
                    f"Committed public catalog {catalog_path} entry {entry.get('id')!r} is bundled; refusing public-core release."
                )
        for found_hash in _HEX64_FIND_RE.findall(raw_text):
            forbidden_hashes.add(found_hash.upper())

    try:
        runtime_manifest = json.loads(blobs["assets/lc2_public_runtime_manifest.json"].decode("utf-8"))
    except json.JSONDecodeError as exc:
        raise ReleaseGuardError(
            f"Committed assets/lc2_public_runtime_manifest.json at {commit_sha} is invalid JSON."
        ) from exc

    if (runtime_manifest.get("source_identity") or {}).get("kind") != "official_bepinex_build":
        raise ReleaseGuardError("Committed public runtime manifest is not marked official_bepinex_build.")
    if runtime_manifest.get("build_profile") != "distribution":
        raise ReleaseGuardError("Committed public runtime manifest build_profile is not 'distribution'.")
    bridge_spec = runtime_manifest.get("bridge") or {}
    features_spec = runtime_manifest.get("features") or {}
    archive_spec = runtime_manifest.get("runtime_archive") or {}
    if bridge_spec.get("diagnostics_enabled") is not False:
        raise ReleaseGuardError("Committed public runtime manifest enables diagnostics on LC2CombatBridge.")

    runtime_expected = {
        "_internal/third_party/lc2_runtime/bepinex-runtime.zip": (
            int(archive_spec["size_bytes"]),
            str(archive_spec["sha256"]).lower(),
        ),
        "_internal/third_party/lc2_runtime/LC2CombatBridge.dll": (
            int(bridge_spec["size_bytes"]),
            str(bridge_spec["sha256"]).lower(),
        ),
        "_internal/third_party/lc2_runtime/LC2ToolboxFeatures.dll": (
            int(features_spec["size_bytes"]),
            str(features_spec["sha256"]).lower(),
        ),
    }

    return {
        "exact_zip_hashes": exact_hashes,
        "normalized_text_zip_hashes": normalized_text_hashes,
        "runtime_expected": runtime_expected,
        "forbidden_hashes": frozenset(forbidden_hashes),
    }


def _verify_zip_against_frozen_manifest_and_contract(
    *,
    zip_path: Path,
    frozen: dict[str, Any],
    contract: dict[str, Any],
) -> dict[str, Any]:
    prefix = frozen["package_name"] + "/"
    expected_files: dict[str, dict[str, Any]] = frozen["files"]
    exact_zip_hashes: dict[str, str] = contract["exact_zip_hashes"]
    normalized_text_zip_hashes: dict[str, str] = contract["normalized_text_zip_hashes"]
    runtime_expected: dict[str, tuple[int, str]] = contract["runtime_expected"]
    forbidden_hashes: frozenset[str] = contract["forbidden_hashes"]

    # Case-folded lookups prevent Windows extraction collisions or case-variant bypasses.
    exact_zip_hashes_folded = {k.casefold(): v for k, v in exact_zip_hashes.items()}
    normalized_text_zip_hashes_folded = {k.casefold(): v for k, v in normalized_text_zip_hashes.items()}
    runtime_expected_folded = {k.casefold(): v for k, v in runtime_expected.items()}

    seen_members: set[str] = set()
    seen_folded_files: set[str] = set()
    actual_rel_paths: set[str] = set()
    runtime_members_folded: set[str] = set()
    seven_zip_members_folded: set[str] = set()

    try:
        with zipfile.ZipFile(zip_path, "r") as archive:
            for info in archive.infolist():
                raw_name = info.filename
                if "\\" in raw_name:
                    raise ReleaseGuardError(f"ZIP member contains backslash separator: {raw_name!r}")
                if raw_name in seen_members:
                    raise ReleaseGuardError(f"Duplicate ZIP member detected: {raw_name!r}")
                seen_members.add(raw_name)

                mode = (info.external_attr >> 16) & 0o170000
                if mode == 0o120000:
                    raise ReleaseGuardError(f"Symlink member is forbidden inside public-core ZIP: {raw_name!r}")

                if info.is_dir():
                    stripped = raw_name.rstrip("/")
                    if stripped and stripped != frozen["package_name"]:
                        if not raw_name.startswith(prefix):
                            raise ReleaseGuardError(f"ZIP directory escapes expected package root: {raw_name!r}")
                        _assert_safe_relative_path(stripped[len(prefix):], "ZIP directory")
                    continue

                folded_dest = raw_name.replace("\\", "/").casefold()
                if folded_dest in seen_folded_files:
                    raise ReleaseGuardError(
                        f"Duplicate Windows case-folded ZIP destination detected: {raw_name!r}"
                    )
                seen_folded_files.add(folded_dest)

                if not raw_name.startswith(prefix):
                    raise ReleaseGuardError(
                        f"ZIP member does not start with expected public-core root {prefix!r}: {raw_name!r}"
                    )
                rel_path = _assert_safe_relative_path(raw_name[len(prefix):], "ZIP member path")
                _assert_allowed_zip_member_path(rel_path)

                if rel_path not in expected_files:
                    raise ReleaseGuardError(
                        f"Unexpected ZIP member not listed in frozen public-core manifest: {rel_path}"
                    )
                actual_rel_paths.add(rel_path)
                rel_folded = rel_path.casefold()

                if rel_folded.startswith("_internal/third_party/lc2_runtime/"):
                    runtime_members_folded.add(rel_folded)
                if rel_folded.startswith("_internal/third_party/7zip/"):
                    seven_zip_members_folded.add(rel_folded)

                expected = expected_files[rel_path]
                need_norm_text = rel_folded in normalized_text_zip_hashes_folded
                digest = hashlib.sha256()
                size = 0
                raw_chunks: list[bytes] = []
                with archive.open(info, "r") as stream:
                    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                        size += len(chunk)
                        digest.update(chunk)
                        if need_norm_text:
                            raw_chunks.append(chunk)

                actual_sha = digest.hexdigest().lower()
                if size != expected["bytes"] or actual_sha != expected["sha256"]:
                    raise ReleaseGuardError(
                        f"ZIP member mismatch against frozen manifest: {rel_path}"
                    )
                if actual_sha.upper() in forbidden_hashes:
                    raise ReleaseGuardError(
                        f"Forbidden third-party payload hash detected in public-core ZIP: {rel_path}"
                    )
                if rel_folded in exact_zip_hashes_folded and actual_sha != exact_zip_hashes_folded[rel_folded]:
                    raise ReleaseGuardError(
                        f"ZIP member does not match committed public-core contract at {frozen['source_commit']}: {rel_path}"
                    )
                if need_norm_text:
                    norm_sha = hashlib.sha256(b"".join(raw_chunks).replace(b"\r\n", b"\n")).hexdigest().lower()
                    if norm_sha != normalized_text_zip_hashes_folded[rel_folded]:
                        raise ReleaseGuardError(
                            f"ZIP text file does not match committed public-core contract at {frozen['source_commit']}: {rel_path}"
                        )
                if rel_folded in runtime_expected_folded:
                    exp_size, exp_sha = runtime_expected_folded[rel_folded]
                    if size != exp_size or actual_sha != exp_sha:
                        raise ReleaseGuardError(
                            f"ZIP runtime binary does not match committed public runtime manifest: {rel_path}"
                        )
    except zipfile.BadZipFile as exc:
        raise ReleaseGuardError(f"Invalid ZIP archive: {zip_path.name}") from exc

    missing = set(expected_files.keys()) - actual_rel_paths
    if missing:
        sample = sorted(missing)[:5]
        raise ReleaseGuardError(
            f"Public-core ZIP is missing {len(missing)} frozen manifest member(s): {sample}"
        )

    expected_runtime_members_folded = set(runtime_expected_folded.keys())
    if runtime_members_folded != expected_runtime_members_folded:
        raise ReleaseGuardError(
            f"Public-core ZIP runtime member set mismatch: got {sorted(runtime_members_folded)}, expected {sorted(expected_runtime_members_folded)}."
        )
    expected_seven_zip_members_folded = {
        "_internal/third_party/7zip/7z.exe",
        "_internal/third_party/7zip/7z.dll",
        "_internal/third_party/7zip/license.txt",
    }
    if seven_zip_members_folded != expected_seven_zip_members_folded:
        raise ReleaseGuardError(
            f"Public-core ZIP 7-Zip member set mismatch: got {sorted(seven_zip_members_folded)}."
        )
    actual_rel_folded = {p.casefold() for p in actual_rel_paths}
    for required_contract_rel in list(exact_zip_hashes.keys()) + list(normalized_text_zip_hashes.keys()):
        if required_contract_rel.casefold() not in actual_rel_folded:
            raise ReleaseGuardError(
                f"Public-core ZIP is missing required contract file: {required_contract_rel}"
            )

    return {
        "verified_member_count": len(actual_rel_paths),
        "exe_sha256": frozen["exe_sha256"],
        "source_commit": frozen["source_commit"],
        "manifest_sha256": frozen["manifest_sha256"],
    }


def _validate_local_assets(
    assets_dir: Path,
    version: str,
    *,
    frozen_manifest: Path | None,
    git_exe: str,
    repo_root: Path,
    commit_sha: str,
) -> dict[str, Any]:
    if frozen_manifest is None:
        raise ReleaseGuardError(
            "--frozen-manifest is required to verify public-core ZIP members and release commit before upload/publish."
        )
    zip_name, sums_name = _expected_asset_names(version)
    zip_path = assets_dir / zip_name
    sums_path = assets_dir / sums_name
    if not zip_path.is_file():
        raise ReleaseGuardError(f"Missing public-core ZIP asset: {zip_path}")
    if not sums_path.is_file():
        raise ReleaseGuardError(f"Missing checksum manifest: {sums_path}")

    zip_size = zip_path.stat().st_size
    zip_sha = _sha256_file(zip_path)
    sums_size = sums_path.stat().st_size
    sums_sha = _sha256_file(sums_path)
    sums_text = sums_path.read_text(encoding="utf-8-sig")

    matching_hashes: list[str] = []
    for line in sums_text.splitlines():
        parts = line.strip().split()
        if len(parts) >= 2 and parts[1].lstrip("*") == zip_name:
            matching_hashes.append(parts[0].lower())
    if len(matching_hashes) != 1:
        raise ReleaseGuardError(
            f"SHA256SUMS.txt must contain exactly one entry for {zip_name} (found {len(matching_hashes)})."
        )
    if matching_hashes[0] != zip_sha.lower():
        raise ReleaseGuardError(
            f"SHA256SUMS.txt mismatch for {zip_name}: file has {matching_hashes[0]}, actual is {zip_sha}."
        )

    frozen = _parse_frozen_manifest(frozen_manifest, version=version, commit_sha=commit_sha)
    if frozen["zip_name"] is not None and frozen["zip_name"] != zip_name:
        raise ReleaseGuardError(
            f"Frozen manifest zip_name mismatch: got {frozen['zip_name']!r}, expected {zip_name!r}."
        )
    if frozen["zip_bytes"] is not None and frozen["zip_bytes"] != zip_size:
        raise ReleaseGuardError(
            f"Frozen manifest zip_bytes mismatch: got {frozen['zip_bytes']}, actual {zip_size}."
        )
    if frozen["zip_sha256"] is not None and frozen["zip_sha256"] != zip_sha.lower():
        raise ReleaseGuardError(
            f"Frozen manifest zip_sha256 mismatch: got {frozen['zip_sha256']}, actual {zip_sha.lower()}."
        )

    contract = _load_commit_public_core_contract(
        git_exe=git_exe,
        repo_root=repo_root,
        commit_sha=commit_sha,
    )
    zip_check = _verify_zip_against_frozen_manifest_and_contract(
        zip_path=zip_path,
        frozen=frozen,
        contract=contract,
    )

    return {
        "files": {
            zip_name: {
                "path": str(zip_path),
                "size": zip_size,
                "sha256": zip_sha,
            },
            sums_name: {
                "path": str(sums_path),
                "size": sums_size,
                "sha256": sums_sha,
            },
        },
        "zip_name": zip_name,
        "sums_name": sums_name,
        "zip_sha256": zip_sha,
        "sums_sha256": sums_sha,
        "frozen_manifest": str(frozen_manifest),
        "frozen_manifest_sha256": zip_check["manifest_sha256"],
        "verified_member_count": zip_check["verified_member_count"],
        "exe_sha256": zip_check["exe_sha256"],
        "source_commit": zip_check["source_commit"],
    }


def _parse_porcelain_z(raw_bytes: bytes) -> list[tuple[str, str, str]]:
    entries: list[tuple[str, str, str]] = []
    tokens = raw_bytes.split(b"\x00")
    i = 0
    while i < len(tokens):
        rec = tokens[i]
        i += 1
        if not rec:
            continue
        text = rec.decode("utf-8", errors="surrogateescape")
        if len(text) < 4:
            continue
        x = text[0]
        y = text[1]
        path = text[3:].replace("\\", "/")
        entries.append((x, y, path))
        if x in {"R", "C"} or y in {"R", "C"}:
            # Consume original source path in NUL-separated rename/copy record.
            if i < len(tokens):
                orig = tokens[i].decode("utf-8", errors="surrogateescape").replace("\\", "/")
                i += 1
                entries.append((x, y, orig))
    return entries


def _validate_worktree_cleanliness(
    *,
    git_exe: str,
    repo_root: Path,
) -> dict[str, Any]:
    raw_status = _run_bytes(
        [git_exe, "-C", str(repo_root), "status", "--porcelain=v1", "-z", "-uall"],
        cwd=repo_root,
        label="git status",
    )
    records = _parse_porcelain_z(raw_status)
    staged_disallowed: list[str] = []
    unstaged_disallowed: list[str] = []
    untracked_disallowed: list[str] = []
    preserved_dirty_tracked: list[str] = []
    preserved_untracked: list[str] = []

    for x, y, path in records:
        if x == "?" and y == "?":
            if path in ALLOWED_PREEXISTING_UNTRACKED:
                preserved_untracked.append(path)
            else:
                untracked_disallowed.append(path)
            continue
        if x != " ":
            staged_disallowed.append(f"{x}{y} {path}")
            continue
        if y != " ":
            if y == "M" and path in ALLOWED_PREEXISTING_DIRTY_TRACKED:
                preserved_dirty_tracked.append(path)
            else:
                unstaged_disallowed.append(f"{x}{y} {path}")

    problems: list[str] = []
    if staged_disallowed:
        problems.append(f"staged changes present ({staged_disallowed[:8]})")
    if unstaged_disallowed:
        problems.append(f"unstaged modifications outside documented exceptions ({unstaged_disallowed[:8]})")
    if untracked_disallowed:
        problems.append(f"untracked files outside documented exceptions ({untracked_disallowed[:8]})")
    if problems:
        raise ReleaseGuardError(
            "Working tree is not clean for release: " + "; ".join(problems)
        )

    return {
        "clean_for_release": True,
        "preserved_preexisting_dirty_tracked": sorted(preserved_dirty_tracked),
        "preserved_preexisting_untracked": sorted(preserved_untracked),
    }


def step_preflight(
    *,
    gh_exe: str,
    git_exe: str,
    repo_root: Path,
    version: str,
    step_name: str,
    requested_commit: str,
    assets_dir: Path | None,
    frozen_manifest: Path | None,
    release_user: str,
    default_active_user: str,
    sc_env: dict[str, str],
    active_secrets: set[str],
    allow_non_seasoncake_head: bool,
) -> dict[str, Any]:
    active_before = _verify_default_active_account(gh_exe, default_active_user)

    # Verify SeasonCake API identity and repository push/admin permissions.
    login = _run(
        [gh_exe, "api", "user", "--jq", ".login"],
        env=sc_env,
        label="gh api user",
        secrets=active_secrets,
    ).stdout.strip()
    if login != release_user:
        raise ReleaseGuardError(f"Scoped GH_TOKEN resolved to '{login}', expected '{release_user}'.")
    repo_info = _parse_json_stdout(
        _run(
            [gh_exe, "api", f"repos/{REPO_SLUG}"],
            env=sc_env,
            label="gh api repo",
            secrets=active_secrets,
        ).stdout,
        "gh api repo",
    )
    raw_perms = repo_info.get("permissions") or {}
    perms = {
        "admin": bool(raw_perms.get("admin")),
        "push": bool(raw_perms.get("push")),
        "pull": bool(raw_perms.get("pull")),
    }
    if not perms["push"] or not perms["admin"]:
        raise ReleaseGuardError(
            f"Account '{release_user}' lacks push/admin permissions on {REPO_SLUG}: admin={perms['admin']}, push={perms['push']}."
        )

    # Verify git credential helper resolves to SeasonCake when GH_TOKEN is set (never print secret!).
    cred_input = f"protocol=https\nhost=github.com\npath={REPO_SLUG}.git\n\n"
    cred_out = _run(
        [git_exe, "-C", str(repo_root), "credential", "fill"],
        env=sc_env,
        input_text=cred_input,
        label="git credential fill",
        secrets=active_secrets,
    ).stdout
    cred_user = ""
    cred_pass_matches = False
    for line in cred_out.splitlines():
        if line.startswith("username="):
            cred_user = line.split("=", 1)[1].strip()
        elif line.startswith("password="):
            returned_pw = line.split("=", 1)[1].strip()
            if returned_pw:
                active_secrets.add(returned_pw)
            cred_pass_matches = returned_pw == sc_env["GH_TOKEN"]
    if not cred_pass_matches:
        raise ReleaseGuardError(
            "git credential fill did NOT resolve to scoped SeasonCake token; refusing to proceed."
        )
    allowed_cred_users = {"x-access-token", release_user}
    if cred_user not in allowed_cred_users:
        raise ReleaseGuardError(
            f"git credential fill returned unexpected username; expected one of {sorted(allowed_cred_users)}."
        )

    # Inspect git repo branch, fetch URL, AND effective push destination URL(s).
    branch = _run(
        [git_exe, "-C", str(repo_root), "rev-parse", "--abbrev-ref", "HEAD"],
        label="git rev-parse branch",
        secrets=active_secrets,
    ).stdout.strip()
    if branch != "main":
        raise ReleaseGuardError(f"Expected branch 'main', got '{branch}'.")

    fetch_urls = [
        line.strip()
        for line in _run(
            [git_exe, "-C", str(repo_root), "remote", "get-url", "--all", "origin"],
            label="git remote get-url",
            secrets=active_secrets,
        ).stdout.splitlines()
        if line.strip()
    ]
    if fetch_urls != [EXPECTED_REMOTE_URL]:
        sanitized = [_sanitize_remote_url(u, active_secrets) for u in fetch_urls]
        raise ReleaseGuardError(
            f"Unexpected origin fetch URL(s) {sanitized}, expected [{EXPECTED_REMOTE_URL!r}]."
        )

    push_urls = [
        line.strip()
        for line in _run(
            [git_exe, "-C", str(repo_root), "remote", "get-url", "--push", "--all", "origin"],
            label="git remote get-url --push",
            secrets=active_secrets,
        ).stdout.splitlines()
        if line.strip()
    ]
    if push_urls != [EXPECTED_REMOTE_URL]:
        sanitized = [_sanitize_remote_url(u, active_secrets) for u in push_urls]
        raise ReleaseGuardError(
            f"Unexpected origin push URL(s) {sanitized}, expected [{EXPECTED_REMOTE_URL!r}]."
        )

    # Resolve HEAD and the ACTUAL target release commit.
    head_sha = _run(
        [git_exe, "-C", str(repo_root), "rev-parse", "HEAD"],
        label="git rev-parse HEAD",
        secrets=active_secrets,
    ).stdout.strip().lower()
    if requested_commit:
        target_commit = _run(
            [git_exe, "-C", str(repo_root), "rev-parse", "--verify", f"{requested_commit}^{{commit}}"],
            label="git rev-parse target commit",
            secrets=active_secrets,
        ).stdout.strip().lower()
    else:
        target_commit = head_sha

    ancestry = _run(
        [git_exe, "-C", str(repo_root), "merge-base", "--is-ancestor", target_commit, head_sha],
        check=False,
        label="git merge-base",
        secrets=active_secrets,
    )
    if ancestry.returncode != 0:
        raise ReleaseGuardError(
            f"Target release commit {target_commit} is not an ancestor of main HEAD {head_sha}."
        )
    if step_name in {"push", "all"} and target_commit != head_sha:
        raise ReleaseGuardError(
            f"Step '{step_name}' requires target commit ({target_commit}) to equal main HEAD ({head_sha})."
        )

    # Verify author AND committer on the ACTUAL target release commit.
    meta_lines = _run(
        [git_exe, "-C", str(repo_root), "show", "-s", "--format=%an%n%ae%n%cn%n%ce", target_commit],
        label="git show commit author",
        secrets=active_secrets,
    ).stdout.splitlines()
    if len(meta_lines) < 4:
        raise ReleaseGuardError(f"Could not read author/committer metadata for commit {target_commit}.")
    author_name, author_email, committer_name, committer_email = [x.strip() for x in meta_lines[:4]]
    author_ok = (
        author_name == EXPECTED_AUTHOR_NAME
        and author_email.lower() == EXPECTED_AUTHOR_EMAIL.lower()
        and committer_name == EXPECTED_AUTHOR_NAME
        and committer_email.lower() == EXPECTED_AUTHOR_EMAIL.lower()
    )
    if not author_ok and not allow_non_seasoncake_head:
        raise ReleaseGuardError(
            f"Target commit {target_commit} identity is author='{author_name} <{author_email}>', "
            f"committer='{committer_name} <{committer_email}>', "
            f"expected '{EXPECTED_AUTHOR_NAME} <{EXPECTED_AUTHOR_EMAIL}>'. "
            "Use `git -c user.name=SeasonCake -c user.email=qilindage@gmail.com commit ...`."
        )

    # Validate full working-tree release-input cleanliness (preserving only the documented pre-existing exceptions).
    worktree_report = _validate_worktree_cleanliness(git_exe=git_exe, repo_root=repo_root)

    ahead_behind_res = _run(
        [git_exe, "-C", str(repo_root), "rev-list", "--left-right", "--count", "origin/main...HEAD"],
        check=False,
        label="git rev-list origin/main",
        secrets=active_secrets,
    )
    ahead_behind = ahead_behind_res.stdout.strip().split() if ahead_behind_res.returncode == 0 else []
    behind_count = int(ahead_behind[0]) if len(ahead_behind) == 2 else 0
    ahead_count = int(ahead_behind[1]) if len(ahead_behind) == 2 else 0

    assets_report: dict[str, Any] | None = None
    if assets_dir is not None:
        assets_report = _validate_local_assets(
            assets_dir,
            version,
            frozen_manifest=frozen_manifest,
            git_exe=git_exe,
            repo_root=repo_root,
            commit_sha=target_commit,
        )

    return {
        "step": "preflight",
        "ok": True,
        "default_active_gh_account": active_before,
        "scoped_release_account": login,
        "repo": REPO_SLUG,
        "permissions": perms,
        "git_credential_username": cred_user,
        "git_credential_matches_scoped_account": cred_pass_matches,
        "branch": branch,
        "origin_fetch_url": EXPECTED_REMOTE_URL,
        "origin_push_url": EXPECTED_REMOTE_URL,
        "head_sha": head_sha,
        "target_commit": target_commit,
        "target_commit_author": f"{author_name} <{author_email}>",
        "target_commit_committer": f"{committer_name} <{committer_email}>",
        "target_commit_matches_seasoncake": author_ok,
        "worktree": worktree_report,
        "commits_behind_origin": behind_count,
        "commits_ahead_of_origin": ahead_count,
        "assets": assets_report,
    }


def step_push(
    *,
    git_exe: str,
    repo_root: Path,
    commit_sha: str,
    sc_env: dict[str, str],
    active_secrets: set[str],
    execute: bool,
) -> dict[str, Any]:
    argv = [git_exe, "-C", str(repo_root), "push"]
    if not execute:
        argv.append("--dry-run")
    argv.extend(["origin", f"{commit_sha}:refs/heads/main"])
    res = _run(
        argv,
        env=sc_env,
        timeout=180,
        label="git push origin main",
        secrets=active_secrets,
    )
    # Allowlisted status fields only; NEVER echo raw child stdout/stderr.
    return {
        "step": "push",
        "executed": execute,
        "remote": "origin",
        "branch": "main",
        "commit_sha": commit_sha,
        "exit_code": res.returncode,
        "status": "pushed" if execute else "dry_run_ok",
    }


def _safe_github_url(url: Any) -> str | None:
    if not isinstance(url, str):
        return None
    cleaned = url.strip()
    if cleaned.startswith(f"https://github.com/{REPO_SLUG}/"):
        return cleaned
    return None


def step_wait_ci(
    *,
    gh_exe: str,
    commit_sha: str,
    sc_env: dict[str, str],
    active_secrets: set[str],
    timeout_seconds: int,
    poll_interval: int,
    execute: bool,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_seconds
    while True:
        raw = _run(
            [
                gh_exe,
                "run",
                "list",
                "--repo",
                REPO_SLUG,
                "--workflow",
                WORKFLOW_NAME,
                "--commit",
                commit_sha,
                "--json",
                "databaseId,status,conclusion,headSha,url,createdAt",
                "--limit",
                "5",
            ],
            env=sc_env,
            label="gh run list",
            secrets=active_secrets,
        ).stdout
        runs = _parse_json_stdout(raw, "gh run list") if raw.strip() else []
        matching = [r for r in runs if str(r.get("headSha") or "").lower() == commit_sha.lower()]
        if matching:
            latest = matching[0]
            status = str(latest.get("status") or "")
            conclusion = latest.get("conclusion")
            run_id = latest.get("databaseId")
            safe_url = _safe_github_url(latest.get("url"))
            if status == "completed":
                if conclusion != "success":
                    raise ReleaseGuardError(
                        f"GitHub Actions CI run {run_id} failed: conclusion={conclusion!r}."
                    )
                return {
                    "step": "wait-ci",
                    "commit": commit_sha,
                    "run_id": run_id,
                    "status": status,
                    "conclusion": conclusion,
                    "url": safe_url,
                }
            if not execute:
                return {
                    "step": "wait-ci",
                    "dry_run": True,
                    "commit": commit_sha,
                    "run_id": run_id,
                    "status": status,
                    "conclusion": conclusion,
                    "url": safe_url,
                }
        elif not execute:
            return {
                "step": "wait-ci",
                "dry_run": True,
                "commit": commit_sha,
                "run_id": None,
                "status": "not_found_yet",
            }
        if time.monotonic() >= deadline:
            raise ReleaseGuardError(f"Timed out waiting for CI '{WORKFLOW_NAME}' on commit {commit_sha}.")
        time.sleep(poll_interval)


def step_create_draft(
    *,
    gh_exe: str,
    git_exe: str,
    repo_root: Path,
    version: str,
    commit_sha: str,
    title: str,
    notes_file: Path,
    assets_dir: Path,
    frozen_manifest: Path | None,
    sc_env: dict[str, str],
    active_secrets: set[str],
    execute: bool,
) -> dict[str, Any]:
    tag_name = f"v{version}"
    if not notes_file.is_file():
        raise ReleaseGuardError(f"Missing release notes file: {notes_file}")

    # Mandatory pre-upload verification of frozen public-core manifest, ZIP members, and commit contract.
    verified_bundle = _validate_local_assets(
        assets_dir,
        version,
        frozen_manifest=frozen_manifest,
        git_exe=git_exe,
        repo_root=repo_root,
        commit_sha=commit_sha,
    )
    zip_name = verified_bundle["zip_name"]
    sums_name = verified_bundle["sums_name"]
    local_files = verified_bundle["files"]

    if not execute:
        return {
            "step": "create-draft",
            "executed": False,
            "tag_name": tag_name,
            "target_commitish": commit_sha,
            "title": title,
            "notes_file": str(notes_file),
            "verified_zip_sha256": verified_bundle["zip_sha256"],
            "verified_sums_sha256": verified_bundle["sums_sha256"],
            "verified_member_count": verified_bundle["verified_member_count"],
            "frozen_manifest_sha256": verified_bundle["frozen_manifest_sha256"],
        }

    # Check whether a draft, published release, or git tag with this tag already exists.
    existing = _parse_json_stdout(
        _run(
            [gh_exe, "api", f"repos/{REPO_SLUG}/releases?per_page=100"],
            env=sc_env,
            label="gh api releases",
            secrets=active_secrets,
        ).stdout,
        "gh api releases",
    )
    for rel in existing:
        if rel.get("tag_name") == tag_name:
            raise ReleaseGuardError(
                f"Release with tag '{tag_name}' already exists (id={rel.get('id')}, draft={bool(rel.get('draft'))})."
            )
    existing_tag = _run(
        [gh_exe, "api", f"repos/{REPO_SLUG}/git/ref/tags/{tag_name}"],
        env=sc_env,
        check=False,
        label="gh api check existing tag",
        secrets=active_secrets,
    )
    if existing_tag.returncode == 0:
        raise ReleaseGuardError(f"Remote git tag '{tag_name}' already exists; refusing to create draft.")

    # Confirm the local ZIP digest has not drifted before upload.
    if _sha256_file(Path(local_files[zip_name]["path"])) != verified_bundle["zip_sha256"]:
        raise ReleaseGuardError("Local public-core ZIP changed after pre-upload verification; aborting upload.")

    _run(
        [
            gh_exe,
            "release",
            "create",
            tag_name,
            "--repo",
            REPO_SLUG,
            "--target",
            commit_sha,
            "--title",
            title,
            "--notes-file",
            str(notes_file),
            "--draft",
            local_files[zip_name]["path"],
            local_files[sums_name]["path"],
        ],
        env=sc_env,
        timeout=300,
        label="gh release create",
        secrets=active_secrets,
    )

    # Read back the created draft and verify remote asset sizes and SHA-256 digests.
    releases = _parse_json_stdout(
        _run(
            [gh_exe, "api", f"repos/{REPO_SLUG}/releases?per_page=100"],
            env=sc_env,
            label="gh api releases readback",
            secrets=active_secrets,
        ).stdout,
        "gh api releases readback",
    )
    matching_drafts = [r for r in releases if r.get("draft") is True and r.get("tag_name") == tag_name]
    if len(matching_drafts) != 1:
        raise ReleaseGuardError(
            f"Expected exactly 1 newly created draft release for tag '{tag_name}', found {len(matching_drafts)}."
        )
    draft = matching_drafts[0]
    if str(draft.get("target_commitish") or "").lower() != commit_sha.lower():
        raise ReleaseGuardError(
            f"Draft target_commitish mismatch: got {draft.get('target_commitish')!r}, expected {commit_sha!r}."
        )
    raw_remote_assets = draft.get("assets") or []
    remote_assets = {a["name"]: a for a in raw_remote_assets if isinstance(a, dict) and "name" in a}
    if len(raw_remote_assets) != len(local_files) or set(remote_assets.keys()) != set(local_files.keys()):
        raise ReleaseGuardError(
            f"Remote draft assets mismatch: got {sorted(remote_assets)}, expected {sorted(local_files)}."
        )
    for name, expected in local_files.items():
        remote = remote_assets[name]
        if remote.get("state") != "uploaded" or remote.get("size") != expected["size"]:
            raise ReleaseGuardError(
                f"Remote asset size/state mismatch for {name}: state={remote.get('state')!r}, size={remote.get('size')!r}, expected={expected['size']}."
            )
        expected_digest = f"sha256:{expected['sha256']}"
        if remote.get("digest") != expected_digest:
            raise ReleaseGuardError(
                f"Remote asset digest mismatch for {name}: got {remote.get('digest')!r}, expected {expected_digest!r}."
            )

    return {
        "step": "create-draft",
        "executed": True,
        "release_id": draft["id"],
        "tag_name": tag_name,
        "target_commitish": commit_sha,
        "html_url": _safe_github_url(draft.get("html_url")),
        "assets_verified": True,
        "verified_zip_sha256": verified_bundle["zip_sha256"],
        "verified_sums_sha256": verified_bundle["sums_sha256"],
        "verified_member_count": verified_bundle["verified_member_count"],
        "frozen_manifest_sha256": verified_bundle["frozen_manifest_sha256"],
    }


def step_publish(
    *,
    gh_exe: str,
    git_exe: str,
    repo_root: Path,
    version: str,
    commit_sha: str,
    assets_dir: Path,
    frozen_manifest: Path | None,
    release_id: int | None,
    sc_env: dict[str, str],
    active_secrets: set[str],
    execute: bool,
    expected_zip_sha256: str | None = None,
) -> dict[str, Any]:
    tag_name = f"v{version}"
    verified_bundle = _validate_local_assets(
        assets_dir,
        version,
        frozen_manifest=frozen_manifest,
        git_exe=git_exe,
        repo_root=repo_root,
        commit_sha=commit_sha,
    )
    if expected_zip_sha256 is not None and verified_bundle["zip_sha256"].lower() != expected_zip_sha256.lower():
        raise ReleaseGuardError(
            "Local public-core ZIP digest drifted from pre-upload verified digest; refusing to publish."
        )
    local_files = verified_bundle["files"]

    # Locate and strictly verify the exact draft release before any mutation.
    if release_id is not None:
        draft = _parse_json_stdout(
            _run(
                [gh_exe, "api", f"repos/{REPO_SLUG}/releases/{release_id}"],
                env=sc_env,
                label="gh api release by id",
                secrets=active_secrets,
            ).stdout,
            "gh api release by id",
        )
        if draft.get("id") != release_id:
            raise ReleaseGuardError(
                f"Remote release ID mismatch: got {draft.get('id')!r}, expected {release_id!r}."
            )
    else:
        releases = _parse_json_stdout(
            _run(
                [gh_exe, "api", f"repos/{REPO_SLUG}/releases?per_page=100"],
                env=sc_env,
                label="gh api releases",
                secrets=active_secrets,
            ).stdout,
            "gh api releases",
        )
        matching_drafts = [r for r in releases if r.get("draft") is True and r.get("tag_name") == tag_name]
        if len(matching_drafts) > 1:
            raise ReleaseGuardError(
                f"Multiple draft releases ({len(matching_drafts)}) exist for tag '{tag_name}'; specify --release-id after cleanup."
            )
        if not matching_drafts:
            if not execute:
                return {
                    "step": "publish",
                    "executed": False,
                    "tag_name": tag_name,
                    "status": "no_draft_found_in_dry_run",
                    "verified_zip_sha256": verified_bundle["zip_sha256"],
                    "verified_member_count": verified_bundle["verified_member_count"],
                }
            raise ReleaseGuardError(f"No draft release found for tag '{tag_name}'.")
        draft = matching_drafts[0]

    if draft.get("draft") is not True:
        raise ReleaseGuardError(f"Release {draft.get('id')} for '{tag_name}' is not a draft.")
    if draft.get("tag_name") != tag_name:
        raise ReleaseGuardError(
            f"Draft release {draft.get('id')} has tag_name={draft.get('tag_name')!r}, expected {tag_name!r}; refusing to publish."
        )
    if str(draft.get("target_commitish") or "").lower() != commit_sha.lower():
        raise ReleaseGuardError(
            f"Draft target_commitish {draft.get('target_commitish')!r} != expected commit {commit_sha!r}."
        )
    if not isinstance(draft.get("name"), str) or not draft["name"].strip():
        raise ReleaseGuardError(f"Draft release {draft.get('id')} has an empty title.")
    if not isinstance(draft.get("body"), str) or not draft["body"].strip():
        raise ReleaseGuardError(f"Draft release {draft.get('id')} has empty release notes.")

    # Verify remote asset digests match the verified public-core bundle AND CI is green.
    raw_remote_assets = draft.get("assets") or []
    remote_assets = {a["name"]: a for a in raw_remote_assets if isinstance(a, dict) and "name" in a}
    if len(raw_remote_assets) != len(local_files) or set(remote_assets.keys()) != set(local_files.keys()):
        raise ReleaseGuardError("Draft asset list does not match verified public-core assets.")
    for name, expected in local_files.items():
        remote = remote_assets[name]
        if remote.get("state") != "uploaded" or remote.get("size") != expected["size"]:
            raise ReleaseGuardError(f"Remote asset size/state mismatch for {name}.")
        if remote.get("digest") != f"sha256:{expected['sha256']}":
            raise ReleaseGuardError(f"Remote asset digest mismatch for {name}.")

    ci_info = step_wait_ci(
        gh_exe=gh_exe,
        commit_sha=commit_sha,
        sc_env=sc_env,
        active_secrets=active_secrets,
        timeout_seconds=10,
        poll_interval=5,
        execute=False,
    )
    if ci_info.get("conclusion") != "success":
        raise ReleaseGuardError(
            f"Refusing to publish before CI succeeds on {commit_sha}: "
            f"status={ci_info.get('status')!r}, conclusion={ci_info.get('conclusion')!r}."
        )

    # Guard against a conflicting remote tag ref created after draft creation BEFORE PATCH.
    preexisting_tag_sha = _resolve_remote_tag_commit_sha(
        gh_exe=gh_exe,
        tag_name=tag_name,
        sc_env=sc_env,
        active_secrets=active_secrets,
        require_exists=False,
    )
    if preexisting_tag_sha is not None and preexisting_tag_sha != commit_sha.lower():
        raise ReleaseGuardError(
            f"Conflicting remote tag '{tag_name}' already points to {preexisting_tag_sha!r}, expected {commit_sha.lower()!r}; refusing to publish."
        )

    if not execute:
        return {
            "step": "publish",
            "executed": False,
            "release_id": draft["id"],
            "tag_name": tag_name,
            "target_commitish": commit_sha,
            "verified_zip_sha256": verified_bundle["zip_sha256"],
            "verified_member_count": verified_bundle["verified_member_count"],
            "ci": ci_info,
        }

    patch_payload = json.dumps(
        {
            "tag_name": tag_name,
            "target_commitish": commit_sha,
            "name": draft["name"],
            "body": draft["body"],
            "draft": False,
            "prerelease": False,
            "make_latest": "true",
        },
        ensure_ascii=False,
    )
    published = _parse_json_stdout(
        _run(
            [
                gh_exe,
                "api",
                "--method",
                "PATCH",
                f"repos/{REPO_SLUG}/releases/{draft['id']}",
                "--input",
                "-",
            ],
            env=sc_env,
            input_text=patch_payload,
            label="gh api publish PATCH",
            secrets=active_secrets,
        ).stdout,
        "gh api publish PATCH",
    )
    if published.get("draft") is not False or published.get("tag_name") != tag_name:
        raise ReleaseGuardError("Release publish readback failed.")

    latest = _parse_json_stdout(
        _run(
            [gh_exe, "api", f"repos/{REPO_SLUG}/releases/latest"],
            env=sc_env,
            label="gh api releases/latest",
            secrets=active_secrets,
        ).stdout,
        "gh api releases/latest",
    )
    if latest.get("id") != draft["id"]:
        raise ReleaseGuardError(
            f"Latest release mismatch after publish: got {latest.get('id')}, expected {draft['id']}."
        )
    tag_sha = _resolve_remote_tag_commit_sha(
        gh_exe=gh_exe,
        tag_name=tag_name,
        sc_env=sc_env,
        active_secrets=active_secrets,
        require_exists=True,
    )
    if tag_sha != commit_sha.lower():
        raise ReleaseGuardError(
            f"Remote tag '{tag_name}' SHA mismatch: got {tag_sha!r}, expected {commit_sha.lower()!r}."
        )

    return {
        "step": "publish",
        "executed": True,
        "release_id": published["id"],
        "tag_name": tag_name,
        "target_commitish": commit_sha,
        "html_url": _safe_github_url(published.get("html_url")),
        "published_at": published.get("published_at"),
        "latest_verified": True,
        "tag_sha": tag_sha,
        "verified_zip_sha256": verified_bundle["zip_sha256"],
        "verified_member_count": verified_bundle["verified_member_count"],
        "ci": ci_info,
    }


def _resolve_remote_tag_commit_sha(
    *,
    gh_exe: str,
    tag_name: str,
    sc_env: dict[str, str],
    active_secrets: set[str],
    require_exists: bool,
) -> str | None:
    res = _run(
        [gh_exe, "api", f"repos/{REPO_SLUG}/git/ref/tags/{tag_name}"],
        env=sc_env,
        check=require_exists,
        label="gh api tag ref",
        secrets=active_secrets,
    )
    if res.returncode != 0:
        return None
    tag_ref = _parse_json_stdout(res.stdout, "gh api tag ref")
    obj = tag_ref.get("object") or {}
    obj_type = str(obj.get("type") or "").lower()
    obj_sha = str(obj.get("sha") or "").lower()
    if obj_type == "tag" and _HEX40_RE.match(obj_sha):
        tag_obj = _parse_json_stdout(
            _run(
                [gh_exe, "api", f"repos/{REPO_SLUG}/git/tags/{obj_sha}"],
                env=sc_env,
                label="gh api tag object",
                secrets=active_secrets,
            ).stdout,
            "gh api tag object",
        )
        return str((tag_obj.get("object") or {}).get("sha") or "").lower()
    return obj_sha


def _assert_non_overlapping_dirs(assets_dir: Path, readback_dir: Path) -> None:
    resolved_assets = assets_dir.resolve()
    resolved_readback = readback_dir.resolve()
    if (
        resolved_assets == resolved_readback
        or resolved_readback.is_relative_to(resolved_assets)
        or resolved_assets.is_relative_to(resolved_readback)
    ):
        raise ReleaseGuardError(
            "--readback-dir must be strictly disjoint from --assets-dir (no equal or nested paths)."
        )


def _validate_pipeline_args(args: argparse.Namespace) -> None:
    step = args.step
    if step in {"create-draft", "all"}:
        if args.assets_dir is None or args.notes_file is None or args.frozen_manifest is None:
            raise ReleaseGuardError(
                "--assets-dir, --notes-file, and --frozen-manifest are required upfront for create-draft/all."
            )
        if not args.assets_dir.is_dir():
            raise ReleaseGuardError(f"Missing --assets-dir directory: {args.assets_dir}")
        if not args.notes_file.is_file():
            raise ReleaseGuardError(f"Missing --notes-file: {args.notes_file}")
        if not args.frozen_manifest.is_file():
            raise ReleaseGuardError(f"Missing --frozen-manifest: {args.frozen_manifest}")
    if step in {"publish", "all"}:
        if args.assets_dir is None or args.frozen_manifest is None:
            raise ReleaseGuardError(
                "--assets-dir and --frozen-manifest are required upfront for publish/all."
            )
        if not args.assets_dir.is_dir():
            raise ReleaseGuardError(f"Missing --assets-dir directory: {args.assets_dir}")
        if not args.frozen_manifest.is_file():
            raise ReleaseGuardError(f"Missing --frozen-manifest: {args.frozen_manifest}")
    if step in {"readback", "all"}:
        if args.assets_dir is None or args.readback_dir is None or args.frozen_manifest is None:
            raise ReleaseGuardError(
                "--assets-dir, --readback-dir, and --frozen-manifest are required upfront for readback/all."
            )
        if not args.assets_dir.is_dir():
            raise ReleaseGuardError(f"Missing --assets-dir directory: {args.assets_dir}")
        if not args.frozen_manifest.is_file():
            raise ReleaseGuardError(f"Missing --frozen-manifest: {args.frozen_manifest}")
        _assert_non_overlapping_dirs(args.assets_dir, args.readback_dir)
    if step == "preflight" and args.assets_dir is not None and args.frozen_manifest is None:
        raise ReleaseGuardError("--frozen-manifest is required when validating --assets-dir during preflight.")


def step_readback(
    *,
    git_exe: str,
    repo_root: Path,
    version: str,
    commit_sha: str,
    assets_dir: Path,
    readback_dir: Path,
    frozen_manifest: Path | None,
    timeout_seconds: int,
) -> dict[str, Any]:
    _assert_non_overlapping_dirs(assets_dir, readback_dir)
    tag_name = f"v{version}"
    verified_bundle = _validate_local_assets(
        assets_dir,
        version,
        frozen_manifest=frozen_manifest,
        git_exe=git_exe,
        repo_root=repo_root,
        commit_sha=commit_sha,
    )
    local_files = verified_bundle["files"]
    readback_dir.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    records = []

    for name, expected in local_files.items():
        target = readback_dir / name
        staging = readback_dir / f".{name}.readback.tmp"
        url = f"https://github.com/{REPO_SLUG}/releases/download/{tag_name}/{name}"
        # Always perform a fresh anonymous HTTP 200 download; never trust pre-existing local files.
        for stale in (target, staging):
            if stale.exists():
                stale.unlink()
        headers = {"User-Agent": "LC2-Release-Readback", "Cache-Control": "no-cache"}
        req = urllib.request.Request(url, headers=headers)
        try:
            resp_ctx = urllib.request.urlopen(req, timeout=30)
        except OSError as exc:
            raise ReleaseGuardError(
                f"Anonymous public download failed for {name}: {type(exc).__name__}."
            ) from None
        downloaded_bytes = 0
        try:
            with resp_ctx as resp:
                if resp.status != 200:
                    raise ReleaseGuardError(
                        f"Unexpected HTTP status {resp.status} downloading {name} (expected 200)."
                    )
                with staging.open("wb") as fh:
                    for chunk in iter(lambda: resp.read(1024 * 1024), b""):
                        fh.write(chunk)
                        downloaded_bytes += len(chunk)
                        if time.monotonic() - started > timeout_seconds:
                            raise ReleaseGuardError(
                                f"Readback timed out after {timeout_seconds}s for {name}."
                            )
            os.replace(staging, target)
        except BaseException:
            if staging.exists():
                staging.unlink(missing_ok=True)
            raise

        actual_size = target.stat().st_size
        actual_sha = _sha256_file(target)
        if downloaded_bytes != expected["size"] or actual_size != expected["size"] or actual_sha != expected["sha256"]:
            raise ReleaseGuardError(
                f"Anonymous public download mismatch for {name}: size={actual_size}/{expected['size']}, sha={actual_sha}/{expected['sha256']}."
            )
        records.append({"name": name, "bytes": actual_size, "sha256": actual_sha, "url": url})

    frozen = _parse_frozen_manifest(frozen_manifest, version=version, commit_sha=commit_sha)
    contract = _load_commit_public_core_contract(
        git_exe=git_exe,
        repo_root=repo_root,
        commit_sha=commit_sha,
    )
    zip_check = _verify_zip_against_frozen_manifest_and_contract(
        zip_path=readback_dir / verified_bundle["zip_name"],
        frozen=frozen,
        contract=contract,
    )

    return {
        "step": "readback",
        "anonymous_public_download": True,
        "artifacts": records,
        "verified_zip_members": zip_check["verified_member_count"],
        "verified_zip_sha256": verified_bundle["zip_sha256"],
        "seconds": round(time.monotonic() - started, 2),
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Safe zero-switch SeasonCake GitHub release publisher for Lost Castle 2 Toolbox."
    )
    parser.add_argument("--version", default="2.0.0", help="Target release version without leading 'v' (e.g. 2.0.0).")
    parser.add_argument(
        "--step",
        choices=("preflight", "push", "wait-ci", "create-draft", "publish", "readback", "all"),
        default="preflight",
        help="Pipeline step to run (default: preflight).",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", default=True, help="Validate without mutating remote (default).")
    mode.add_argument("--execute", action="store_true", default=False, help="Actually perform remote mutations.")
    parser.add_argument("--repo-root", type=Path, default=PROJECT_ROOT, help="Git repository root.")
    parser.add_argument("--commit", default="", help="Exact commit SHA for CI/release (defaults to HEAD).")
    parser.add_argument("--title", default="", help="GitHub Release title (for create-draft / all).")
    parser.add_argument("--notes-file", type=Path, default=None, help="Markdown notes file for GitHub Release.")
    parser.add_argument("--assets-dir", type=Path, default=None, help="Directory holding public-core ZIP + SHA256SUMS.txt.")
    parser.add_argument("--release-id", type=int, default=None, help="Existing draft Release ID (for publish step).")
    parser.add_argument("--readback-dir", type=Path, default=None, help="Directory to store anonymous readback downloads.")
    parser.add_argument(
        "--frozen-manifest",
        type=Path,
        default=None,
        help="Required public-core.frozen-package.json for pre-upload, publish, and readback verification.",
    )
    parser.add_argument("--receipt", type=Path, default=None, help="Optional JSON receipt output path.")
    parser.add_argument("--ci-timeout", type=int, default=900, help="Seconds to wait for GitHub Actions CI.")
    parser.add_argument("--poll-interval", type=int, default=15, help="Seconds between CI poll requests.")
    parser.add_argument("--readback-timeout", type=int, default=300, help="Seconds allowed for public download readback.")
    parser.add_argument("--release-user", default=EXPECTED_RELEASE_ACCOUNT, help="Keyring account used for release (SeasonCake).")
    parser.add_argument("--default-active-user", default=EXPECTED_DEFAULT_ACTIVE_ACCOUNT, help="Default gh account that must remain active.")
    parser.add_argument(
        "--allow-non-seasoncake-head",
        action="store_true",
        default=False,
        help="Allow dry-run preflight when target commit was not authored by SeasonCake (ignored with --execute).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    # Validate all required pipeline arguments upfront BEFORE any auth check, push, or remote mutation.
    _validate_pipeline_args(args)
    execute = bool(args.execute)
    repo_root = args.repo_root.resolve()
    gh_exe = _find_gh()
    git_exe = _find_git()

    active_secrets: set[str] = {
        os.environ[k].strip() for k in TOKEN_ENV_KEYS if os.environ.get(k, "").strip()
    }

    # Guard default active account BEFORE retrieving SeasonCake token.
    _verify_default_active_account(gh_exe, args.default_active_user)
    token = _get_seasoncake_token(gh_exe, args.release_user)
    active_secrets.add(token)
    sc_env = _child_env_with_token(token)

    summary: dict[str, Any] = {
        "recorded_at": datetime.now(timezone.utc).isoformat(),
        "version": args.version,
        "step": args.step,
        "mode": "execute" if execute else "dry-run",
        "results": [],
    }
    try:
        frozen_manifest = args.frozen_manifest.resolve() if args.frozen_manifest else None
        assets_dir = args.assets_dir.resolve() if args.assets_dir else None

        preflight = step_preflight(
            gh_exe=gh_exe,
            git_exe=git_exe,
            repo_root=repo_root,
            version=args.version,
            step_name=args.step,
            requested_commit=args.commit.strip(),
            assets_dir=assets_dir,
            frozen_manifest=frozen_manifest,
            release_user=args.release_user,
            default_active_user=args.default_active_user,
            sc_env=sc_env,
            active_secrets=active_secrets,
            allow_non_seasoncake_head=args.allow_non_seasoncake_head and not execute,
        )
        summary["results"].append(preflight)
        commit_sha = preflight["target_commit"]

        if args.step in {"push", "all"}:
            summary["results"].append(
                step_push(
                    git_exe=git_exe,
                    repo_root=repo_root,
                    commit_sha=commit_sha,
                    sc_env=sc_env,
                    active_secrets=active_secrets,
                    execute=execute,
                )
            )

        if args.step in {"wait-ci", "all"}:
            summary["results"].append(
                step_wait_ci(
                    gh_exe=gh_exe,
                    commit_sha=commit_sha,
                    sc_env=sc_env,
                    active_secrets=active_secrets,
                    timeout_seconds=args.ci_timeout,
                    poll_interval=args.poll_interval,
                    execute=execute,
                )
            )

        draft_id = args.release_id
        verified_zip_sha: str | None = (
            preflight["assets"]["zip_sha256"] if preflight.get("assets") else None
        )

        if args.step in {"create-draft", "all"}:
            if assets_dir is None or args.notes_file is None or frozen_manifest is None:
                raise ReleaseGuardError(
                    "--assets-dir, --notes-file, and --frozen-manifest are required for create-draft/all."
                )
            title = args.title.strip() or f"{args.version} · Lost Castle 2 Toolbox"
            draft_res = step_create_draft(
                gh_exe=gh_exe,
                git_exe=git_exe,
                repo_root=repo_root,
                version=args.version,
                commit_sha=commit_sha,
                title=title,
                notes_file=args.notes_file.resolve(),
                assets_dir=assets_dir,
                frozen_manifest=frozen_manifest,
                sc_env=sc_env,
                active_secrets=active_secrets,
                execute=execute,
            )
            summary["results"].append(draft_res)
            draft_id = draft_res.get("release_id") or draft_id
            verified_zip_sha = draft_res.get("verified_zip_sha256") or verified_zip_sha

        if args.step in {"publish", "all"}:
            if assets_dir is None or frozen_manifest is None:
                raise ReleaseGuardError(
                    "--assets-dir and --frozen-manifest are required for publish/all."
                )
            summary["results"].append(
                step_publish(
                    gh_exe=gh_exe,
                    git_exe=git_exe,
                    repo_root=repo_root,
                    version=args.version,
                    commit_sha=commit_sha,
                    assets_dir=assets_dir,
                    frozen_manifest=frozen_manifest,
                    release_id=draft_id,
                    sc_env=sc_env,
                    active_secrets=active_secrets,
                    execute=execute,
                    expected_zip_sha256=verified_zip_sha,
                )
            )

        if args.step in {"readback", "all"}:
            if assets_dir is None or args.readback_dir is None or frozen_manifest is None:
                raise ReleaseGuardError(
                    "--assets-dir, --readback-dir, and --frozen-manifest are required for readback/all."
                )
            if args.step == "all" and not execute:
                summary["results"].append(
                    {"step": "readback", "executed": False, "note": "Skipped in --dry-run (release not yet public)."}
                )
            else:
                summary["results"].append(
                    step_readback(
                        git_exe=git_exe,
                        repo_root=repo_root,
                        version=args.version,
                        commit_sha=commit_sha,
                        assets_dir=assets_dir,
                        readback_dir=args.readback_dir.resolve(),
                        frozen_manifest=frozen_manifest,
                        timeout_seconds=args.readback_timeout,
                    )
                )
    except ReleaseGuardError as exc:
        raise ReleaseGuardError(_redact_secrets(str(exc), active_secrets)) from None
    finally:
        # Clear sensitive references and verify default active account is STILL untouched.
        sc_env.pop("GH_TOKEN", None)
        token = ""
        active_after = _verify_default_active_account(gh_exe, args.default_active_user)
        summary["default_active_gh_account_after"] = active_after

    rendered = _redact_secrets(json.dumps(summary, ensure_ascii=False, indent=2), active_secrets)
    for variant in _expand_secret_variants(active_secrets):
        if variant in rendered:
            raise ReleaseGuardError("Refusing to emit receipt containing redacted secret material.")

    if args.receipt is not None:
        args.receipt.parent.mkdir(parents=True, exist_ok=True)
        args.receipt.write_text(rendered + "\n", encoding="utf-8")
    sys.stdout.buffer.write((rendered + "\n").encode("utf-8"))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ReleaseGuardError as exc:
        safe_msg = _redact_secrets(str(exc))
        sys.stderr.buffer.write((f"ERROR: {safe_msg}\n").encode("utf-8"))
        raise SystemExit(2)
    except Exception as exc:
        safe_msg = _redact_secrets(f"Unexpected {type(exc).__name__}: {exc}")
        sys.stderr.buffer.write((f"ERROR: {safe_msg}\n").encode("utf-8"))
        raise SystemExit(2)
