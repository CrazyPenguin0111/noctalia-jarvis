import contextlib
import io
import json
import os
from pathlib import Path
import socket
import struct
import tempfile
import time
import unittest
from unittest.mock import MagicMock, Mock, patch

import radio


STATION_ID = "01234567-89ab-cdef-0123-456789abcdef"
STATION = {"id": STATION_ID, "name": "Test Radio", "country": "United States", "countrycode": "US",
           "url": "https://radio.example.com/live", "latitude": 40.5, "longitude": -74.5}


class ValidationTests(unittest.TestCase):
    def test_country_is_bounded_alpha2(self):
        self.assertEqual(radio._country("us"), "US")
        for value in ("USA", "US&limit=999", "1A", "U\n", None, "éé"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                radio._country(value)

    def test_uuid_is_canonical(self):
        self.assertEqual(radio._uuid(STATION_ID.upper()), STATION_ID)
        for value in ("../file", "--help", "https://station", STATION_ID + "\n", None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                radio._uuid(value)

    def test_urls_exclude_local_protocols_and_credentials(self):
        for value in ("file:///etc/passwd", "edl://anything", "avdevice://alsa", "https://user:pass@example.com/a", "http://127.0.0.1/a", "http://[::1]/a", "http://192.168.1.1/a", "https://localhost/a", "https://router.local/a", "https://example.com/\nfoo", "https://example.com:0/a", "https://example.com:99999/a", "http://2130706433/a", "https://example.com./a"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                radio._url(value)
        self.assertEqual(radio._url(STATION["url"]), STATION["url"])

    def test_dns_private_or_mixed_addresses_rejected(self):
        for addresses in (["127.0.0.1"], ["8.8.8.8", "192.168.0.1"], []):
            entries = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 443)) for address in addresses]
            with self.subTest(addresses=addresses), patch("radio.socket.getaddrinfo", return_value=entries), self.assertRaises(ValueError):
                radio._public_stream(STATION["url"])

    def test_dns_public_address_allowed(self):
        with patch("radio.socket.getaddrinfo", return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443))]):
            self.assertEqual(radio._public_stream(STATION["url"]), STATION["url"])

    def test_station_metadata_sanitized_and_finite(self):
        value = {"stationuuid": STATION_ID, "name": "Test\x1b Radio\u202e", "country": "United States", "countrycode": "US",
                 "lastcheckok": 1, "url_resolved": STATION["url"], "geo_lat": float("nan"), "geo_long": 500}
        result = radio._station(value, "US")
        self.assertNotIn("\x1b", result["name"])
        self.assertNotIn("\u202e", result["name"])
        self.assertIsNone(result["latitude"])
        self.assertIsNone(result["longitude"])

    def test_wrong_country_and_broken_station_ignored(self):
        value = {"stationuuid": STATION_ID, "name": "Test", "countrycode": "GB", "lastcheckok": 1, "url_resolved": STATION["url"]}
        with self.assertRaises(ValueError):
            radio._station(value, "US")
        value.update(countrycode="US", lastcheckok=0)
        with self.assertRaises(ValueError):
            radio._station(value, "US")

    def test_directory_redirect_rejects_other_hosts(self):
        handler = radio._DirectoryRedirects()
        for value in ("http://de1.api.radio-browser.info/json", "https://example.com/json", "https://user@de1.api.radio-browser.info/json", "https://de1.api.radio-browser.info:444/json"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                handler.redirect_request(None, None, 302, "", {}, value)

    def test_lookup_timeout_is_bounded(self):
        with self.assertRaisesRegex(RuntimeError, "timed out"):
            radio._bounded(lambda: time.sleep(0.1), timeout=0.001)


class RadioTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary.name)
        self.radio = radio.Radio(self.base / "runtime", self.base / "cache")

    def tearDown(self):
        self.temporary.cleanup()

    def cached(self, **overrides):
        group = {"updated": time.time(), "stations": [dict(STATION)]}
        group.update(overrides)
        radio._write(self.radio.station_cache, {"US": group})

    def active(self):
        radio._write(self.radio.metadata, {"requested": True, "pid": 123, "process_start": "987654", "id": STATION_ID, "name": "Test Radio", "country": "United States", "volume": 40})

    def test_directories_and_cache_private(self):
        self.cached()
        self.assertEqual(self.radio.runtime.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.radio.cache.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.radio.station_cache.stat().st_mode & 0o777, 0o600)

    def test_status_is_stopped_without_network_or_player(self):
        with patch("radio._fetch_stations") as fetch, patch("radio.subprocess.Popen") as spawn:
            self.assertEqual(self.radio.status()["state"], "stopped")
            self.assertEqual(self.radio.status()["volume"], 40)
            self.assertFalse(self.radio.playback_active())
            fetch.assert_not_called()
            spawn.assert_not_called()

    def test_station_cache_does_not_fetch_again_or_expose_url(self):
        self.cached()
        with patch("radio._fetch_stations") as fetch:
            result = self.radio.stations("US")
        fetch.assert_not_called()
        self.assertEqual(result["stations"][0]["id"], STATION_ID)
        self.assertNotIn("url", result["stations"][0])
        self.assertNotIn(STATION["url"], json.dumps(result))
        self.assertTrue(result["cached"])

    def test_expired_cache_refreshes_only_requested_country(self):
        self.cached(updated=time.time() - 4000)
        with patch("radio._fetch_stations", return_value=[STATION]) as fetch:
            result = self.radio.stations("US")
        fetch.assert_called_once_with("US")
        self.assertFalse(result["cached"])

    def test_cache_country_count_bounded(self):
        cache = {"A" + chr(65 + index): {"updated": index, "stations": []} for index in range(12)}
        radio._write(self.radio.station_cache, cache)
        with patch("radio._fetch_stations", return_value=[STATION]):
            self.radio.stations("US")
        self.assertLessEqual(len(radio._read(self.radio.station_cache, {})), radio.MAX_COUNTRIES)

    def test_play_unknown_station_never_spawns(self):
        with patch("radio.subprocess.Popen") as spawn, self.assertRaises(ValueError):
            self.radio.play(STATION_ID)
        spawn.assert_not_called()

    def test_play_expired_station_never_spawns(self):
        self.cached(updated=time.time() - 90000)
        with patch("radio.subprocess.Popen") as spawn, self.assertRaises(ValueError):
            self.radio.play(STATION_ID)
        spawn.assert_not_called()

    def test_play_corrupt_cached_list_rejected(self):
        self.cached(stations=None)
        with patch("radio.subprocess.Popen") as spawn, self.assertRaises(ValueError):
            self.radio.play(STATION_ID)
        spawn.assert_not_called()

    def test_play_cached_local_url_rejected(self):
        bad = dict(STATION, url="file:///etc/passwd")
        self.cached(stations=[bad])
        with patch("radio.subprocess.Popen") as spawn, self.assertRaises(ValueError):
            self.radio.play(STATION_ID)
        spawn.assert_not_called()

    def test_play_uses_fixed_safe_argv_only(self):
        self.cached()
        process = Mock(pid=123)
        process.poll.return_value = None
        def start(command, **options):
            self.radio.socket.touch(mode=0o600)
            return process
        with patch("radio._public_stream", side_effect=lambda value: value), patch("radio.shutil.which", return_value="/usr/bin/mpv"), patch("radio.subprocess.Popen", side_effect=start) as spawn, patch.object(self.radio, "status", return_value={"state": "loading"}):
            result = self.radio.play(STATION_ID)
        command = spawn.call_args.args[0]
        self.assertEqual(command[-2:], ["--", STATION["url"]])
        for argument in ("--no-config", "--load-scripts=no", "--scripts=", "--ytdl=no", "--video=no", "--autoload-files=no", "--access-references=no", "--load-unsafe-playlists=no", "--curl-max-redirects=0", "--volume=40", "--demuxer-lavf-o=protocol_whitelist=[http,https,tcp,tls],max_redirects=0"):
            self.assertIn(argument, command)
        self.assertNotIn("shell", spawn.call_args.kwargs)
        self.assertEqual(spawn.call_args.kwargs["umask"], 0o077)
        self.assertEqual(result["status"]["state"], "loading")

    def test_status_reports_actual_audio_playing(self):
        self.active()
        with patch.object(self.radio, "_ipc", side_effect=[False, False, 32, {"samplerate": 48000}]):
            result = self.radio.status()
        self.assertEqual(result["state"], "playing")
        self.assertEqual(result["volume"], 32)

    def test_switch_reuses_owned_player_without_stop_or_spawn_and_preserves_volume(self):
        self.cached()
        self.active()
        metadata = radio._read(self.radio.metadata, {})
        metadata.update(id="11111111-1111-1111-1111-111111111111", volume=23)
        radio._write(self.radio.metadata, metadata)
        events = []
        def validate(value):
            events.append("validate")
            return value
        def command(value):
            events.append(value)
        with patch("radio._public_stream", side_effect=validate), patch("radio.shutil.which", return_value="/usr/bin/mpv"), patch.object(self.radio, "_ipc", side_effect=command), patch.object(self.radio, "_stop") as stop, patch("radio.subprocess.Popen") as spawn, patch.object(self.radio, "status", return_value={"state": "loading"}):
            self.radio.play(STATION_ID)
        self.assertEqual(events, ["validate", ["loadfile", STATION["url"], "replace"], ["set_property", "pause", False]])
        stop.assert_not_called()
        spawn.assert_not_called()
        saved = radio._read(self.radio.metadata, {})
        self.assertEqual(saved["pid"], 123)
        self.assertEqual(saved["process_start"], "987654")
        self.assertEqual(saved["volume"], 23)
        self.assertEqual(saved["id"], STATION_ID)
        self.assertEqual(saved["expected_url"], STATION["url"])

    def test_failed_load_does_not_replace_metadata_or_spawn(self):
        self.cached()
        self.active()
        before = self.radio.metadata.read_bytes()
        for error in (RuntimeError("identity changed"), RuntimeError("command rejected"), TimeoutError()):
            with self.subTest(error=str(error)), patch("radio._public_stream", return_value=STATION["url"]), patch("radio.shutil.which", return_value="/usr/bin/mpv"), patch.object(self.radio, "_ipc", side_effect=error), patch("radio.subprocess.Popen") as spawn, self.assertRaises(type(error)):
                self.radio.play(STATION_ID)
            self.assertEqual(self.radio.metadata.read_bytes(), before)
            spawn.assert_not_called()

    def test_missing_socket_with_same_live_player_does_not_spawn_duplicate(self):
        self.cached()
        self.active()
        with patch("radio._public_stream", return_value=STATION["url"]), patch("radio.shutil.which", return_value="/usr/bin/mpv"), patch("radio._process_start", return_value="987654"), patch("radio.subprocess.Popen") as spawn, self.assertRaisesRegex(RuntimeError, "starting or busy"):
            self.radio.play(STATION_ID)
        spawn.assert_not_called()

    def test_dead_player_stale_socket_is_replaced_safely(self):
        self.cached()
        self.active()
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(str(self.radio.socket))
        listener.close()
        self.radio.socket.chmod(0o600)
        process = Mock(pid=456)
        process.poll.return_value = None
        def start(command, **options):
            self.assertFalse(self.radio.socket.exists())
            self.radio.socket.touch(mode=0o600)
            return process
        with patch("radio._public_stream", return_value=STATION["url"]), patch("radio.shutil.which", return_value="/usr/bin/mpv"), patch("radio._process_start", side_effect=lambda pid: "new-start" if pid == 456 else None), patch("radio.subprocess.Popen", side_effect=start) as spawn, patch.object(self.radio, "status", return_value={"state": "loading"}):
            self.radio.play(STATION_ID)
        spawn.assert_called_once()
        self.assertEqual(radio._read(self.radio.metadata, {})["pid"], 456)

    def test_switch_rejects_unsafe_socket_permissions_without_spawning(self):
        self.cached()
        self.active()
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(listener.close)
        listener.bind(str(self.radio.socket))
        self.radio.socket.chmod(0o666)
        with patch("radio._public_stream", return_value=STATION["url"]), patch("radio.shutil.which", return_value="/usr/bin/mpv"), patch("radio.subprocess.Popen") as spawn, self.assertRaisesRegex(RuntimeError, "socket"):
            self.radio.play(STATION_ID)
        spawn.assert_not_called()

    def test_unpause_failure_keeps_metadata_of_accepted_new_load(self):
        self.active()
        metadata = radio._read(self.radio.metadata, {})
        with patch.object(self.radio, "_ipc", side_effect=[None, RuntimeError("pause failed")]), self.assertRaisesRegex(RuntimeError, "pause failed"):
            self.radio._replace_stream(STATION["url"], STATION, metadata, 40)
        self.assertEqual(radio._read(self.radio.metadata, {})["expected_url"], STATION["url"])

    def test_pending_switch_does_not_mislabel_previous_audio_as_new_station(self):
        self.active()
        metadata = radio._read(self.radio.metadata, {})
        metadata["expected_url"] = STATION["url"]
        radio._write(self.radio.metadata, metadata)
        with patch.object(self.radio, "_ipc", side_effect=[False, "https://previous.example.com/live"]):
            result = self.radio.status()
        self.assertEqual(result["state"], "loading")
        self.assertNotIn("https://", json.dumps(result))
        with patch.object(self.radio, "_ipc", side_effect=[True, None]):
            self.assertEqual(self.radio.status()["state"], "error")
        with patch.object(self.radio, "_ipc", side_effect=[False, STATION["url"], False, 23, {"samplerate": 48000}]):
            result = self.radio.status()
        self.assertEqual(result["state"], "playing")
        self.assertEqual(result["volume"], 23)

    def test_public_stream_validation_precedes_any_player_command(self):
        self.cached()
        self.active()
        with patch("radio._public_stream", side_effect=ValueError("Private stream")), patch.object(self.radio, "_ipc") as ipc, patch("radio.subprocess.Popen") as spawn, self.assertRaises(ValueError):
            self.radio.play(STATION_ID)
        ipc.assert_not_called()
        spawn.assert_not_called()

    def test_status_reports_loading_when_audio_not_ready(self):
        self.active()
        with patch.object(self.radio, "_ipc", side_effect=[False, False, 40, None]):
            self.assertEqual(self.radio.status()["state"], "loading")

    def test_status_detects_switch_during_property_poll(self):
        self.active()
        metadata = radio._read(self.radio.metadata, {})
        metadata["expected_url"] = STATION["url"]
        radio._write(self.radio.metadata, metadata)
        def query(command, **options):
            if command[-1] == "audio-params":
                current = dict(metadata, id="11111111-1111-1111-1111-111111111111", name="New station",
                               expected_url="https://new.example.com/live", volume=27)
                radio._write(self.radio.metadata, current)
                return {"samplerate": 48000}
            return {"idle-active": False, "path": STATION["url"], "pause": False, "volume": 40}[command[-1]]
        with patch.object(self.radio, "_ipc", side_effect=query):
            result = self.radio.status()
        self.assertEqual(result["state"], "loading")
        self.assertEqual(result["name"], "New station")
        self.assertNotEqual(result["station_id"], STATION_ID)
        self.assertEqual(result["volume"], 27)

    def test_status_detects_stop_during_property_poll(self):
        self.active()
        def query(command, **options):
            if command[-1] == "audio-params":
                radio._write(self.radio.metadata, {"requested": False, "volume": 40})
                return {"samplerate": 48000}
            return {"idle-active": False, "pause": False, "volume": 40}[command[-1]]
        with patch.object(self.radio, "_ipc", side_effect=query):
            result = self.radio.status()
        self.assertEqual(result["state"], "stopped")
        self.assertEqual(result["station_id"], "")

    def test_status_reports_paused(self):
        self.active()
        with patch.object(self.radio, "_ipc", side_effect=[False, True, 40, {"samplerate": 48000}]):
            self.assertEqual(self.radio.status()["state"], "paused")

    def test_status_does_not_assume_playing_after_player_failure(self):
        self.active()
        with patch.object(self.radio, "_ipc", side_effect=FileNotFoundError()):
            self.assertEqual(self.radio.status()["state"], "error")

    def test_playback_active_uses_one_bounded_ipc(self):
        self.active()
        with patch.object(self.radio, "_ipc", return_value=False) as ipc:
            self.assertTrue(self.radio.playback_active())
        ipc.assert_called_once_with(["get_property", "idle-active"], timeout=0.15)

    def test_conservative_guard_keeps_live_verified_player_paused_on_timeout(self):
        self.active()
        def timeout(*arguments, **options):
            self.radio._verified_pid = 123
            raise TimeoutError()
        with patch.object(self.radio, "_ipc", side_effect=timeout), patch("radio._process_start", return_value="987654"):
            self.assertTrue(self.radio.playback_may_be_active())

    def test_conservative_guard_does_not_pause_for_dead_or_reused_pid(self):
        self.active()
        def timeout(*arguments, **options):
            self.radio._verified_pid = 123
            raise TimeoutError()
        for started in (None, "different"):
            with self.subTest(started=started), patch.object(self.radio, "_ipc", side_effect=timeout), patch("radio._process_start", return_value=started):
                self.assertFalse(self.radio.playback_may_be_active())

    def test_conservative_guard_requires_verified_identity(self):
        self.active()
        with patch.object(self.radio, "_ipc", side_effect=TimeoutError()), patch("radio._process_start", return_value="987654"):
            self.assertFalse(self.radio.playback_may_be_active())

    def test_conservative_guard_false_when_missing_refused_or_not_owned(self):
        self.active()
        for error in (FileNotFoundError(), ConnectionRefusedError(), RuntimeError("wrong owner")):
            with self.subTest(error=type(error).__name__), patch.object(self.radio, "_ipc", side_effect=error):
                self.assertFalse(self.radio.playback_may_be_active())

    def test_conservative_guard_actual_idle_is_false(self):
        self.active()
        with patch.object(self.radio, "_ipc", return_value=True):
            self.assertFalse(self.radio.playback_may_be_active())

    def test_ipc_rejects_wrong_peer_before_sending(self):
        self.active()
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(listener.close)
        listener.bind(str(self.radio.socket))
        self.radio.socket.chmod(0o600)
        connection = MagicMock()
        connection.__enter__.return_value = connection
        connection.getsockopt.return_value = struct.pack("3i", 999, os.getuid(), os.getgid())
        with patch("radio.socket.socket", return_value=connection), self.assertRaisesRegex(RuntimeError, "identity"):
            self.radio._ipc(["quit"])
        connection.sendall.assert_not_called()

    def test_ipc_cumulative_event_budget_is_bounded(self):
        self.active()
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(listener.close)
        listener.bind(str(self.radio.socket))
        self.radio.socket.chmod(0o600)
        connection = MagicMock()
        connection.__enter__.return_value = connection
        connection.getsockopt.return_value = struct.pack("3i", 123, os.getuid(), os.getgid())
        connection.recv.return_value = b'{"event":"tick"}\n' * 256
        with patch("radio.socket.socket", return_value=connection), patch("radio._process_start", return_value="987654"), self.assertRaisesRegex(RuntimeError, "respond"):
            self.radio._ipc(["get_property", "idle-active"])
        self.assertLess(connection.recv.call_count, 20)

    def test_ipc_rejects_reused_or_missing_process_identity_before_sending(self):
        self.active()
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(listener.close)
        listener.bind(str(self.radio.socket))
        self.radio.socket.chmod(0o600)
        connection = MagicMock()
        connection.__enter__.return_value = connection
        connection.getsockopt.return_value = struct.pack("3i", 123, os.getuid(), os.getgid())
        for started in (None, "different-start", ""):
            with self.subTest(started=started), patch("radio.socket.socket", return_value=connection), patch("radio._process_start", return_value=started), self.assertRaisesRegex(RuntimeError, "identity"):
                self.radio._ipc(["loadfile", STATION["url"], "replace"])
        connection.sendall.assert_not_called()
        self.assertIsNone(self.radio._verified_pid)

    def test_ipc_requires_stored_starttime_and_accepts_matching_owned_player(self):
        self.active()
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(listener.close)
        listener.bind(str(self.radio.socket))
        self.radio.socket.chmod(0o600)
        connection = MagicMock()
        connection.__enter__.return_value = connection
        connection.getsockopt.return_value = struct.pack("3i", 123, os.getuid(), os.getgid())
        connection.recv.return_value = b'{"request_id":1,"error":"success","data":false}\n'
        metadata = radio._read(self.radio.metadata, {})
        metadata.pop("process_start")
        radio._write(self.radio.metadata, metadata)
        with patch("radio.socket.socket", return_value=connection), patch("radio._process_start", return_value="987654"), self.assertRaisesRegex(RuntimeError, "identity"):
            self.radio._ipc(["get_property", "idle-active"])
        connection.sendall.assert_not_called()
        self.active()
        with patch("radio.socket.socket", return_value=connection), patch("radio._process_start", return_value="987654"):
            self.assertFalse(self.radio._ipc(["get_property", "idle-active"]))
        connection.sendall.assert_called_once()
        self.assertEqual(self.radio._verified_pid, 123)

    def test_stop_without_player_does_not_kill_anything(self):
        with patch("radio.subprocess.Popen") as spawn, patch("radio.os.kill") as kill:
            self.assertEqual(self.radio.stop()["status"]["state"], "stopped")
        spawn.assert_not_called()
        kill.assert_not_called()

    def test_volume_bounded_and_saved_when_stopped(self):
        for value in (-1, 101, True, "5; touch x", "-1", None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.radio.volume(value)
        self.assertEqual(self.radio.volume("25")["status"]["volume"], 25)

    def test_volume_updates_only_private_ipc(self):
        self.active()
        with patch.object(self.radio, "_ipc") as ipc, patch.object(self.radio, "status", return_value={"state": "playing"}):
            self.radio.volume(20)
        ipc.assert_called_once_with(["set_property", "volume", 20])

    def test_wrong_socket_owner_or_type_denied(self):
        self.radio.socket.touch(mode=0o600)
        with self.assertRaisesRegex(RuntimeError, "socket"):
            self.radio._ipc(["quit"])

    def test_main_errors_are_json_and_do_not_spawn(self):
        output = io.StringIO()
        with patch("radio.Radio", return_value=self.radio), patch("radio.subprocess.Popen") as spawn, contextlib.redirect_stdout(output):
            radio.main(["play", "--unsafe"])
        self.assertTrue(json.loads(output.getvalue())["error"])
        spawn.assert_not_called()


if __name__ == "__main__":
    unittest.main()
