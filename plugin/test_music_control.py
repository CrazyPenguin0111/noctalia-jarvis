import contextlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import unittest
from unittest.mock import Mock, patch

import music_control as music


SPOTIFY_ID = "AbCdEfGhIjKlMnOpQrStUv"
VIDEO_ID = "AbCdEfGhI_1"
PLAYLIST_ID = "PL0123456789abcd"


def variant(signature, value):
    return {"type": signature, "data": value}


def properties(status="Paused"):
    return {"PlaybackStatus": variant("s", status), "Volume": variant("d", 0.5),
            "Metadata": variant("a{sv}", {"xesam:title": variant("s", "Example song"),
                "xesam:artist": variant("as", ["Example artist"]), "mpris:trackid": variant("o", "/tracks/first")}),
            **{name: variant("b", True) for name in ("CanControl", "CanPlay", "CanPause", "CanGoNext", "CanGoPrevious")}}


class ValidationTests(unittest.TestCase):
    def test_youtube_identity_decodes_canonical_dbus_escapes_once(self):
        examples = (("Tq_lUu1PWwA", "Tq_5flUu1PWwA"), ("AbCdEfGhI-1", "AbCdEfGhI_2d1"),
                    ("_AbCdEfGh-1", "_5fAbCdEfGh_2d1"), ("ABC_2dEFGHI", "ABC_5f2dEFGHI"),
                    ("vCOd8IexY1M", "vCOd8IexY1M"))
        for identifier, encoded in examples:
            for namespace in ("xosms", "mpris"):
                with self.subTest(identifier=identifier, namespace=namespace):
                    player = {"client": "youtube-music", "url": "",
                              "track_id": "/org/" + namespace + "/MediaPlayer2/Track/" + encoded}
                    self.assertTrue(music.matches_track(player, identifier))
                    self.assertFalse(music.matches_track(player, "DifferentID"))

    def test_malformed_or_unrelated_paths_cannot_confirm_youtube_identity(self):
        for suffix in ("Tq_lUu1PWwA", "Tq_5FlUu1PWwA", "Tq_00lUu1PWwA", "Tq_2flUu1PWwA",
                       "Tq_5flUu1PWwA/extra", "Tq_5flUu1PWw", "Tq_5flUu1PWwAA", "Tq_5glUu1PWwA"):
            with self.subTest(suffix=suffix):
                player = {"client": "youtube-music", "url": "", "title": "Gaffed Card",
                          "track_id": "/org/xosms/MediaPlayer2/Track/" + suffix}
                self.assertFalse(music.matches_track(player, "Tq_lUu1PWwA"))
        player["track_id"] = "/unrelated/Track/Tq_5flUu1PWwA"
        self.assertFalse(music.matches_track(player, "Tq_lUu1PWwA"))

    def test_encoded_track_id_must_agree_with_any_verified_url(self):
        player = {"client": "youtube-music", "url": "https://youtu.be/vCOd8IexY1M",
                  "track_id": "/org/xosms/MediaPlayer2/Track/Tq_5flUu1PWwA"}
        self.assertFalse(music.matches_track(player, "vCOd8IexY1M"))
        self.assertFalse(music.matches_track(player, "Tq_lUu1PWwA"))
        player["url"] = "https://youtu.be/Tq_lUu1PWwA"
        self.assertTrue(music.matches_track(player, "Tq_lUu1PWwA"))

    def test_spotify_links_are_canonicalized_without_tracking(self):
        for category in ("track", "album", "playlist", "artist"):
            uri = "spotify:" + category + ":" + SPOTIFY_ID
            self.assertEqual(music.media_uri("spotify", uri), uri)
            for prefix in ("", "intl-en/"):
                self.assertEqual(music.media_uri("spotify", "https://open.spotify.com/" + prefix + category + "/" + SPOTIFY_ID + "?si=tracking#discard"), uri)

    def test_youtube_links_use_the_native_app_not_the_browser(self):
        for hostname in ("music.youtube.com", "youtube.com", "www.youtube.com"):
            url = "https://" + hostname + "/watch?v=" + VIDEO_ID
            self.assertEqual(music.media_uri("youtube-music", url), "ytmd://play/" + VIDEO_ID)
            self.assertEqual(music.media_uri("youtube-music", url + "&list=" + PLAYLIST_ID), "ytmd://play/" + VIDEO_ID + "/" + PLAYLIST_ID)
        self.assertEqual(music.media_uri("youtube-music", "https://youtu.be/" + VIDEO_ID + "?si=tracking"), "ytmd://play/" + VIDEO_ID)
        self.assertEqual(music.media_uri("youtube-music", "ytmd://play/" + VIDEO_ID), "ytmd://play/" + VIDEO_ID)

    def test_untrusted_links_are_rejected_before_launch(self):
        urls = ("file:///etc/passwd", "javascript:alert(1)", "spotify:search:example", "ytmd://settings", "$(touch example)",
                "https://open.spotify.com.evil/track/" + SPOTIFY_ID, "https://user:secret@open.spotify.com/track/" + SPOTIFY_ID,
                "https://open.spotify.com:444/track/" + SPOTIFY_ID, "https://open.spotify.com/track/short", "spotify:track:" + SPOTIFY_ID + "\n",
                "https://music.youtube.com/playlist?list=" + PLAYLIST_ID, "https://music.youtube.com/watch?v=" + VIDEO_ID + "&v=" + VIDEO_ID,
                "https://music.youtube.com/watch?v=" + VIDEO_ID + "&list=bad/argument", "ytmd://play/" + VIDEO_ID + "/../settings",
                "https://music.youtube.com/watch?v=" + VIDEO_ID + "\u202e", "https://youtu.be\\@evil/" + VIDEO_ID, None, "")
        for client in music.CLIENTS:
            for url in urls:
                with self.subTest(client=client, url=url), self.assertRaises(ValueError):
                    music.media_uri(client, url)

    def test_clients_and_volume_are_strict(self):
        for value in (None, True, [], "youtube", "spotify;anything", "--all", "spotify\n"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                music._client(value)
        for value in (None, True, -1, 101, "1.5", "50; anything", "50\n", " 50", "٥٠"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                music._percent(value)
        for value in (0, "50", 100):
            self.assertEqual(music._percent(value), int(value))

    def test_dispatch_validates_before_calling_control(self):
        control = Mock()
        music.dispatch(["play", "spotify"], control)
        control.control.assert_called_once_with("play", "spotify")
        music.dispatch(["pause"], control)
        self.assertEqual(control.control.call_args.args, ("pause", "auto"))
        music.dispatch(["volume", "youtube-music", "40"], control)
        control.volume.assert_called_once_with("youtube-music", 40)
        music.dispatch(["open", "youtube-music", "https://youtu.be/" + VIDEO_ID], control)
        control.open.assert_called_once_with("youtube-music", "ytmd://play/" + VIDEO_ID)
        for arguments in ([], ["search", "spotify", "song"], ["launch", "auto"], ["play", "spotify", "extra"],
                          ["volume", "auto", "101"], ["open", "auto", "https://example.com"], ["status", "all"]):
            control.reset_mock()
            with self.subTest(arguments=arguments), self.assertRaises(ValueError):
                music.dispatch(arguments, control)
            self.assertEqual(control.mock_calls, [])


class PlayerTests(unittest.TestCase):
    def setUp(self):
        self.control = music.MusicControl()
        self.names = [music.SERVICES["spotify"], music.SERVICES["youtube-music"], "org.mpris.MediaPlayer2.firefox.instance_1_42",
                      "org.mpris.MediaPlayer2.spotify_fake", "org.mpris.MediaPlayer2.chromium.instance1"]
        self.owners = {music.SERVICES["spotify"]: ":1.101", music.SERVICES["youtube-music"]: ":1.102"}
        self.state = {":1.101": properties(), ":1.102": properties()}
        self.mutations = []
        self.apply_changes = True
        self.control._bus = Mock(side_effect=self.bus)
        self.control._catalog = Mock(return_value={"spotify": Path("/apps/spotify.desktop"), "youtube-music": Path("/apps/youtube-music-desktop-app.desktop")})
        self.control._launch = Mock()
        sleeper = patch("music_control.time.sleep")
        sleeper.start()
        self.addCleanup(sleeper.stop)

    def bus(self, *arguments, signature=None):
        if arguments[:4] == ("call", "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus"):
            if arguments[4] == "ListNames":
                return self.names
            if arguments[4] == "GetNameOwner":
                return self.owners[arguments[6]]
        owner = arguments[1]
        self.assertIn(owner, self.state)
        if arguments[0] == "call" and arguments[3] == music.PROPERTIES_INTERFACE:
            if arguments[6] == music.ROOT_INTERFACE:
                return {"SupportedUriSchemes": variant("as", ["spotify"])}
            return self.state[owner]
        self.mutations.append(arguments)
        if self.apply_changes:
            if arguments[0] == "set-property":
                self.state[owner]["Volume"] = variant("d", float(arguments[-1]))
            elif arguments[4] in ("Play", "Pause", "Stop", "PlayPause"):
                previous = self.state[owner]["PlaybackStatus"]["data"]
                value = {"Play": "Playing", "Pause": "Paused", "Stop": "Stopped", "PlayPause": "Paused" if previous == "Playing" else "Playing"}[arguments[4]]
                self.state[owner]["PlaybackStatus"] = variant("s", value)
            elif arguments[4] in ("Next", "Previous"):
                self.state[owner]["Metadata"]["data"]["mpris:trackid"] = variant("o", "/tracks/second")

    def test_status_is_readonly_and_excludes_browser_videos(self):
        result = self.control.status()
        self.assertEqual([entry["client"] for entry in result["players"]], ["spotify", "youtube-music"])
        self.assertTrue(all(entry["installed"] and entry["mpris_available"] for entry in result["clients"]))
        self.assertTrue(all("_owner" not in entry for entry in result["players"]))
        self.assertEqual(self.mutations, [])
        self.control._launch.assert_not_called()

    def test_each_control_targets_only_named_unique_connection(self):
        for action, method in music.METHODS.items():
            with self.subTest(action=action):
                self.state[":1.101"] = properties()
                result = self.control.control(action, "spotify")
                self.assertTrue(result["confirmed"])
                self.assertEqual(self.mutations[-1], ("call", ":1.101", music.PLAYER_PATH, music.PLAYER_INTERFACE, method))
                self.assertEqual(self.state[":1.102"]["PlaybackStatus"]["data"], "Paused")
        self.control._launch.assert_not_called()

    def test_auto_prefers_sole_playing_music_client(self):
        self.state[":1.102"]["PlaybackStatus"] = variant("s", "Playing")
        result = self.control.control("pause")
        self.assertEqual(result["player"]["client"], "youtube-music")
        self.assertEqual(self.mutations[0][1], ":1.102")

    def test_explicit_client_does_not_query_other_players(self):
        del self.owners[music.SERVICES["youtube-music"]]
        self.assertTrue(self.control.control("play", "spotify")["confirmed"])
        self.assertEqual(len(self.mutations), 1)

    def test_ambiguous_players_are_not_guessed(self):
        for status in ("Playing", "Paused"):
            for properties in self.state.values():
                properties["PlaybackStatus"] = variant("s", status)
            with self.assertRaisesRegex(RuntimeError, "More than one"):
                self.control.control("play")
        self.assertEqual(self.mutations, [])
        self.control._launch.assert_not_called()

    def test_duplicate_named_instances_are_not_guessed(self):
        self.names.append(music.SERVICES["spotify"] + ".instance2")
        self.owners[self.names[-1]] = ":1.101"
        with self.assertRaisesRegex(RuntimeError, "More than one"):
            self.control.control("play", "spotify")
        self.assertEqual(self.mutations, [])

    def test_no_running_player_only_explicit_play_can_launch(self):
        self.names = []
        for action in ("pause", "toggle", "next", "previous", "stop"):
            with self.subTest(action=action), self.assertRaisesRegex(RuntimeError, "No matching"):
                self.control.control(action, "spotify")
        with self.assertRaisesRegex(RuntimeError, "No matching"):
            self.control.control("play", "auto")
        self.control._launch.assert_not_called()
        player = self.control._read("spotify", music.SERVICES["spotify"], ":1.101")
        self.control.players = Mock(side_effect=[[], [player]])
        self.assertTrue(self.control.control("play", "spotify")["confirmed"])
        self.control._launch.assert_called_once_with("spotify")

    def test_launch_without_mpris_does_not_claim_playback(self):
        self.names = []
        with patch.object(music, "START_SECONDS", 0), self.assertRaisesRegex(RuntimeError, "Enhanced media service"):
            self.control.control("play", "youtube-music")
        self.assertEqual(self.mutations, [])
        self.control._launch.assert_called_once_with("youtube-music")

    def test_capability_denial_never_controls_another_player(self):
        for name in ("CanControl", "CanPlay"):
            self.state[":1.101"] = properties()
            self.state[":1.101"][name] = variant("b", False)
            with self.assertRaisesRegex(RuntimeError, "cannot perform"):
                self.control.control("play", "spotify")
        self.assertEqual(self.mutations, [])

    def test_missing_capability_is_not_assumed_true(self):
        self.state[":1.101"].pop("CanControl")
        with self.assertRaises(RuntimeError):
            self.control.control("play", "spotify")
        self.assertEqual(self.mutations, [])

    def test_volume_changes_player_not_system_or_other_music(self):
        result = self.control.volume("youtube-music", 35)
        self.assertTrue(result["confirmed"])
        self.assertEqual(result["player"]["volume_percent"], 35)
        self.assertEqual(self.mutations, [("set-property", ":1.102", music.PLAYER_PATH, music.PLAYER_INTERFACE, "Volume", "d", "0.35")])
        self.assertEqual(self.state[":1.101"]["Volume"]["data"], 0.5)

    def test_unobserved_change_is_not_reported_as_success_and_is_not_retried(self):
        self.apply_changes = False
        result = self.control.control("play", "spotify")
        self.assertFalse(result["confirmed"])
        self.assertEqual(result["state"], "requested")
        self.assertIn("not yet verified", result["message"])
        self.assertEqual(len(self.mutations), 1)

    def test_metadata_is_bounded_and_not_used_as_commands(self):
        self.state[":1.101"]["Metadata"]["data"].update({"xesam:title": variant("s", "\x1b\u202e" + "X" * 500),
            "xesam:artist": variant("as", ["artist"] * 30)})
        result = self.control.status("spotify")["players"][0]
        self.assertEqual(result["title"], "X" * 300)
        self.assertEqual(len(result["artists"]), 10)
        self.assertEqual(self.mutations, [])

    def test_spotify_uri_uses_targeted_openuri(self):
        result = self.control.open("spotify", "https://open.spotify.com/track/" + SPOTIFY_ID)
        self.assertFalse(result["confirmed"])
        self.assertEqual(self.mutations, [("call", ":1.101", music.PLAYER_PATH, music.PLAYER_INTERFACE, "OpenUri", "s", "spotify:track:" + SPOTIFY_ID)])
        self.control._launch.assert_not_called()

    def test_youtube_uri_goes_to_installed_client_without_claiming_playback(self):
        result = self.control.open("youtube-music", "https://music.youtube.com/watch?v=" + VIDEO_ID)
        self.assertFalse(result["confirmed"])
        self.control._launch.assert_called_once_with("youtube-music", "ytmd://play/" + VIDEO_ID)
        self.assertEqual(self.mutations, [])

    def test_invalid_uri_never_launches_or_queries(self):
        with self.assertRaises(ValueError):
            self.control.open("spotify", "https://example.com/track")
        self.control._launch.assert_not_called()
        self.control._bus.assert_not_called()

    def select_track(self, owner, identifier, status="Paused"):
        client = "spotify" if owner == ":1.101" else "youtube-music"
        prefix = "/com/spotify/track/" if client == "spotify" else "/org/xosms/MediaPlayer2/Track/"
        if client == "youtube-music":
            identifier = identifier.replace("_", "_5f").replace("-", "_2d")
        self.state[owner]["Metadata"]["data"]["mpris:trackid"] = variant("o", prefix + identifier)
        self.state[owner]["PlaybackStatus"] = variant("s", status)

    def test_gaffed_card_reproduction_resumes_selected_escaped_track_without_relaunch(self):
        self.state[":1.102"]["Metadata"]["data"]["mpris:trackid"] = variant("o", "/org/xosms/MediaPlayer2/Track/Tq_5flUu1PWwA")
        result = self.control.open("youtube-music", "https://music.youtube.com/watch?v=Tq_lUu1PWwA")
        self.assertTrue(result["confirmed"])
        self.assertTrue(result["matched_track"])
        self.assertEqual(result["requested_track_id"], "Tq_lUu1PWwA")
        self.assertEqual(self.mutations, [("call", ":1.102", music.PLAYER_PATH, music.PLAYER_INTERFACE, "Play")])
        self.control._launch.assert_not_called()

    def test_loaded_youtube_song_is_resumed_once_and_verified_by_id(self):
        self.control._launch.side_effect = lambda client, uri: self.select_track(":1.102", VIDEO_ID)
        result = self.control.open("youtube-music", "https://music.youtube.com/watch?v=" + VIDEO_ID)
        self.assertTrue(result["confirmed"])
        self.assertTrue(result["matched_track"])
        self.assertEqual(result["requested_track_id"], VIDEO_ID)
        self.assertEqual(result["player"]["client"], "youtube-music")
        self.assertEqual(self.mutations, [("call", ":1.102", music.PLAYER_PATH, music.PLAYER_INTERFACE, "Play")])
        self.assertEqual(self.state[":1.101"]["PlaybackStatus"]["data"], "Paused")

    def test_already_playing_correct_song_does_not_restart_or_open_another_app(self):
        self.select_track(":1.102", VIDEO_ID, "Playing")
        result = self.control.open("youtube-music", "https://youtu.be/" + VIDEO_ID)
        self.assertTrue(result["confirmed"])
        self.assertEqual(self.mutations, [])
        self.control._launch.assert_not_called()

    def test_wrong_song_with_same_title_never_resumes_or_confirms(self):
        for status in ("Paused", "Playing"):
            with self.subTest(status=status):
                self.select_track(":1.102", "DifferentID", status)
                result = self.control.open("youtube-music", "https://youtu.be/" + VIDEO_ID)
                self.assertFalse(result["confirmed"])
                self.assertFalse(result["matched_track"])
                self.assertIn("Do not resume the old queue", result["message"])
                self.assertEqual(self.mutations, [])

    def test_paused_matching_song_without_effective_play_never_retries(self):
        self.select_track(":1.102", VIDEO_ID)
        self.apply_changes = False
        result = self.control.open("youtube-music", "https://youtu.be/" + VIDEO_ID)
        self.assertFalse(result["confirmed"])
        self.assertTrue(result["matched_track"])
        self.assertEqual(len(self.mutations), 1)
        self.assertEqual(self.mutations[0][-1], "Play")

    def test_link_waits_for_delayed_metadata_instead_of_playing_the_old_queue(self):
        original_read = self.control._read
        reads = 0

        def delayed_read(client, service, owner):
            nonlocal reads
            reads += 1
            if reads == 4:
                self.select_track(owner, VIDEO_ID)
            elif reads < 4:
                self.assertEqual(self.mutations, [])
            return original_read(client, service, owner)

        self.control._read = Mock(side_effect=delayed_read)
        result = self.control.open("youtube-music", "https://youtu.be/" + VIDEO_ID)
        self.assertTrue(result["confirmed"])
        self.assertEqual(len(self.mutations), 1)
        self.assertGreaterEqual(reads, 5)

    def test_spotify_matching_track_is_confirmed_without_cross_player_control(self):
        self.select_track(":1.101", SPOTIFY_ID)
        result = self.control.open("spotify", "spotify:track:" + SPOTIFY_ID)
        self.assertTrue(result["confirmed"])
        self.assertEqual(self.mutations, [("call", ":1.101", music.PLAYER_PATH, music.PLAYER_INTERFACE, "Play")])

    def test_conflicting_ids_are_not_a_match_and_titles_are_not_identity(self):
        player = {"client": "youtube-music", "url": "https://youtu.be/" + VIDEO_ID,
                  "track_id": "/org/xosms/MediaPlayer2/Track/DifferentID", "title": "Requested song"}
        self.assertFalse(music.matches_track(player, VIDEO_ID))
        player["track_id"] = ""
        self.assertTrue(music.matches_track(player, VIDEO_ID))
        player["url"] = "https://music.youtube.com.evil/watch?v=" + VIDEO_ID
        self.assertFalse(music.matches_track(player, VIDEO_ID))

    def test_player_disappearing_during_open_is_not_confirmed_or_replaced(self):
        original_read = self.control._read
        self.control._read = Mock(side_effect=[original_read("youtube-music", music.SERVICES["youtube-music"], ":1.102"),
                                              RuntimeError("Player closed")])
        result = self.control.open("youtube-music", "https://youtu.be/" + VIDEO_ID)
        self.assertFalse(result["confirmed"])
        self.assertEqual(self.mutations, [])
        self.assertEqual(self.control._read.call_count, 2)


class TransportTests(unittest.TestCase):
    def test_busctl_contract_and_invalid_responses(self):
        control = music.MusicControl()
        with patch.object(control, "_run", return_value=json.dumps({"type": "as", "data": [["player"]]})) as run:
            self.assertEqual(control._bus("call", "service", signature="as"), ["player"])
            self.assertEqual(run.call_args.args[0][:5], ["busctl", "--user", "--auto-start=no", "--timeout=5s", "--json=short"])
        for response in ("not JSON", "[]", '{"type":"s","data":["wrong"]}', '{"type":"as","data":[]}', '{"type":"as","data":[[],[]]}'):
            with self.subTest(response=response), patch.object(control, "_run", return_value=response), self.assertRaises(RuntimeError):
                control._bus("call", "service", signature="as")

    def test_launcher_is_detached_and_never_uses_shell_or_browser(self):
        control = music.MusicControl()
        with patch.object(control, "_catalog", return_value={"youtube-music": Path("/apps/music desktop.desktop")}), \
             patch("music_control.shutil.which", return_value="/usr/bin/gio"), \
             patch("music_control.subprocess.run", return_value=subprocess.CompletedProcess([], 0, None, None)) as run:
            control._launch("youtube-music", "https://youtu.be/" + VIDEO_ID)
        self.assertEqual(run.call_args.args[0], ["/usr/bin/gio", "launch", "/apps/music desktop.desktop", "ytmd://play/" + VIDEO_ID])
        options = run.call_args.kwargs
        self.assertTrue(options["start_new_session"])
        self.assertEqual(options["stdout"], subprocess.DEVNULL)
        self.assertEqual(options["stderr"], subprocess.DEVNULL)
        self.assertFalse(options.get("shell", False))

    def test_run_errors_are_not_silent_successes_or_secret_dumps(self):
        control = music.MusicControl()
        with patch("music_control.shutil.which", return_value="/usr/bin/busctl"):
            for response in (subprocess.CompletedProcess([], 1, "", "private client diagnostic"), subprocess.TimeoutExpired("busctl", 8)):
                with self.subTest(response=type(response).__name__):
                    options = {"side_effect": response} if isinstance(response, Exception) else {"return_value": response}
                    with patch("music_control.subprocess.run", **options), self.assertRaises(RuntimeError) as error:
                        control._run(["busctl"])
                    self.assertNotIn("private client diagnostic", str(error.exception))

    def test_cli_errors_are_json_and_nonzero(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            status = music.main(["unsupported"])
        self.assertEqual(status, 1)
        self.assertFalse(json.loads(output.getvalue())["ok"])


class IsolatedBusTests(unittest.TestCase):
    def test_real_busctl_against_private_fixture_players_never_desktop_players(self):
        if not shutil.which("dbus-run-session") or not shutil.which("busctl") or not Path("/usr/bin/python3").exists():
            self.skipTest("Private D-Bus integration tools are unavailable")
        probe = subprocess.run(["/usr/bin/python3", "-c", "from gi.repository import Gio, GLib"], capture_output=True, timeout=5)
        if probe.returncode:
            self.skipTest("System Python GObject bindings are unavailable")
        script = r"""
import os
import threading
from gi.repository import Gio, GLib
import music_control as music

xml = '''<node>
<interface name="org.mpris.MediaPlayer2">
  <property name="SupportedUriSchemes" type="as" access="read"/>
</interface>
<interface name="org.mpris.MediaPlayer2.Player">
  <method name="Play"/><method name="Pause"/><method name="PlayPause"/>
  <method name="Next"/><method name="Previous"/><method name="Stop"/>
  <method name="OpenUri"><arg type="s" direction="in"/></method>
  <property name="PlaybackStatus" type="s" access="read"/>
  <property name="Volume" type="d" access="readwrite"/>
  <property name="Metadata" type="a{sv}" access="read"/>
  <property name="CanControl" type="b" access="read"/>
  <property name="CanPlay" type="b" access="read"/>
  <property name="CanPause" type="b" access="read"/>
  <property name="CanGoNext" type="b" access="read"/>
  <property name="CanGoPrevious" type="b" access="read"/>
</interface></node>'''
node = Gio.DBusNodeInfo.new_for_xml(xml)
connections = {}
states = {}
def fixture(name):
    connection = Gio.DBusConnection.new_for_address_sync(os.environ['DBUS_SESSION_BUS_ADDRESS'],
        Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION, None, None)
    result = connection.call_sync('org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus', 'RequestName',
        GLib.Variant('(su)', (name, 0)), GLib.VariantType.new('(u)'), Gio.DBusCallFlags.NONE, 3000, None)
    assert result.unpack()[0] == 1
    state = {'status': 'Paused', 'volume': 0.5, 'uri': None, 'calls': [], 'track_id': '/fixture/track'}
    def method(connection, sender, path, interface, method_name, parameters, invocation):
        state['calls'].append(method_name)
        if method_name == 'Play': state['status'] = 'Playing'
        elif method_name == 'Pause': state['status'] = 'Paused'
        elif method_name == 'Stop': state['status'] = 'Stopped'
        elif method_name == 'OpenUri': state['uri'] = parameters.unpack()[0]
        invocation.return_value(None)
    def get_property(connection, sender, path, interface, property_name):
        if property_name == 'PlaybackStatus': return GLib.Variant('s', state['status'])
        if property_name == 'Volume': return GLib.Variant('d', state['volume'])
        if property_name == 'SupportedUriSchemes': return GLib.Variant('as', ['spotify'])
        if property_name == 'Metadata': return GLib.Variant('a{sv}', {
            'xesam:title': GLib.Variant('s', 'Local fixture only'),
            'xesam:artist': GLib.Variant('as', ['No audio']),
            'mpris:trackid': GLib.Variant('o', state['track_id'])})
        return GLib.Variant('b', True)
    def set_property(connection, sender, path, interface, property_name, value):
        if property_name != 'Volume': return False
        state['volume'] = value.unpack()
        return True
    for interface in node.interfaces:
        connection.register_object(music.PLAYER_PATH, interface, method, get_property, set_property)
    connections[name] = connection
    states[name] = state
for name in (*music.SERVICES.values(), 'org.mpris.MediaPlayer2.firefox.jarvis_fixture'):
    fixture(name)
loop = GLib.MainLoop()
thread = threading.Thread(target=loop.run, daemon=True)
thread.start()
try:
    control = music.MusicControl()
    discovered = control.players()
    assert len(discovered) == 2
    assert all(player['_owner'] == connections[player['service']].get_unique_name() for player in discovered)
    assert control.control('play', 'spotify')['confirmed']
    assert control.control('pause', 'auto')['confirmed']
    assert control.volume('youtube-music', 27)['player']['volume_percent'] == 27
    assert control.open('spotify', 'spotify:track:AbCdEfGhIjKlMnOpQrStUv')['state'] == 'requested'
    assert states[music.SERVICES['spotify']]['uri'] == 'spotify:track:AbCdEfGhIjKlMnOpQrStUv'
    assert states[music.SERVICES['youtube-music']]['status'] == 'Paused'
    youtube = states[music.SERVICES['youtube-music']]
    def native_fixture_launch(client, uri):
        assert client == 'youtube-music'
        assert uri == 'ytmd://play/Tq_lUu1PWwA'
        youtube['track_id'] = '/org/xosms/MediaPlayer2/Track/' + Gio.dbus_escape_object_path('Tq_lUu1PWwA')
        youtube['status'] = 'Paused'
    control._launch = native_fixture_launch
    result = control.open('youtube-music', 'https://music.youtube.com/watch?v=Tq_lUu1PWwA')
    assert result['confirmed'] and result['matched_track']
    assert result['requested_track_id'] == 'Tq_lUu1PWwA'
    assert youtube['track_id'] == '/org/xosms/MediaPlayer2/Track/Tq_5flUu1PWwA'
    assert youtube['status'] == 'Playing' and youtube['calls'] == ['Play']
    assert states['org.mpris.MediaPlayer2.firefox.jarvis_fixture']['calls'] == []
    print('Private MPRIS integration passed; no real music clients were controlled.')
finally:
    loop.quit()
    thread.join(timeout=3)
    for connection in connections.values(): connection.close_sync(None)
"""
        result = subprocess.run(["dbus-run-session", "--", "/usr/bin/python3", "-c", script],
                                cwd=Path(music.__file__).parent, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn("Private MPRIS integration passed", result.stdout)


if __name__ == "__main__":
    unittest.main()
