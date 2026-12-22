"""Explicit station discovery and private, audio-only Radio Browser playback."""

from __future__ import annotations

from contextlib import contextmanager
import fcntl
import ipaddress
import json
import math
import os
from pathlib import Path
import queue
import random
import re
import shutil
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
import uuid


MAX_RESPONSE = 524288
CACHE_SECONDS = 3600
MAX_COUNTRIES = 8
MAX_STATIONS = 12
USER_AGENT = "Noctalia-Jarvis/1.0"


def _label(value, limit=120):
    if not isinstance(value, str):
        return ""
    return " ".join("".join(character for character in value if not unicodedata.category(character).startswith("C")).split())[:limit]


def _country(value):
    if not isinstance(value, str) or not re.fullmatch("[A-Za-z]{2}", value):
        raise ValueError("Choose a country on the radio globe first.")
    return value.upper()


def _uuid(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", value):
        raise ValueError("Select a station from the current country list.")
    return str(uuid.UUID(value))


def _url(value):
    if not isinstance(value, str) or not value or len(value) > 4096 or any(character.isspace() or unicodedata.category(character).startswith("C") for character in value):
        raise ValueError("This station has an unsupported stream address.")
    try:
        parsed = urlsplit(value)
        host = parsed.hostname
        port = parsed.port
        if parsed.scheme not in ("http", "https") or not host or parsed.username is not None or parsed.password is not None or port == 0:
            raise ValueError()
        if not re.fullmatch(r"[A-Za-z0-9.:-]+", host) or host.endswith(".") or host.lower() in ("localhost", "localhost.localdomain") or host.lower().endswith((".local", ".localhost", ".internal", ".home", ".lan")):
            raise ValueError()
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            if "." not in host:
                raise ValueError()
        else:
            if not address.is_global:
                raise ValueError()
    except ValueError:
        raise ValueError("This station has an unsupported stream address.") from None
    return value


def _bounded(function, timeout=3):
    results = queue.Queue(maxsize=1)
    def worker():
        try:
            results.put((True, function()))
        except Exception as error:
            results.put((False, error))
    threading.Thread(target=worker, daemon=True).start()
    try:
        success, value = results.get(timeout=timeout)
    except queue.Empty:
        raise RuntimeError("Radio directory lookup timed out. Please try again.") from None
    if not success:
        raise RuntimeError("Radio directory is unavailable. Check your connection.") from None
    return value


def _public_stream(value):
    parsed = urlsplit(_url(value))
    addresses = _bounded(lambda: socket.getaddrinfo(parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM))
    if not addresses or any(not ipaddress.ip_address(address[4][0]).is_global for address in addresses):
        raise ValueError("Private-network radio streams are not supported.")
    return value


def _servers():
    def resolve():
        hosts = set()
        addresses = socket.getaddrinfo("all.api.radio-browser.info", 443, type=socket.SOCK_STREAM)
        for address in addresses[:12]:
            try:
                host = socket.gethostbyaddr(address[4][0])[0].lower().rstrip(".")
            except OSError:
                continue
            if re.fullmatch(r"[a-z0-9-]+\.api\.radio-browser\.info", host):
                hosts.add(host)
        return sorted(hosts)
    hosts = _bounded(resolve)
    if not hosts:
        raise RuntimeError("No Radio Browser directory mirror is available right now.")
    random.SystemRandom().shuffle(hosts)
    return hosts[:2]


class _DirectoryRedirects(HTTPRedirectHandler):
    def redirect_request(self, request, file_pointer, code, message, headers, new_url):
        parsed = urlsplit(new_url)
        if parsed.scheme != "https" or not re.fullmatch(r"[a-z0-9-]+\.api\.radio-browser\.info", parsed.hostname or "") or parsed.username is not None or parsed.password is not None or parsed.port not in (None, 443):
            raise ValueError("The radio directory returned an unsafe redirect.")
        return super().redirect_request(request, file_pointer, code, message, headers, new_url)


def _fetch_stations(country):
    query = urlencode({"countrycode": country, "hidebroken": "true", "order": "clickcount", "reverse": "true", "limit": MAX_STATIONS})
    opener = build_opener(ProxyHandler({}), _DirectoryRedirects())
    for host in _servers():
        try:
            request = Request("https://" + host + "/json/stations/search?" + query,
                              headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
            with opener.open(request, timeout=3) as response:
                payload = response.read(MAX_RESPONSE + 1)
            if len(payload) > MAX_RESPONSE:
                raise ValueError("Oversized directory response.")
            values = json.loads(payload)
            if not isinstance(values, list):
                raise ValueError("Invalid directory response.")
            stations = []
            seen = set()
            for value in values[:MAX_STATIONS]:
                try:
                    station = _station(value, country)
                except (ValueError, TypeError, AttributeError):
                    continue
                if station["id"] not in seen:
                    stations.append(station)
                    seen.add(station["id"])
            return stations
        except (OSError, ValueError):
            continue
    raise RuntimeError("Radio Browser could not load this country. Please try again shortly.")


def _station(value, country):
    if not isinstance(value, dict) or _country(value.get("countrycode")) != country or value.get("lastcheckok") != 1:
        raise ValueError("Invalid station.")
    result = {"id": _uuid(value.get("stationuuid")), "name": _label(value.get("name")),
              "country": _label(value.get("country"), 80), "countrycode": country,
              "url": _url(value.get("url_resolved")), "latitude": None, "longitude": None}
    if not result["name"]:
        raise ValueError("Station has no name.")
    for source, target, limit in (("geo_lat", "latitude", 90), ("geo_long", "longitude", 180)):
        number = value.get(source)
        if type(number) in (int, float) and math.isfinite(number) and -limit <= number <= limit:
            result[target] = number
    return result


def _cached_station(value, country):
    if not isinstance(value, dict):
        raise ValueError("Invalid cached station.")
    return _station({"stationuuid": value.get("id"), "name": value.get("name"),
                     "country": value.get("country"), "countrycode": value.get("countrycode"),
                     "url_resolved": value.get("url"), "geo_lat": value.get("latitude"),
                     "geo_long": value.get("longitude"), "lastcheckok": 1}, country)


def _read(path, default):
    try:
        with path.open("rb") as stream:
            data = stream.read(MAX_RESPONSE + 1)
        if len(data) <= MAX_RESPONSE:
            value = json.loads(data)
            if isinstance(value, dict):
                return value
    except (OSError, ValueError):
        pass
    return default


def _write(path, value):
    descriptor, temporary = tempfile.mkstemp(prefix=".radio-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _process_start(pid):
    if type(pid) is not int or pid <= 0:
        return None
    try:
        fields = (Path("/proc") / str(pid) / "stat").read_text().rpartition(")")[2].split()
        return fields[19]
    except (OSError, ValueError, IndexError):
        return None


class Radio:
    def __init__(self, runtime=None, cache=None):
        if runtime is None:
            base = os.environ.get("XDG_RUNTIME_DIR")
            if not base:
                raise RuntimeError("The desktop audio runtime is unavailable.")
            runtime = Path(base) / "noctalia-jarvis-radio"
        self.runtime = Path(runtime)
        self.cache = Path(cache) if cache is not None else Path.home() / ".cache/noctalia-jarvis/radio"
        for directory in (self.runtime, self.cache):
            if directory.is_symlink():
                raise RuntimeError("The radio state directory is not private.")
            directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            if directory.stat().st_uid != os.getuid():
                raise RuntimeError("The radio state directory has the wrong owner.")
            directory.chmod(0o700)
        self.socket = self.runtime / "mpv.sock"
        if len(os.fsencode(self.socket)) >= 104:
            raise RuntimeError("The desktop runtime path is too long for radio playback.")
        self.metadata = self.runtime / "player.json"
        self.station_cache = self.cache / "stations.json"
        self._verified_pid = None

    @contextmanager
    def locked(self):
        descriptor = os.open(self.runtime / "control.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            deadline = time.monotonic() + 2
            while True:
                try:
                    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise RuntimeError("Radio controls are busy. Please try again.")
                    time.sleep(0.05)
            yield
        finally:
            os.close(descriptor)

    def _ipc(self, command, *, wait=True, timeout=0.3, optional=False):
        self._verified_pid = None
        details = self.socket.lstat()
        if not stat.S_ISSOCK(details.st_mode) or details.st_uid != os.getuid() or details.st_mode & 0o077:
            raise RuntimeError("The private radio player socket could not be verified.")
        metadata = _read(self.metadata, {})
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(timeout)
            connection.connect(str(self.socket))
            peer_pid, peer_uid, _ = struct.unpack("3i", connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))
            started = metadata.get("process_start")
            if (peer_uid != os.getuid() or peer_pid != metadata.get("pid")
                    or not isinstance(started, str) or not started or _process_start(peer_pid) != started):
                raise RuntimeError("The radio player identity changed; no command was sent.")
            self._verified_pid = peer_pid
            connection.sendall(json.dumps({"command": command, "request_id": 1}).encode() + b"\n")
            if not wait:
                return None
            received = bytearray()
            total = 0
            deadline = time.monotonic() + timeout
            while total <= 65536 and time.monotonic() < deadline:
                connection.settimeout(max(0.001, deadline - time.monotonic()))
                chunk = connection.recv(4096)
                if not chunk:
                    break
                total += len(chunk)
                received.extend(chunk)
                while b"\n" in received:
                    line, _, remainder = received.partition(b"\n")
                    received = bytearray(remainder)
                    response = json.loads(line)
                    if isinstance(response, dict) and response.get("request_id") == 1:
                        if optional and response.get("error") == "property unavailable":
                            return None
                        if response.get("error") != "success":
                            raise RuntimeError("The radio player could not complete that command.")
                        return response.get("data")
        raise RuntimeError("The radio player did not respond.")

    def playback_active(self):
        if not _read(self.metadata, {}).get("requested"):
            return False
        try:
            return self._ipc(["get_property", "idle-active"], timeout=0.15) is False
        except (OSError, ValueError, RuntimeError):
            return False

    def playback_may_be_active(self):
        metadata = _read(self.metadata, {})
        if not metadata.get("requested"):
            return False
        try:
            return self._ipc(["get_property", "idle-active"], timeout=0.15) is False
        except TimeoutError:
            started = metadata.get("process_start")
            return (isinstance(started, str) and bool(started) and self._verified_pid == metadata.get("pid")
                    and _process_start(self._verified_pid) == started)
        except (OSError, ValueError, RuntimeError):
            return False

    def _consistent_status(self, result, metadata):
        current = _read(self.metadata, {})
        identity = ("requested", "pid", "process_start", "id", "expected_url")
        if any(current.get(field) != metadata.get(field) for field in identity):
            if current.get("requested"):
                result.update(state="loading", station_id=_label(current.get("id"), 36),
                              name=_label(current.get("name")), country=_label(current.get("country"), 80), error="")
            else:
                result.update(state="stopped", station_id="", name="", country="", error="")
            volume = current.get("volume")
            if type(volume) in (int, float) and math.isfinite(volume) and 0 <= volume <= 100:
                result["volume"] = volume
        return result

    def status(self):
        metadata = _read(self.metadata, {})
        volume = metadata.get("volume", 40)
        if type(volume) not in (int, float) or not math.isfinite(volume) or not 0 <= volume <= 100:
            volume = 40
        result = {"state": "stopped", "station_id": "", "name": "", "country": "", "volume": volume, "error": ""}
        if not metadata.get("requested"):
            return self._consistent_status(result, metadata)
        result.update(station_id=_label(metadata.get("id"), 36), name=_label(metadata.get("name")), country=_label(metadata.get("country"), 80))
        try:
            idle = self._ipc(["get_property", "idle-active"])
            expected_url = metadata.get("expected_url")
            if isinstance(expected_url, str) and self._ipc(["get_property", "path"], optional=True) != expected_url:
                if idle is True:
                    result.update(state="error", error="This station is unavailable or stopped streaming.")
                else:
                    result["state"] = "loading"
                return self._consistent_status(result, metadata)
            paused = self._ipc(["get_property", "pause"])
            actual_volume = self._ipc(["get_property", "volume"])
            if type(actual_volume) in (int, float) and math.isfinite(actual_volume):
                result["volume"] = max(0, min(100, actual_volume))
            if idle is True:
                result.update(state="error", error="This station is unavailable or stopped streaming.")
            elif idle is False:
                audio = self._ipc(["get_property", "audio-params"], optional=True)
                if isinstance(audio, dict) and audio:
                    result["state"] = "paused" if paused is True else "playing"
                else:
                    result["state"] = "loading"
            else:
                result.update(state="error", error="The radio player returned an unreadable status.")
        except (OSError, ValueError, RuntimeError):
            result.update(state="error", error="The radio player is unavailable. Select the station again to retry.")
        return self._consistent_status(result, metadata)

    def stations(self, country):
        country = _country(country)
        cache = _read(self.station_cache, {})
        existing = cache.get(country)
        fresh = isinstance(existing, dict) and type(existing.get("updated")) in (int, float) and 0 <= time.time() - existing["updated"] < CACHE_SECONDS and isinstance(existing.get("stations"), list)
        if fresh:
            stations = []
            for candidate in existing["stations"][:MAX_STATIONS]:
                try:
                    stations.append(_cached_station(candidate, country))
                except (ValueError, TypeError, AttributeError):
                    continue
        else:
            stations = _fetch_stations(country)
            with self.locked():
                cache = _read(self.station_cache, {})
                cache[country] = {"updated": time.time(), "stations": stations}
                valid = [(key, value) for key, value in cache.items() if re.fullmatch("[A-Z]{2}", key) and isinstance(value, dict) and type(value.get("updated")) in (int, float)]
                cache = dict(sorted(valid, key=lambda pair: pair[1]["updated"], reverse=True)[:MAX_COUNTRIES])
                _write(self.station_cache, cache)
        public = [{key: station.get(key) for key in ("id", "name", "country", "countrycode", "latitude", "longitude")} for station in stations if isinstance(station, dict)]
        return {"stations": public, "countrycode": country, "cached": fresh, "status": self.status(), "error": ""}

    def _stop(self):
        if self.socket.exists():
            try:
                self._ipc(["quit"], wait=False)
            except (ConnectionRefusedError, FileNotFoundError):
                details = self.socket.lstat()
                if stat.S_ISSOCK(details.st_mode) and details.st_uid == os.getuid():
                    self.socket.unlink()
            deadline = time.monotonic() + 2
            while self.socket.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            if self.socket.exists():
                raise RuntimeError("The existing radio player has not stopped yet.")
        metadata = _read(self.metadata, {})
        _write(self.metadata, {"requested": False, "volume": metadata.get("volume", 40)})

    def stop(self):
        with self.locked():
            self._stop()
        return {"stations": [], "status": self.status(), "error": ""}

    def _replace_stream(self, stream, selected, metadata, volume):
        try:
            self._ipc(["loadfile", stream, "replace"])
        except (FileNotFoundError, ConnectionRefusedError):
            started = metadata.get("process_start")
            if isinstance(started, str) and started and _process_start(metadata.get("pid")) == started:
                raise RuntimeError("The radio player is still starting or busy. Please try the station again.") from None
            try:
                details = self.socket.lstat()
            except FileNotFoundError:
                return False
            if not stat.S_ISSOCK(details.st_mode) or details.st_uid != os.getuid() or details.st_mode & 0o077:
                raise RuntimeError("The private radio player socket could not be verified.") from None
            self.socket.unlink()
            return False
        _write(self.metadata, {"requested": True, "pid": metadata.get("pid"), "process_start": metadata.get("process_start"),
                               "id": selected["id"], "name": _label(selected.get("name")),
                               "country": _label(selected.get("country"), 80), "volume": volume, "expected_url": stream})
        self._ipc(["set_property", "pause", False])
        return True

    def play(self, station_id):
        station_id = _uuid(station_id)
        cache = _read(self.station_cache, {})
        selected = None
        for country, group in list(cache.items())[:MAX_COUNTRIES]:
            if not isinstance(group, dict) or type(group.get("updated")) not in (int, float) or not 0 <= time.time() - group["updated"] < 86400 or not isinstance(group.get("stations"), list):
                continue
            for station in group["stations"][:MAX_STATIONS]:
                try:
                    station = _cached_station(station, _country(country))
                except (ValueError, TypeError, AttributeError):
                    continue
                if station["id"] == station_id:
                    selected = station
                    break
        if selected is None:
            raise ValueError("Refresh the country list and choose one of its stations.")
        stream = _public_stream(selected.get("url"))
        executable = shutil.which("mpv")
        if executable is None:
            raise RuntimeError("Install mpv to enable radio playback.")
        with self.locked():
            metadata = _read(self.metadata, {})
            volume = metadata.get("volume", 40)
            if type(volume) not in (int, float) or not math.isfinite(volume) or not 0 <= volume <= 100:
                volume = 40
            if not self._replace_stream(stream, selected, metadata, volume):
                argv = [executable, "--no-config", "--load-scripts=no", "--scripts=", "--ytdl=no", "--video=no",
                        "--audio-display=no", "--force-window=no", "--osc=no", "--osd-level=0", "--terminal=no",
                        "--input-terminal=no", "--input-default-bindings=no", "--autoload-files=no", "--access-references=no",
                        "--load-unsafe-playlists=no", "--playlist-inherit-options=no", "--cookies=no", "--tls-verify=yes",
                        "--demuxer-lavf-o=protocol_whitelist=[http,https,tcp,tls],max_redirects=0", "--network-timeout=10",
                        "--curl-max-redirects=0", "--curl-connect-timeout=5", "--curl-max-retries=1",
                        "--audio-client-name=J.A.R.V.I.S Radio", "--idle=yes", "--volume=" + str(volume),
                        "--input-ipc-server=" + str(self.socket), "--", stream]
                environment = {key: os.environ[key] for key in ("HOME", "USER", "LOGNAME", "LANG", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS", "PULSE_SERVER", "PIPEWIRE_REMOTE") if key in os.environ}
                environment["PATH"] = "/usr/bin:/bin"
                process = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                           cwd=self.runtime, env=environment, start_new_session=True, umask=0o077)
                _write(self.metadata, {"requested": True, "pid": process.pid, "process_start": _process_start(process.pid), "id": station_id,
                                       "name": _label(selected.get("name")), "country": _label(selected.get("country"), 80), "volume": volume,
                                       "expected_url": stream})
                deadline = time.monotonic() + 2
                while not self.socket.exists() and process.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.05)
                if self.socket.exists():
                    self.socket.chmod(0o600)
                elif process.poll() is not None:
                    raise RuntimeError("The radio player could not start. Choose another station.")
        return {"stations": [], "status": self.status(), "error": ""}

    def volume(self, value):
        if isinstance(value, str) and re.fullmatch(r"[0-9]{1,3}", value):
            value = int(value)
        if type(value) is not int or not 0 <= value <= 100:
            raise ValueError("Radio volume must be between 0 and 100.")
        with self.locked():
            metadata = _read(self.metadata, {})
            if metadata.get("requested"):
                self._ipc(["set_property", "volume", value])
            metadata["volume"] = value
            _write(self.metadata, metadata)
        return {"stations": [], "status": self.status(), "error": ""}


def playback_active():
    try:
        return Radio().playback_active()
    except (OSError, ValueError, RuntimeError):
        return False


def playback_may_be_active():
    try:
        return Radio().playback_may_be_active()
    except (OSError, ValueError, RuntimeError):
        return False


def main(arguments=None):
    arguments = list(sys.argv[1:] if arguments is None else arguments)
    radio = None
    try:
        radio = Radio()
        if arguments == ["status"]:
            result = {"stations": [], "status": radio.status(), "error": ""}
        elif arguments == ["stop"]:
            result = radio.stop()
        elif len(arguments) == 2 and arguments[0] in ("stations", "play", "volume"):
            result = getattr(radio, arguments[0])(arguments[1])
        else:
            raise ValueError("Choose stations COUNTRY, play STATION, stop, status, or volume LEVEL.")
    except Exception as error:
        message = str(error) if isinstance(error, (ValueError, RuntimeError)) else "Radio is temporarily unavailable. Please try again."
        status = radio.status() if radio is not None else {"state": "error", "station_id": "", "name": "", "country": "", "volume": 40, "error": message}
        result = {"stations": [], "status": status, "error": message}
    print(json.dumps(result, ensure_ascii=True, allow_nan=False))


if __name__ == "__main__":
    main()
