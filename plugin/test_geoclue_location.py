import io
import json
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import geoclue_location as location


CLIENT_PATH = "/org/freedesktop/GeoClue2/Client/42"
LOCATION_PATH = "/org/freedesktop/GeoClue2/Location/42"


def properties():
    return {"Latitude": 12.5, "Longitude": -23.5, "Accuracy": 5000.0,
            "Timestamp": (1700000000, 125000), "Description": "Not disclosed"}


class Variant:
    def __init__(self, signature, value):
        self.signature, self.value = signature, value

    def unpack(self):
        return self.value


class BusError(Exception):
    def __init__(self, remote=None, code=None):
        self.remote, self.code = remote, code
        super().__init__("Untrusted error containing private location details")

    def matches(self, domain, code):
        return self.code == code


def native_adapter():
    gio = SimpleNamespace(
        DBusCallFlags=SimpleNamespace(NONE=0, NO_AUTO_START=1),
        DBusSignalFlags=SimpleNamespace(NONE=0),
        DBusConnectionFlags=SimpleNamespace(AUTHENTICATION_CLIENT=1, MESSAGE_BUS_CONNECTION=2),
        BusType=SimpleNamespace(SYSTEM=1),
        Cancellable=SimpleNamespace(new=Mock(return_value=Mock())),
        DBusError=SimpleNamespace(get_remote_error=lambda error: error.remote),
        IOErrorEnum=SimpleNamespace(CANCELLED=1, TIMED_OUT=2, PERMISSION_DENIED=3, NOT_FOUND=4, CONNECTION_CLOSED=5),
        io_error_quark=lambda: 17,
        dbus_address_get_for_bus_sync=Mock(return_value="unix:path=/mock/system-bus"),
        DBusConnection=SimpleNamespace(new_for_address_sync=Mock(return_value=Mock())),
    )
    glib = SimpleNamespace(Variant=Variant, Error=BusError, MainContext=SimpleNamespace(default=Mock(return_value=Mock())))
    adapter = location.GioAdapter(gio, glib)
    adapter.connection = Mock()
    return adapter


