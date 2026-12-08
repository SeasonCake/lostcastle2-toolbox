from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zipfile


PROJECT_ROOT = Path(__file__).resolve().parents[1]
BUILD_SCRIPT = PROJECT_ROOT / "build-public.ps1"
PUBLISH_SCRIPT = PROJECT_ROOT / "tools" / "publish_seasoncake_release.py"
PUBLIC_README = PROJECT_ROOT / "package_assets" / "public-core.README.txt"
PUBLIC_MOD_CATALOG = PROJECT_ROOT / "assets" / "mod_catalog.public.json"
PUBLIC_COMMUNITY_CATALOG = (
    PROJECT_ROOT / "assets" / "community_mod_catalog.public.json"
)
PUBLIC_RUNTIME_MANIFEST = (
    PROJECT_ROOT / "assets" / "lc2_public_runtime_manifest.json"
)
PUBLIC_RUNTIME_ROOT = PROJECT_ROOT / "third_party" / "lc2_public_runtime"

PUBLIC_MOD_CATALOG_SHA256 = (
    "01941C51665E0A56D9645AFFB1CD3B3E953DCA63D1C0A31A529D7E61F7B0E9BA"
)
PUBLIC_COMMUNITY_CATALOG_SHA256 = (
    "040D0D17214C42E6C131E95009161E10F9AF023E263BEE35A6A6969B7DDB7874"
)
PUBLIC_RUNTIME_MANIFEST_SHA256 = (
    "06AAA965450B0AC6388A6A9AEBCE84B058A33673A1F13BAE8942FC6C1A1444C0"
)
OFFICIAL_RUNTIME_SHA256 = (
    "BB1C510909B69522733791F3A0817A487379A52DA6468A492F1C9C19B3EC6F9A"
)
BRIDGE_SHA256 = (
    "CD36897B2FA5EC7518AAD602B7BF5EDB9A406E7C4230FFC7381B9EA4FE5D6083"
)
FEATURES_SHA256 = (
    "883B776D55FBD4FB5D8E2BEE0717115899932A57A88F73D09095FBCACAB9D3D3"
)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


