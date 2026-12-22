import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import calendar_control as calendar


PAYLOAD = {"account_id": "jarvis_local", "calendar_id": "jarvis-local", "title": "Synthetic calendar test",
           "start": "2030-06-01T12:00:00-04:00", "end": "2030-06-01T13:00:00-04:00", "reminder_minutes": 10}
ACCOUNT = {"type": "caldav", "name": "Synthetic account", "provider": "custom", "server_url": "https://calendar.example.com/dav/",
           "username": "dummy-user", "credential_source": "secret-service", "calendars": []}
ATTRIBUTES = {"application": "noctalia", "scope": "calendar", "owner": "remote", "name": "password", "version": "1", "xdg:schema": "dev.noctalia.Secret"}


class ValidationTests(unittest.TestCase):
    def test_valid_explicit_offsets_and_zero_reminder(self):
        result = calendar.validate_event(dict(PAYLOAD, reminder_minutes=0))
        self.assertEqual(result["start"], PAYLOAD["start"])
        self.assertEqual(result["reminder_minutes"], 0)
        self.assertEqual(calendar.validate_event(dict(PAYLOAD, start="2030-06-01T12:00Z"))["start"], "2030-06-01T12:00:00+00:00")

    def test_missing_and_invitation_fields_rejected(self):
        for extra in ("attendees", "organizer", "method", "rrule", "url", "password", "command"):
            with self.subTest(extra=extra), self.assertRaises(calendar.CalendarError):
                calendar.validate_event(dict(PAYLOAD, **{extra: "not allowed"}))
        with self.assertRaises(calendar.CalendarError):
            calendar.validate_event({"title": "Missing date"})

    def test_naive_or_invalid_times_rejected(self):
        for value in ("2030-06-01T12:00:00", "tomorrow", "2030-06-01", "2030-06-01T12:00:00+15:00", "2030-99-01T12:00:00Z"):
            with self.subTest(value=value), self.assertRaises(calendar.CalendarError):
                calendar.validate_event(dict(PAYLOAD, start=value))

    def test_duration_order_and_reminder_bounds(self):
        for end in (PAYLOAD["start"], "2030-05-01T12:00Z", "2030-08-01T12:00Z"):
            with self.subTest(end=end), self.assertRaises(calendar.CalendarError):
                calendar.validate_event(dict(PAYLOAD, end=end))
        for reminder in (True, -1, 10081, "15"):
            with self.subTest(reminder=reminder), self.assertRaises(calendar.CalendarError):
                calendar.validate_event(dict(PAYLOAD, reminder_minutes=reminder))

    def test_text_and_identifiers_bounded(self):
        for update in ({"title": "\0"}, {"title": "x" * 201}, {"description": "x" * 2001}, {"account_id": "remote\nother"}, {"calendar_id": ".."}):
            with self.subTest(update=list(update)), self.assertRaises(calendar.CalendarError):
                calendar.validate_event(dict(PAYLOAD, **update))

    def test_endpoint_rejects_untrusted_redirects_and_credentials(self):
        for address in ("http://calendar.example.com/dav/", "https://evil.example.com/", "https://u:p@calendar.example.com/", "https://calendar.example.com:444/", "https://calendar.example.com/#x"):
            with self.subTest(address=address), self.assertRaises(calendar.CalendarError):
                calendar._endpoint(address, ACCOUNT)
        self.assertEqual(calendar._endpoint(ACCOUNT["server_url"], ACCOUNT), ACCOUNT["server_url"])
        cloud = {"provider": "icloud"}
        self.assertEqual(calendar._endpoint("https://p42-caldav.icloud.com/collection/", cloud), "https://p42-caldav.icloud.com/collection/")
        for address in ("https://caldav.icloud.com.evil.example/", "https://mail.icloud.com/"):
            with self.assertRaises(calendar.CalendarError):
                calendar._endpoint(address, cloud)


class LocalDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / "calendars"
        self.control = calendar.CalendarControl(config={}, local_root=self.root)

    def test_default_account_and_collection_need_no_writes_or_credentials(self):
        with patch("calendar_control._credential") as credential, patch("calendar_control._client") as client:
            self.assertEqual(self.control.accounts()["accounts"][0]["id"], "jarvis_local")
            self.assertEqual(self.control.calendars("jarvis_local")["calendars"][0]["id"], "jarvis-local")
        self.assertFalse(self.root.exists())
        credential.assert_not_called()
        client.assert_not_called()

    def test_read_only_accounts_are_not_writable_or_discovered(self):
        self.control.configured["read_only"] = {"type": "ics", "name": "Subscription", "server_url": "https://private.invalid/token"}
        metadata = self.control.accounts()
        self.assertNotIn("token", json.dumps(metadata))
        self.assertFalse(metadata["accounts"][1]["writable"])
        with self.assertRaisesRegex(calendar.CalendarError, "read-only"):
            self.control.calendars("read_only")

    def test_local_metadata_symlink_and_fifo_are_not_followed(self):
        self.root.mkdir()
        secret = Path(self.temporary.name) / "dummy-secret"
        secret.write_text("DUMMY VALUE MUST NOT BE EXPOSED")
        for name in ("linked", "fifo"):
            path = self.root / name
            path.mkdir()
            if name == "linked":
                (path / "displayname").symlink_to(secret)
            else:
                os.mkfifo(path / "displayname")
        result = self.control.calendars("jarvis_local")
        self.assertNotIn("DUMMY", json.dumps(result))
        self.assertEqual({item["id"] for item in result["calendars"]}, {"jarvis-local", "linked", "fifo"})

    def test_local_symlink_directory_not_discovered(self):
        self.root.mkdir()
        outside = Path(self.temporary.name) / "outside"
        outside.mkdir()
        (outside / "displayname").write_text("Outside")
        (self.root / "link").symlink_to(outside, target_is_directory=True)
        self.assertEqual(len(self.control.calendars("jarvis_local")["calendars"]), 1)


