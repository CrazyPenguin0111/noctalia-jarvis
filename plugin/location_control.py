"""On-demand coarse system location with a cached desktop-weather fallback."""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import stat
import subprocess
import sys
import time
import unicodedata


MAX_CACHE_BYTES = 1024 * 1024
MAX_TRANSPORT_BYTES = 16384
SYSTEM_MAX_AGE_SECONDS = 300
WEATHER_STALE_SECONDS = 6 * 60 * 60
FUTURE_TOLERANCE_SECONDS = 30
TRANSPORT_TIMEOUT_SECONDS = 7
COORDINATE_RESOLUTION_DEGREES = 0.01
SYSTEM_REASONS = {"unavailable", "denied", "timeout", "invalid", "failed"}
PRECISION_NOTICE = "Coordinates are rounded to 0.01 degrees, not a precise GPS position. Source accuracy does not describe the rounded coordinate precision."


def _number(value):
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def _coordinates(value):
    latitude = value.get("latitude")
    longitude = value.get("longitude")
    if not _number(latitude) or not _number(longitude) or not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
        return None
    return tuple(round(coordinate, 2) or 0.0 for coordinate in (latitude, longitude))


def _age(timestamp, now):
    if not _number(timestamp) or timestamp <= 0:
        return None, "invalid_timestamp"
    if timestamp > now + FUTURE_TOLERANCE_SECONDS:
        return None, "future_timestamp"
    return int(max(0, now - timestamp)), None


def _label(value, default):
    if not isinstance(value, str):
        return default
    cleaned = "".join(" " if unicodedata.category(character).startswith("C") else character for character in value[:1024])
    return " ".join(cleaned.split())[:160] or default


def _private_regular(info):
    return stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1 and not info.st_mode & 0o022


def _cache_path():
    configured = os.environ.get("XDG_CACHE_HOME", "")
    directory = Path(configured) if configured and Path(configured).is_absolute() else Path.home() / ".cache"
    return directory / "noctalia/weather.json"