class ProbeTests(unittest.TestCase):
    def adapter(self):
        adapter = Mock(spec=location.GioAdapter)
        adapter.available.return_value = True
        adapter.create_client.return_value = CLIENT_PATH
        adapter.wait_location.return_value = LOCATION_PATH
        adapter.read_location.return_value = properties()
        return adapter

    def test_success_is_one_fix_with_source_timestamp_and_no_description(self):
        adapter = self.adapter()
        result = location.probe(adapter)
        self.assertEqual(result, {"ok": True, "source": "geoclue", "latitude": 12.5,
                                  "longitude": -23.5, "accuracy_m": 5000.0, "observed_at": 1700000000.125})
        self.assertEqual([call[0] for call in adapter.mock_calls], [
            "available", "create_client", "configure", "subscribe", "start", "wait_location",
            "read_location", "stop", "delete_client", "close"
        ])

    def test_unavailable_does_not_create_or_start_a_client(self):
        adapter = self.adapter()
        adapter.available.return_value = False
        self.assertEqual(location.probe(adapter)["reason"], "unavailable")
        adapter.create_client.assert_not_called()
        adapter.start.assert_not_called()
        adapter.close.assert_called_once()

    def test_missing_gi_is_unavailable_without_traceback(self):
        with patch.object(location, "GioAdapter", side_effect=ImportError("private detail")):
            self.assertEqual(location.probe(), {"ok": False, "source": "geoclue", "reason": "unavailable"})

    def test_failure_at_each_post_creation_stage_still_stops_deletes_and_closes(self):
        for stage in ("configure", "subscribe", "start", "wait_location", "read_location"):
            with self.subTest(stage=stage):
                adapter = self.adapter()
                getattr(adapter, stage).side_effect = location.LocationError("denied")
                self.assertEqual(location.probe(adapter)["reason"], "denied")
                adapter.stop.assert_called_once()
                adapter.delete_client.assert_called_once()
                adapter.close.assert_called_once()

    def test_acquisition_timeout_preserves_cleanup_reserve(self):
        clock = Mock(return_value=100.0)
        adapter = self.adapter()
        def timeout(deadline):
            self.assertEqual(deadline.expires, 104.0)
            clock.return_value = 104.0
            deadline.remaining()
        adapter.wait_location.side_effect = timeout
        result = location.probe(adapter, clock)
        self.assertEqual(result["reason"], "timeout")
        self.assertAlmostEqual(adapter.stop.call_args.args[1].expires, 104.35)
        self.assertLessEqual(adapter.delete_client.call_args.args[1].expires, 105.0)
        self.assertEqual(adapter.close.call_args.args[0].expires, 105.0)

    def test_cleanup_failures_do_not_skip_later_cleanup_or_leak_details(self):
        adapter = self.adapter()
        adapter.stop.side_effect = RuntimeError("private failure")
        adapter.delete_client.side_effect = RuntimeError("private failure")
        adapter.close.side_effect = RuntimeError("private failure")
        self.assertTrue(location.probe(adapter)["ok"])
        adapter.delete_client.assert_called_once()
        adapter.close.assert_called_once()

    def test_unknown_errors_have_only_safe_failed_reason(self):
        adapter = self.adapter()
        adapter.start.side_effect = RuntimeError("SECRET location coordinates")
        self.assertEqual(location.probe(adapter), {"ok": False, "source": "geoclue", "reason": "failed"})

    def test_bad_paths_never_start_or_read_arbitrary_objects(self):
        for field in ("create_client", "wait_location"):
            for path in ("/", "/org/other/Location/42", "/org/freedesktop/GeoClue2/Location/../../x", None, 42):
                adapter = self.adapter()
                getattr(adapter, field).return_value = path
                self.assertEqual(location.probe(adapter)["reason"], "invalid")
                adapter.read_location.assert_not_called()
                if field == "create_client":
                    adapter.start.assert_not_called()

    def test_nonfinite_boolean_or_out_of_range_properties_are_rejected(self):
        for key, value in (("Latitude", 91), ("Latitude", -91), ("Longitude", 181),
                           ("Accuracy", -1), ("Accuracy", 50000000), ("Latitude", True),
                           ("Longitude", float("nan")), ("Accuracy", float("inf")),
                           ("Latitude", "12.5"), ("Longitude", None)):
            fixture = properties()
            fixture[key] = value
            with self.assertRaises(location.LocationError):
                location.normalize_location(fixture)

    def test_invalid_timestamps_are_rejected_and_not_replaced_with_now(self):
        for timestamp in (None, 17, (), (1,), (1, 2, 3), (True, 0), (1.5, 0),
                          (-1, 0), (1, -1), (1, 1000000), (1, False), (253402300800, 0)):
            fixture = properties()
            fixture["Timestamp"] = timestamp
            with self.assertRaises(location.LocationError):
                location.normalize_location(fixture)
        fixture = properties()
        fixture["Timestamp"] = (1, 0)
        self.assertEqual(location.normalize_location(fixture)["observed_at"], 1)

    def test_cli_rejects_extra_arguments_before_any_location_request(self):
        for arguments in (["watch"], ["current", "extra"], ["--accuracy=exact"]):
            with patch.object(location, "probe") as probe, patch("sys.stdout", new_callable=io.StringIO) as output:
                self.assertEqual(location.main(arguments), 1)
                self.assertEqual(json.loads(output.getvalue())["reason"], "invalid")
                probe.assert_not_called()

    def test_cli_failure_is_safe_json_and_nonzero(self):
        for arguments in ([], ["current"]):
            with patch.object(location, "probe", return_value={"ok": False, "source": "geoclue", "reason": "denied"}), patch("sys.stdout", new_callable=io.StringIO) as output:
                self.assertEqual(location.main(arguments), 1)
                self.assertEqual(json.loads(output.getvalue()), {"ok": False, "source": "geoclue", "reason": "denied"})