@unittest.skipUnless(importlib.util.find_spec("icalendar"), "Calendar dependencies require the JARVIS venv")
class CreationTests(LocalDiscoveryTests):
    def test_local_event_atomic_private_and_native_readable(self):
        from icalendar import Calendar
        result = self.control.create_event(PAYLOAD)
        files = list((self.root / "jarvis-local").iterdir())
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0].suffix, ".ics")
        self.assertEqual(files[0].stat().st_mode & 0o777, 0o600)
        self.assertEqual((self.root / "jarvis-local").stat().st_mode & 0o777, 0o700)
        parsed = Calendar.from_ical(files[0].read_bytes())
        events = parsed.walk("VEVENT")
        self.assertEqual(len(events), 1)
        self.assertEqual(str(events[0]["UID"]), result["id"])
        self.assertEqual(events[0].decoded("DTSTART").hour, 16)
        self.assertEqual(events[0].decoded("DTEND").hour, 17)
        self.assertEqual(parsed.walk("VALARM")[0].decoded("TRIGGER").total_seconds(), -600)
        self.assertEqual(str(parsed.walk("VALARM")[0]["ACTION"]), "DISPLAY")
        for component in parsed.walk():
            self.assertNotIn("ATTENDEE", component)
            self.assertNotIn("ORGANIZER", component)
            self.assertNotIn("METHOD", component)

    def test_ical_text_cannot_inject_invitation_fields(self):
        from icalendar import Calendar
        result = self.control.create_event(dict(PAYLOAD, title="Hello\nATTENDEE:mailto:dummy@example.invalid"))
        event = Calendar.from_ical(next((self.root / "jarvis-local").glob("*.ics")).read_bytes()).walk("VEVENT")[0]
        self.assertEqual(str(event["SUMMARY"]), result["title"])
        self.assertNotIn("ATTENDEE", event)

    def test_unknown_collection_never_creates_paths(self):
        with self.assertRaises(calendar.CalendarError):
            self.control.create_event(dict(PAYLOAD, calendar_id="../../outside"))
        self.assertFalse(self.root.exists())

    def remote(self):
        self.control.configured["remote"] = dict(ACCOUNT)
        selected = Mock(url="https://calendar.example.com/dav/personal/")
        selected.get_display_name.return_value = "Personal"
        client = Mock()
        client.get_calendars.return_value = [selected]
        return client, selected

    def test_remote_creation_uses_no_overwrite_and_no_invitation(self):
        client, selected = self.remote()
        with patch("calendar_control._client", return_value=contextlib.nullcontext(client)):
            result = self.control.create_event(dict(PAYLOAD, account_id="remote", calendar_id="personal"))
        self.assertTrue(result["created"])
        selected.add_event.assert_called_once()
        self.assertEqual(selected.add_event.call_args.kwargs, {"no_overwrite": True, "increase_seqno": False})
        self.assertNotIn("ATTENDEE", selected.add_event.call_args.args[0])

    def test_remote_write_failure_is_uncertain_and_never_retried(self):
        client, selected = self.remote()
        selected.add_event.side_effect = TimeoutError("DUMMY PASSWORD https://private.example/token")
        with patch("calendar_control._client", return_value=contextlib.nullcontext(client)), self.assertRaisesRegex(calendar.CalendarError, "Check your calendar before retrying") as caught:
            self.control.create_event(dict(PAYLOAD, account_id="remote", calendar_id="personal"))
        self.assertNotIn("PASSWORD", str(caught.exception))
        self.assertNotIn("https://", str(caught.exception))
        selected.add_event.assert_called_once()

    def test_remote_unknown_calendar_does_not_submit(self):
        client, selected = self.remote()
        with patch("calendar_control._client", return_value=contextlib.nullcontext(client)), self.assertRaises(calendar.CalendarError):
            self.control.create_event(dict(PAYLOAD, account_id="remote", calendar_id="absent"))
        selected.add_event.assert_not_called()

    def test_remote_native_id_normalization_and_selected_filters(self):
        client, selected = self.remote()
        selected.url = "https://calendar.example.com/dav/My%20Calendar/"
        self.control.configured["remote"]["calendars"] = ["MyCalendar"]
        with patch("calendar_control._client", return_value=contextlib.nullcontext(client)):
            result = self.control.calendars("remote")
        self.assertEqual(result["calendars"][0]["id"], "MyCalendar")
        self.assertIsNone(result["calendars"][0]["writable"])
        self.assertNotIn("https://", json.dumps(result))

    def test_remote_untrusted_collection_url_rejected(self):
        client, selected = self.remote()
        selected.url = "https://evil.example.com/dav/personal/"
        with patch("calendar_control._client", return_value=contextlib.nullcontext(client)), self.assertRaises(calendar.CalendarError):
            self.control.calendars("remote")
        selected.get_display_name.assert_not_called()