class LocationControl:
    def __init__(self, cache_path=None, transport_path=None, clock=None):
        self.cache_path = Path(cache_path) if cache_path is not None else _cache_path()
        self.transport_path = Path(transport_path) if transport_path is not None else Path(__file__).resolve().parent / "geoclue_location.py"
        self.clock = clock or time.time

    def _transport_available(self):
        try:
            return _private_regular(self.transport_path.lstat())
        except OSError:
            return False

    def _system(self, now):
        if not self._transport_available():
            return None, "unavailable"
        try:
            response = subprocess.run(
                ["/usr/bin/python3", str(self.transport_path), "current"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=TRANSPORT_TIMEOUT_SECONDS,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return None, "timeout"
        except OSError:
            return None, "unavailable"
        if not isinstance(response.stdout, bytes) or not 0 < len(response.stdout) <= MAX_TRANSPORT_BYTES:
            return None, "invalid"
        try:
            payload = json.loads(response.stdout)
        except (ValueError, UnicodeError, RecursionError):
            return None, "invalid"
        if not isinstance(payload, dict) or payload.get("source") != "geoclue":
            return None, "invalid"
        if payload.get("ok") is False:
            reason = payload.get("reason")
            return None, reason if isinstance(reason, str) and reason in SYSTEM_REASONS else "unavailable"
        coordinates = _coordinates(payload)
        source_accuracy = payload.get("accuracy_m")
        age, timestamp_error = _age(payload.get("observed_at"), now)
        if response.returncode != 0 or payload.get("ok") is not True or coordinates is None or timestamp_error:
            return None, "invalid"
        if source_accuracy is not None and (not _number(source_accuracy) or source_accuracy < 0):
            return None, "invalid"
        if age > SYSTEM_MAX_AGE_SECONDS:
            return None, "stale"
        return {
            "ok": True,
            "source": "geoclue",
            "name": "System location",
            "current_device": True,
            "latitude": coordinates[0],
            "longitude": coordinates[1],
            "accuracy_m": None,
            "source_accuracy_m": source_accuracy,
            "coordinate_resolution_degrees": COORDINATE_RESOLUTION_DEGREES,
            "precision_notice": PRECISION_NOTICE,
            "observed_at": payload["observed_at"],
            "age_seconds": age,
            "stale": False,
            "provenance": "A recent fix supplied by the system GeoClue location service; its underlying positioning method is unspecified.",
        }, None

    def _read_cache(self):
        directory = None
        descriptor = None
        try:
            directory = os.open(self.cache_path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            directory_info = os.fstat(directory)
            if directory_info.st_uid != os.getuid() or directory_info.st_mode & 0o022:
                return None, "unsafe_cache"
            descriptor = os.open(self.cache_path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            before = os.fstat(descriptor)
            if not _private_regular(before):
                return None, "unsafe_cache"
            if not 0 < before.st_size <= MAX_CACHE_BYTES:
                return None, "invalid_cache_size"
            chunks = []
            remaining = MAX_CACHE_BYTES + 1
            while remaining:
                chunk = os.read(descriptor, min(65536, remaining))
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
            after = os.fstat(descriptor)
            raw = b"".join(chunks)
            if len(raw) > MAX_CACHE_BYTES or (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                return None, "changed_cache"
            payload = json.loads(raw)
            snapshot = payload.get("snapshot") if isinstance(payload, dict) else None
            if not isinstance(snapshot, dict) or snapshot.get("valid") is not True:
                return None, "invalid_cache"
            return snapshot, None
        except FileNotFoundError:
            return None, "cache_missing"
        except OSError:
            return None, "unsafe_cache"
        except (ValueError, UnicodeError, RecursionError):
            return None, "invalid_cache"
        finally:
            if descriptor is not None:
                os.close(descriptor)
            if directory is not None:
                os.close(directory)

    def _weather(self, now):
        snapshot, error = self._read_cache()
        if error:
            return None, error
        coordinates = _coordinates(snapshot)
        if coordinates is None:
            return None, "invalid_coordinates"
        age, error = _age(snapshot.get("fetched_at"), now)
        if error:
            return None, error
        return {
            "ok": True,
            "source": "desktop_weather",
            "name": _label(snapshot.get("location_name"), "Desktop weather location"),
            "source_label": _label(snapshot.get("source_label"), "Unspecified desktop weather source"),
            "current_device": False,
            "latitude": coordinates[0],
            "longitude": coordinates[1],
            "accuracy_m": None,
            "source_accuracy_m": None,
            "coordinate_resolution_degrees": COORDINATE_RESOLUTION_DEGREES,
            "precision_notice": PRECISION_NOTICE,
            "observed_at": None,
            "weather_fetched_at": snapshot["fetched_at"],
            "age_seconds": age,
            "stale": age > WEATHER_STALE_SECONDS,
            "stale_after_seconds": WEATHER_STALE_SECONDS,
            "provenance": "The location stored in the existing desktop weather cache, not a current observation of this PC. weather_fetched_at dates the weather fetch only; location age is unknown. This fallback only reads the cache; no new public-IP lookup or weather refresh was requested.",
        }, None

    def cached_weather(self):
        snapshot, error = self._read_cache()
        if error:
            return {"ok": False, "error": "No usable cached desktop weather.", "reason": error}
        age, error = _age(snapshot.get("fetched_at"), self.clock())
        current = snapshot.get("current")
        if error or not isinstance(current, dict) or not _number(current.get("temperature_c")):
            return {"ok": False, "error": "Cached weather has no valid current conditions or timestamp."}
        fields = {name: current[name] for name in (
            "temperature_c", "apparent_temperature_c", "wind_speed_kmh", "weather_code", "humidity",
        ) if _number(current.get(name))}
        return {"ok": True, "source": "desktop_weather", "current_device": False,
                "location": _label(snapshot.get("location_name"), "Desktop weather location"),
                "current": fields, "fetched_at": snapshot["fetched_at"], "age_seconds": age,
                "stale": age > 7200, "stale_after_seconds": 7200, "refreshed": False}

    def current(self):
        now = self.clock()
        system, system_reason = self._system(now)
        if system is not None:
            return system
        weather, weather_reason = self._weather(now)
        if weather is not None:
            weather["fallback_reason"] = system_reason
            return weather
        return {
            "ok": False,
            "source": None,
            "current_device": False,
            "fallback_reason": system_reason,
            "weather_reason": weather_reason,
            "error": "No usable system location or cached desktop weather location is available. No public-IP lookup or weather refresh was performed.",
        }

    def diagnose(self):
        weather, reason = self._weather(self.clock())
        metadata = {"available": weather is not None}
        if weather is not None:
            metadata.update({"age_seconds": weather["age_seconds"], "stale": weather["stale"], "current_device": False})
        else:
            metadata["reason"] = reason
        return {
            "ok": True,
            "mode": "diagnose",
            "system_transport_available": self._transport_available(),
            "system_location_queried": False,
            "weather_cache": metadata,
            "fallback_policy": "system_then_cached_weather",
            "public_ip_lookup": False,
            "location_values_included": False,
        }


def dispatch(arguments, control=None):
    if arguments not in ([], ["current"], ["diagnose"]):
        raise ValueError("Usage: location_control.py [current|diagnose]")
    control = control or LocationControl()
    return control.diagnose() if arguments == ["diagnose"] else control.current()


def main(arguments=None):
    try:
        result = dispatch(sys.argv[1:] if arguments is None else arguments)
    except (OSError, ValueError, RuntimeError):
        result = {"ok": False, "error": "Unable to read location. Usage: location_control.py [current|diagnose]"}
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