class NativeProtocolTests(unittest.TestCase):
    def setUp(self):
        self.adapter = native_adapter()
        self.deadline = location.Deadline(200.0, lambda: 100.0)
        timer_patch = patch.object(location.threading, "Timer")
        self.timer = timer_patch.start()
        self.addCleanup(timer_patch.stop)

    def test_missing_service_checks_bus_only_without_activation(self):
        self.adapter.connection.call_sync.side_effect = [Variant("(b)", (False,)), Variant("(as)", (["other.Service"],))]
        self.assertFalse(self.adapter.available(self.deadline))
        for call in self.adapter.connection.call_sync.call_args_list:
            self.assertEqual(call.args[0], "org.freedesktop.DBus")
            self.assertEqual(call.args[6], self.adapter.gio.DBusCallFlags.NO_AUTO_START)
        self.assertEqual([call.args[3] for call in self.adapter.connection.call_sync.call_args_list], ["NameHasOwner", "ListActivatableNames"])

    def test_running_service_does_not_need_activation_lookup(self):
        self.adapter.connection.call_sync.return_value = Variant("(b)", (True,))
        self.assertTrue(self.adapter.available(self.deadline))
        self.adapter.connection.call_sync.assert_called_once()

    def test_activatable_service_is_available_but_check_does_not_start_it(self):
        self.adapter.connection.call_sync.side_effect = [Variant("(b)", (False,)), Variant("(as)", ([location.SERVICE],))]
        self.assertTrue(self.adapter.available(self.deadline))
        self.assertEqual(self.adapter.connection.call_sync.call_count, 2)

    def test_only_city_accuracy_and_stable_desktop_id_are_set(self):
        self.adapter.connection.call_sync.return_value = Variant("()", ())
        self.adapter.configure(CLIENT_PATH, self.deadline)
        calls = self.adapter.connection.call_sync.call_args_list
        self.assertEqual(len(calls), 2)
        for call, name, signature, value in zip(calls, ["DesktopId", "RequestedAccuracyLevel"], ["s", "u"], ["noctalia-jarvis", 4]):
            self.assertEqual(call.args[1:4], (CLIENT_PATH, location.PROPERTIES, "Set"))
            parameters = call.args[4]
            self.assertEqual(parameters.signature, "(ssv)")
            self.assertEqual(parameters.value[:2], (location.CLIENT, name))
            self.assertEqual((parameters.value[2].signature, parameters.value[2].value), (signature, value))

    def test_subscription_is_fixed_to_this_client_and_one_location(self):
        self.adapter.subscribe(CLIENT_PATH)
        arguments = self.adapter.connection.signal_subscribe.call_args.args
        self.assertEqual(arguments[:4], (location.SERVICE, location.CLIENT, "LocationUpdated", CLIENT_PATH))
        self.adapter._updated(None, None, None, None, None, Variant("(oo)", ("/", LOCATION_PATH)), None)
        self.adapter._updated(None, None, None, None, None, Variant("(oo)", (LOCATION_PATH, LOCATION_PATH + "9")), None)
        self.assertEqual(self.adapter.wait_location(self.deadline), LOCATION_PATH)

    def test_invalid_signal_location_is_not_read(self):
        self.adapter._updated(None, None, None, None, None, Variant("(oo)", ("/", "/other/private")), None)
        with self.assertRaises(location.LocationError):
            self.adapter.wait_location(self.deadline)

    def test_wait_stops_at_deadline_without_continuous_tracking(self):
        with self.assertRaises(location.LocationError) as caught:
            self.adapter.wait_location(location.Deadline(99, lambda: 100))
        self.assertEqual(caught.exception.reason, "timeout")

    def test_cleanup_does_not_reactivate_service_and_closes_private_connection(self):
        self.adapter.connection.call_sync.return_value = Variant("()", ())
        self.adapter.subscription = 7
        self.adapter.stop(CLIENT_PATH, self.deadline)
        self.adapter.delete_client(CLIENT_PATH, self.deadline)
        self.adapter.close(self.deadline)
        calls = self.adapter.connection.call_sync.call_args_list
        self.assertEqual([call.args[3] for call in calls], ["Stop", "DeleteClient"])
        self.assertTrue(all(call.args[6] == 1 for call in calls))
        self.adapter.connection.signal_unsubscribe.assert_called_once_with(7)
        self.adapter.connection.close_sync.assert_called_once()

    def test_private_system_bus_connection_has_message_bus_authentication_flags(self):
        self.adapter.connection = None
        self.adapter._connect(self.deadline)
        self.adapter.gio.dbus_address_get_for_bus_sync.assert_called_once()
        arguments = self.adapter.gio.DBusConnection.new_for_address_sync.call_args.args
        self.assertEqual(arguments[:3], ("unix:path=/mock/system-bus", 3, None))

    def test_native_errors_are_classified_without_echoing_message(self):
        for remote, code, reason in (
            ("org.freedesktop.DBus.Error.AccessDenied", None, "denied"),
            ("org.freedesktop.DBus.Error.ServiceUnknown", None, "unavailable"),
            ("org.freedesktop.DBus.Error.NoReply", None, "timeout"),
            (None, 1, "timeout"), (None, 3, "denied"), (None, None, "failed"),
        ):
            result = self.adapter._error(BusError(remote, code))
            self.assertEqual(str(result), reason)

    def test_bounded_native_call_cancels_its_watchdog_after_failure(self):
        with self.assertRaises(location.LocationError) as caught:
            self.adapter._bounded(self.deadline, Mock(side_effect=BusError(code=2)))
        self.assertEqual(caught.exception.reason, "timeout")
        self.timer.return_value.start.assert_called_once()
        self.timer.return_value.cancel.assert_called_once()


if __name__ == "__main__":
    unittest.main()
