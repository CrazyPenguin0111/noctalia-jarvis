import io
import json
import os
from pathlib import Path
import socket
import struct
import tempfile
import tomllib
import unittest
from unittest.mock import MagicMock, patch

import runtime_control as runtime


def snapshot(phase="idle", pid=123, verified=True):
    return {"ok": True, "pid": pid, "phase": phase, "backend_verified": verified,
            "busy": phase not in {"idle", "error"} if verified else None}


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.control = runtime.RuntimeControl(self.directory, self.directory)

    def files(self):
        for name in runtime.ENTRY_FILES:
            (self.directory / name).write_text("return {}\n")

    def test_status_uses_fixed_service_and_no_write_command(self):
        output = "LoadState=loaded\nActiveState=active\nSubState=running\nMainPID=123\n"
        with patch.object(self.control, "_run", return_value=output) as command, patch.object(self.control, "_backend", return_value={"phase": "idle", "pending": None}):
            result = self.control.status()
        self.assertFalse(result["busy"])
        self.assertTrue(result["backend_verified"])
        self.assertEqual(command.call_args.args[0], ["/usr/bin/systemctl", "--user", "--no-ask-password", "show", "--no-pager", "--property=LoadState,ActiveState,SubState,MainPID", runtime.SERVICE])

    def test_inactive_service_is_safe_without_socket(self):
        with patch.object(self.control, "_service", return_value={"active": "inactive", "substate": "dead", "pid": 0}), patch.object(self.control, "_backend") as backend:
            self.assertFalse(self.control.status()["busy"])
        backend.assert_not_called()

    def test_missing_backend_fails_closed(self):
        with patch.object(self.control, "_service", return_value={"active": "active", "substate": "running", "pid": 123}), patch.object(self.control, "_backend", side_effect=OSError):
            self.assertIsNone(self.control.status()["busy"])

    def test_pending_approval_is_busy_even_if_phase_idle(self):
        with patch.object(self.control, "_service", return_value={"active": "active", "substate": "running", "pid": 123}), patch.object(self.control, "_backend", return_value={"phase": "idle", "pending": {}}):
            self.assertTrue(self.control.status()["busy"])

    def test_backend_peer_identity_checked_before_send(self):
        for process, owner in [(999, os.getuid()), (123, os.getuid() + 1)]:
            connection = MagicMock()
            connection.__enter__.return_value = connection
            connection.getsockopt.return_value = struct.pack("3i", process, owner, 0)
            with patch.object(socket, "socket", return_value=connection), self.assertRaises(RuntimeError):
                self.control._backend(123)
            connection.sendall.assert_not_called()

    def test_backend_reads_fresh_status_only(self):
        connection = MagicMock()
        connection.__enter__.return_value = connection
        connection.getsockopt.return_value = struct.pack("3i", 123, os.getuid(), 0)
        connection.makefile.return_value = io.BytesIO(b'{"phase":"idle"}\n')
        with patch.object(socket, "socket", return_value=connection):
            self.assertEqual(self.control._backend(123), {"phase": "idle"})
        connection.sendall.assert_called_once_with(b'{"command":"status","text":""}\n')

    def test_backend_rejects_missing_newline_and_invalid_phase(self):
        for payload in [b'{"phase":"idle"}', b'{"phase":"surprise"}\n', b'[]\n']:
            connection = MagicMock()
            connection.__enter__.return_value = connection
            connection.getsockopt.return_value = struct.pack("3i", 123, os.getuid(), 0)
            connection.makefile.return_value = io.BytesIO(payload)
            with patch.object(socket, "socket", return_value=connection), self.assertRaises(RuntimeError):
                self.control._backend(123)

    def test_busy_and_unknown_restart_and_reload_require_confirmation(self):
        for action in ["restart", "reload"]:
            for current in [snapshot("thinking"), snapshot(verified=False)]:
                with patch.object(self.control, "status", return_value=current), patch.object(self.control, "_run") as command:
                    result = getattr(self.control, action)()
                self.assertTrue(result["requires_confirmation"])
                command.assert_not_called()

    def test_idle_restart_verifies_different_pid_and_ready_backend(self):
        with patch.object(self.control, "status", side_effect=[snapshot(), snapshot(pid=456)]), patch.object(self.control, "_run") as command:
            result = self.control.restart()
        self.assertEqual(result["state"], "ready")
        command.assert_called_once_with(["/usr/bin/systemctl", "--user", "--no-ask-password", "restart", runtime.SERVICE], timeout=25)

    def test_busy_restart_requires_explicit_flag(self):
        with patch.object(self.control, "status", side_effect=[snapshot("working"), snapshot(pid=456)]), patch.object(self.control, "_run"):
            self.assertEqual(self.control.restart(confirm_busy=True)["state"], "ready")

    def test_same_pid_does_not_falsely_confirm_restart(self):
        with patch.object(self.control, "status", return_value=snapshot()), patch.object(self.control, "_run"), patch.object(runtime.time, "monotonic", side_effect=[0, 9]):
            result = self.control.restart()
        self.assertFalse(result["ok"])
        self.assertEqual(result["state"], "unverified")

    def test_deferred_restart_queues_only_fixed_target(self):
        with patch.object(self.control, "status", return_value=snapshot("working")), patch.object(self.control, "_run") as command:
            result = self.control.restart(confirm_busy=True, defer=True)
        self.assertEqual(result["state"], "queued")
        self.assertRegex(result["unit"], r"^noctalia-jarvis-restart-[0-9a-f]{32}\.timer$")
        arguments = command.call_args.args[0]
        self.assertEqual(arguments[:5], ["/usr/bin/systemd-run", "--user", "--no-ask-password", "--quiet", "--collect"])
        self.assertIn("--on-active=3s", arguments)
        self.assertEqual(arguments[-6:], ["--", "/usr/bin/systemctl", "--user", "--no-ask-password", "restart", runtime.SERVICE])

    def test_reload_preserves_every_file_content_inode_and_mtime(self):
        self.files()
        before = {name: ((self.directory / name).read_bytes(), (self.directory / name).stat()) for name in runtime.ENTRY_FILES}
        with patch.object(self.control, "status", return_value=snapshot()), patch.object(self.control, "_run", return_value="eugene/jarvis [local] 1.9.0 enabled requires python3\n") as command:
            result = self.control.reload()
        self.assertEqual(result["state"], "requested")
        self.assertEqual(result["scope"], "eugene/jarvis")
        self.assertEqual(command.call_args.args[0][-3:], ["msg", "plugins", "list"])
        for name, (content, info) in before.items():
            self.assertEqual((self.directory / name).read_bytes(), content)
            after = (self.directory / name).stat()
            self.assertEqual((info.st_ino, info.st_mtime_ns, info.st_size), (after.st_ino, after.st_mtime_ns, after.st_size))

    def test_reload_rejects_disabled_or_nonlocal_plugin(self):
        for listing in ["eugene/jarvis [local] 1.9.0 disabled", "eugene/jarvis [community] 1.9.0 enabled", ""]:
            with patch.object(self.control, "status", return_value=snapshot()), patch.object(self.control, "_run", return_value=listing), self.assertRaises(RuntimeError):
                self.control.reload()

    def test_reload_rejects_symlink_entry(self):
        self.files()
        entry = self.directory / runtime.ENTRY_FILES[0]
        entry.unlink()
        entry.symlink_to(self.directory / runtime.ENTRY_FILES[1])
        with patch.object(self.control, "status", return_value=snapshot()), patch.object(self.control, "_run", return_value="eugene/jarvis [local] 1.9.0 enabled"), self.assertRaises(OSError):
            self.control.reload()

    def test_reload_rejects_group_writable_entry_before_write_open(self):
        self.files()
        entry = self.directory / runtime.ENTRY_FILES[-1]
        entry.chmod(0o664)
        with patch.object(self.control, "status", return_value=snapshot()), patch.object(self.control, "_run", return_value="eugene/jarvis [local] 1.9.0 enabled"), patch.object(runtime.os, "open", wraps=os.open) as opened, self.assertRaises(RuntimeError):
            self.control.reload()
        self.assertTrue(all(call.args[1] & os.O_WRONLY == 0 for call in opened.call_args_list))

    def test_reload_file_list_matches_manifest_and_settings_last(self):
        manifest = tomllib.loads((Path(runtime.__file__).parent / "plugin.toml").read_text())
        entries = {item["entry"] for category in ["service", "desktop_widget", "layer", "panel", "widget"] for item in manifest.get(category, [])}
        self.assertEqual(set(runtime.ENTRY_FILES), entries)
        self.assertEqual(runtime.ENTRY_FILES[-1], "settings.luau")

    def test_invalid_arguments_never_construct_control(self):
        for arguments in [[], ["stop"], ["status", "--confirm-busy"], ["reload", "--defer"], ["restart", "anything"], ["restart", "--defer", "--defer"], ["restart", ";reboot"]]:
            with patch.object(runtime, "RuntimeControl") as constructor, self.assertRaises(ValueError):
                runtime.dispatch(arguments)
            constructor.assert_not_called()

    def test_dispatch_passes_only_boolean_flags(self):
        control = MagicMock()
        runtime.dispatch(["restart", "--confirm-busy", "--defer"], control)
        control.restart.assert_called_once_with(confirm_busy=True, defer=True)
        runtime.dispatch(["reload", "--confirm-busy"], control)
        control.reload.assert_called_once_with(confirm_busy=True)

    def test_command_failure_returns_json_without_raw_command_output(self):
        with patch.object(runtime, "dispatch", side_effect=RuntimeError("Safe error")), patch("sys.stdout", new_callable=io.StringIO) as output:
            self.assertEqual(runtime.main(["restart"]), 1)
        self.assertEqual(json.loads(output.getvalue()), {"ok": False, "error": "Safe error"})


if __name__ == "__main__":
    unittest.main()
