import contextlib
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

import capture_control as capture


class ValidationTests(unittest.TestCase):
    def test_duration_has_strict_limits(self):
        for value in (5, "10", 60):
            self.assertEqual(capture._seconds(value), int(value))
        for value in (True, False, 0, 4, 61, "1e1", "10.0", "10; id", "10\n", " 10", "-1", None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                capture._seconds(value)

    def test_target_is_fixed(self):
        for value in ("screen", "region"):
            self.assertEqual(capture._target(value), value)
        for value in ("all", "portal", "DP-1", "screen; id", "region\n", "--help", ""):
            with self.subTest(value=value), self.assertRaises(ValueError):
                capture._target(value)

    def test_dispatch_supports_only_documented_forms(self):
        control = Mock()
        capture.dispatch(["record"], control)
        control.record.assert_called_once_with(10, "screen")
        control.reset_mock()
        capture.dispatch(["record", "region"], control)
        control.record.assert_called_once_with(10, "region")
        control.reset_mock()
        capture.dispatch(["record", "60", "screen"], control)
        control.record.assert_called_once_with(60, "screen")
        capture.dispatch(["screenshot", "region"], control)
        control.screenshot.assert_called_once_with("region")
        for arguments in ([], ["stop"], ["record", "61"], ["record", "5", "screen", "extra"], ["status", "extra"], ["screenshot", "screen", "extra"]):
            with self.subTest(arguments=arguments), self.assertRaises(ValueError):
                capture.dispatch(arguments, control)


class CaptureTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.home = Path(self.temporary.name)
        self.control = capture.CaptureControl(self.home)
        self.binaries = patch("capture_control._binary", side_effect=lambda name: "/usr/bin/" + name)
        self.binaries.start()

    def tearDown(self):
        self.binaries.stop()
        self.temporary.cleanup()

    def record_process(self, arguments, **options):
        self.arguments = arguments
        self.options = options
        Path(arguments[arguments.index("-o") + 1]).write_bytes(b"mock local video")
        process = Mock(pid=123456)
        process.wait.return_value = 124
        process.poll.return_value = None
        return process

    def screenshot_process(self, arguments, **options):
        self.arguments = arguments
        self.options = options
        directory = Path(arguments[arguments.index("--directory") + 1])
        (directory / "screenshot.png").write_bytes(b"mock local screenshot")
        return subprocess.CompletedProcess(arguments, 0, "ok", "")

    def test_screenshot_uses_native_file_only_override(self):
        with patch("capture_control.subprocess.run", side_effect=self.screenshot_process) as run:
            result = self.control.screenshot()
        self.assertEqual(result["state"], "saved")
        self.assertTrue(result["local_only"])
        self.assertEqual(self.arguments[:3], ["/usr/bin/noctalia", "msg", "screenshot-fullscreen"])
        for flag in ("--save-to-file", "--no-copy-to-clipboard", "--no-pipe-to-command", "--no-annotate", "--no-remember-last-region"):
            self.assertIn(flag, self.arguments)
        self.assertNotIn("--pipe-command", self.arguments)
        self.assertNotIn("shell", self.options)
        self.assertEqual(self.options["timeout"], 10)
        self.assertEqual(Path(result["path"]).stat().st_mode & 0o777, 0o600)
        self.assertEqual(Path(result["path"]).parent.stat().st_mode & 0o777, 0o700)
        run.assert_called_once()

    def test_region_screenshot_uses_native_picker_not_recorder_or_slurp(self):
        with patch("capture_control.subprocess.run", side_effect=self.screenshot_process), patch("capture_control.subprocess.Popen") as spawn:
            result = self.control.screenshot("region")
        self.assertEqual(result["target"], "region")
        self.assertEqual(self.arguments[2], "screenshot-region")
        spawn.assert_not_called()

    def test_unfinished_picker_never_claims_saved(self):
        completed = subprocess.CompletedProcess([], 0, "ok", "")
        with patch("capture_control.subprocess.run", return_value=completed), patch("capture_control.time.monotonic", side_effect=[0, 31]):
            result = self.control.screenshot("region")
        self.assertEqual(result["state"], "pending")
        self.assertIn("picker", result["notice"])
        self.assertFalse(Path(result["path"]).exists())

    def test_native_screenshot_error_propagates(self):
        completed = subprocess.CompletedProcess([], 1, "", "Capture unavailable")
        with patch("capture_control.subprocess.run", return_value=completed), self.assertRaisesRegex(RuntimeError, "Capture unavailable"):
            self.control.screenshot()

    def test_recording_has_independent_timer_and_no_audio(self):
        with patch("capture_control.subprocess.Popen", side_effect=self.record_process) as spawn, patch("capture_control.os.killpg") as kill:
            result = self.control.record(10)
        self.assertEqual(self.arguments[:5], ["/usr/bin/timeout", "--signal=INT", "--kill-after=3s", "10s", "/usr/bin/gpu-screen-recorder"])
        self.assertEqual(self.arguments[5:7], ["-w", "screen"])
        self.assertNotIn("-a", self.arguments)
        self.assertNotIn("-sc", self.arguments)
        self.assertNotIn("-p", self.arguments)
        self.assertNotIn("-r", self.arguments)
        self.assertNotIn("shell", self.options)
        self.assertTrue(self.options["start_new_session"])
        self.assertEqual(len(self.options["pass_fds"]), 1)
        self.assertEqual(result["state"], "saved")
        self.assertFalse(result["audio"])
        self.assertTrue(result["path"].endswith("recording.mkv"))
        self.assertEqual(Path(result["path"]).stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.control.state_path.stat().st_mode & 0o777, 0o600)
        spawn.assert_called_once()
        kill.assert_not_called()

    def test_recording_seconds_bound_timer(self):
        for duration in (5, 60):
            with self.subTest(duration=duration), patch("capture_control.subprocess.Popen", side_effect=self.record_process):
                self.control.record(duration)
                self.assertEqual(self.arguments[3], str(duration) + "s")

    def test_missing_region_selector_fails_without_recording(self):
        def binary(name):
            if name == "slurp":
                raise RuntimeError("missing")
            return "/usr/bin/" + name
        with patch("capture_control._binary", side_effect=binary), patch("capture_control.subprocess.Popen") as spawn, self.assertRaisesRegex(RuntimeError, "requires slurp"):
            self.control.record(5, "region")
        spawn.assert_not_called()

    def test_region_selection_is_bounded_and_geometry_stays_one_argument(self):
        completed = subprocess.CompletedProcess([], 0, "640x480+-1920+20\n", "")
        with patch("capture_control.subprocess.run", return_value=completed) as run, patch("capture_control.subprocess.Popen", side_effect=self.record_process):
            result = self.control.record(15, "region")
        self.assertEqual(result["target"], "region")
        self.assertEqual(self.arguments[self.arguments.index("-region") + 1], "640x480+-1920+20")
        self.assertEqual(run.call_args.kwargs["timeout"], 45)
        self.assertEqual(run.call_args.args[0], ["/usr/bin/slurp", "-f", "%wx%h+%x+%y"])

    def test_invalid_or_cancelled_region_never_launches_recorder(self):
        for value in ("0x480+0+0", "640x480+0+0;id", "99999x2+0+0", "1x1+0+0\n1x1+0+0", "", "640x480+nan+0"):
            completed = subprocess.CompletedProcess([], 0, value, "")
            with self.subTest(value=value), patch("capture_control.subprocess.run", return_value=completed), patch("capture_control.subprocess.Popen") as spawn, self.assertRaises(RuntimeError):
                self.control.record(10, "region")
            spawn.assert_not_called()
        with patch("capture_control.subprocess.run", return_value=subprocess.CompletedProcess([], 1, "", "")), patch("capture_control.subprocess.Popen") as spawn, self.assertRaisesRegex(RuntimeError, "cancelled"):
            self.control.record(10, "region")
        spawn.assert_not_called()

    def test_existing_own_recording_is_not_stopped(self):
        with self.control._record_lock(), patch("capture_control.subprocess.Popen") as spawn, patch("capture_control.os.killpg") as kill:
            self.assertTrue(self.control.status()["recording"])
            with self.assertRaisesRegex(RuntimeError, "already active"):
                self.control.record(10)
        spawn.assert_not_called()
        kill.assert_not_called()

    def test_status_never_inspects_or_stops_unrelated_recorders(self):
        with patch("capture_control.subprocess.run") as run, patch("capture_control.subprocess.Popen") as spawn, patch("capture_control.os.killpg") as kill:
            result = self.control.status()
        self.assertFalse(result["recording"])
        self.assertEqual(result["scope"], "JARVIS-owned recordings only")
        run.assert_not_called()
        spawn.assert_not_called()
        kill.assert_not_called()
        self.assertFalse(self.control.state_directory.exists())

    def test_timeout_cleanup_signals_only_new_child_process_group(self):
        process = Mock(pid=123456)
        process.poll.return_value = None
        process.wait.side_effect = [subprocess.TimeoutExpired("owned", 18), subprocess.TimeoutExpired("owned", 3), -9]
        with patch("capture_control.subprocess.Popen", return_value=process), patch("capture_control.os.killpg") as kill, self.assertRaises(subprocess.TimeoutExpired):
            self.control.record(10)
        self.assertEqual(kill.call_args_list[0].args, (123456, signal.SIGINT))
        self.assertEqual(kill.call_args_list[1].args, (123456, signal.SIGKILL))
        self.assertEqual(capture._read_json(self.control.state_path)["state"], "error")

    def test_already_reaped_child_is_not_signalled(self):
        process = Mock(pid=123456)
        process.poll.return_value = 0
        process.wait.side_effect = KeyboardInterrupt()
        with patch("capture_control.subprocess.Popen", return_value=process), patch("capture_control.os.killpg") as kill, self.assertRaises(KeyboardInterrupt):
            self.control.record(10)
        kill.assert_not_called()

    def test_cancellation_signals_stop_only_owned_group_and_restore_handlers(self):
        for cancellation in (signal.SIGTERM, signal.SIGINT):
            handlers = {}
            waits = []
            process = Mock(pid=123456)
            process.poll.return_value = None
            def register(signum, handler):
                handlers[signum] = handler
            def wait(**options):
                waits.append(options)
                if len(waits) == 1:
                    handlers[cancellation](cancellation, None)
                return 0
            process.wait.side_effect = wait
            with self.subTest(cancellation=cancellation), patch("capture_control.signal.signal", side_effect=register), patch("capture_control.signal.getsignal", return_value=signal.SIG_DFL), patch("capture_control.subprocess.Popen", return_value=process), patch("capture_control.os.killpg") as kill, self.assertRaisesRegex(capture.CaptureCancelled, "cancelled"):
                self.control.record(10)
            kill.assert_called_once_with(123456, signal.SIGINT)
            self.assertEqual(handlers[signal.SIGTERM], signal.SIG_DFL)
            self.assertEqual(handlers[signal.SIGINT], signal.SIG_DFL)
            self.assertEqual(capture._read_json(self.control.state_path)["state"], "error")

    def test_spawn_failure_restores_handlers_without_signalling_anything(self):
        with patch("capture_control.signal.signal") as register, patch("capture_control.signal.getsignal", return_value=signal.SIG_DFL), patch("capture_control.subprocess.Popen", side_effect=OSError("spawn failed")), patch("capture_control.os.killpg") as kill, self.assertRaises(OSError):
            self.control.record(10)
        self.assertEqual(register.call_args_list[-2].args, (signal.SIGINT, signal.SIG_DFL))
        self.assertEqual(register.call_args_list[-1].args, (signal.SIGTERM, signal.SIG_DFL))
        kill.assert_not_called()

    def test_no_output_or_hard_kill_is_never_success(self):
        for returncode in (0, 124, 137, 1):
            process = Mock(pid=123456)
            process.wait.return_value = returncode
            with self.subTest(returncode=returncode), patch("capture_control.subprocess.Popen", return_value=process), self.assertRaises(RuntimeError):
                self.control.record(5)

    def test_partial_output_on_recorder_error_does_not_claim_saved(self):
        def failed(arguments, **options):
            process = self.record_process(arguments, **options)
            process.wait.return_value = 137
            return process
        with patch("capture_control.subprocess.Popen", side_effect=failed), self.assertRaises(RuntimeError):
            self.control.record(5)
        self.assertEqual(capture._read_json(self.control.state_path)["state"], "error")

    def test_capture_directories_and_files_reject_symlinks(self):
        real = self.home / "real"
        real.mkdir()
        link = self.home / "link"
        link.symlink_to(real, target_is_directory=True)
        with self.assertRaises(RuntimeError):
            capture._private_directory(link)
        actual_file = real / "file"
        actual_file.write_text("test")
        file_link = self.home / "file-link"
        file_link.symlink_to(actual_file)
        self.assertFalse(capture._saved_file(file_link))

    def test_stale_recording_state_is_not_reported_active(self):
        capture._private_directory(self.control.state_directory)
        capture._write_json(self.control.state_path, {"state": "recording", "path": "/old/path"})
        result = self.control.status()
        self.assertFalse(result["recording"])
        self.assertEqual(result["last_recording"]["state"], "finished_unverified")

    def test_main_prints_only_machine_readable_error(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), patch("capture_control.dispatch", side_effect=RuntimeError("not available")):
            code = capture.main(["record"])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(output.getvalue()), {"ok": False, "error": "not available", "local_only": True})


if __name__ == "__main__":
    unittest.main()
