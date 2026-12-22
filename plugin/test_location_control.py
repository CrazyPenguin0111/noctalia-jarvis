import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

import location_control as location


NOW = 1700000000


class LocationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.cache = self.directory / "weather.json"
        self.transport = self.directory / "geoclue_location.py"
        self.transport.write_text("fixture", encoding="utf-8")
        self.control = location.LocationControl(self.cache, self.transport, clock=lambda: NOW)
        self.run_patch = patch("location_control.subprocess.run")
        self.run = self.run_patch.start()
        self.addCleanup(self.run_patch.stop)
        self.failure()

    def failure(self, reason="unavailable"):
        self.run.return_value = subprocess.CompletedProcess([], 1, json.dumps({"ok": False, "source": "geoclue", "reason": reason}).encode())

    def system(self, **overrides):
        payload = {"ok": True, "source": "geoclue", "latitude": 12.345678, "longitude": -45.678912, "accuracy_m": 5, "observed_at": NOW - 10}
        payload.update(overrides)
        self.run.return_value = subprocess.CompletedProcess([], 0, json.dumps(payload).encode())

    def weather(self, **overrides):
        snapshot = {"valid": True, "latitude": 24.123456, "longitude": -67.789012, "location_name": "Fixture Town", "source_label": "Auto", "fetched_at": NOW - 900}
        snapshot.update(overrides)
        self.cache.write_text(json.dumps({"snapshot": snapshot}), encoding="utf-8")

    def test_system_preferred_and_coordinates_coarsened(self):
        self.system()
        with patch.object(self.control, "_read_cache") as cache:
            result = self.control.current()
        cache.assert_not_called()
        self.assertTrue(result["ok"])
        self.assertEqual(result["source"], "geoclue")
        self.assertEqual((result["latitude"], result["longitude"]), (12.35, -45.68))
        self.assertEqual(result["coordinate_resolution_degrees"], 0.01)
        self.assertIsNone(result["accuracy_m"])
        self.assertEqual(result["source_accuracy_m"], 5)
        self.assertEqual(result["observed_at"], NOW - 10)
        self.assertEqual(result["age_seconds"], 10)
        self.assertTrue(result["current_device"])
        self.assertFalse(result["stale"])

    def test_cached_weather_returns_only_bounded_conditions_without_location_transport(self):
        self.weather(current={"temperature_c": 15, "apparent_temperature_c": 14, "wind_speed_kmh": 12,
                              "weather_code": 2, "credential": "never returned", "humidity": float("nan")})
        result = self.control.cached_weather()
        self.assertTrue(result["ok"])
        self.assertEqual(result["current"], {"temperature_c": 15, "apparent_temperature_c": 14,
                                             "wind_speed_kmh": 12, "weather_code": 2})
        self.assertEqual(result["age_seconds"], 900)
        self.assertFalse(result["current_device"])
        self.assertFalse(result["refreshed"])
        self.assertNotIn("latitude", result)
        self.assertNotIn("longitude", result)
        self.run.assert_not_called()

    def test_cached_weather_staleness_and_invalid_data_are_explicit(self):
        self.weather(fetched_at=NOW - 7201, current={"temperature_c": 15})
        self.assertTrue(self.control.cached_weather()["stale"])
        for timestamp, current in ((NOW + 31, {"temperature_c": 10}), (NOW, {}),
                                   (NOW, {"temperature_c": True}), (NOW, {"temperature_c": float("inf")})):
            with self.subTest(timestamp=timestamp, current=current):
                self.weather(fetched_at=timestamp, current=current)
                self.assertFalse(self.control.cached_weather()["ok"])
        self.run.assert_not_called()

    def test_transport_uses_fixed_interpreter_argv_and_deadline(self):
        self.control.current()
        self.run.assert_called_once_with(
            ["/usr/bin/python3", str(self.transport), "current"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=7, check=False,
        )

    def test_no_accuracy_claim_for_missing_source_accuracy(self):
        self.system(accuracy_m=None)
        result = self.control.current()
        self.assertTrue(result["ok"])
        self.assertIsNone(result["accuracy_m"])
        self.assertIsNone(result["source_accuracy_m"])

    def test_system_invalid_coordinate_types_ranges_and_finiteness(self):
        self.weather()
        for field, value in (("latitude", 90.1), ("longitude", -180.1), ("latitude", True), ("longitude", "12"), ("latitude", None), ("latitude", float("nan")), ("longitude", float("inf")), ("latitude", 10 ** 400)):
            with self.subTest(field=field, value=str(value)[:20]):
                self.system(**{field: value})
                result = self.control.current()
                self.assertEqual(result["source"], "desktop_weather")
                self.assertEqual(result["fallback_reason"], "invalid")

    def test_system_accuracy_validation(self):
        for value in (-1, True, "5", float("nan"), float("inf")):
            with self.subTest(value=value):
                self.system(accuracy_m=value)
                self.assertEqual(self.control.current()["fallback_reason"], "invalid")

    def test_system_invalid_time_and_stale_fix(self):
        for value, reason in ((None, "invalid"), (True, "invalid"), (0, "invalid"), ("1700000000", "invalid"), (float("nan"), "invalid"), (NOW + 31, "invalid"), (NOW - 301, "stale")):
            with self.subTest(value=value):
                self.system(observed_at=value)
                self.assertEqual(self.control.current()["fallback_reason"], reason)

    def test_system_small_clock_skew_and_age_boundary(self):
        for timestamp, age in ((NOW + 30, 0), (NOW - 300, 300)):
            with self.subTest(timestamp=timestamp):
                self.system(observed_at=timestamp)
                result = self.control.current()
                self.assertTrue(result["ok"])
                self.assertEqual(result["age_seconds"], age)

    def test_system_malformed_payloads_fail_closed(self):
        for raw in (b"", b"not json", b"[]", b"null", b"\xff", b" " * (location.MAX_TRANSPORT_BYTES + 1), b'{"ok":1,"source":"geoclue"}', b'{"ok":true,"source":"other"}'):
            with self.subTest(raw=raw[:30]):
                self.run.return_value = subprocess.CompletedProcess([], 0, raw)
                self.assertEqual(self.control.current()["fallback_reason"], "invalid")

    def test_nonzero_success_body_is_rejected(self):
        self.system()
        self.run.return_value.returncode = 1
        self.assertEqual(self.control.current()["fallback_reason"], "invalid")

    def test_failure_reasons_are_allowlisted_and_never_raw(self):
        for reason in ("denied", "timeout", "failed", "invalid", "unavailable"):
            self.failure(reason)
            self.assertEqual(self.control.current()["fallback_reason"], reason)
        for reason in ("private address", ["denied"], None):
            self.failure(reason)
            result = self.control.current()
            self.assertEqual(result["fallback_reason"], "unavailable")
            self.assertNotIn("private address", json.dumps(result))

    def test_child_timeout_and_os_error_fall_back_without_retry(self):
        self.weather()
        for error, reason in ((subprocess.TimeoutExpired("private", 7, b"private location"), "timeout"), (OSError("private location"), "unavailable")):
            with self.subTest(reason=reason):
                self.run.reset_mock()
                self.run.side_effect = error
                result = self.control.current()
                self.assertEqual(result["source"], "desktop_weather")
                self.assertEqual(result["fallback_reason"], reason)
                self.assertNotIn("private location", json.dumps(result))
                self.run.assert_called_once()

    def test_missing_or_unsafe_transport_is_not_executed(self):
        self.transport.unlink()
        self.assertEqual(self.control.current()["fallback_reason"], "unavailable")
        self.transport.symlink_to(self.directory / "other")
        self.assertEqual(self.control.current()["fallback_reason"], "unavailable")
        self.transport.unlink()
        self.transport.write_text("fixture")
        self.transport.chmod(0o666)
        self.assertEqual(self.control.current()["fallback_reason"], "unavailable")
        self.run.assert_not_called()

    def test_weather_source_and_timestamps_are_explicit(self):
        self.weather()
        result = self.control.current()
        self.assertEqual(result["source"], "desktop_weather")
        self.assertEqual(result["source_label"], "Auto")
        self.assertFalse(result["current_device"])
        self.assertIsNone(result["observed_at"])
        self.assertEqual(result["weather_fetched_at"], NOW - 900)
        self.assertEqual(result["age_seconds"], 900)
        self.assertEqual((result["latitude"], result["longitude"]), (24.12, -67.79))
        self.assertIsNone(result["accuracy_m"])
        self.assertIsNone(result["source_accuracy_m"])
        self.assertIn("location age is unknown", result["provenance"])

    def test_stale_weather_is_returned_but_never_current(self):
        self.weather(fetched_at=NOW - location.WEATHER_STALE_SECONDS - 1)
        result = self.control.current()
        self.assertTrue(result["ok"])
        self.assertTrue(result["stale"])
        self.assertFalse(result["current_device"])
        self.assertEqual(result["stale_after_seconds"], 21600)

    def test_weather_staleness_boundary(self):
        self.weather(fetched_at=NOW - location.WEATHER_STALE_SECONDS)
        self.assertFalse(self.control.current()["stale"])

    def test_weather_invalid_timestamps_are_not_device_observations(self):
        for timestamp, reason in ((None, "invalid_timestamp"), (True, "invalid_timestamp"), (0, "invalid_timestamp"), (float("inf"), "invalid_timestamp"), (NOW + 31, "future_timestamp")):
            with self.subTest(timestamp=timestamp):
                self.weather(fetched_at=timestamp)
                result = self.control.current()
                self.assertFalse(result["ok"])
                self.assertEqual(result["weather_reason"], reason)

    def test_weather_coordinates_validate_and_zero_is_valid(self):
        for field, value in (("latitude", 91), ("longitude", -181), ("latitude", False), ("longitude", "1"), ("latitude", float("nan"))):
            with self.subTest(field=field, value=value):
                self.weather(**{field: value})
                self.assertEqual(self.control.current()["weather_reason"], "invalid_coordinates")
        self.weather(latitude=0, longitude=0)
        self.assertTrue(self.control.current()["ok"])

    def test_weather_labels_are_bounded_plain_text(self):
        self.weather(location_name="  Fixture\n Town\x00\u202e " + "z" * 300, source_label=123)
        result = self.control.current()
        self.assertLessEqual(len(result["name"]), 160)
        self.assertNotIn("\n", result["name"])
        self.assertNotIn("\x00", result["name"])
        self.assertNotIn("\u202e", result["name"])
        self.assertEqual(result["source_label"], "Unspecified desktop weather source")

    def test_cache_missing_and_malformed(self):
        self.assertEqual(self.control.current()["weather_reason"], "cache_missing")
        for raw in (b"{", b"[]", b"null", b"\xff", b'{"snapshot":null}', b'{"snapshot":{"valid":1}}', b'{"snapshot":{"valid":false}}'):
            with self.subTest(raw=raw):
                self.cache.write_bytes(raw)
                self.assertEqual(self.control.current()["weather_reason"], "invalid_cache")

    def test_cache_size_is_bounded_before_read(self):
        self.cache.write_bytes(b"x" * (location.MAX_CACHE_BYTES + 1))
        with patch("location_control.os.read") as read:
            self.assertEqual(self.control.current()["weather_reason"], "invalid_cache_size")
        read.assert_not_called()
        self.cache.write_bytes(b"")
        self.assertEqual(self.control.current()["weather_reason"], "invalid_cache_size")

    def test_cache_symlink_hardlink_fifo_and_directory_rejected(self):
        original = self.directory / "original"
        original.write_text("{}")
        self.cache.symlink_to(original)
        self.assertEqual(self.control.current()["weather_reason"], "unsafe_cache")
        self.cache.unlink()
        os.link(original, self.cache)
        self.assertEqual(self.control.current()["weather_reason"], "unsafe_cache")
        self.cache.unlink()
        os.mkfifo(self.cache)
        self.assertEqual(self.control.current()["weather_reason"], "unsafe_cache")
        self.cache.unlink()
        self.cache.mkdir()
        self.assertEqual(self.control.current()["weather_reason"], "unsafe_cache")

    def test_cache_directory_symlink_is_rejected(self):
        self.weather()
        link = self.directory / "linked-directory"
        link.symlink_to(self.directory, target_is_directory=True)
        self.control.cache_path = link / "weather.json"
        self.assertEqual(self.control.current()["weather_reason"], "unsafe_cache")

    def test_wrong_owner_or_publicly_writable_cache_rejected(self):
        self.weather()
        self.cache.chmod(0o666)
        self.assertEqual(self.control.current()["weather_reason"], "unsafe_cache")
        self.cache.chmod(0o644)
        with patch("location_control.os.getuid", return_value=os.getuid() + 1):
            self.assertEqual(self.control.current()["weather_reason"], "unsafe_cache")
        self.directory.chmod(0o777)
        self.assertEqual(self.control.current()["weather_reason"], "unsafe_cache")

    def test_cache_in_place_change_is_rejected(self):
        self.weather()
        native_read = os.read
        changed = False

        def changing_read(descriptor, limit):
            nonlocal changed
            data = native_read(descriptor, limit)
            if not changed:
                changed = True
                with self.cache.open("ab") as stream:
                    stream.write(b" ")
            return data

        with patch("location_control.os.read", side_effect=changing_read):
            self.assertEqual(self.control.current()["weather_reason"], "changed_cache")

    def test_diagnose_never_calls_system_or_returns_location_values(self):
        self.weather(location_name="Private Name", source_label="Private Source")
        result = self.control.diagnose()
        self.run.assert_not_called()
        self.assertFalse(result["system_location_queried"])
        self.assertFalse(result["location_values_included"])
        self.assertFalse(result["public_ip_lookup"])
        self.assertEqual(result["weather_cache"], {"available": True, "age_seconds": 900, "stale": False, "current_device": False})
        serialized = json.dumps(result)
        for forbidden in ("latitude", "longitude", "Private Name", "Private Source", "24.12", "67.79", str(self.cache)):
            self.assertNotIn(forbidden, serialized)

    def test_diagnose_reports_missing_or_stale_cache_without_queries(self):
        self.assertEqual(self.control.diagnose()["weather_cache"], {"available": False, "reason": "cache_missing"})
        self.weather(fetched_at=NOW - 99999)
        self.assertTrue(self.control.diagnose()["weather_cache"]["stale"])
        self.run.assert_not_called()

    def test_cache_is_unchanged_after_current_and_diagnose(self):
        self.weather()
        before = self.cache.stat()
        content = self.cache.read_bytes()
        self.control.current()
        self.control.diagnose()
        after = self.cache.stat()
        self.assertEqual(self.cache.read_bytes(), content)
        self.assertEqual((before.st_ino, before.st_mtime_ns, before.st_size), (after.st_ino, after.st_mtime_ns, after.st_size))


class CommandTests(unittest.TestCase):
    def test_dispatch_is_fixed_and_rejects_extra_arguments_first(self):
        control = Mock()
        location.dispatch([], control)
        location.dispatch(["current"], control)
        self.assertEqual(control.current.call_count, 2)
        location.dispatch(["diagnose"], control)
        control.diagnose.assert_called_once_with()
        for arguments in (["refresh"], ["current", "precise"], ["diagnose", "extra"], ["current; id"], ["--ip"]):
            with self.subTest(arguments=arguments), patch("location_control.LocationControl") as factory:
                with self.assertRaises(ValueError):
                    location.dispatch(arguments)
                factory.assert_not_called()

    def test_xdg_cache_home_requires_absolute_path(self):
        for configured, expected in (("/tmp/cache-fixture", Path("/tmp/cache-fixture/noctalia/weather.json")), ("relative", Path("/fixture-home/.cache/noctalia/weather.json")), ("", Path("/fixture-home/.cache/noctalia/weather.json"))):
            with self.subTest(configured=configured), patch.dict(os.environ, {"XDG_CACHE_HOME": configured}), patch("location_control.Path.home", return_value=Path("/fixture-home")):
                self.assertEqual(location._cache_path(), expected)

    def test_main_json_errors_never_include_raw_exception(self):
        output = io.StringIO()
        with patch("location_control.dispatch", side_effect=OSError("private location data")), contextlib.redirect_stdout(output):
            self.assertEqual(location.main(["current"]), 1)
        result = json.loads(output.getvalue())
        self.assertFalse(result["ok"])
        self.assertNotIn("private location data", output.getvalue())

    def test_main_diagnostic_success(self):
        output = io.StringIO()
        with patch("location_control.dispatch", return_value={"ok": True, "mode": "diagnose"}) as dispatch, contextlib.redirect_stdout(output):
            self.assertEqual(location.main(["diagnose"]), 0)
        dispatch.assert_called_once_with(["diagnose"])
        self.assertEqual(json.loads(output.getvalue()), {"ok": True, "mode": "diagnose"})


if __name__ == "__main__":
    unittest.main()
