from __future__ import annotations

import argparse
from contextlib import redirect_stderr, redirect_stdout
import io
import inspect
from itertools import combinations
import json
from pathlib import Path
import random
import sys
import tempfile
import time
import unittest
from unittest import mock

import keyview


class KeyViewTests(unittest.TestCase):
    def test_wrapped_receipt_keeps_tk_size_requirement_instead_of_paragraph_width(self) -> None:
        widget = mock.Mock()
        values = {"font": "TkDefaultFont", "text": "long wrapped text", "wraplength": 524}
        widget.cget.side_effect = values.__getitem__
        widget.winfo_pixels.side_effect = int
        widget.winfo_rootx.return_value = widget.winfo_rooty.return_value = 0
        widget.winfo_width.return_value = 522
        widget.winfo_height.return_value = 60
        widget.winfo_reqwidth.return_value = 528
        widget.winfo_reqheight.return_value = 60
        font = mock.Mock()
        font.measure.return_value = 918
        font.metrics.return_value = 18
        with mock.patch.object(keyview.tkfont, "Font", return_value=font):
            receipt = keyview._widget_receipt(widget, window_left=0, window_top=0)
        self.assertEqual(receipt["font"]["unwrapped_measure"], 918)
        self.assertEqual(receipt["font"]["measure"], 528)
        self.assertGreater(receipt["requested_width"], receipt["actual"]["width"])
        values["wraplength"] = 0
        with mock.patch.object(keyview.tkfont, "Font", return_value=font):
            unwrapped = keyview._widget_receipt(widget, window_left=0, window_top=0)
        self.assertEqual(unwrapped["font"]["measure"], 918)

    def test_receipt_multiline_width_uses_the_widest_rendered_line(self) -> None:
        text = "● 游戏未运行\n可从顶部启动"
        known_measurements = {
            text: 215,
            "● 游戏未运行": 120,
            "可从顶部启动": 126,
        }
        font = mock.Mock()
        font.measure.side_effect = known_measurements.__getitem__

        measured = keyview._measure_multiline_text_width(font, text)

        self.assertEqual(measured, 126)
        self.assertGreater(known_measurements[text], 140)
        font.measure.assert_has_calls(
            [mock.call("● 游戏未运行"), mock.call("可从顶部启动")]
        )

    def test_qa_ready_marker_binds_capture_to_pid_and_start_time(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            receipt = Path(temp_dir) / "main.receipt.json"

            marker = keyview.write_qa_capture_ready_marker(receipt, 123456789)

            self.assertTrue(marker.samefile(receipt.with_suffix(".ready.json")))
            self.assertEqual(
                json.loads(marker.read_text(encoding="utf-8")),
                {
                    "pid": keyview.os.getpid(),
                    "capture_after_ns": 123456789,
                },
            )

    def test_qa_progress_marker_records_the_latest_bounded_stage(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            receipt = Path(temp_dir) / "main.receipt.json"

            marker = keyview.write_qa_progress_marker(receipt, "labels_measured")
            payload = json.loads(marker.read_text(encoding="utf-8"))

            self.assertTrue(marker.samefile(receipt.with_suffix(".progress.json")))
            self.assertEqual(payload["pid"], keyview.os.getpid())
            self.assertEqual(payload["stage"], "labels_measured")
            self.assertIsInstance(payload["recorded_ns"], int)

    def test_qa_ready_is_published_by_the_running_tk_event_loop(self) -> None:
        source = inspect.getsource(keyview.main)

        self.assertIn("root.after_idle(begin_qa_capture)", source)
        self.assertIn(
            "write_qa_capture_ready_marker(args.qa_ui_receipt, qa_started_ns)",
            inspect.getsource(keyview.main).split("def begin_qa_capture", 1)[1],
        )
        self.assertNotIn('qa_state["last_size"]', source)
        begin_source = source.split("def begin_qa_capture", 1)[1]
        self.assertLess(
            begin_source.index("selected_qa_window_is_ready(window)"),
            begin_source.index("write_qa_capture_ready_marker"),
        )
        self.assertIn(
            'if args.qa_ui_window == "keyboard":\n'
            "                return keyboard_app.is_visible_on_desktop()",
            source,
        )

    def test_startup_uses_explicit_keyboard_visibility_actions(self) -> None:
        source = inspect.getsource(keyview.main)

        self.assertIn("keyboard_app.hide_overlay()", source)
        self.assertIn("root.after(250, keyboard_app.show_overlay)", source)
        self.assertNotIn("root.after(250, keyboard_app.toggle_visible)", source)

    def test_initial_hotkey_state_swallows_keys_held_during_startup(self) -> None:
        with mock.patch.object(
            keyview,
            "is_key_down",
            side_effect=lambda vk_code: vk_code == keyview.HOTKEY_VIRTUAL_KEYS["F10"],
        ) as reader:
            state = keyview.initial_hotkey_state()

        self.assertEqual(
            state,
            {"F8": False, "F9": False, "F10": True, "F11": False},
        )
        self.assertEqual(reader.call_count, len(keyview.HOTKEY_VIRTUAL_KEYS))

    def test_window_clamp_supports_primary_right_and_negative_monitors(self) -> None:
        cases = (
            ((1800, 1000, 400, 200, (0, 0, 1920, 1040)), (1520, 840)),
            ((3700, 1000, 400, 200, (1920, 40, 3840, 1080)), (3440, 880)),
            ((-2100, -30, 600, 300, (-1920, 0, 0, 1040)), (-1920, 0)),
            ((50, 80, 2200, 1400, (0, 0, 1920, 1040)), (0, 0)),
        )
        for arguments, expected in cases:
            with self.subTest(arguments=arguments):
                self.assertEqual(keyview.clamp_window_position(*arguments), expected)

    def test_game_foreground_topmost_reassertion_is_fail_closed(self) -> None:
        self.assertTrue(
            keyview.should_reassert_overlay_topmost(
                visible=True,
                always_on_top=True,
                game_process_id=42,
                foreground_process_id=42,
            )
        )
        for fields in (
            dict(visible=False, always_on_top=True, game_process_id=42, foreground_process_id=42),
            dict(visible=True, always_on_top=False, game_process_id=42, foreground_process_id=42),
            dict(visible=True, always_on_top=True, game_process_id=None, foreground_process_id=42),
            dict(visible=True, always_on_top=True, game_process_id=42, foreground_process_id=7),
        ):
            with self.subTest(fields=fields):
                self.assertFalse(keyview.should_reassert_overlay_topmost(**fields))

    def test_first_show_reasserts_topmost_without_requesting_focus(self) -> None:
        app = object.__new__(keyview.KeyViewApp)
        app.visible = False
        app.always_on_top = True
        app.settings_window = None
        app.root = mock.Mock()
        app._apply_window_roles = mock.Mock()
        app._show_native_overlay_no_activate = mock.Mock(return_value=True)
        app._sync_background_layer = mock.Mock()
        app._reassert_overlay_topmost_no_activate = mock.Mock()

        app.show_overlay()

        app.root.deiconify.assert_called_once_with()
        app.root.update_idletasks.assert_called_once_with()
        app.root.attributes.assert_called_once_with("-topmost", True)
        app.root.focus_force.assert_not_called()
        app._apply_window_roles.assert_called_once_with()
        app._show_native_overlay_no_activate.assert_called_once_with()
        app._sync_background_layer.assert_called_once_with()
        app._reassert_overlay_topmost_no_activate.assert_called_once_with()
        self.assertTrue(app.visible)

    def test_visibility_toggle_uses_real_desktop_state_not_stale_flag(self) -> None:
        app = object.__new__(keyview.KeyViewApp)
        app.visible = True
        app.is_visible_on_desktop = mock.Mock(return_value=False)
        app.show_overlay = mock.Mock()
        app.hide_overlay = mock.Mock()

        app.toggle_visible()

        app.show_overlay.assert_called_once_with()
        app.hide_overlay.assert_not_called()

        app.is_visible_on_desktop.return_value = True
        app.toggle_visible()
        app.hide_overlay.assert_called_once_with()

    def test_native_show_requests_no_activation(self) -> None:
        app = object.__new__(keyview.KeyViewApp)
        app.root = mock.Mock()
        app.always_on_top = True
        app._shell_hwnd = mock.Mock(return_value=123)

        with mock.patch.object(keyview.user32, "IsWindow", return_value=True), mock.patch.object(
            keyview.user32, "ShowWindow"
        ) as show_window, mock.patch.object(
            keyview.user32, "SetWindowPos", return_value=True
        ) as set_window_pos, mock.patch.object(
            keyview.user32, "IsWindowVisible", return_value=True
        ), mock.patch.object(
            keyview.user32, "IsIconic", return_value=False
        ):
            shown = app._show_native_overlay_no_activate()

        self.assertTrue(shown)
        show_window.assert_called_once_with(123, 4)
        flags = set_window_pos.call_args.args[-1]
        self.assertTrue(flags & 0x0010)
        self.assertTrue(flags & 0x0040)

    def test_build_profiles_are_explicit_and_fail_closed(self) -> None:
        project_root = Path(__file__).resolve().parents[1]
        diagnostic = keyview.load_build_profile(project_root, packaged=False)
        self.assertEqual(diagnostic.profile_id, "diagnostic")
        self.assertTrue(diagnostic.combat_diagnostics_available)
        self.assertTrue(diagnostic.bridge_diagnostics_enabled)

        with tempfile.TemporaryDirectory() as revision_dir:
            revision_root = Path(revision_dir)
            (revision_root / "assets").mkdir()
            revision_path = revision_root / "assets/build_profile.json"
            payload = json.loads((project_root / "assets/build_profiles/diagnostic/build_profile.json").read_text(encoding="utf-8"))
            payload["candidate_revision"] = 2
            revision_path.write_text(json.dumps(payload), encoding="utf-8")
            self.assertEqual(keyview.load_build_profile(revision_root, packaged=True).candidate_revision, 2)
            for invalid in (True, 0, 1000, "2"):
                payload["candidate_revision"] = invalid
                revision_path.write_text(json.dumps(payload), encoding="utf-8")
                with self.subTest(revision=invalid), self.assertRaises(keyview.BuildProfileError):
                    keyview.load_build_profile(revision_root, packaged=True)

        with tempfile.TemporaryDirectory() as temp_dir:
            resource_root = Path(temp_dir)
            assets = resource_root / "assets"
            assets.mkdir()
            distribution_source = (
                project_root
                / "assets"
                / "build_profiles"
                / "distribution"
                / "build_profile.json"
            )
            (assets / "build_profile.json").write_text(
                distribution_source.read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            distribution = keyview.load_build_profile(resource_root, packaged=True)
            self.assertEqual(distribution.profile_id, "distribution")
            self.assertFalse(distribution.combat_diagnostics_available)

            manifest_path = assets / "lc2_runtime_manifest.json"
            manifest_path.write_text(
                json.dumps(
                    {
                        "build_profile": "distribution",
                        "bridge": {"diagnostics_enabled": False},
                    }
                ),
                encoding="utf-8",
            )
            keyview.validate_packaged_build_profile(
                distribution,
                manifest_path,
                packaged=True,
            )
            manifest_path.write_text(
                json.dumps(
                    {
                        "build_profile": "distribution",
                        "bridge": {"diagnostics_enabled": True},
                    }
                ),
                encoding="utf-8",
            )
            with self.assertRaises(keyview.BuildProfileError):
                keyview.validate_packaged_build_profile(
                    distribution,
                    manifest_path,
                    packaged=True,
                )
            (assets / "build_profile.json").unlink()
            with self.assertRaises(keyview.BuildProfileError):
                keyview.load_build_profile(resource_root, packaged=True)

        main_source = inspect.getsource(keyview.main)
        self.assertIn("CombatMatchArchiver", main_source)
        self.assertIn("event_batch_sink=", main_source)
        build_source = (Path(__file__).resolve().parents[1] / "build.ps1").read_text(
            encoding="utf-8"
        )
        self.assertIn("[string]$BuildProfile = 'Diagnostic'", build_source)
        self.assertIn("-p:CombatDiagnostics=$bridgeDiagnostics", build_source)
        self.assertIn(
            "verify_packaged_runtime.py --package $packageRoot",
            build_source,
        )
        self.assertIn(f"$appVersion = '{keyview.APP_VERSION}'", build_source)
        self.assertIn('"失落城堡2工具箱$appVersion-诊断候选-r$CandidateRevision"', build_source)
        self.assertIn("[int]$CandidateRevision = 1", build_source)
        self.assertIn('"失落城堡2工具箱$appVersion-实时数值监测+一键MOD安装"', build_source)

    def test_app_window_uses_the_packaged_toolbox_icon(self) -> None:
        root = mock.Mock()
        keyview.apply_app_window_icon(root)
        root.iconbitmap.assert_called_once_with(
            default=str(keyview.RESOURCE_DIR / "assets" / "keyview.ico")
        )
        build_source = (Path(__file__).resolve().parents[1] / "build.ps1").read_text(
            encoding="utf-8"
        )
        self.assertIn(
            "'--add-data', \"$(Join-Path $projectRoot 'assets\\keyview.ico');assets\"",
            build_source,
        )

        from PIL import Image

        with Image.open(
            Path(__file__).resolve().parents[1] / "assets" / "keyview.ico"
        ) as icon:
            sizes = icon.info.get("sizes", set())
        self.assertTrue(
            {
                (16, 16),
                (20, 20),
                (24, 24),
                (32, 32),
                (40, 40),
                (48, 48),
                (64, 64),
                (96, 96),
                (128, 128),
                (256, 256),
            }.issubset(sizes)
        )

    def test_build_package_includes_project_and_third_party_notices(self) -> None:
        build_source = (Path(__file__).resolve().parents[1] / "build.ps1").read_text(
            encoding="utf-8"
        )
        self.assertIn("Copy-Item -LiteralPath '.\\LICENSE'", build_source)
        self.assertIn(
            "Copy-Item -LiteralPath '.\\THIRD_PARTY_NOTICES.md'",
            build_source,
        )
        self.assertIn("Packaged license or third-party notices are missing.", build_source)

    def test_group_package_guides_are_user_facing_not_diagnostic_handoffs(self) -> None:
        project_root = Path(__file__).resolve().parents[1]
        usage = (project_root / "package_assets" / "使用说明.txt").read_text(
            encoding="utf-8"
        )
        runtime = (
            project_root / "package_assets" / "运行环境" / "README.txt"
        ).read_text(encoding="utf-8")
        notices = (project_root / "THIRD_PARTY_NOTICES.md").read_text(
            encoding="utf-8"
        )

        self.assertIn("Mini HUD 局中", usage)
        self.assertIn("正式分享版不保存逐事件对局明细", usage)
        self.assertIn("正式分享版不保存逐事件对局明细", runtime)
        self.assertIn("导出诊断", usage)
        self.assertIn("当前统计快照", usage)
        self.assertIn("documented in the repository", notices)
        for text in (usage, runtime, notices):
            for internal_term in (
                "诊断候选",
                "128 MiB",
                "network SyncEnd",
                "r5 Bridge",
            ):
                self.assertNotIn(internal_term, text)

    def test_windows_fixed_and_string_versions_match_the_app_version(self) -> None:
        version_source = (
            Path(__file__).resolve().parents[1] / "version_info.txt"
        ).read_text(encoding="utf-8")
        numeric_parts = [int(part) for part in keyview.APP_VERSION.split(".")]
        numeric_version = tuple((numeric_parts + [0, 0, 0, 0])[:4])
        rendered_numeric = ", ".join(str(part) for part in numeric_version)
        self.assertIn(f"filevers=({rendered_numeric})", version_source)
        self.assertIn(f"prodvers=({rendered_numeric})", version_source)
        self.assertIn(
            f"StringStruct('FileVersion', '{keyview.APP_VERSION}')",
            version_source,
        )
        self.assertIn(
            f"StringStruct('ProductVersion', '{keyview.APP_VERSION}')",
            version_source,
        )

    def test_process_path_query_preserves_full_64_bit_handle_identity(self) -> None:
        observed = keyview._process_executable_path(keyview.os.getpid())
        self.assertIsNotNone(observed)
        self.assertEqual(
            str(observed).casefold(),
            str(Path(sys.executable).resolve()).casefold(),
        )

    def test_process_creation_time_uses_same_epoch_as_file_mtime(self) -> None:
        created_ns = keyview._process_creation_time_ns(keyview.os.getpid())
        self.assertIsNotNone(created_ns)
        assert created_ns is not None
        self.assertLess(created_ns, keyview.time.time_ns())

    def test_mod_panel_hotkey_requires_exact_game_path_and_foreground(self) -> None:
        app = keyview.KeyViewApp.__new__(keyview.KeyViewApp)
        app.game_process_id = 42
        app.settings = {"game_path": r"C:\Games\Lost Castle 2\LostCastle2.exe"}
        expected = Path(app.settings["game_path"])
        backend = object()
        with mock.patch.object(keyview, "resolve_game_exe", return_value=expected), mock.patch.object(
            keyview, "_process_executable_path", return_value=expected
        ), mock.patch.object(keyview, "focus_process_window", return_value=True), mock.patch.object(
            keyview, "WindowsSendInputBackend", return_value=backend
        ), mock.patch.object(keyview, "send_hotkey") as sender, mock.patch.object(
            keyview.time, "sleep"
        ):
            self.assertTrue(app.open_game_panel_hotkey("INS"))
        sender.assert_called_once_with(backend, "INS")

        with mock.patch.object(keyview, "resolve_game_exe", return_value=expected), mock.patch.object(
            keyview, "_process_executable_path", return_value=Path(r"C:\Other\LostCastle2.exe")
        ), mock.patch.object(keyview, "focus_process_window") as focus:
            self.assertFalse(app.open_game_panel_hotkey("INS"))
        focus.assert_not_called()

    def test_game_process_enumeration_failure_freezes_runtime_setup(self) -> None:
        with mock.patch.object(
            keyview.kernel32, "CreateToolhelp32Snapshot", return_value=123
        ), mock.patch.object(
            keyview.kernel32, "Process32FirstW", return_value=False
        ), mock.patch.object(keyview.kernel32, "CloseHandle") as close_handle:
            running_or_unknown = keyview.is_exact_game_process_running(
                Path(r"C:\fixture\Lost Castle 2\LostCastle2.exe")
            )

        self.assertTrue(running_or_unknown)
        close_handle.assert_called_once_with(123)

    def test_game_launch_preflight_can_stop_start_before_steam_or_exe(self) -> None:
        app = keyview.KeyViewApp.__new__(keyview.KeyViewApp)
        app.game_process_id = None
        app.before_game_launch = lambda: False
        app.settings = {}

        with mock.patch.object(keyview.os, "startfile") as startfile, mock.patch.object(
            keyview.subprocess, "Popen"
        ) as popen:
            keyview.KeyViewApp.launch_game(app)

        startfile.assert_not_called()
        popen.assert_not_called()

    def test_restore_interaction_recovers_hidden_pure_click_through_overlay(self) -> None:
        actions: list[object] = []

        class Root:
            def lift(self) -> None:
                actions.append("lift")

        app = mock.Mock()
        app.click_through = True
        app.key_only = True
        app.visible = False
        app.root = Root()
        app._set_click_through.side_effect = lambda value: setattr(app, "click_through", value)
        app._set_clean_mode.side_effect = lambda value, save=False: setattr(app, "key_only", value)
        app.is_visible_on_desktop.return_value = False
        app.show_overlay.side_effect = lambda: setattr(app, "visible", True)

        keyview.KeyViewApp.restore_interaction(app)

        app._set_click_through.assert_called_once_with(False)
        app._set_clean_mode.assert_called_once_with(False, save=False)
        app.show_overlay.assert_called_once_with()
        app._sync_background_layer.assert_called_once_with()
        app._save_current_settings.assert_called_once_with()
        self.assertTrue(app.visible)
        self.assertFalse(app.key_only)
        self.assertFalse(app.click_through)
        self.assertEqual(actions, ["lift"])

    def test_self_test_reports_game_presence_without_exposing_local_path(self) -> None:
        private_path = Path("private-install") / "LostCastle2.exe"
        output = io.StringIO()
        # This test covers source-mode game presence/privacy, not a private bundle.
        # Give it the same tracked-only inputs available to a clean public checkout.
        with tempfile.TemporaryDirectory() as temp_dir:
            resource_root = Path(temp_dir)
            self._copy_source_self_test_assets(resource_root)
            with mock.patch.object(keyview, "RESOURCE_DIR", resource_root):
                with mock.patch.object(keyview, "resolve_game_exe", return_value=private_path):
                    with redirect_stdout(output):
                        self.assertEqual(keyview.self_test(), 0)
        payload = json.loads(output.getvalue())
        self.assertTrue(payload["game_exe_found"])
        self.assertEqual(payload["runtime_bundle"], "not_present_source_checkout")
        self.assertEqual(payload["build_profile"], "diagnostic")
        self.assertTrue(payload["combat_diagnostics"])
        self.assertNotIn("game_exe", payload)
        self.assertNotIn(str(private_path), output.getvalue())

    @staticmethod
    def _copy_source_self_test_assets(resource_root: Path) -> None:
        project_root = Path(__file__).resolve().parents[1]
        for relative in (
            "assets/build_profiles/diagnostic/build_profile.json",
            "assets/lc2_runtime_manifest.json",
        ):
            target = resource_root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes((project_root / relative).read_bytes())

    def test_self_test_cli_uses_utf8_on_an_english_windows_output_stream(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            resource_root = Path(temp_dir)
            self._copy_source_self_test_assets(resource_root)
            encoded = io.BytesIO()
            output = io.TextIOWrapper(encoded, encoding="cp1252", write_through=True)
            try:
                with mock.patch.object(keyview, "RESOURCE_DIR", resource_root):
                    with mock.patch.object(keyview, "resolve_game_exe", return_value=None):
                        with redirect_stdout(output):
                            self.assertEqual(keyview.main(["--self-test"]), 0)
                result = json.loads(encoded.getvalue().decode("utf-8"))
                self.assertEqual(result["app"], keyview.APP_NAME)
                self.assertEqual(result["runtime_bundle"], "not_present_source_checkout")
            finally:
                output.close()

    def test_source_self_test_is_explicit_when_third_party_runtime_is_absent(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            resource_root = Path(temp_dir)
            self._copy_source_self_test_assets(resource_root)
            output = io.StringIO()
            with mock.patch.object(keyview, "RESOURCE_DIR", resource_root):
                with mock.patch.object(keyview, "resolve_game_exe", return_value=None):
                    with redirect_stdout(output):
                        self.assertEqual(keyview.self_test(), 0)
                    # A partially present bundle must still use strict verification.
                    (resource_root / "third_party/lc2_runtime").mkdir(parents=True)
                    with self.assertRaises(keyview.RuntimeSetupError):
                        keyview.self_test()
        payload = json.loads(output.getvalue())
        self.assertFalse(payload["game_exe_found"])
        self.assertEqual(payload["runtime_bundle"], "not_present_source_checkout")
        self.assertEqual(payload["build_profile"], "diagnostic")

    def test_window_size_parser_accepts_bounded_qa_geometry(self) -> None:
        self.assertEqual(keyview.parse_window_size("780x560"), (780, 560))
        with self.assertRaises(argparse.ArgumentTypeError):
            keyview.parse_window_size("500x300")

    def test_qa_receipt_requires_a_paired_png_capture(self) -> None:
        args = keyview.parse_args(
            [
                "--qa-ui-receipt",
                "receipt.json",
                "--qa-ui-screenshot",
                "capture.png",
                "--qa-ui-window",
                "hud",
            ]
        )
        self.assertEqual(args.qa_ui_window, "hud")
        self.assertEqual(args.qa_ui_receipt, Path("receipt.json"))
        self.assertIsNone(args.qa_select_mod)
        selected = keyview.parse_args(["--qa-select-mod", "player-live-stats"])
        self.assertEqual(selected.qa_select_mod, "player-live-stats")
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            keyview.parse_args(["--qa-ui-receipt", "receipt.json"])

    def test_demo_local_player_slot_can_model_a_non_host_client(self) -> None:
        args = keyview.parse_args(
            ["--demo-party-size", "4", "--demo-local-player-slot", "2"]
        )
        self.assertEqual(args.demo_party_size, 4)
        self.assertEqual(args.demo_local_player_slot, 2)
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            keyview.parse_args(
                ["--demo-party-size", "2", "--demo-local-player-slot", "2"]
            )
        sixteen = keyview.parse_args(
            ["--demo-party-size", "16", "--demo-local-player-slot", "15"]
        )
        self.assertEqual(sixteen.demo_party_size, 16)
        self.assertEqual(sixteen.demo_local_player_slot, 15)
        self.assertEqual(keyview.parse_args(["--qa-team-scroll", "1"]).qa_team_scroll, 1.0)
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            keyview.parse_args(["--qa-team-scroll", "1.1"])

    def test_png_dimensions_reads_the_capture_header(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            capture = Path(temporary_directory) / "capture.png"
            capture.write_bytes(
                b"\x89PNG\r\n\x1a\n"
                b"\x00\x00\x00\rIHDR"
                b"\x00\x00\x01\x72\x00\x00\x02\x04"
            )
            self.assertEqual(keyview._png_dimensions(capture), (370, 516))

    def test_bounded_window_message_returns_quickly_for_invalid_handle(self) -> None:
        started = time.perf_counter()
        self.assertEqual(
            keyview._send_window_message_bounded(
                0,
                0x007F,
                0,
                timeout_ms=10,
            ),
            0,
        )
        self.assertLess(time.perf_counter() - started, 0.5)

    def test_combat_hud_opens_by_default_with_an_explicit_startup_opt_out(self) -> None:
        self.assertTrue(keyview.parse_args([]).show_combat_hud)
        self.assertTrue(keyview.parse_args(["--show-combat-hud"]).show_combat_hud)
        self.assertFalse(
            keyview.parse_args(["--hide-combat-hud-on-start"]).show_combat_hud
        )

    def test_z_order_helper_detects_only_candidate_above_reference(self) -> None:
        previous = {40: 30, 30: 20, 20: 10, 10: 0}
        getter = lambda hwnd: previous.get(hwnd, 0)
        self.assertTrue(keyview.hwnd_is_above(20, 40, getter))
        self.assertTrue(keyview.hwnd_is_above(10, 40, getter))
        self.assertFalse(keyview.hwnd_is_above(40, 20, getter))
        self.assertFalse(keyview.hwnd_is_above(20, 20, getter))

    def test_layout_and_virtual_keys_match(self) -> None:
        self.assertEqual(set(keyview.LOST_CASTLE_KEYS), set(keyview.DEFAULT_KEY_LAYOUT))
        self.assertEqual(set(keyview.PHYSICAL_KEY_GEOMETRY), set(keyview.KEY_DEFINITIONS))
        self.assertEqual(
            len({definition[1] for definition in keyview.KEY_DEFINITIONS.values()}),
            len(keyview.KEY_DEFINITIONS),
        )
        for key_only in (False, True):
            layout = keyview.layout_for_keys(keyview.LOST_CASTLE_KEYS, key_only=key_only)
            overlay_height = keyview.overlay_height(layout, key_only=key_only)
            for x, y, width, height in layout.values():
                self.assertGreater(width, 0)
                self.assertGreater(height, 0)
                self.assertLessEqual(x + width, keyview.WINDOW_WIDTH)
                self.assertLessEqual(y + height, overlay_height)

    def test_custom_layout_is_bounded(self) -> None:
        keys = list(keyview.KEY_DEFINITIONS)[: keyview.MAX_DISPLAY_KEYS]
        layout = keyview.layout_for_keys(keys)
        overlay_height = keyview.overlay_height(layout, key_only=False)
        self.assertEqual(set(layout), set(keys))
        for x, y, width, height in layout.values():
            self.assertGreaterEqual(x, 0)
            self.assertGreaterEqual(y, 0)
            self.assertLessEqual(x + width, keyview.WINDOW_WIDTH)
            self.assertLessEqual(y + height, overlay_height)

    def test_custom_layout_preserves_wide_keys_and_spacing(self) -> None:
        keys = ["W", "A", "S", "D", "I", "J", "K", "L", "SPACE", "U"]
        layout = keyview.layout_for_keys(keys)
        self.assertGreater(layout["SPACE"][2], layout["W"][2])
        rows: dict[int, list[tuple[int, int]]] = {}
        for x, y, width, _height in layout.values():
            rows.setdefault(y, []).append((x, x + width))
        for intervals in rows.values():
            ordered = sorted(intervals)
            for left, right in zip(ordered, ordered[1:]):
                self.assertGreaterEqual(right[0] - left[1], 10)
        self.assertLess(layout["W"][1], layout["A"][1])
        self.assertEqual(layout["U"][1], layout["I"][1])
        self.assertEqual(layout, keyview.layout_for_keys(list(reversed(keys))))

    def test_game_layout_keeps_core_landmarks_when_accessories_are_added(self) -> None:
        core = list(keyview.LOST_CASTLE_KEYS)
        baseline = keyview.layout_for_keys(core)
        mixed = keyview.layout_for_keys(
            core + ["TAB", "ALT", "M", "ENTER", "RIGHT"]
        )
        for key in keyview.GAME_LAYOUT_KEYS.intersection(core):
            if key != "SPACE":
                self.assertEqual(mixed[key], baseline[key])
        self.assertEqual(set(mixed), set(core + ["TAB", "ALT", "M", "ENTER", "RIGHT"]))
        self.assertEqual(
            len({mixed[key][1] for key in ("TAB", "ALT", "M", "ENTER", "RIGHT")}),
            1,
        )
        self.assertGreater(mixed["SPACE"][2], mixed["TAB"][2])
        self.assertGreater(mixed["SPACE"][1], mixed["TAB"][1])

    def test_selected_tab_is_rendered_in_game_layout(self) -> None:
        selected = list(keyview.LOST_CASTLE_KEYS) + ["TAB"]
        layout = keyview.layout_for_keys(selected)
        self.assertIn("TAB", layout)
        self.assertEqual(set(layout), set(selected))

    def test_general_layout_follows_physical_keyboard_rows(self) -> None:
        layout = keyview.layout_for_keys(["T", "Q", "L", "A", "LMB", "SPACE"])
        self.assertEqual(layout["Q"][1], layout["T"][1])
        self.assertLess(layout["Q"][0], layout["T"][0])
        self.assertLess(layout["Q"][1], layout["A"][1])
        self.assertLess(layout["A"][1], layout["SPACE"][1])
        self.assertLessEqual(layout["SPACE"][1], layout["LMB"][1])

    def test_representative_layouts_cover_keys_without_overlap(self) -> None:
        cases = (
            list(keyview.LOST_CASTLE_KEYS),
            list(keyview.LOST_CASTLE_KEYS) + ["TAB"],
            list(keyview.LOST_CASTLE_KEYS) + ["ALT", "M", "ENTER", "RIGHT"],
            ["Q", "W", "E", "A", "S", "D", "Z", "X", "C", "SPACE"],
            ["TAB", "Q", "T", "A", "G", "M", "SPACE", "LEFT", "UP", "RIGHT"],
            ["ESC", "RMB"],
            ["F1", "RIGHT"],
            ["BACKSPACE", "SHIFT", "LMB"],
            list(keyview.KEY_DEFINITIONS)[: keyview.MAX_DISPLAY_KEYS],
        )
        rng = random.Random(20260825)
        keys = list(keyview.KEY_DEFINITIONS)
        cases += tuple(
            rng.sample(keys, rng.randint(1, keyview.MAX_DISPLAY_KEYS))
            for _ in range(1000)
        )
        for selected in cases:
            for key_only in (False, True):
                layout = keyview.layout_for_keys(selected, key_only=key_only)
                self.assertEqual(set(layout), set(selected))
                height = keyview.overlay_height(layout, key_only=key_only)
                rectangles = list(layout.items())
                for key, (x, y, width, key_height) in rectangles:
                    self.assertGreaterEqual(x, 0, key)
                    self.assertGreaterEqual(y, 0, key)
                    self.assertLessEqual(x + width, keyview.WINDOW_WIDTH, key)
                    self.assertLessEqual(y + key_height, height, key)
                for index, (left_key, left) in enumerate(rectangles):
                    lx, ly, lw, lh = left
                    for right_key, right in rectangles[index + 1 :]:
                        rx, ry, rw, rh = right
                        overlaps = not (
                            lx + lw <= rx
                            or rx + rw <= lx
                            or ly + lh <= ry
                            or ry + rh <= ly
                        )
                        self.assertFalse(overlaps, (left_key, right_key, selected, layout))

    def test_every_two_key_distance_pair_stays_bounded_and_non_overlapping(self) -> None:
        for selected in combinations(keyview.KEY_DEFINITIONS, 2):
            for key_only in (False, True):
                layout = keyview.layout_for_keys(selected, key_only=key_only)
                self.assertEqual(set(layout), set(selected))
                height = keyview.overlay_height(layout, key_only=key_only)
                left, right = layout.values()
                for x, y, width, key_height in (left, right):
                    self.assertGreaterEqual(x, 0)
                    self.assertGreaterEqual(y, 0)
                    self.assertLessEqual(x + width, keyview.WINDOW_WIDTH)
                    self.assertLessEqual(y + key_height, height)
                lx, ly, lw, lh = left
                rx, ry, rw, rh = right
                self.assertTrue(
                    lx + lw <= rx
                    or rx + rw <= lx
                    or ly + lh <= ry
                    or ry + rh <= ly,
                    (selected, layout),
                )

    def test_gamepad_layout_is_complete_bounded_and_non_overlapping(self) -> None:
        for key_only in (False, True):
            layout = keyview.gamepad_layout(key_only=key_only)
            self.assertEqual(set(layout), set(keyview.GAMEPAD_LABELS))
            height = keyview.overlay_height(layout, key_only=key_only)
            rectangles = list(layout.items())
            for key, (x, y, width, key_height) in rectangles:
                self.assertGreaterEqual(x, 0, key)
                self.assertGreaterEqual(y, 0, key)
                self.assertLessEqual(x + width, keyview.WINDOW_WIDTH, key)
                self.assertLessEqual(y + key_height, height, key)
            for index, (left_key, (lx, ly, lw, lh)) in enumerate(rectangles):
                for right_key, (rx, ry, rw, rh) in rectangles[index + 1 :]:
                    overlaps = not (
                        lx + lw <= rx
                        or rx + rw <= lx
                        or ly + lh <= ry
                        or ry + rh <= ly
                    )
                    self.assertFalse(overlaps, (left_key, right_key, layout))

    def test_xinput_state_maps_buttons_triggers_and_stick_motion(self) -> None:
        class FakeXInput:
            @staticmethod
            def XInputGetState(index: int, pointer: object) -> int:
                self.assertEqual(index, 0)
                state = pointer._obj
                state.gamepad.buttons = (
                    keyview.XINPUT_BUTTONS["PAD_A"]
                    | keyview.XINPUT_BUTTONS["PAD_LB"]
                )
                state.gamepad.left_trigger = 31
                state.gamepad.right_thumb_x = 9000
                return 0

        with mock.patch.object(keyview, "XINPUT", FakeXInput()):
            connected, active = keyview.read_gamepad_state()
        self.assertTrue(connected)
        self.assertTrue(active["PAD_A"])
        self.assertTrue(active["PAD_LB"])
        self.assertTrue(active["PAD_LT"])
        self.assertTrue(active["PAD_RS"])
        self.assertFalse(active["PAD_B"])

        with mock.patch.object(keyview, "XINPUT", None):
            connected, active = keyview.read_gamepad_state()
        self.assertFalse(connected)
        self.assertFalse(any(active.values()))

    def test_color_presets_are_complete(self) -> None:
        required = {
            "name",
            "background",
            "panel_outline",
            "idle",
            "idle_outline",
            "inner_outline",
            "key_text",
            "active",
            "active_outline",
            "active_text",
        }
        self.assertIn(keyview.DEFAULT_COLOR_PRESET, keyview.COLOR_PRESETS)
        for preset in keyview.COLOR_PRESETS.values():
            self.assertEqual(set(preset), required)

    def test_settings_roundtrip_and_opacity_clamp(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "settings.json"
            keyview.save_settings(
                {
                    "background_opacity": 2.5,
                    "x": 100,
                    "y": 200,
                    "selected_keys": ["W", "A", "W", "NOT_A_KEY"],
                },
                path,
            )
            loaded = keyview.load_settings(path)
            self.assertEqual(loaded["background_opacity"], 1.0)
            self.assertEqual((loaded["x"], loaded["y"]), (100, 200))
            self.assertEqual(loaded["selected_keys"], ["W", "A"])
            self.assertEqual(loaded["color_preset"], keyview.DEFAULT_COLOR_PRESET)
            self.assertEqual(loaded["ui_scale"], 1.0)
            self.assertEqual(
                (loaded["toolbox_width"], loaded["toolbox_height"]),
                (1280, 900),
            )
            self.assertEqual(loaded["input_display_mode"], "keyboard")
            self.assertEqual(loaded["toolbox_ui_scale"], 1.15)
            self.assertEqual(loaded["hud_ui_scale"], 1.0)
            json.loads(path.read_text(encoding="utf-8"))

    def test_settings_theme_fallback_and_scale_clamp(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "settings.json"
            path.write_text(
                '{"color_preset":"missing","ui_scale":9,'
                '"input_display_mode":"unknown","toolbox_ui_scale":8,'
                '"hud_ui_scale":0.1}',
                encoding="utf-8",
            )
            loaded = keyview.load_settings(path)
            self.assertEqual(loaded["color_preset"], keyview.DEFAULT_COLOR_PRESET)
            self.assertEqual(loaded["ui_scale"], 1.8)
            self.assertEqual(loaded["input_display_mode"], "keyboard")
            self.assertEqual(loaded["toolbox_ui_scale"], 1.8)
            self.assertEqual(loaded["hud_ui_scale"], 0.85)

    def test_toolbox_window_size_is_bounded(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "settings.json"
            path.write_text(
                '{"toolbox_width":99999,"toolbox_height":12}',
                encoding="utf-8",
            )
            loaded = keyview.load_settings(path)
            self.assertEqual((loaded["toolbox_width"], loaded["toolbox_height"]), (1400, 560))

    def test_fresh_settings_default_to_the_spacious_toolbox_profile(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            loaded = keyview.load_settings(Path(temp_dir) / "missing-settings.json")
        self.assertEqual(
            (loaded["toolbox_width"], loaded["toolbox_height"]),
            (1280, 900),
        )
        self.assertEqual(loaded["toolbox_ui_scale"], 1.15)

    def test_legacy_default_and_spacious_profiles_migrate_to_the_new_default(self) -> None:
        profiles = ((900, 650, 1.0), (1160, 840, 1.15))
        for width, height, scale in profiles:
            with self.subTest(profile=(width, height, scale)):
                with tempfile.TemporaryDirectory() as temp_dir:
                    path = Path(temp_dir) / "settings.json"
                    path.write_text(
                        json.dumps(
                            {
                                "toolbox_width": width,
                                "toolbox_height": height,
                                "toolbox_ui_scale": scale,
                            }
                        ),
                        encoding="utf-8",
                    )
                    loaded = keyview.load_settings(path)
                self.assertEqual(
                    (loaded["toolbox_width"], loaded["toolbox_height"]),
                    (1280, 900),
                )
                self.assertEqual(loaded["toolbox_ui_scale"], 1.15)

    def test_standard_and_custom_toolbox_profiles_are_not_migrated(self) -> None:
        profiles = ((1000, 720, 1.0), (1080, 760, 1.0))
        for width, height, scale in profiles:
            with self.subTest(profile=(width, height, scale)):
                with tempfile.TemporaryDirectory() as temp_dir:
                    path = Path(temp_dir) / "settings.json"
                    path.write_text(
                        json.dumps(
                            {
                                "toolbox_width": width,
                                "toolbox_height": height,
                                "toolbox_ui_scale": scale,
                            }
                        ),
                        encoding="utf-8",
                    )
                    loaded = keyview.load_settings(path)
                self.assertEqual(
                    (loaded["toolbox_width"], loaded["toolbox_height"]),
                    (width, height),
                )
                self.assertEqual(loaded["toolbox_ui_scale"], scale)

    def test_toolbox_window_size_setter_updates_persisted_state(self) -> None:
        app = object.__new__(keyview.KeyViewApp)
        app.settings = {}
        with mock.patch.object(keyview.KeyViewApp, "_save_current_settings") as save:
            app.set_toolbox_window_size(1080, 760)
        self.assertEqual(app.toolbox_window_size, (1080, 760))
        self.assertEqual(
            (app.settings["toolbox_width"], app.settings["toolbox_height"]),
            (1080, 760),
        )
        save.assert_called_once()

    def test_v1_settings_migrate_opacity(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "settings.json"
            path.write_text('{"opacity": 0.7}', encoding="utf-8")
            loaded = keyview.load_settings(path)
            self.assertEqual(loaded["background_opacity"], 0.7)
            self.assertNotIn("opacity", loaded)

    def test_configured_game_path_resolves_without_local_install(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            game_exe = Path(temp_dir) / "LostCastle2.exe"
            game_exe.touch()
            with mock.patch.object(keyview, "steam_install_location", return_value=None):
                result = keyview.resolve_game_exe(game_exe)
        self.assertEqual(result, game_exe.resolve())

    def test_missing_game_path_returns_none(self) -> None:
        missing = Path("Z:/does-not-exist/LostCastle2.exe")
        with mock.patch.object(keyview, "steam_install_location", return_value=None):
            result = keyview.resolve_game_exe(missing)
        self.assertIsNone(result)

    def test_app_version_is_2_0_1_and_corrupt_settings_quarantined_and_sanitized(self) -> None:
        self.assertEqual(keyview.APP_VERSION, "2.0.1")
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            corrupt_path = root / "settings.json"
            corrupt_path.write_text("{broken json", encoding="utf-8")
            loaded = keyview.load_settings(corrupt_path)
            self.assertEqual(loaded["selected_keys"], list(keyview.LOST_CASTLE_KEYS))
            self.assertEqual(loaded["y"], 90)
            self.assertEqual(len(list(root.glob("settings.json.corrupt.*.bak"))), 1)

            # UTF-8 BOM + hostile field types must never crash startup
            hostile = root / "hostile.json"
            hostile.write_bytes(
                b"\xef\xbb\xbf"
                + json.dumps(
                    {
                        "x": "bad",
                        "y": None,
                        "selected_keys": None,
                        "game_path": 123,
                        "always_on_top": "yes",
                        "background_opacity": True,
                    }
                ).encode("utf-8")
            )
            cleaned = keyview.load_settings(hostile)
            self.assertIsNone(cleaned["x"])
            self.assertEqual(cleaned["y"], 90)
            self.assertEqual(cleaned["selected_keys"], list(keyview.LOST_CASTLE_KEYS))
            self.assertEqual(cleaned["game_path"], str(keyview.DEFAULT_GAME_EXE))
            self.assertEqual(cleaned["background_opacity"], 0.88)
            with mock.patch.object(keyview, "steam_install_location", return_value=None):
                self.assertIsNone(keyview.resolve_game_exe(123))  # type: ignore[arg-type]

    def test_steam_libraryfolders_vdf_discovery_and_custom_exe_launch(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            steam_root = root / "Steam"
            (steam_root / "steamapps").mkdir(parents=True)
            other_lib = root / "GameDrive" / "SteamLibrary"
            game_dir = other_lib / "steamapps" / "common" / "Lost Castle 2"
            game_dir.mkdir(parents=True)
            game_exe = game_dir / "LostCastle2.exe"
            game_exe.write_bytes(b"game")
            (other_lib / "steamapps" / f"appmanifest_{keyview.STEAM_APP_ID}.acf").write_text(
                '"AppState"\n{\n\t"installdir"\t\t"Lost Castle 2"\n}\n',
                encoding="utf-8",
            )
            vdf = steam_root / "steamapps" / "libraryfolders.vdf"
            escaped = str(other_lib).replace("\\", "\\\\")
            vdf.write_text(
                f'"libraryfolders"\n{{\n\t"1"\n\t{{\n\t\t"path"\t\t"{escaped}"\n\t}}\n}}\n',
                encoding="utf-8",
            )
            libs = keyview.parse_steam_library_folders(vdf)
            self.assertEqual(libs, [other_lib])
            found = keyview.steam_library_game_dirs(steam_root)
            self.assertEqual(found, [game_dir])

            # Custom non-Steam path launches directly via Popen instead of steam://
            custom_dir = root / "CustomLC2"
            custom_dir.mkdir()
            custom_exe = custom_dir / "LostCastle2.exe"
            custom_exe.write_bytes(b"custom")
            app = keyview.KeyViewApp.__new__(keyview.KeyViewApp)
            app.game_process_id = None
            app.before_game_launch = None
            app.settings = {"game_path": str(custom_exe)}
            app.canvas = mock.Mock()
            app.running_text = 1
            with mock.patch.object(keyview, "steam_install_location", return_value=game_dir), mock.patch.object(
                keyview, "steam_library_game_dirs", return_value=[game_dir]
            ), mock.patch.object(keyview.os, "startfile") as startfile, mock.patch.object(
                keyview.subprocess, "Popen"
            ) as popen:
                keyview.KeyViewApp.launch_game(app)
            startfile.assert_not_called()
            popen.assert_called_once_with([str(custom_exe.resolve())], cwd=str(custom_dir.resolve()))

    def test_hidden_overlay_blocks_bare_f8_to_f11_while_allowing_chord_and_visible_polling(self) -> None:
        self.assertFalse(keyview.should_poll_overlay_hotkey("F8", overlay_visible=False, hotkey_spec="F8"))
        self.assertFalse(keyview.should_poll_overlay_hotkey("F10", overlay_visible=False, hotkey_spec="F10"))
        self.assertTrue(keyview.should_poll_overlay_hotkey("F8", overlay_visible=False, hotkey_spec="Ctrl+Alt+F8"))
        self.assertTrue(keyview.should_poll_overlay_hotkey("F10", overlay_visible=True, hotkey_spec="F10"))

        app = keyview.KeyViewApp.__new__(keyview.KeyViewApp)
        app.visible = False
        app.settings = {"overlay_hotkeys": {"F8": "F8", "F9": "F9", "F10": "F10", "F11": "F11"}}
        app.hotkey_state = {"F8": False, "F9": False, "F10": False, "F11": False}
        app.toggle_visible = mock.Mock()
        app.toggle_click_through = mock.Mock()
        app.open_settings = mock.Mock()
        app.toggle_clean_mode = mock.Mock()

        # Pressing bare F10 while overlay is hidden MUST NOT pop up KeyView settings!
        with mock.patch.object(keyview, "is_key_down", side_effect=lambda vk: vk == 0x79):
            app._poll_overlay_hotkeys()
        app.open_settings.assert_not_called()

        # Pressing bare F10 while overlay is visible opens settings
        app.visible = True
        with mock.patch.object(keyview, "is_key_down", side_effect=lambda vk: vk == 0x79):
            app._poll_overlay_hotkeys()
        app.open_settings.assert_called_once()

    def test_xinput_falls_back_to_slots_1_through_3(self) -> None:
        class SlotTwoXInput:
            @staticmethod
            def XInputGetState(index: int, pointer: object) -> int:
                if index != 2:
                    return 1167  # ERROR_DEVICE_NOT_CONNECTED
                state = pointer._obj
                state.gamepad.buttons = keyview.XINPUT_BUTTONS["PAD_X"]
                return 0

        with mock.patch.object(keyview, "XINPUT", SlotTwoXInput()):
            connected, active = keyview.read_gamepad_state()
        self.assertTrue(connected)
        self.assertTrue(active["PAD_X"])
        self.assertFalse(active["PAD_A"])

    def test_ensure_runtime_asks_confirmation_before_replacing_existing_bepinex(self) -> None:
        root = mock.Mock()
        runtime = mock.Mock()
        runtime.status.return_value = mock.Mock(ready=False, state="conflict", detail="old bepinex")
        runtime.needs_framework_update.return_value = True
        exporter = mock.Mock()

        with mock.patch.object(keyview.messagebox, "askyesno", return_value=False) as ask:
            ok = keyview.ensure_runtime_for_action(root, runtime, exporter)
        self.assertFalse(ok)
        ask.assert_called_once()
        runtime.install.assert_not_called()

    def test_single_instance_focuses_existing_window_and_crash_log_writes_cleanly(self) -> None:
        with mock.patch.object(keyview.kernel32, "CreateMutexW", return_value=77), mock.patch.object(
            keyview.ctypes, "get_last_error", return_value=183
        ), mock.patch.object(
            keyview, "_focus_existing_toolbox_window", return_value=True
        ) as focus, mock.patch.object(
            keyview.user32, "MessageBoxW"
        ) as msgbox, mock.patch.object(
            keyview.kernel32, "CloseHandle"
        ) as close_handle:
            self.assertIsNone(keyview.ensure_single_instance())
        focus.assert_called_once()
        msgbox.assert_not_called()
        close_handle.assert_called_once_with(77)

        with tempfile.TemporaryDirectory() as temp_dir:
            log_path = keyview._write_startup_crash_log(RuntimeError("boom"), "Traceback...", Path(temp_dir))
            self.assertIsNotNone(log_path)
            assert log_path is not None
            text = log_path.read_text(encoding="utf-8")
            self.assertIn(keyview.APP_VERSION, text)
            self.assertIn("RuntimeError: boom", text)

    def test_p2_3_load_settings_handles_non_finite_json_floats_without_overflow(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            settings_path = Path(temp_dir) / "settings.json"
            settings_path.write_text(
                '{"toolbox_width": 1e999, "toolbox_height": -1e999, "toolbox_ui_scale": 1e999, "x": 1e999, "y": -1e999, "ui_scale": 1e999}',
                encoding="utf-8",
            )
            loaded = keyview.load_settings(settings_path)
            self.assertEqual(loaded["toolbox_width"], keyview.DEFAULT_TOOLBOX_WIDTH)
            self.assertEqual(loaded["toolbox_height"], keyview.DEFAULT_TOOLBOX_HEIGHT)
            self.assertEqual(loaded["toolbox_ui_scale"], keyview.DEFAULT_TOOLBOX_UI_SCALE)
            self.assertIsNone(loaded["x"])
            self.assertEqual(loaded["y"], 90)
            self.assertEqual(loaded["ui_scale"], 1.0)

    def test_p2_4_settings_dialog_drag_uses_native_absolute_move_for_negative_coords(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            missing_settings = Path(temp_dir) / "settings.json"
            root = keyview.tk.Tk()
            root.withdraw()
            app = None
            try:
                with mock.patch.object(keyview, "CONFIG_FILE", missing_settings), mock.patch.object(
                    keyview, "LEGACY_CONFIG_FILE", Path(temp_dir) / "legacy.json"
                ):
                    app = keyview.KeyViewApp(root, demo=True)
                    app.open_settings()
                    self.assertIsNotNone(app.settings_window)
                    assert app.settings_window is not None
                    shell = app.settings_window.winfo_children()[0]
                    header = shell.winfo_children()[0]

                    app.settings_window.update()
                    with mock.patch.object(keyview, "move_tk_window_no_activate", return_value=True) as native_move:
                        with mock.patch.object(app.settings_window, "winfo_x", return_value=-100), mock.patch.object(
                            app.settings_window, "winfo_y", return_value=-40
                        ), mock.patch.object(app.settings_window, "geometry") as tk_geom:
                            header.event_generate("<ButtonPress-1>", x=150, y=50)
                            header.event_generate("<B1-Motion>", x=10, y=10)
                            app.settings_window.update()
                    native_move.assert_called_with(app.settings_window, -240, -80)
                    tk_geom.assert_not_called()
                    app._close_settings()
            finally:
                if app is not None:
                    try:
                        app.shutdown()
                    except Exception:
                        pass
                try:
                    root.destroy()
                except Exception:
                    pass

    def test_is_any_game_process_running_fails_closed_and_wired_into_game_features(self) -> None:
        with mock.patch.object(keyview.kernel32, "CreateToolhelp32Snapshot", return_value=0):
            self.assertIsNone(keyview.is_any_game_process_running())
        main_source = inspect.getsource(keyview.main)
        self.assertIn("game_running_provider=is_any_game_process_running", main_source)


if __name__ == "__main__":
    unittest.main()
