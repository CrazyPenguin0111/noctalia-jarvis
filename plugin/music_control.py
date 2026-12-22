"""Targeted local Spotify and YTMDesktop control through MPRIS and native URIs."""

from __future__ import annotations

import json
import math
import re
import shutil
import subprocess
import sys
import time
import unicodedata
from urllib.parse import parse_qs, urlsplit


CLIENTS = {"spotify": "Spotify", "youtube-music": "YouTube Music"}
SERVICES = {"spotify": "org.mpris.MediaPlayer2.spotify", "youtube-music": "org.mpris.MediaPlayer2.ytmdesktop"}
METHODS = {"play": "Play", "pause": "Pause", "toggle": "PlayPause", "next": "Next", "previous": "Previous", "stop": "Stop"}
PLAYER_PATH = "/org/mpris/MediaPlayer2"
PLAYER_INTERFACE = "org.mpris.MediaPlayer2.Player"
ROOT_INTERFACE = "org.mpris.MediaPlayer2"
PROPERTIES_INTERFACE = "org.freedesktop.DBus.Properties"
START_SECONDS = 12
OPEN_POLLS = 40


def _client(value, allow_auto=True):
    if not isinstance(value, str) or (value not in CLIENTS and not (allow_auto and value == "auto")):
        raise ValueError("Choose spotify or youtube-music" + (", or auto for an unambiguous running player." if allow_auto else "."))
    return value


def _percent(value):
    if isinstance(value, bool) or not re.fullmatch(r"[0-9]{1,3}", str(value)) or not 0 <= int(value) <= 100:
        raise ValueError("Music volume must be a whole number from 0 to 100.")
    return int(value)


def _clean(value, limit=300):
    if not isinstance(value, str):
        return ""
    return "".join(character for character in value if not unicodedata.category(character).startswith("C"))[:limit]


def _variant(properties, name, signature, default=None):
    value = properties.get(name)
    if not isinstance(value, dict) or value.get("type") != signature:
        return default
    data = value.get("data")
    valid = {"b": lambda: type(data) is bool, "s": lambda: isinstance(data, str),
             "o": lambda: isinstance(data, str), "as": lambda: isinstance(data, list) and all(isinstance(item, str) for item in data),
             "d": lambda: type(data) in (float, int) and math.isfinite(data), "a{sv}": lambda: isinstance(data, dict)}
    return data if signature in valid and valid[signature]() else default


def media_uri(client, value):
    _client(client, allow_auto=False)
    if (not isinstance(value, str) or not value or len(value) > 2048 or "\\" in value
            or any(character.isspace() or unicodedata.category(character).startswith("C") for character in value)):
        raise ValueError("Provide one Spotify or YouTube Music track link without whitespace or control characters.")
    if client == "spotify" and re.fullmatch(r"spotify:(track|album|playlist|artist):[A-Za-z0-9]{22}", value):
        return value
    if client == "youtube-music" and re.fullmatch(r"ytmd://play/[A-Za-z0-9_-]{11}(?:/[A-Za-z0-9_-]{10,200})?", value):
        return value
    parsed = urlsplit(value)
    if parsed.scheme != "https" or parsed.username is not None or parsed.password is not None or parsed.port not in (None, 443):
        raise ValueError("Use an HTTPS music link or a supported native music URI, not a local file or command.")
    if client == "spotify" and parsed.hostname == "open.spotify.com":
        match = re.fullmatch(r"/(?:intl-[a-z]{2}/)?(track|album|playlist|artist)/([A-Za-z0-9]{22})/?", parsed.path)
        if match:
            return "spotify:" + match[1] + ":" + match[2]
    if client == "youtube-music":
        query = parse_qs(parsed.query, keep_blank_values=True, max_num_fields=30)
        video = None
        if parsed.hostname in {"music.youtube.com", "youtube.com", "www.youtube.com"} and parsed.path == "/watch" and len(query.get("v", [])) == 1:
            video = query["v"][0]
        elif parsed.hostname == "youtu.be":
            video = parsed.path.removeprefix("/")
        playlists = query.get("list", [])
        if video and re.fullmatch(r"[A-Za-z0-9_-]{11}", video) and len(playlists) <= 1:
            if not playlists:
                return "ytmd://play/" + video
            if re.fullmatch(r"[A-Za-z0-9_-]{10,200}", playlists[0]):
                return "ytmd://play/" + video + "/" + playlists[0]
    raise ValueError("Use a Spotify track/album/playlist/artist link, or a YouTube watch link with a video ID. Song-name search and playlist-only YouTube links are not supported.")