class PublicBuildTests(unittest.TestCase):
    def test_build_output_root_rejects_existing_or_external_paths_before_writes(self) -> None:
        powershell = shutil.which("pwsh")
        if powershell is None:
            self.skipTest("PowerShell 7 is unavailable")
        sentinel = PROJECT_ROOT / "README.md"
        before = sha256(sentinel)
        for script in (PROJECT_ROOT / "build.ps1", BUILD_SCRIPT):
            for output in (PROJECT_ROOT, PROJECT_ROOT.parent / "outside-build-output"):
                with self.subTest(script=script.name, output=str(output)):
                    result = subprocess.run(
                        [powershell, "-NoProfile", "-File", str(script),
                         "-OutputRoot", str(output)],
                        cwd=PROJECT_ROOT, capture_output=True, text=True,
                        encoding="utf-8", errors="replace", timeout=30,
                    )
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("OutputRoot must be a new directory", result.stderr)
                    self.assertEqual(sha256(sentinel), before)

    def test_public_build_uses_isolated_roots_and_an_explicit_allowlist(self) -> None:
        script = BUILD_SCRIPT.read_text(encoding="utf-8-sig")
        self.assertIn("失落城堡2工具箱2.0.1-public-core", script)
        self.assertIn("$publicBuildParent = Join-Path $buildOutputRoot 'build'", script)
        self.assertIn(
            "$publicBuildRoot = Join-Path $publicBuildParent 'public-core'", script
        )
        self.assertIn("$publicDistParent = Join-Path $buildOutputRoot 'dist'", script)
        self.assertIn(
            "$publicDistRoot = Join-Path $publicDistParent 'public-core'", script
        )
        self.assertIn("package\\public-core", script)
        self.assertNotIn("& .\\build.ps1", script)
        self.assertNotIn("Invoke-Expression", script)

        arguments = script.split("$pyInstallerArguments = @(", 1)[1].split(
            "Invoke-PythonChecked $pyInstallerArguments", 1
        )[0]
        self.assertIn("$publicStageAssets 'mod_catalog.json'", arguments)
        self.assertIn("$publicStageAssets 'community_mod_catalog.json'", arguments)
        self.assertIn("$publicStageAssets 'lc2_runtime_manifest.json'", arguments)
        self.assertIn(
            '"$publicRuntimeSource;third_party/lc2_runtime"', arguments
        )
        self.assertIn('"$sevenZipSource;third_party/7zip"', arguments)
        self.assertNotIn("community_mods", arguments)
        self.assertNotIn("LC2GoldFree.dll", arguments)
        self.assertNotIn("LostCastle2SoulStoneTrainer", arguments)

        self.assertIn(
            "PUBLIC_CORE_THIRD_PARTY_NOTICES.md", script
        )
        self.assertIn("Get-ForbiddenPayloadHashes", script)
        self.assertIn("--self-test", script)
        self.assertIn("FileVersion", script)
        self.assertIn("Fresh config directory is not empty", script)
        self.assertIn("Public distribution package must not contain exports", script)

        community_script = (PROJECT_ROOT / "build.ps1").read_text(encoding="utf-8-sig")
        self.assertIn("$appVersion = '2.0.1'", community_script)
        self.assertIn("$featuresVersion = '2.0.1'", community_script)
        self.assertIn("Retired crashing trainer binary must not be bundled", community_script)
        self.assertNotIn("可选灵魂石修改器扩展包.zip", community_script)
        community_pyinstaller = community_script.split("$pyInstallerArgs = @(", 1)[1].split(
            "py -3 @pyInstallerArgs", 1
        )[0]
        self.assertNotIn("LostCastle2SoulStoneTrainer", community_pyinstaller)

    def test_public_readme_states_the_distribution_and_data_boundaries(self) -> None:
        text = PUBLIC_README.read_text(encoding="utf-8")
        for expected in (
            "public-core",
            "不包含灵魂石修改器",
            "金币编辑器 DLL",
            "不包含任何社区 MOD",
            "用户自行提供原包",
            "实时估算",
            "官方结算",
            OFFICIAL_RUNTIME_SHA256,
            BRIDGE_SHA256,
            FEATURES_SHA256,
            "THIRD_PARTY_NOTICES.md",
        ):
            self.assertIn(expected, text)

    def test_frozen_public_manifests_are_nonbundled_and_official(self) -> None:
        self.assertEqual(sha256(PUBLIC_MOD_CATALOG), PUBLIC_MOD_CATALOG_SHA256)
        self.assertEqual(
            sha256(PUBLIC_COMMUNITY_CATALOG), PUBLIC_COMMUNITY_CATALOG_SHA256
        )
        self.assertEqual(
            sha256(PUBLIC_RUNTIME_MANIFEST), PUBLIC_RUNTIME_MANIFEST_SHA256
        )

        catalogs = (
            (PUBLIC_MOD_CATALOG, 2),
            (PUBLIC_COMMUNITY_CATALOG, 123),
        )
        for path, expected_count in catalogs:
            payload = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(payload["schema_version"], 2)
            self.assertEqual(len(payload["entries"]), expected_count)
            for entry in payload["entries"]:
                operation = entry["operation"]
                self.assertIs(operation["bundled"], False)
                self.assertNotIn("bundle_dir", operation)
                self.assertEqual(
                    entry["integrity_policy"]["redistribution_status"],
                    "public_core_user_supplied_required",
                )
                self.assertIn(
                    "source_redistribution_status", entry["integrity_policy"]
                )
                self.assertNotIn(
                    "third_party/", json.dumps(entry, ensure_ascii=False).lower()
                )

        runtime = json.loads(PUBLIC_RUNTIME_MANIFEST.read_text(encoding="utf-8"))
        self.assertEqual(runtime["source_identity"]["kind"], "official_bepinex_build")
        self.assertEqual(runtime["source_identity"]["build"], 791)
        self.assertEqual(runtime["source_identity"]["sha256"], OFFICIAL_RUNTIME_SHA256)
        self.assertEqual(runtime["runtime_archive"]["sha256"], OFFICIAL_RUNTIME_SHA256)
        self.assertEqual(runtime["runtime_archive"]["size_bytes"], 34_336_890)
        self.assertEqual(runtime["runtime_file_count"], 228)
        self.assertEqual(len(runtime["runtime_files"]), 228)
        self.assertEqual(runtime["runtime_uncompressed_bytes"], 75_668_296)
        self.assertEqual(runtime["build_profile"], "distribution")
        self.assertEqual(runtime["bridge"]["sha256"], BRIDGE_SHA256)
        self.assertEqual(runtime["bridge"]["size_bytes"], 104_448)
        self.assertIs(runtime["bridge"]["diagnostics_enabled"], False)
        self.assertEqual(runtime["features"]["sha256"], FEATURES_SHA256)
        self.assertEqual(runtime["features"]["size_bytes"], 118_784)
        lowered = [spec["path"].lower() for spec in runtime["runtime_files"]]
        for forbidden_prefix in (
            "bepinex/plugins/",
            "bepinex/cache/",
            "bepinex/interop/",
            "bepinex/unity-libs/",
            "bepinex/config/",
        ):
            self.assertFalse(
                any(path.startswith(forbidden_prefix) for path in lowered),
                forbidden_prefix,
            )

    def test_validate_only_runs_when_ignored_binary_inputs_are_present(self) -> None:
        runtime_archive = PUBLIC_RUNTIME_ROOT / "bepinex-runtime.zip"
        bridge = PUBLIC_RUNTIME_ROOT / "LC2CombatBridge.dll"
        features = PUBLIC_RUNTIME_ROOT / "LC2ToolboxFeatures.dll"
        if not runtime_archive.is_file() or not bridge.is_file() or not features.is_file():
            self.skipTest("ignored public runtime binaries are absent in this checkout")
        self.assertEqual(runtime_archive.stat().st_size, 34_336_890)
        self.assertEqual(sha256(runtime_archive), OFFICIAL_RUNTIME_SHA256)
        self.assertEqual(bridge.stat().st_size, 104_448)
        self.assertEqual(sha256(bridge), BRIDGE_SHA256)
        self.assertEqual(features.stat().st_size, 118_784)
        self.assertEqual(sha256(features), FEATURES_SHA256)

        powershell = shutil.which("pwsh") or shutil.which("powershell")
        if powershell is None:
            self.skipTest("PowerShell is unavailable")
        completed = subprocess.run(
            [
                powershell,
                "-NoLogo",
                "-NoProfile",
                "-File",
                str(BUILD_SCRIPT),
                "-ValidateOnly",
            ],
            cwd=PROJECT_ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
            check=False,
        )
        self.assertEqual(
            completed.returncode,
            0,
            f"stdout:\n{completed.stdout}\nstderr:\n{completed.stderr}",
        )
        self.assertIn('"status": "validated"', completed.stdout)
        self.assertIn('"runtime_members": 228', completed.stdout)

    def test_release_copy_has_no_internal_codenames_or_known_typos(self) -> None:
        announcement = (PROJECT_ROOT / "package_assets" / "2.0.1群公告.txt").read_text(encoding="utf-8")
        update_notes = (PROJECT_ROOT / "package_assets" / "2.0.1更新说明.txt").read_text(encoding="utf-8")
        readme_zh = (PROJECT_ROOT / "README.zh-CN.md").read_text(encoding="utf-8")
        release_notes = (PROJECT_ROOT / "docs" / "LC2_2.0.1_RELEASE_NOTES.zh-CN.md").read_text(encoding="utf-8")
        for label, text in (
            ("2.0.1群公告.txt", announcement),
            ("2.0.1更新说明.txt", update_notes),
            ("README.zh-CN.md", readme_zh),
            ("LC2_2.0.1_RELEASE_NOTES.zh-CN.md", release_notes),
        ):
            with self.subTest(doc=label):
                self.assertNotIn("Codex", text)
                self.assertNotIn("pan.quark.cn", text)
                self.assertNotIn("夸克", text)
        self.assertLessEqual(len(announcement), 380, f"2.0.1群公告.txt too long for QQ limit: {len(announcement)} chars")
        self.assertIn("2.0.1", announcement)
        self.assertIn("2.0.1", update_notes)
        self.assertIn("https://space.bilibili.com/88048665)", readme_zh)
        self.assertNotIn("https://space.bilibili.com/88048665?", readme_zh)


