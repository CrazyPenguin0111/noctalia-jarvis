"""One requested, city-level GeoClue fix with bounded lifetime and no fallback."""

import json
import math
import re
import sys
import threading
import time


SERVICE = "org.freedesktop.GeoClue2"
MANAGER_PATH = "/org/freedesktop/GeoClue2/Manager"
MANAGER = SERVICE + ".Manager"
CLIENT = SERVICE + ".Client"
LOCATION = SERVICE + ".Location"
PROPERTIES = "org.freedesktop.DBus.Properties"
DESKTOP_ID = "noctalia-jarvis"
CITY_ACCURACY = 4
TOTAL_SECONDS = 5.0
ACQUISITION_SECONDS = 4.0
REASONS = {"unavailable", "denied", "timeout", "invalid", "failed"}


class LocationError(Exception):
    def __init__(self, reason):
        self.reason = reason if reason in REASONS else "failed"
        super().__init__(self.reason)


class Deadline:
    def __init__(self, expires, clock=time.monotonic):
        self.expires = expires
        self.clock = clock

    def remaining(self):
        remaining = self.expires - self.clock()
        if remaining <= 0:
            raise LocationError("timeout")
        return remaining


def object_path(value, kind):
    if not isinstance(value, str) or len(value) > 256 or not re.fullmatch(
        r"/org/freedesktop/GeoClue2/" + kind + r"/[A-Za-z0-9_]+", value
    ):
        raise LocationError("invalid")
    return value


def normalize_location(properties):
    if not isinstance(properties, dict):
        raise LocationError("invalid")
    values = [properties.get(key) for key in ("Latitude", "Longitude", "Accuracy")]
    if not all(isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) for value in values):
        raise LocationError("invalid")
    latitude, longitude, accuracy = values
    if not -90 <= latitude <= 90 or not -180 <= longitude <= 180 or not 0 <= accuracy <= 40075000:
        raise LocationError("invalid")
    timestamp = properties.get("Timestamp")
    if not isinstance(timestamp, (list, tuple)) or len(timestamp) != 2:
        raise LocationError("invalid")
    seconds, microseconds = timestamp
    if not all(isinstance(value, int) and not isinstance(value, bool) for value in timestamp):
        raise LocationError("invalid")
    if not 0 <= seconds <= 253402300799 or not 0 <= microseconds < 1000000:
        raise LocationError("invalid")
    return {"ok": True, "source": "geoclue", "latitude": latitude, "longitude": longitude,
            "accuracy_m": accuracy, "observed_at": seconds + microseconds / 1000000}


