import contextlib
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import schedule_control as schedule


NOW = datetime(2026, 12, 20, 12, 0, 0, tzinfo=timezone.utc)


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.home = Path(self.temporary.name)
        self.runner = patch("schedule_control.subprocess.run", return_value=subprocess.CompletedProcess([], 0, "", "")).start()
        self.addCleanup(patch.stopall)
        self.clock = patch("schedule_control._now", return_value=NOW).start()
        patch("schedule_control.os.access", return_value=True).start()
        self.control = schedule.ScheduleControl(self.home)
        self.notification_wait = patch.object(self.control, "_wait_for_notifications").start()

    def timer(self, seconds=60, label="Tea"):
        return self.control.timer(seconds, label)["job"]

    def calls(self):
        return [call.args[0] for call in self.runner.call_args_list]

    def notifications(self):
        return [arguments for arguments in self.calls() if arguments[0] == "/usr/bin/notify-send"]

    def expired(self, job):
        self.clock.return_value = schedule._instant(job["due_at"]) + timedelta(seconds=1)

    def test_timer_persists_private_units_and_requires_activation(self):
        job = self.timer()
        self.assertEqual(job["status"], "scheduled")
        self.assertEqual(job["due_at"], (NOW + timedelta(seconds=60)).isoformat())
        self.assertEqual(self.control.state_directory.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.control._path(job["id"]).stat().st_mode & 0o777, 0o600)
        for path, content in self.control._units(job).items():
            self.assertEqual(path.read_text(), content)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual([arguments[3] for arguments in self.calls()], ["daemon-reload", "enable", "is-active"])
        self.assertIn("--now", self.calls()[1])
        self.assertIn("--quiet", self.calls()[2])
        self.assertFalse(self.notifications())

    def test_timer_boundaries(self):
        for seconds in (1, schedule.MAX_SECONDS, "90"):
            with self.subTest(seconds=seconds):
                self.assertEqual(self.timer(seconds)["kind"], "timer")
        for seconds in (0, -1, schedule.MAX_SECONDS + 1, True, "1.5", "1;echo", " 1", None, float("nan")):
            with self.subTest(seconds=seconds), self.assertRaises(ValueError):
                self.control.timer(seconds, "Test")

    def test_labels_are_bounded_without_control_characters(self):
        for label in ("", "  ", "a" * 161, "line\nbreak", "line\rbreak", "nul\0", "tab\t", "hidden\u202e", None):
            with self.subTest(label=label), self.assertRaises(ValueError):
                self.control.timer(60, label)
        self.assertEqual(self.timer(label="  Café reminder  ")["label"], "Café reminder")
        self.assertEqual(len(self.timer(label="a" * 160)["label"]), 160)

    def test_user_label_never_enters_unit_content(self):
        label = '$(touch nope); %n "quoted" $HOME <b>private</b>'
        job = self.timer(label=label)
        for content in self.control._units(job).values():
            self.assertNotIn(label, content)
            self.assertNotIn("touch nope", content)
        service = next(content for path, content in self.control._units(job).items() if path.suffix == ".service")
        self.assertIn("ExecStart=:/usr/bin/python3 -I ", service)
        self.assertIn(" fire " + job["id"], service)
        self.assertNotIn("sh -c", service)

    def test_alarm_offset_converts_to_utc(self):
        job = self.control.alarm("2026-12-21T08:30-05:00", "Morning")["job"]
        self.assertEqual(job["due_at"], "2026-12-21T13:30:00+00:00")
        timer = next(content for path, content in self.control._units(job).items() if path.suffix == ".timer")
        self.assertIn("OnCalendar=2026-12-21 13:30:00 UTC", timer)
        self.assertIn("Persistent=true", timer)
        self.assertIn("WakeSystem=false", timer)
        self.assertIn("AccuracySec=1s", timer)

    def test_alarm_requires_valid_explicit_offset_and_future(self):
        for value in ("tomorrow", "2026-12-21", "2026-12-21T08:00", "2026-12-21T08:00 EST",
                      "2026-12-21T08:00:00+25:00", "2026-02-30T08:00Z", NOW.isoformat(),
                      "2026-12-20T11:59:59.900000Z", "2040-12-21T08:00:00Z", None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.control.alarm(value, "Test")
        self.assertFalse(self.calls())

    def test_fractional_future_is_rounded_up_never_early(self):
        job = self.control.alarm("2026-12-20T12:00:00.100000Z", "Soon")["job"]
        self.assertEqual(job["due_at"], "2026-12-20T12:00:01+00:00")

    def test_missing_local_program_rejected_without_units(self):
        with patch("schedule_control.os.access", return_value=False), self.assertRaises(RuntimeError):
            self.timer()
        self.assertEqual(self.control.list()["jobs"], [])
        self.assertFalse(self.calls())

    def test_activation_or_active_check_failure_never_reports_scheduled(self):
        for failed_command in ("daemon-reload", "enable", "is-active"):
            with self.subTest(command=failed_command):
                def command(arguments, **options):
                    return subprocess.CompletedProcess(arguments, 1 if arguments[3] == failed_command else 0, "", "Not active")
                self.runner.side_effect = command
                with self.assertRaises(RuntimeError):
                    self.timer()
                jobs = self.control.list()["jobs"]
                self.assertTrue(all(job["status"] == "failed" for job in jobs))
        self.assertFalse(self.notifications())

    def test_activation_timeout_is_failure(self):
        self.runner.side_effect = subprocess.TimeoutExpired("systemctl", 10)
        with self.assertRaises(RuntimeError):
            self.timer()
        self.assertEqual(self.control.list()["jobs"][0]["status"], "failed")

    def test_successful_units_survive_new_helper_instance(self):
        job = self.timer()
        restarted = schedule.ScheduleControl(self.home)
        self.assertEqual(restarted.list()["jobs"][0], job)

    def test_list_is_metadata_only_and_does_not_claim_current_systemd_state(self):
        self.timer()
        self.runner.reset_mock()
        result = self.control.list()
        self.assertFalse(result["systemd_status_checked"])
        self.assertIn("external changes", result["notice"])
        self.runner.assert_not_called()

    def test_cancel_scopes_cleanup_to_own_units_and_is_idempotent(self):
        job = self.timer()
        unrelated = self.control.unit_directory / "unrelated.service"
        unrelated.write_text("Leave alone")
        self.runner.reset_mock()
        result = self.control.cancel(job["id"])
        self.assertEqual(result["job"]["status"], "cancelled")
        self.assertEqual(result["warning"], "")
        self.assertEqual(unrelated.read_text(), "Leave alone")
        self.assertFalse(any(path.exists() for path in self.control._units(job)))
        for arguments in self.calls():
            if arguments[3] != "daemon-reload":
                self.assertEqual(arguments[-1], schedule.PREFIX + job["id"] + ".timer")
        self.runner.reset_mock()
        self.control.cancel(job["id"])
        self.runner.assert_not_called()

    def test_failed_cancel_cleanup_still_blocks_fire_and_reports_warning(self):
        job = self.timer()
        self.runner.return_value = subprocess.CompletedProcess([], 1, "", "No bus")
        result = self.control.cancel(job["id"])
        self.assertTrue(result["ok"])
        self.assertTrue(result["warning"])
        self.expired(job)
        self.runner.reset_mock()
        self.assertFalse(self.control.fire(job["id"])["fired"])
        self.runner.assert_not_called()

    def test_invalid_and_unknown_ids_never_control_systemd(self):
        for identifier in ("../other", "--all", "abcd", "A" * 12, "0" * 12, None):
            with self.subTest(identifier=identifier), self.assertRaises(ValueError):
                self.control.cancel(identifier)
        self.runner.assert_not_called()

    def test_fire_before_deadline_has_no_effect(self):
        job = self.timer()
        self.runner.reset_mock()
        result = self.control.fire(job["id"])
        self.assertFalse(result["fired"])
        self.assertEqual(result["job"]["status"], "scheduled")
        self.runner.assert_not_called()

    def test_due_fire_notifies_once_and_respects_desktop_sound_policy(self):
        job = self.timer(label='<b>Tea & biscuits</b> "quoted"')
        self.expired(job)
        self.runner.reset_mock()
        result = self.control.fire(job["id"])
        self.assertTrue(result["fired"])
        self.assertEqual(result["job"]["notification"], "submitted")
        arguments = self.notifications()[0]
        self.assertIn("--urgency=normal", arguments)
        self.assertIn("--hint=string:sound-name:alarm-clock-elapsed", arguments)
        self.assertIn("--", arguments)
        self.assertEqual(arguments[-1], "&lt;b&gt;Tea &amp; biscuits&lt;/b&gt; &quot;quoted&quot;")
        self.assertEqual(arguments[-2], "Timer finished")
        self.assertFalse(self.control.fire(job["id"])["fired"])
        self.assertEqual(len(self.notifications()), 1)

    def test_alarm_has_distinct_notification_title(self):
        job = self.control.alarm("2026-12-21T08:00Z", "Morning")["job"]
        self.expired(job)
        self.control.fire(job["id"])
        self.assertEqual(self.notifications()[0][-2], "Alarm")

    def test_notification_readiness_is_checked_before_delivery_claim(self):
        job = self.timer()
        self.expired(job)
        self.notification_wait.side_effect = RuntimeError("Notifications not ready")
        with self.assertRaisesRegex(RuntimeError, "not ready"):
            self.control.fire(job["id"])
        pending = self.control._read(job["id"])
        self.assertEqual(pending["status"], "scheduled")
        self.assertEqual(pending["notification"], "pending")
        self.assertNotIn("attempted_at", pending)
        self.assertFalse(self.notifications())
        self.notification_wait.side_effect = None
        self.assertTrue(self.control.fire(job["id"])["fired"])
        self.assertEqual(len(self.notifications()), 1)

    def test_cancellation_while_waiting_for_notification_server_prevents_delivery(self):
        job = self.timer()
        self.expired(job)
        self.notification_wait.side_effect = lambda: self.control.cancel(job["id"])
        result = self.control.fire(job["id"])
        self.assertFalse(result["fired"])
        self.assertEqual(result["job"]["status"], "cancelled")
        self.assertFalse(self.notifications())

    def test_readiness_probe_is_fixed_bounded_and_retries_absent_owner(self):
        self.runner.side_effect = [subprocess.CompletedProcess([], 0, "b false\n", ""),
                                   subprocess.CompletedProcess([], 0, "b true\n", "")]
        with patch("schedule_control.time.sleep") as sleep, patch("schedule_control.time.monotonic", side_effect=[0, 1]):
            schedule.ScheduleControl._wait_for_notifications(self.control)
        sleep.assert_called_once_with(1)
        expected = ["/usr/bin/busctl", "--user", "--timeout=1s", "call", "org.freedesktop.DBus",
                    "/org/freedesktop/DBus", "org.freedesktop.DBus", "NameHasOwner", "s", "org.freedesktop.Notifications"]
        self.assertEqual(self.calls(), [expected, expected])
        self.assertTrue(all(call.kwargs["timeout"] == 2 for call in self.runner.call_args_list))

    def test_readiness_unavailable_or_malformed_result_expires_without_notification(self):
        for outcome in (subprocess.CompletedProcess([], 1, "", "No bus"),
                        subprocess.CompletedProcess([], 0, "b false", ""),
                        subprocess.CompletedProcess([], 0, "true", ""),
                        subprocess.TimeoutExpired("busctl", 2)):
            with self.subTest(outcome=outcome):
                self.runner.side_effect = outcome if isinstance(outcome, Exception) else None
                self.runner.return_value = outcome
                with patch("schedule_control.time.monotonic", side_effect=[0, 21]), patch("schedule_control.time.sleep") as sleep:
                    with self.assertRaisesRegex(RuntimeError, "remains pending"):
                        schedule.ScheduleControl._wait_for_notifications(self.control)
                sleep.assert_not_called()
        self.assertFalse(self.notifications())

    def test_generated_service_bounds_startup_retry_window(self):
        job = self.timer()
        service = next(content for path, content in self.control._units(job).items() if path.suffix == ".service")
        self.assertIn("StartLimitIntervalSec=300\nStartLimitBurst=5", service)
        self.assertIn("TimeoutStartSec=90", service)
        self.assertIn("Restart=on-failure\nRestartSec=5s", service)

    def test_notification_failure_is_persisted_without_duplicate_retry(self):
        job = self.timer()
        self.expired(job)
        def command(arguments, **options):
            return subprocess.CompletedProcess(arguments, int(arguments[0] == "/usr/bin/notify-send"), "", "Notification server unavailable")
        self.runner.side_effect = command
        result = self.control.fire(job["id"])
        self.assertFalse(result["ok"])
        self.assertEqual(result["job"]["status"], "failed")
        self.assertEqual(result["job"]["notification"], "failed")
        self.assertFalse(self.control.fire(job["id"])["fired"])
        self.assertEqual(len(self.notifications()), 1)

    def test_concurrent_fire_claim_is_idempotent_and_cannot_be_cancelled_mid_delivery(self):
        job = self.timer()
        self.expired(job)
        def command(arguments, **options):
            if arguments[0] == "/usr/bin/notify-send":
                self.assertFalse(self.control.fire(job["id"])["fired"])
                with self.assertRaisesRegex(RuntimeError, "being delivered"):
                    self.control.cancel(job["id"])
            return subprocess.CompletedProcess(arguments, 0, "", "")
        self.runner.side_effect = command
        self.assertTrue(self.control.fire(job["id"])["fired"])
        self.assertEqual(len(self.notifications()), 1)

    def test_arming_fire_waits_for_activation_confirmation(self):
        def command(arguments, **options):
            if arguments[3] == "enable":
                identifier = arguments[-1].removeprefix(schedule.PREFIX).removesuffix(".timer")
                with self.assertRaisesRegex(RuntimeError, "activation"):
                    self.control.fire(identifier)
            return subprocess.CompletedProcess(arguments, 0, "", "")
        self.runner.side_effect = command
        self.assertEqual(self.timer()["status"], "scheduled")
        self.assertFalse(self.notifications())

    def test_cancel_during_activation_cannot_be_overwritten(self):
        def command(arguments, **options):
            if arguments[3] == "enable":
                identifier = arguments[-1].removeprefix(schedule.PREFIX).removesuffix(".timer")
                self.control.cancel(identifier)
            return subprocess.CompletedProcess(arguments, 0, "", "")
        self.runner.side_effect = command
        with self.assertRaisesRegex(RuntimeError, "cancelled"):
            self.timer()
        self.assertEqual(self.control.list()["jobs"][0]["status"], "cancelled")
        self.assertFalse(self.notifications())

    def test_stale_delivery_recovery_requires_confirmed_inactive_own_service(self):
        job = self.timer()
        job.update(status="firing", attempted_at=(NOW - timedelta(seconds=90)).isoformat(), notification="attempted")
        self.control._save(job)
        for state in ("active", "activating", "unknown", ""):
            self.runner.return_value = subprocess.CompletedProcess([], 0, state, "")
            with self.subTest(state=state), self.assertRaises(RuntimeError):
                self.control.cancel(job["id"])
        self.runner.return_value = subprocess.CompletedProcess([], 0, "inactive\n", "")
        result = self.control.cancel(job["id"])
        self.assertEqual(result["job"]["status"], "cancelled")
        self.assertEqual(result["job"]["notification"], "delivery_unknown")
        shows = [arguments for arguments in self.calls() if arguments[3] == "show"]
        self.assertTrue(all(arguments[-1] == schedule.PREFIX + job["id"] + ".service" for arguments in shows))

    def test_symlink_ancestor_and_group_writable_unit_directory_rejected(self):
        other = self.home / "other"
        other.mkdir()
        linked = self.home / "linked"
        linked.symlink_to(other, target_is_directory=True)
        with self.assertRaises(RuntimeError):
            schedule.ScheduleControl(linked)
        self.control.unit_directory.chmod(0o775)
        with self.assertRaisesRegex(RuntimeError, str(self.control.unit_directory)):
            schedule.ScheduleControl(self.home)

    def test_symlink_metadata_never_read_or_replaced(self):
        outside = self.home / "outside.json"
        outside.write_text("Private outside file")
        identifier = "123456789abc"
        self.control._path(identifier).symlink_to(outside)
        with self.assertRaises(OSError):
            self.control.cancel(identifier)
        with self.assertRaises(OSError):
            schedule._write(self.control._path(identifier), "overwrite")
        self.assertEqual(outside.read_text(), "Private outside file")
        self.runner.assert_not_called()

    def test_fifo_and_nonprivate_metadata_rejected(self):
        fifo = self.home / "pipe"
        os.mkfifo(fifo, 0o600)
        with self.assertRaises(RuntimeError):
            schedule._owned_file(fifo)
        job = self.timer()
        self.control._path(job["id"]).chmod(0o644)
        with self.assertRaises(RuntimeError):
            self.control.list()

    def test_symlink_or_foreign_unit_is_not_removed(self):
        for symlink in (True, False):
            with self.subTest(symlink=symlink):
                job = self.timer()
                path = next(iter(self.control._units(job)))
                path.unlink()
                outside = self.home / (job["id"] + ".txt")
                outside.write_text("Foreign data")
                if symlink:
                    path.symlink_to(outside)
                else:
                    path.write_text("[Unit]\nDescription=Someone else's unit\n")
                    path.chmod(0o600)
                self.runner.reset_mock()
                self.assertTrue(self.control.cancel(job["id"])["warning"])
                self.assertTrue(path.exists())
                self.assertEqual(outside.read_text(), "Foreign data")
                self.runner.assert_not_called()

    def test_corrupt_and_mismatched_metadata_is_rejected(self):
        job = self.timer()
        for content in ("not JSON", "[]", json.dumps(dict(job, id="123456789abc"))):
            schedule._write(self.control._path(job["id"]), content)
            with self.assertRaises(RuntimeError):
                self.control.cancel(job["id"])

    def test_active_limit_and_terminal_receipt_pruning(self):
        with patch("schedule_control.MAX_ACTIVE", 2), patch("schedule_control.KEEP_TERMINAL", 1):
            first, second = self.timer(), self.timer()
            with self.assertRaisesRegex(RuntimeError, "active"):
                self.timer()
            self.control.cancel(first["id"])
            self.control.cancel(second["id"])
            self.timer()
            self.assertEqual(len(self.control.list()["jobs"]), 2)

    def test_helper_path_escapes_systemd_specifiers_and_quotes(self):
        self.control.script = self.home / 'has space%value$HOME"quote\\name.py'
        job = self.timer()
        service = next(content for path, content in self.control._units(job).items() if path.suffix == ".service")
        self.assertIn('space%%value$HOME\\"quote\\\\name.py', service)
        self.assertIn("ExecStart=:", service)
        with self.assertRaises(ValueError):
            schedule._unit_argument("bad\npath")

    def test_all_subprocess_calls_are_bounded_direct_argv(self):
        job = self.timer()
        self.expired(job)
        self.control.fire(job["id"])
        for call in self.runner.call_args_list:
            self.assertIsInstance(call.args[0], list)
            self.assertEqual(call.kwargs["timeout"], 10)
            self.assertNotIn("shell", call.kwargs)
            self.assertEqual(call.kwargs["stdin"], subprocess.DEVNULL)


class DispatchTests(unittest.TestCase):
    def test_invalid_cli_does_not_initialize_store_or_run_commands(self):
        with patch("schedule_control.ScheduleControl") as factory:
            for arguments in ([], ["timer"], ["alarm", "time"], ["list", "extra"], ["cancel"], ["remove", "--all"]):
                with self.subTest(arguments=arguments), self.assertRaises(ValueError):
                    schedule.dispatch(arguments)
            factory.assert_not_called()

    def test_cli_error_is_json_with_failure_exit_code(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), patch("schedule_control.ScheduleControl") as factory:
            result = schedule.main(["unknown"])
        self.assertEqual(result, 1)
        self.assertFalse(json.loads(output.getvalue())["ok"])
        factory.assert_not_called()


if __name__ == "__main__":
    unittest.main()