def _load_publish_module():
    spec = importlib.util.spec_from_file_location("publish_seasoncake_release", PUBLISH_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class PublishSeasonCakeReleaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.mod = _load_publish_module()
        cls.git_exe = shutil.which("git")
        if not cls.git_exe:
            raise unittest.SkipTest("git is unavailable")

    def _git(self, repo: Path, *args: str, env_extra: dict[str, str] | None = None) -> str:
        env = dict(os.environ)
        if env_extra:
            env.update(env_extra)
        res = subprocess.run(
            [self.git_exe, "-C", str(repo), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
            env=env,
        )
        return res.stdout.strip()

    def _init_fixture_repo(
        self,
        root: Path,
        *,
        runtime_bytes: bytes = b"official-bepinex-zip-bytes",
        bridge_bytes: bytes = b"bridge-dll-bytes",
        features_bytes: bytes = b"features-dll-bytes",
        forbidden_mod_bytes: bytes = b"community-mod-payload-bytes",
    ) -> tuple[Path, str, dict[str, bytes]]:
        repo = root / "repo"
        repo.mkdir()
        self._git(repo, "init", "-b", "main")
        self._git(repo, "remote", "add", "origin", self.mod.EXPECTED_REMOTE_URL)

        forbidden_mod_sha = hashlib.sha256(forbidden_mod_bytes).hexdigest().upper()
        runtime_sha = hashlib.sha256(runtime_bytes).hexdigest().upper()
        bridge_sha = hashlib.sha256(bridge_bytes).hexdigest().upper()
        features_sha = hashlib.sha256(features_bytes).hexdigest().upper()

        mod_catalog_public = json.dumps(
            {
                "schema_version": 2,
                "entries": [
                    {
                        "id": "soul-stone-trainer",
                        "operation": {"bundled": False, "files": []},
                    }
                ],
            },
            indent=2,
        ).encode("utf-8")
        community_catalog_public = json.dumps(
            {
                "schema_version": 2,
                "entries": [
                    {
                        "id": "sample-community-mod",
                        "operation": {
                            "bundled": False,
                            "files": [
                                {
                                    "path": "BepInEx/plugins/Sample.dll",
                                    "size_bytes": len(forbidden_mod_bytes),
                                    "sha256": forbidden_mod_sha,
                                }
                            ],
                        },
                    }
                ],
            },
            indent=2,
        ).encode("utf-8")
        public_runtime_manifest = json.dumps(
            {
                "schema_version": 1,
                "build_profile": "distribution",
                "source_identity": {"kind": "official_bepinex_build", "build": 791},
                "runtime_archive": {
                    "filename": "bepinex-runtime.zip",
                    "size_bytes": len(runtime_bytes),
                    "sha256": runtime_sha,
                },
                "bridge": {
                    "filename": "LC2CombatBridge.dll",
                    "size_bytes": len(bridge_bytes),
                    "sha256": bridge_sha,
                    "diagnostics_enabled": False,
                },
                "features": {
                    "filename": "LC2ToolboxFeatures.dll",
                    "size_bytes": len(features_bytes),
                    "sha256": features_sha,
                },
            },
            indent=2,
        ).encode("utf-8")

        tracked: dict[str, bytes] = {
            "AGENTS.md": b"original agents\n",
            "docs/LC2_1.9.1_RELEASE_NOTES.zh-CN.md": b"1.9.1 notes\n",
            "build-public.ps1": b"# build public\n",
            "assets/mod_catalog.public.json": mod_catalog_public,
            "assets/community_mod_catalog.public.json": community_catalog_public,
            "assets/lc2_public_runtime_manifest.json": public_runtime_manifest,
            "assets/build_profiles/distribution/build_profile.json": b'{"profile":"distribution"}\n',
            "PUBLIC_CORE_THIRD_PARTY_NOTICES.md": b"public-core notices\n",
            "LICENSE": b"MIT License\n",
            "package_assets/public-core.README.txt": b"public-core readme\n",
            "third_party/7zip/7z.exe": b"7z-exe-bytes",
            "third_party/7zip/7z.dll": b"7z-dll-bytes",
            "third_party/7zip/License.txt": b"7z-license-line1\n7z-license-line2\n",
        }
        for rel, content in tracked.items():
            target = repo / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)

        self._git(repo, "add", ".")
        self._git(
            repo,
            "-c",
            f"user.name={self.mod.EXPECTED_AUTHOR_NAME}",
            "-c",
            f"user.email={self.mod.EXPECTED_AUTHOR_EMAIL}",
            "commit",
            "-m",
            "Release fixture commit",
        )
        commit_sha = self._git(repo, "rev-parse", "HEAD").lower()
        return repo, commit_sha, tracked

    def _build_public_zip_and_manifest(
        self,
        assets_dir: Path,
        *,
        version: str,
        commit_sha: str,
        tracked: dict[str, bytes],
        runtime_bytes: bytes = b"official-bepinex-zip-bytes",
        bridge_bytes: bytes = b"bridge-dll-bytes",
        features_bytes: bytes = b"features-dll-bytes",
        extra_members: dict[str, bytes] | None = None,
        override_members: dict[str, bytes] | None = None,
        manifest_commit_override: str | None = None,
        package_dir_override: str | None = None,
    ) -> tuple[Path, Path, Path, str]:
        assets_dir.mkdir(parents=True, exist_ok=True)
        pkg_dir = package_dir_override or f"失落城堡2工具箱{version}-public-core"
        exe_bytes = b"MZ-dummy-toolbox-exe"
        members: dict[str, bytes] = {
            "失落城堡2工具箱.exe": exe_bytes,
            "LICENSE": tracked["LICENSE"],
            "THIRD_PARTY_NOTICES.md": tracked["PUBLIC_CORE_THIRD_PARTY_NOTICES.md"],
            "使用说明.txt": tracked["package_assets/public-core.README.txt"],
            "_internal/assets/mod_catalog.json": tracked["assets/mod_catalog.public.json"],
            "_internal/assets/community_mod_catalog.json": tracked["assets/community_mod_catalog.public.json"],
            "_internal/assets/lc2_runtime_manifest.json": tracked["assets/lc2_public_runtime_manifest.json"],
            "_internal/assets/build_profile.json": tracked["assets/build_profiles/distribution/build_profile.json"],
            "_internal/third_party/lc2_runtime/bepinex-runtime.zip": runtime_bytes,
            "_internal/third_party/lc2_runtime/LC2CombatBridge.dll": bridge_bytes,
            "_internal/third_party/lc2_runtime/LC2ToolboxFeatures.dll": features_bytes,
            "_internal/third_party/7zip/7z.exe": tracked["third_party/7zip/7z.exe"],
            "_internal/third_party/7zip/7z.dll": tracked["third_party/7zip/7z.dll"],
            # Simulate Windows CRLF checkout of 7-Zip License.txt.
            "_internal/third_party/7zip/License.txt": tracked["third_party/7zip/License.txt"].replace(b"\n", b"\r\n"),
        }
        if extra_members:
            members.update(extra_members)
        if override_members:
            members.update(override_members)

        zip_name, sums_name = self.mod._expected_asset_names(version)
        zip_path = assets_dir / zip_name
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for rel, data in sorted(members.items()):
                zf.writestr(f"{pkg_dir}/{rel}", data)

        zip_sha = self.mod._sha256_file(zip_path)
        sums_path = assets_dir / sums_name
        sums_path.write_text(f"{zip_sha}  {zip_name}\n", encoding="utf-8")

        manifest_files = [
            {
                "path": rel,
                "bytes": len(data),
                "sha256": hashlib.sha256(data).hexdigest().lower(),
            }
            for rel, data in sorted(members.items())
        ]
        frozen_path = assets_dir / "public-core.frozen-package.json"
        frozen_path.write_text(
            json.dumps(
                {
                    "app_version": version,
                    "package_name": pkg_dir,
                    "build_profile": "public-core",
                    "source_commit": manifest_commit_override or commit_sha,
                    "package": str(assets_dir / pkg_dir),
                    "exe_sha256": hashlib.sha256(members["失落城堡2工具箱.exe"]).hexdigest().lower(),
                    "file_count": len(manifest_files),
                    "total_bytes": sum(f["bytes"] for f in manifest_files),
                    "files": manifest_files,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        return zip_path, sums_path, frozen_path, zip_sha

    def test_child_env_strips_tracing_and_external_tokens(self) -> None:
        injected = {
            "GIT_TRACE": "1",
            "GIT_TRACE_CURL": "1",
            "GIT_CURL_VERBOSE": "1",
            "GH_DEBUG": "api",
            "DEBUG": "1",
            "GITHUB_TOKEN": "ghp_should_be_stripped_123456",
            "GIT_ASKPASS": "C:\\fake\\askpass.cmd",
        }
        with mock.patch.dict(os.environ, injected, clear=False):
            sc_env = self.mod._child_env_with_token("gho_scoped_secret_9876543210")
            clean_env = self.mod._sanitized_base_env(strip_tokens=True)
        for key in injected:
            self.assertNotIn(key, sc_env)
            self.assertNotIn(key, clean_env)
        self.assertEqual(sc_env["GH_TOKEN"], "gho_scoped_secret_9876543210")
        self.assertNotIn("GH_TOKEN", clean_env)
        self.assertEqual(sc_env["GIT_TERMINAL_PROMPT"], "0")
        self.assertEqual(sc_env["GH_PROMPT_DISABLED"], "1")

    def test_credentials_never_leak_in_errors_push_summary_or_receipt(self) -> None:
        synthetic_secret = "SYNTH_CRED_8d9e7f6a5b4c3d2e"
        fake_fail = subprocess.CompletedProcess(
            args=["git", "push"],
            returncode=1,
            stdout=f"remote: leaked {synthetic_secret}",
            stderr=f"fatal: https://SeasonCake:{synthetic_secret}@github.com/SeasonCake/lostcastle2-toolbox.git",
        )
        with mock.patch.object(subprocess, "run", return_value=fake_fail):
            with self.assertRaises(self.mod.ReleaseGuardError) as ctx:
                self.mod._run(
                    ["git", "push", "origin", "main"],
                    label="git push origin main",
                    secrets={synthetic_secret},
                )
        self.assertNotIn(synthetic_secret, str(ctx.exception))
        self.assertIn("exit code 1", str(ctx.exception))

        fake_push_ok = subprocess.CompletedProcess(
            args=["git", "push"],
            returncode=0,
            stdout=f"To https://x-access-token:{synthetic_secret}@github.com/SeasonCake/lostcastle2-toolbox.git",
            stderr=f"Authorization: Basic {synthetic_secret}",
        )
        with mock.patch.object(subprocess, "run", return_value=fake_push_ok):
            push_summary = self.mod.step_push(
                git_exe=self.git_exe,
                repo_root=PROJECT_ROOT,
                commit_sha="a" * 40,
                sc_env={"GH_TOKEN": synthetic_secret},
                active_secrets={synthetic_secret},
                execute=False,
            )
        rendered = json.dumps(push_summary, ensure_ascii=False)
        self.assertNotIn(synthetic_secret, rendered)
        self.assertNotIn("stdout", push_summary)
        self.assertNotIn("stderr", push_summary)
        self.assertEqual(push_summary["status"], "dry_run_ok")

        with self.assertRaises(self.mod.ReleaseGuardError) as json_ctx:
            self.mod._parse_json_stdout(f"not-json {synthetic_secret}", "gh api repo")
        self.assertNotIn(synthetic_secret, str(json_ctx.exception))

    def test_preflight_validates_push_url_target_commit_and_worktree_cleanliness(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo, head_sha, _ = self._init_fixture_repo(tmp_path)

            # Create an earlier non-SeasonCake commit before SeasonCake HEAD to test --commit targeting.
            repo2 = tmp_path / "repo_mixed"
            repo2.mkdir()
            self._git(repo2, "init", "-b", "main")
            self._git(repo2, "remote", "add", "origin", self.mod.EXPECTED_REMOTE_URL)
            (repo2 / "README.md").write_text("base\n", encoding="utf-8")
            self._git(repo2, "add", ".")
            self._git(
                repo2,
                "-c",
                "user.name=OtherAuthor",
                "-c",
                "user.email=other@example.com",
                "commit",
                "-m",
                "Other author commit",
            )
            other_sha = self._git(repo2, "rev-parse", "HEAD").lower()
            (repo2 / "README.md").write_text("seasoncake\n", encoding="utf-8")
            self._git(repo2, "add", ".")
            self._git(
                repo2,
                "-c",
                f"user.name={self.mod.EXPECTED_AUTHOR_NAME}",
                "-c",
                f"user.email={self.mod.EXPECTED_AUTHOR_EMAIL}",
                "commit",
                "-m",
                "SeasonCake head commit",
            )

            sc_token = "gho_fixture_token_1234567890"
            real_run = subprocess.run

            def fake_subprocess_run(argv, *args, **kwargs):
                exe = Path(argv[0]).name.lower()
                if exe == "gh":
                    if argv[1:3] == ["auth", "status"]:
                        return subprocess.CompletedProcess(
                            argv,
                            0,
                            "github.com\n  Logged in to github.com account baristapaper\n  - Active account: true\n",
                            "",
                        )
                    if argv[1:3] == ["api", "user"]:
                        return subprocess.CompletedProcess(argv, 0, "SeasonCake\n", "")
                    if argv[1:3] == ["api", f"repos/{self.mod.REPO_SLUG}"]:
                        return subprocess.CompletedProcess(
                            argv,
                            0,
                            json.dumps({"permissions": {"admin": True, "push": True, "pull": True}}),
                            "",
                        )
                if len(argv) >= 5 and argv[3:5] == ["credential", "fill"]:
                    return subprocess.CompletedProcess(
                        argv,
                        0,
                        f"username=x-access-token\npassword={sc_token}\n",
                        "",
                    )
                return real_run(argv, *args, **kwargs)

            def run_preflight(target_repo: Path, requested_commit: str = ""):
                with mock.patch.object(subprocess, "run", side_effect=fake_subprocess_run):
                    return self.mod.step_preflight(
                        gh_exe="gh",
                        git_exe=self.git_exe,
                        repo_root=target_repo,
                        version="2.0.0",
                        step_name="preflight",
                        requested_commit=requested_commit,
                        assets_dir=None,
                        frozen_manifest=None,
                        release_user="SeasonCake",
                        default_active_user="baristapaper",
                        sc_env=self.mod._child_env_with_token(sc_token),
                        active_secrets={sc_token},
                        allow_non_seasoncake_head=False,
                    )

            # 1. Preserving ONLY the two documented pre-existing unstaged edits + local note passes.
            (repo / "AGENTS.md").write_text("preexisting local agents edit\n", encoding="utf-8")
            (repo / "docs" / "LC2_1.9.1_RELEASE_NOTES.zh-CN.md").write_text(
                "preexisting 1.9.1 edit\n", encoding="utf-8"
            )
            note = repo / "docs" / "LC2_SIMPLIFICATION_PLAN_2026-10-31.zh-CN.md"
            note.write_text("local plan\n", encoding="utf-8")
            res = run_preflight(repo)
            self.assertTrue(res["ok"])
            self.assertEqual(res["target_commit"], head_sha)
            self.assertEqual(
                res["worktree"]["preserved_preexisting_dirty_tracked"],
                ["AGENTS.md", "docs/LC2_1.9.1_RELEASE_NOTES.zh-CN.md"],
            )
            self.assertEqual(
                res["worktree"]["preserved_preexisting_untracked"],
                ["docs/LC2_SIMPLIFICATION_PLAN_2026-10-31.zh-CN.md"],
            )

            # 2. Unstaged modification to a release build input MUST fail.
            (repo / "build-public.ps1").write_text("# tampered\n", encoding="utf-8")
            with self.assertRaises(self.mod.ReleaseGuardError) as dirty_ctx:
                run_preflight(repo)
            self.assertIn("unstaged modifications", str(dirty_ctx.exception))
            self._git(repo, "checkout", "--", "build-public.ps1")

            # 3. Staging even a documented pre-existing edit MUST fail.
            self._git(repo, "add", "AGENTS.md")
            with self.assertRaises(self.mod.ReleaseGuardError) as staged_ctx:
                run_preflight(repo)
            self.assertIn("staged changes", str(staged_ctx.exception))
            self._git(repo, "reset", "HEAD", "AGENTS.md")

            # 4. Alternate push URL (with embedded credential) MUST fail and redact credential.
            push_secret = "PUSH_URL_SECRET_999888"
            self._git(
                repo,
                "remote",
                "set-url",
                "--push",
                "origin",
                f"https://SeasonCake:{push_secret}@evil.example/repo.git",
            )
            with self.assertRaises(self.mod.ReleaseGuardError) as pushurl_ctx:
                run_preflight(repo)
            self.assertIn("origin push URL", str(pushurl_ctx.exception))
            self.assertNotIn(push_secret, str(pushurl_ctx.exception))
            self._git(repo, "remote", "set-url", "--push", "origin", self.mod.EXPECTED_REMOTE_URL)

            # 5. Passing --commit pointing to a non-SeasonCake commit fails even when HEAD is SeasonCake.
            with self.assertRaises(self.mod.ReleaseGuardError) as author_ctx:
                run_preflight(repo2, requested_commit=other_sha)
            self.assertIn("OtherAuthor", str(author_ctx.exception))

    def test_pre_upload_rejects_missing_manifest_community_zip_and_forged_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            forbidden_mod_bytes = b"community-mod-payload-bytes"
            repo, commit_sha, tracked = self._init_fixture_repo(
                tmp_path, forbidden_mod_bytes=forbidden_mod_bytes
            )
            notes = tmp_path / "notes.md"
            notes.write_text("# 2.0.0\n", encoding="utf-8")

            # A. Valid public-core ZIP + valid frozen manifest succeeds in dry-run create-draft.
            valid_dir = tmp_path / "valid_assets"
            _, _, valid_frozen, valid_zip_sha = self._build_public_zip_and_manifest(
                valid_dir, version="2.0.0", commit_sha=commit_sha, tracked=tracked
            )
            draft_res = self.mod.step_create_draft(
                gh_exe="gh",
                git_exe=self.git_exe,
                repo_root=repo,
                version="2.0.0",
                commit_sha=commit_sha,
                title="2.0.0",
                notes_file=notes,
                assets_dir=valid_dir,
                frozen_manifest=valid_frozen,
                sc_env={"GH_TOKEN": "tok"},
                active_secrets={"tok"},
                execute=False,
            )
            self.assertEqual(draft_res["verified_zip_sha256"], valid_zip_sha)
            self.assertEqual(draft_res["verified_member_count"], 14)

            # B. Omitting --frozen-manifest fails BEFORE any gh invocation.
            with mock.patch.object(self.mod, "_run") as mock_run:
                with self.assertRaises(self.mod.ReleaseGuardError):
                    self.mod.step_create_draft(
                        gh_exe="gh",
                        git_exe=self.git_exe,
                        repo_root=repo,
                        version="2.0.0",
                        commit_sha=commit_sha,
                        title="2.0.0",
                        notes_file=notes,
                        assets_dir=valid_dir,
                        frozen_manifest=None,
                        sc_env={"GH_TOKEN": "tok"},
                        active_secrets={"tok"},
                        execute=True,
                    )
                mock_run.assert_not_called()

            # C. Community ZIP renamed to public-core filename with matching SHA256SUMS.txt
            # AND EVEN a forged frozen manifest fails pre-upload (community path / forbidden hash).
            comm_dir = tmp_path / "community_forged"
            _, _, forged_frozen, _ = self._build_public_zip_and_manifest(
                comm_dir,
                version="2.0.0",
                commit_sha=commit_sha,
                tracked=tracked,
                extra_members={"_internal/third_party/community_mods/Sample.dll": forbidden_mod_bytes},
            )
            with self.assertRaises(self.mod.ReleaseGuardError) as comm_ctx:
                self.mod._validate_local_assets(
                    comm_dir,
                    "2.0.0",
                    frozen_manifest=forged_frozen,
                    git_exe=self.git_exe,
                    repo_root=repo,
                    commit_sha=commit_sha,
                )
            self.assertIn("Forbidden community MOD", str(comm_ctx.exception))

            # D. Forbidden payload bytes hidden under an innocuous filename with forged manifest STILL fail!
            sneaky_dir = tmp_path / "sneaky_forged"
            _, _, sneaky_frozen, _ = self._build_public_zip_and_manifest(
                sneaky_dir,
                version="2.0.0",
                commit_sha=commit_sha,
                tracked=tracked,
                extra_members={"_internal/benign_looking.bin": forbidden_mod_bytes},
            )
            with self.assertRaises(self.mod.ReleaseGuardError) as sneaky_ctx:
                self.mod._validate_local_assets(
                    sneaky_dir,
                    "2.0.0",
                    frozen_manifest=sneaky_frozen,
                    git_exe=self.git_exe,
                    repo_root=repo,
                    commit_sha=commit_sha,
                )
            self.assertIn("Forbidden third-party payload hash", str(sneaky_ctx.exception))

            # E. Frozen manifest bound to a different release commit fails pre-upload.
            wrong_commit_dir = tmp_path / "wrong_commit"
            _, _, wrong_commit_frozen, _ = self._build_public_zip_and_manifest(
                wrong_commit_dir,
                version="2.0.0",
                commit_sha=commit_sha,
                tracked=tracked,
                manifest_commit_override="b" * 40,
            )
            with self.assertRaises(self.mod.ReleaseGuardError) as commit_ctx:
                self.mod._validate_local_assets(
                    wrong_commit_dir,
                    "2.0.0",
                    frozen_manifest=wrong_commit_frozen,
                    git_exe=self.git_exe,
                    repo_root=repo,
                    commit_sha=commit_sha,
                )
            self.assertIn("source_commit", str(commit_ctx.exception))

    def test_publish_verifies_explicit_release_id_tag_commit_and_digests_before_patch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo, commit_sha, tracked = self._init_fixture_repo(tmp_path)
            assets_dir = tmp_path / "assets"
            zip_path, sums_path, frozen_path, zip_sha = self._build_public_zip_and_manifest(
                assets_dir, version="2.0.0", commit_sha=commit_sha, tracked=tracked
            )
            sums_sha = self.mod._sha256_file(sums_path)
            zip_name, sums_name = self.mod._expected_asset_names("2.0.0")

            good_assets = [
                {"name": zip_name, "state": "uploaded", "size": zip_path.stat().st_size, "digest": f"sha256:{zip_sha}"},
                {"name": sums_name, "state": "uploaded", "size": sums_path.stat().st_size, "digest": f"sha256:{sums_sha}"},
            ]

            patch_called = False

            def make_gh_mock(draft_payload: dict):
                def _fake_run(argv, **kwargs):
                    nonlocal patch_called
                    if "--method" in argv and "PATCH" in argv:
                        patch_called = True
                        return subprocess.CompletedProcess(
                            argv,
                            0,
                            json.dumps(
                                {
                                    "id": draft_payload["id"],
                                    "draft": False,
                                    "tag_name": "v2.0.0",
                                    "html_url": f"https://github.com/{self.mod.REPO_SLUG}/releases/tag/v2.0.0",
                                    "published_at": "2026-12-01T12:00:00Z",
                                }
                            ),
                            "",
                        )
                    if argv[1:3] == ["api", f"repos/{self.mod.REPO_SLUG}/releases/{draft_payload['id']}"]:
                        return subprocess.CompletedProcess(argv, 0, json.dumps(draft_payload), "")
                    if argv[1:3] == ["run", "list"]:
                        return subprocess.CompletedProcess(
                            argv,
                            0,
                            json.dumps(
                                [
                                    {
                                        "databaseId": 12345,
                                        "status": "completed",
                                        "conclusion": "success",
                                        "headSha": commit_sha,
                                        "url": f"https://github.com/{self.mod.REPO_SLUG}/actions/runs/12345",
                                    }
                                ]
                            ),
                            "",
                        )
                    if argv[1:3] == ["api", f"repos/{self.mod.REPO_SLUG}/releases/latest"]:
                        return subprocess.CompletedProcess(
                            argv, 0, json.dumps({"id": draft_payload["id"]}), ""
                        )
                    if argv[1:3] == ["api", f"repos/{self.mod.REPO_SLUG}/git/ref/tags/v2.0.0"]:
                        if not patch_called:
                            return subprocess.CompletedProcess(argv, 1, "", "Not Found")
                        return subprocess.CompletedProcess(
                            argv, 0, json.dumps({"object": {"type": "commit", "sha": commit_sha}}), ""
                        )
                    raise AssertionError(f"Unexpected gh command: {argv}")

                return _fake_run

            # 1. Supplied --release-id whose draft has wrong tag_name MUST fail before PATCH.
            wrong_tag_draft = {
                "id": 777,
                "draft": True,
                "tag_name": "v1.9.9",
                "target_commitish": commit_sha,
                "name": "Wrong Tag",
                "body": "Notes",
                "assets": good_assets,
            }
            with mock.patch.object(self.mod, "_run", side_effect=make_gh_mock(wrong_tag_draft)):
                with self.assertRaises(self.mod.ReleaseGuardError) as tag_ctx:
                    self.mod.step_publish(
                        gh_exe="gh",
                        git_exe=self.git_exe,
                        repo_root=repo,
                        version="2.0.0",
                        commit_sha=commit_sha,
                        assets_dir=assets_dir,
                        frozen_manifest=frozen_path,
                        release_id=777,
                        sc_env={"GH_TOKEN": "tok"},
                        active_secrets={"tok"},
                        execute=True,
                    )
            self.assertIn("tag_name", str(tag_ctx.exception))
            self.assertFalse(patch_called)

            # 2. Matching --release-id, tag_name, commit, digests, and green CI succeeds cleanly.
            valid_draft = {
                "id": 888,
                "draft": True,
                "tag_name": "v2.0.0",
                "target_commitish": commit_sha,
                "name": "2.0.0 · Lost Castle 2 Toolbox",
                "body": "Release notes",
                "assets": good_assets,
            }
            with mock.patch.object(self.mod, "_run", side_effect=make_gh_mock(valid_draft)):
                pub_res = self.mod.step_publish(
                    gh_exe="gh",
                    git_exe=self.git_exe,
                    repo_root=repo,
                    version="2.0.0",
                    commit_sha=commit_sha,
                    assets_dir=assets_dir,
                    frozen_manifest=frozen_path,
                    release_id=888,
                    sc_env={"GH_TOKEN": "tok"},
                    active_secrets={"tok"},
                    execute=True,
                    expected_zip_sha256=zip_sha,
                )
            self.assertTrue(patch_called)
            self.assertTrue(pub_res["executed"])
            self.assertTrue(pub_res["latest_verified"])
            self.assertEqual(pub_res["tag_sha"], commit_sha)
            self.assertEqual(pub_res["verified_zip_sha256"], zip_sha)

            # 3. Conflicting pre-existing remote tag pointing to another commit MUST fail BEFORE PATCH.
            patch_called = False
            conflict_sha = "d" * 40

            def conflict_tag_mock(argv, **kwargs):
                nonlocal patch_called
                if "--method" in argv and "PATCH" in argv:
                    patch_called = True
                    raise AssertionError("PATCH must not execute when remote tag points to a different commit")
                if argv[1:3] == ["api", f"repos/{self.mod.REPO_SLUG}/git/ref/tags/v2.0.0"]:
                    return subprocess.CompletedProcess(
                        argv, 0, json.dumps({"object": {"type": "commit", "sha": conflict_sha}}), ""
                    )
                return make_gh_mock(valid_draft)(argv, **kwargs)

            with mock.patch.object(self.mod, "_run", side_effect=conflict_tag_mock):
                with self.assertRaises(self.mod.ReleaseGuardError) as conflict_ctx:
                    self.mod.step_publish(
                        gh_exe="gh",
                        git_exe=self.git_exe,
                        repo_root=repo,
                        version="2.0.0",
                        commit_sha=commit_sha,
                        assets_dir=assets_dir,
                        frozen_manifest=frozen_path,
                        release_id=888,
                        sc_env={"GH_TOKEN": "tok"},
                        active_secrets={"tok"},
                        execute=True,
                        expected_zip_sha256=zip_sha,
                    )
            self.assertIn("Conflicting remote tag", str(conflict_ctx.exception))
            self.assertFalse(patch_called)

    def test_sanitize_remote_url_handles_invalid_url_value_error_without_leaking_secret(self) -> None:
        secret = "SYNTH_IPV6_SECRET_445566"
        malformed = f"https://SeasonCake:{secret}@[::1:80/SeasonCake/lostcastle2-toolbox.git"
        sanitized = self.mod._sanitize_remote_url(malformed, {secret})
        self.assertNotIn(secret, sanitized)
        self.assertEqual(sanitized, "<invalid-remote-url>")

    def test_pre_upload_rejects_windows_case_folded_duplicate_zip_destinations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo, commit_sha, tracked = self._init_fixture_repo(tmp_path)

            # Case 1: Frozen manifest itself contains case-folded duplicates (LICENSE + license).
            dup_dir = tmp_path / "dup_manifest"
            _, _, dup_frozen, _ = self._build_public_zip_and_manifest(
                dup_dir,
                version="2.0.0",
                commit_sha=commit_sha,
                tracked=tracked,
                extra_members={"license": b"rogue shadow file"},
            )
            with self.assertRaises(self.mod.ReleaseGuardError) as man_ctx:
                self.mod._validate_local_assets(
                    dup_dir,
                    "2.0.0",
                    frozen_manifest=dup_frozen,
                    git_exe=self.git_exe,
                    repo_root=repo,
                    commit_sha=commit_sha,
                )
            self.assertIn("case-folded", str(man_ctx.exception))

            # Case 2: Clean manifest, but ZIP contains a second case-colliding member.
            zip_dir = tmp_path / "dup_zip"
            zip_path, sums_path, frozen_path, _ = self._build_public_zip_and_manifest(
                zip_dir,
                version="2.0.0",
                commit_sha=commit_sha,
                tracked=tracked,
            )
            with zipfile.ZipFile(zip_path, "a", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("失落城堡2工具箱2.0.0-public-core/license", b"shadow bytes")
            new_sha = self.mod._sha256_file(zip_path)
            sums_path.write_text(f"{new_sha}  {zip_path.name}\n", encoding="utf-8")
            with self.assertRaises(self.mod.ReleaseGuardError) as zip_ctx:
                self.mod._validate_local_assets(
                    zip_dir,
                    "2.0.0",
                    frozen_manifest=frozen_path,
                    git_exe=self.git_exe,
                    repo_root=repo,
                    commit_sha=commit_sha,
                )
            self.assertIn("case-folded", str(zip_ctx.exception))

    def test_readback_rejects_overlapping_dirs_and_requires_fresh_http_download(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo, commit_sha, tracked = self._init_fixture_repo(tmp_path)
            assets_dir = tmp_path / "assets"
            zip_path, sums_path, frozen_path, zip_sha = self._build_public_zip_and_manifest(
                assets_dir, version="2.0.0", commit_sha=commit_sha, tracked=tracked
            )

            # 1. Equal or nested readback_dir MUST fail immediately.
            for bad_readback in (assets_dir, assets_dir / "nested"):
                with self.subTest(bad_readback=str(bad_readback)):
                    with self.assertRaises(self.mod.ReleaseGuardError) as ov_ctx:
                        self.mod.step_readback(
                            git_exe=self.git_exe,
                            repo_root=repo,
                            version="2.0.0",
                            commit_sha=commit_sha,
                            assets_dir=assets_dir,
                            readback_dir=bad_readback,
                            frozen_manifest=frozen_path,
                            timeout_seconds=30,
                        )
                    self.assertIn("disjoint", str(ov_ctx.exception))

            # 2. Pre-existing complete local files in readback_dir MUST NOT skip HTTP contact.
            readback_dir = tmp_path / "readback"
            readback_dir.mkdir()
            shutil.copy2(zip_path, readback_dir / zip_path.name)
            shutil.copy2(sums_path, readback_dir / sums_path.name)
            with mock.patch.object(
                self.mod.urllib.request, "urlopen", side_effect=OSError("offline")
            ) as mock_open:
                with self.assertRaises(self.mod.ReleaseGuardError) as off_ctx:
                    self.mod.step_readback(
                        git_exe=self.git_exe,
                        repo_root=repo,
                        version="2.0.0",
                        commit_sha=commit_sha,
                        assets_dir=assets_dir,
                        readback_dir=readback_dir,
                        frozen_manifest=frozen_path,
                        timeout_seconds=30,
                    )
                self.assertIn("Anonymous public download failed", str(off_ctx.exception))
                self.assertEqual(mock_open.call_count, 1)

            # 3. Fresh HTTP 200 responses for both assets succeed and verify all members.
            payload_by_name = {
                zip_path.name: zip_path.read_bytes(),
                sums_path.name: sums_path.read_bytes(),
            }

            class _FakeResp:
                def __init__(self, data: bytes) -> None:
                    self.status = 200
                    self._chunks = [data, b""]

                def read(self, _n: int = -1) -> bytes:
                    return self._chunks.pop(0) if self._chunks else b""

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

            def fake_urlopen(req, timeout=30):
                for name, data in payload_by_name.items():
                    if req.full_url.endswith("/" + name):
                        return _FakeResp(data)
                raise AssertionError(f"Unexpected URL: {req.full_url}")

            with mock.patch.object(self.mod.urllib.request, "urlopen", side_effect=fake_urlopen) as mock_ok:
                rb = self.mod.step_readback(
                    git_exe=self.git_exe,
                    repo_root=repo,
                    version="2.0.0",
                    commit_sha=commit_sha,
                    assets_dir=assets_dir,
                    readback_dir=readback_dir,
                    frozen_manifest=frozen_path,
                    timeout_seconds=30,
                )
            self.assertEqual(mock_ok.call_count, 2)
            self.assertTrue(rb["anonymous_public_download"])
            self.assertEqual(rb["verified_zip_sha256"], zip_sha)
            self.assertEqual(rb["verified_zip_members"], 14)

    def test_all_step_validates_required_args_upfront_before_auth_or_push(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            assets_dir = tmp_path / "assets"
            assets_dir.mkdir()
            notes = tmp_path / "notes.md"
            notes.write_text("# 2.0.0\n", encoding="utf-8")
            frozen = tmp_path / "frozen.json"
            frozen.write_text("{}\n", encoding="utf-8")

            # Missing --readback-dir on `--step all --execute` MUST fail BEFORE auth or push.
            with mock.patch.object(self.mod, "_verify_default_active_account") as mock_auth:
                with mock.patch.object(self.mod, "step_push") as mock_push:
                    with self.assertRaises(self.mod.ReleaseGuardError) as ctx:
                        self.mod.main(
                            [
                                "--step",
                                "all",
                                "--execute",
                                "--assets-dir",
                                str(assets_dir),
                                "--notes-file",
                                str(notes),
                                "--frozen-manifest",
                                str(frozen),
                            ]
                        )
            self.assertIn("--readback-dir", str(ctx.exception))
            mock_auth.assert_not_called()
            mock_push.assert_not_called()


if __name__ == "__main__":
    unittest.main()