@unittest.skipUnless(importlib.util.find_spec("secretstorage") and importlib.util.find_spec("caldav"), "Calendar dependencies require the JARVIS venv")
class CredentialTests(unittest.TestCase):
    def test_lookup_only_exact_existing_unlocked_native_secret(self):
        item = Mock()
        item.is_locked.return_value = False
        item.get_attributes.return_value = ATTRIBUTES
        item.get_secret.return_value = b"UNMISTAKABLE DUMMY PASSWORD"
        connection = Mock()
        with patch("secretstorage.dbus_init", return_value=connection), patch("secretstorage.search_items", return_value=iter([item])) as search:
            self.assertEqual(calendar._credential("remote", ACCOUNT), "UNMISTAKABLE DUMMY PASSWORD")
        search.assert_called_once_with(connection, ATTRIBUTES)
        item.unlock.assert_not_called()
        connection.close.assert_called_once()

    def test_locked_or_ambiguous_credentials_never_read_or_unlock(self):
        for ambiguous in (False, True):
            item = Mock()
            item.is_locked.return_value = True
            with self.subTest(ambiguous=ambiguous), patch("secretstorage.dbus_init", return_value=Mock()), patch("secretstorage.search_items", return_value=iter([item, item] if ambiguous else [item])), self.assertRaises(calendar.CalendarError):
                calendar._credential("remote", ACCOUNT)
            item.get_secret.assert_not_called()
            item.unlock.assert_not_called()

    def test_wrong_secret_attributes_rejected_before_read(self):
        item = Mock()
        item.is_locked.return_value = False
        item.get_attributes.return_value = dict(ATTRIBUTES, owner="another-account")
        with patch("secretstorage.dbus_init", return_value=Mock()), patch("secretstorage.search_items", return_value=iter([item])), self.assertRaises(calendar.CalendarError):
            calendar._credential("remote", ACCOUNT)
        item.get_secret.assert_not_called()

    def test_transport_tls_and_redirect_identity_guard(self):
        client = Mock()
        response = Mock(status_code=302, headers={"Location": "https://evil.example.com/private"})
        request = Mock(return_value=response)
        client.session.request = request
        with patch("caldav.DAVClient", return_value=client) as factory, patch("calendar_control._credential", return_value="DUMMY"):
            with calendar._client("remote", ACCOUNT) as guarded:
                with self.assertRaisesRegex(calendar.CalendarError, "trusted host"):
                    guarded.session.request("PROPFIND", ACCOUNT["server_url"])
        self.assertTrue(factory.call_args.kwargs["ssl_verify_cert"])
        self.assertTrue(factory.call_args.kwargs["require_tls"])
        self.assertFalse(factory.call_args.kwargs["rate_limit_handle"])
        self.assertFalse(client.session.trust_env)
        self.assertFalse(request.call_args.kwargs["allow_redirects"])
        request.assert_called_once()
        client.close.assert_called_once()

    def test_same_host_redirect_preserves_method_without_automatic_following(self):
        client = Mock()
        client.session.request = Mock(side_effect=[Mock(status_code=301, headers={"Location": "/canonical/"}), Mock(status_code=207)])
        original = client.session.request
        with patch("caldav.DAVClient", return_value=client), patch("calendar_control._credential", return_value="DUMMY"):
            with calendar._client("remote", ACCOUNT) as guarded:
                self.assertEqual(guarded.session.request("PROPFIND", ACCOUNT["server_url"]).status_code, 207)
        self.assertEqual(original.call_args_list[1].args, ("PROPFIND", "https://calendar.example.com/canonical/"))


class CliTests(unittest.TestCase):
    def test_errors_are_sanitized_json(self):
        output = io.StringIO()
        control = Mock()
        control.accounts.side_effect = RuntimeError("DUMMY PASSWORD NEVER PRINT")
        with patch("calendar_control.CalendarControl", return_value=control), patch("calendar_control.logging.disable"), contextlib.redirect_stdout(output):
            self.assertEqual(calendar.main(["accounts"]), 1)
        self.assertNotIn("PASSWORD", output.getvalue())
        self.assertIn("error", json.loads(output.getvalue()))

    def test_oversized_input_never_creates_event(self):
        control = Mock()
        with patch("calendar_control.CalendarControl", return_value=control), patch("calendar_control.logging.disable"), patch("sys.stdin", io.StringIO("x" * (calendar.MAX_INPUT + 1))), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(calendar.main(["create"]), 1)
        control.create_event.assert_not_called()


if __name__ == "__main__":
    unittest.main()