def track_identifier(client, uri):
    if client == "spotify":
        match = re.fullmatch(r"spotify:track:([A-Za-z0-9]{22})", uri)
    else:
        match = re.fullmatch(r"ytmd://play/([A-Za-z0-9_-]{11})(?:/[A-Za-z0-9_-]{10,200})?", uri)
    return match[1] if match else None


def matches_track(player, identifier):
    if not identifier:
        return False
    identities = []
    if player.get("url"):
        try:
            identity = track_identifier(player["client"], media_uri(player["client"], player["url"]))
            if identity:
                identities.append(identity)
        except ValueError:
            pass
    pattern = (r"/com/spotify/track/([A-Za-z0-9]{22})" if player["client"] == "spotify"
               else r"/org/(?:xosms|mpris)/MediaPlayer2/Track/((?:[A-Za-z0-9]|_2d|_5f){11})")
    match = re.fullmatch(pattern, player.get("track_id", ""))
    if match:
        identity = match[1]
        if player["client"] == "youtube-music":
            identity = re.sub(r"_(2d|5f)", lambda escaped: "-" if escaped[1] == "2d" else "_", identity)
        identities.append(identity)
    return bool(identities) and all(identity == identifier for identity in identities)


class MusicControl:
    def _run(self, arguments, *, detach=False):
        executable = shutil.which(arguments[0])
        if executable is None:
            raise RuntimeError("Required local music tool is not installed: " + arguments[0] + ".")
        try:
            result = subprocess.run([executable, *arguments[1:]], stdin=subprocess.DEVNULL,
                                    stdout=subprocess.DEVNULL if detach else subprocess.PIPE,
                                    stderr=subprocess.DEVNULL if detach else subprocess.PIPE,
                                    text=True, timeout=8, check=False, start_new_session=detach)
        except subprocess.TimeoutExpired:
            raise RuntimeError("The music command timed out; its outcome is unknown. Check music status before retrying.") from None
        if result.returncode:
            raise RuntimeError("The local music client did not accept the command. Check that it is running, signed in, and has media controls enabled.")
        output = result.stdout or ""
        if len(output) > 262144:
            raise RuntimeError("The local music client returned an oversized response.")
        return output

    def _bus(self, *arguments, signature=None):
        output = self._run(["busctl", "--user", "--auto-start=no", "--timeout=5s", "--json=short", *arguments])
        if signature is None:
            return None
        try:
            response = json.loads(output)
            if not isinstance(response, dict) or response.get("type") != signature or not isinstance(response.get("data"), list) or len(response["data"]) != 1:
                raise ValueError()
            return response["data"][0]
        except (ValueError, TypeError):
            raise RuntimeError("The local music client returned an invalid response.") from None

    def _properties(self, owner, interface):
        result = self._bus("call", owner, PLAYER_PATH, PROPERTIES_INTERFACE, "GetAll", "s", interface, signature="a{sv}")
        if not isinstance(result, dict):
            raise RuntimeError("The local music client returned invalid player properties.")
        return result

    def _read(self, client, service, owner):
        properties = self._properties(owner, PLAYER_INTERFACE)
        metadata = _variant(properties, "Metadata", "a{sv}", {})
        status = _variant(properties, "PlaybackStatus", "s", "Unknown")
        volume = _variant(properties, "Volume", "d")
        return {"client": client, "name": CLIENTS[client], "service": service, "_owner": owner,
                "playback_status": status if status in {"Playing", "Paused", "Stopped"} else "Unknown",
                "title": _clean(_variant(metadata, "xesam:title", "s")),
                "artists": [_clean(artist) for artist in _variant(metadata, "xesam:artist", "as", [])[:10]],
                "url": _clean(_variant(metadata, "xesam:url", "s"), 2048),
                "track_id": _clean(_variant(metadata, "mpris:trackid", "o"), 500),
                "volume_percent": round(volume * 100, 2) if volume is not None and 0 <= volume <= 10 else None,
                "capabilities": {name: _variant(properties, name, "b", False) for name in
                                 ("CanControl", "CanPlay", "CanPause", "CanGoNext", "CanGoPrevious")}}

    def players(self, requested_client="auto"):
        _client(requested_client)
        names = self._bus("call", "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "ListNames", signature="as")
        if not isinstance(names, list) or len(names) > 4096 or not all(isinstance(name, str) for name in names):
            raise RuntimeError("The desktop session returned an invalid player list.")
        players = []
        for name in sorted(set(names)):
            client = next((client for client, service in SERVICES.items() if re.fullmatch(re.escape(service) + r"(?:\.[A-Za-z0-9_]+)*", name)), None)
            if client is None or (requested_client != "auto" and client != requested_client):
                continue
            if len(players) >= 16:
                raise RuntimeError("Too many music clients are running. Close duplicate clients and try again.")
            owner = self._bus("call", "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "GetNameOwner", "s", name, signature="s")
            if not isinstance(owner, str) or not re.fullmatch(r":[0-9]+\.[0-9]+", owner):
                raise RuntimeError("The music client's local connection could not be verified.")
            players.append(self._read(client, name, owner))
        return players

    def _catalog(self):
        from actions import _app_catalog
        return _app_catalog()

    def _launch(self, client, uri=None):
        _client(client, allow_auto=False)
        desktop = self._catalog().get(client)
        if desktop is None:
            raise RuntimeError(CLIENTS[client] + " is not installed in the local application catalog.")
        arguments = ["gio", "launch", str(desktop)]
        if uri is not None:
            arguments.append(media_uri(client, uri))
        self._run(arguments, detach=True)

    def launch(self, client):
        self._launch(client)
        return {"ok": True, "action": "launch", "client": client, "state": "requested", "confirmed": False,
                "message": "Requested opening " + CLIENTS[client] + ". Playback has not been verified."}

    def _select(self, client, players):
        matches = [player for player in players if client == "auto" or player["client"] == client]
        if len(matches) > 1 and client == "auto":
            playing = [player for player in matches if player["playback_status"] == "Playing"]
            if len(playing) == 1:
                return playing[0]
        if len(matches) > 1:
            raise RuntimeError("More than one music player matches. Specify Spotify or YouTube Music, or close duplicate instances.")
        return matches[0] if matches else None

    def _resolve(self, client, *, start=False):
        _client(client)
        player = self._select(client, self.players(client))
        if player is not None:
            return player
        if not start or client == "auto":
            raise RuntimeError("No matching music player is running. Say 'play music on Spotify' or 'play music on YouTube Music' to open a specific client.")
        self._launch(client)
        deadline = time.monotonic() + START_SECONDS
        while time.monotonic() < deadline:
            time.sleep(0.4)
            player = self._select(client, self.players(client))
            if player is not None:
                return player
        raise RuntimeError(CLIENTS[client] + " was opened, but its player is not ready. Sign in and select a song in the app. For YTMDesktop, enable Settings → Integrations → Enhanced media service. Playback was not verified.")

    def status(self, client="auto"):
        _client(client)
        catalog = self._catalog()
        players = [self._public(player) for player in self.players(client)]
        return {"ok": True, "action": "status", "clients": [{"client": name, "name": label, "installed": name in catalog,
                "mpris_available": any(player["client"] == name for player in players)} for name, label in CLIENTS.items() if client == "auto" or client == name],
                "players": players, "notice": "Only local Spotify and YTMDesktop players are listed; browser videos are excluded. An app may be open without exposing its player yet."}

    @staticmethod
    def _public(player):
        return {key: value for key, value in player.items() if not key.startswith("_")}

    def _after(self, action, before, expected=None, volume=None):
        observed = before
        confirmed = False
        for attempt in range(5):
            if attempt:
                time.sleep(0.2)
            try:
                observed = self._read(before["client"], before["service"], before["_owner"])
            except RuntimeError:
                break
            if expected:
                confirmed = observed["playback_status"] == expected
            elif volume is not None:
                confirmed = observed["volume_percent"] is not None and abs(observed["volume_percent"] - volume) < 0.5
            else:
                confirmed = bool(before["track_id"] and observed["track_id"] and before["track_id"] != observed["track_id"])
            if confirmed:
                break
        message = CLIENTS[before["client"]] + ": "
        if confirmed:
            message += "volume is " + str(volume) + " percent." if volume is not None else (
                "playback is " + observed["playback_status"].lower() + "." if expected else "track changed.")
        else:
            message += "the " + action + " request was accepted, but its result is not yet verified."
        return {"ok": True, "action": action, "state": "confirmed" if confirmed else "requested", "confirmed": confirmed,
                "player": self._public(observed), "message": message}

    def control(self, action, client="auto"):
        if action not in METHODS:
            raise ValueError("Unsupported music playback action.")
        player = self._resolve(client, start=action == "play")
        capability = {"play": "CanPlay", "pause": "CanPause", "next": "CanGoNext", "previous": "CanGoPrevious",
                      "toggle": "CanPause" if player["playback_status"] == "Playing" else "CanPlay", "stop": "CanControl"}[action]
        if not player["capabilities"]["CanControl"] or not player["capabilities"][capability]:
            raise RuntimeError(CLIENTS[player["client"]] + " cannot perform that action right now. Sign in and select a playable track in the app.")
        self._bus("call", player["_owner"], PLAYER_PATH, PLAYER_INTERFACE, METHODS[action])
        expected = {"play": "Playing", "pause": "Paused", "stop": "Stopped",
                    "toggle": "Paused" if player["playback_status"] == "Playing" else "Playing"}.get(action)
        return self._after(action, player, expected=expected)

    def volume(self, client, value):
        percent = _percent(value)
        player = self._resolve(client)
        if not player["capabilities"]["CanControl"] or player["volume_percent"] is None:
            raise RuntimeError("This client does not expose controllable player volume.")
        self._bus("set-property", player["_owner"], PLAYER_PATH, PLAYER_INTERFACE, "Volume", "d", str(percent / 100))
        return self._after("volume", player, volume=percent)

    def open(self, client, value):
        uri = media_uri(client, value)
        player = self._resolve(client, start=True)
        identifier = track_identifier(client, uri)
        if not matches_track(player, identifier):
            if client == "spotify":
                root = self._properties(player["_owner"], ROOT_INTERFACE)
                if "spotify" not in _variant(root, "SupportedUriSchemes", "as", []):
                    raise RuntimeError("This Spotify client does not expose native URI playback through MPRIS.")
                self._bus("call", player["_owner"], PLAYER_PATH, PLAYER_INTERFACE, "OpenUri", "s", uri)
            else:
                self._launch(client, uri)
        observed = player
        matched = False
        confirmed = False
        play_requested = False
        for attempt in range(OPEN_POLLS if identifier else 1):
            if attempt:
                time.sleep(0.25)
            try:
                observed = self._read(client, player["service"], player["_owner"])
            except RuntimeError:
                break
            matched = matches_track(observed, identifier)
            if not matched:
                continue
            if observed["playback_status"] == "Playing":
                confirmed = True
                break
            capabilities = observed["capabilities"]
            if (not play_requested and observed["playback_status"] in {"Paused", "Stopped"}
                    and capabilities["CanControl"] and capabilities["CanPlay"]):
                self._bus("call", player["_owner"], PLAYER_PATH, PLAYER_INTERFACE, "Play")
                play_requested = True
        message = (CLIENTS[client] + " is playing the requested track: " + observed["title"] + "." if confirmed else
                   "The requested track is selected in " + CLIENTS[client] + ", but playback is not confirmed." if matched else
                   CLIENTS[client] + " did not confirm the requested track. Do not resume the old queue or claim it is playing; check the app.")
        if not identifier:
            message = "Opened the requested collection in " + CLIENTS[client] + ". Playback of a specific track is not verified."
        return {"ok": True, "action": "open", "client": client, "state": "confirmed" if confirmed else "requested",
                "confirmed": confirmed, "matched_track": matched, "requested_uri": uri, "requested_track_id": identifier,
                "player": self._public(observed), "message": message}


def dispatch(arguments, control=None):
    control = control or MusicControl()
    if arguments and arguments[0] in {"list", "status"} and len(arguments) <= 2:
        return control.status(_client(arguments[1]) if len(arguments) == 2 else "auto")
    if arguments and arguments[0] in METHODS and len(arguments) <= 2:
        return control.control(arguments[0], _client(arguments[1]) if len(arguments) == 2 else "auto")
    if len(arguments) == 2 and arguments[0] == "launch":
        return control.launch(_client(arguments[1], allow_auto=False))
    if len(arguments) == 3 and arguments[0] == "volume":
        return control.volume(_client(arguments[1]), _percent(arguments[2]))
    if len(arguments) == 3 and arguments[0] == "open":
        client = _client(arguments[1], allow_auto=False)
        return control.open(client, media_uri(client, arguments[2]))
    raise ValueError("Usage: music_control.py status [PLAYER] | launch PLAYER | play|pause|toggle|next|previous|stop [PLAYER] | volume PLAYER 0..100 | open PLAYER URL. PLAYER is spotify, youtube-music, or auto for an unambiguous running client.")


def main(arguments=None):
    try:
        result = dispatch(list(sys.argv[1:] if arguments is None else arguments))
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError, KeyboardInterrupt) as error:
        result = {"ok": False, "error": _clean(str(error), 600) or "Music control cancelled."}
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