class GioAdapter:
    def __init__(self, gio=None, glib=None):
        if gio is None or glib is None:
            import gi
            gi.require_version("Gio", "2.0")
            from gi.repository import Gio, GLib
            gio, glib = Gio, GLib
        self.gio, self.glib = gio, glib
        self.connection = None
        self.subscription = None
        self.location = None

    def _error(self, error):
        remote = self.gio.DBusError.get_remote_error(error)
        if remote in {"org.freedesktop.DBus.Error.AccessDenied", "org.freedesktop.DBus.Error.AuthFailed",
                      SERVICE + ".Error.NotAuthorized", SERVICE + ".Error.PermissionDenied"}:
            return LocationError("denied")
        if remote in {"org.freedesktop.DBus.Error.ServiceUnknown", "org.freedesktop.DBus.Error.NameHasNoOwner",
                      "org.freedesktop.DBus.Error.UnknownObject"}:
            return LocationError("unavailable")
        if remote in {"org.freedesktop.DBus.Error.NoReply", "org.freedesktop.DBus.Error.Timeout",
                      "org.freedesktop.DBus.Error.TimedOut"}:
            return LocationError("timeout")
        for name, reason in (("CANCELLED", "timeout"), ("TIMED_OUT", "timeout"),
                             ("PERMISSION_DENIED", "denied"), ("NOT_FOUND", "unavailable"),
                             ("CONNECTION_CLOSED", "unavailable")):
            if error.matches(self.gio.io_error_quark(), getattr(self.gio.IOErrorEnum, name)):
                return LocationError(reason)
        return LocationError("failed")

    def _bounded(self, deadline, operation):
        remaining = deadline.remaining()
        cancellation = self.gio.Cancellable.new()
        timer = threading.Timer(remaining, cancellation.cancel)
        timer.daemon = True
        timer.start()
        try:
            return operation(cancellation, max(1, int(remaining * 1000)))
        except self.glib.Error as error:
            raise self._error(error) from None
        finally:
            timer.cancel()

    def _connect(self, deadline):
        if self.connection is None:
            address = self._bounded(deadline, lambda cancellation, timeout: self.gio.dbus_address_get_for_bus_sync(self.gio.BusType.SYSTEM, cancellation))
            flags = self.gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | self.gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION
            self.connection = self._bounded(deadline, lambda cancellation, timeout: self.gio.DBusConnection.new_for_address_sync(address, flags, None, cancellation))

    def _call(self, path, interface, method, signature, arguments, deadline, destination=SERVICE, no_auto_start=False):
        self._connect(deadline)
        flags = self.gio.DBusCallFlags.NO_AUTO_START if no_auto_start else self.gio.DBusCallFlags.NONE
        parameters = self.glib.Variant(signature, arguments) if signature else None
        result = self._bounded(deadline, lambda cancellation, timeout: self.connection.call_sync(
            destination, path, interface, method, parameters, None, flags, timeout, cancellation
        ))
        return result.unpack()

    def available(self, deadline):
        arguments = ("/org/freedesktop/DBus", "org.freedesktop.DBus")
        owned = self._call(*arguments, "NameHasOwner", "(s)", (SERVICE,), deadline,
                           destination="org.freedesktop.DBus", no_auto_start=True)[0]
        if owned:
            return True
        activatable = self._call(*arguments, "ListActivatableNames", None, (), deadline,
                                 destination="org.freedesktop.DBus", no_auto_start=True)[0]
        return SERVICE in activatable

    def create_client(self, deadline):
        return object_path(self._call(MANAGER_PATH, MANAGER, "GetClient", None, (), deadline)[0], "Client")

    def configure(self, client, deadline):
        for name, signature, value in (("DesktopId", "s", DESKTOP_ID), ("RequestedAccuracyLevel", "u", CITY_ACCURACY)):
            self._call(client, PROPERTIES, "Set", "(ssv)", (CLIENT, name, self.glib.Variant(signature, value)), deadline)

    def subscribe(self, client):
        self.subscription = self.connection.signal_subscribe(
            SERVICE, CLIENT, "LocationUpdated", client, None,
            self.gio.DBusSignalFlags.NONE, self._updated, None
        )

    def _updated(self, connection, sender, path, interface, signal, parameters, user_data):
        try:
            previous, current = parameters.unpack()
            if current != "/" and self.location is None:
                self.location = object_path(current, "Location")
        except (TypeError, ValueError, LocationError):
            self.location = False

    def start(self, client, deadline):
        self._call(client, CLIENT, "Start", None, (), deadline)

    def wait_location(self, deadline):
        context = self.glib.MainContext.default()
        while self.location is None:
            remaining = deadline.remaining()
            context.iteration(False)
            if self.location is None:
                time.sleep(min(0.01, remaining))
        return object_path(self.location, "Location")

    def read_location(self, location, deadline):
        return self._call(location, PROPERTIES, "GetAll", "(s)", (LOCATION,), deadline)[0]

    def stop(self, client, deadline):
        self._call(client, CLIENT, "Stop", None, (), deadline, no_auto_start=True)

    def delete_client(self, client, deadline):
        self._call(MANAGER_PATH, MANAGER, "DeleteClient", "(o)", (client,), deadline, no_auto_start=True)

    def close(self, deadline):
        if self.connection is not None:
            if self.subscription is not None:
                self.connection.signal_unsubscribe(self.subscription)
                self.subscription = None
            self._bounded(deadline, lambda cancellation, timeout: self.connection.close_sync(cancellation))


def probe(adapter=None, clock=time.monotonic):
    started = clock()
    acquisition = Deadline(started + ACQUISITION_SECONDS, clock)
    client = None
    try:
        adapter = adapter if adapter is not None else GioAdapter()
        if not adapter.available(acquisition):
            raise LocationError("unavailable")
        client = object_path(adapter.create_client(acquisition), "Client")
        adapter.configure(client, acquisition)
        adapter.subscribe(client)
        adapter.start(client, acquisition)
        location = object_path(adapter.wait_location(acquisition), "Location")
        return normalize_location(adapter.read_location(location, acquisition))
    except LocationError as error:
        return {"ok": False, "source": "geoclue", "reason": error.reason}
    except (ImportError, ModuleNotFoundError):
        return {"ok": False, "source": "geoclue", "reason": "unavailable"}
    except Exception:
        return {"ok": False, "source": "geoclue", "reason": "failed"}
    finally:
        if adapter is not None:
            if client is not None:
                for method in (adapter.stop, adapter.delete_client):
                    try:
                        method(client, Deadline(min(started + TOTAL_SECONDS, clock() + 0.35), clock))
                    except Exception:
                        pass
            try:
                adapter.close(Deadline(started + TOTAL_SECONDS, clock))
            except Exception:
                pass


def main(arguments=None):
    arguments = sys.argv[1:] if arguments is None else arguments
    result = probe() if arguments in ([], ["current"]) else {"ok": False, "source": "geoclue", "reason": "invalid"}
    print(json.dumps(result, allow_nan=False))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
