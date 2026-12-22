"""Explicit, non-inviting event creation in native local and CalDAV calendars."""

from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
import json
import logging
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tomllib
import unicodedata
from urllib.parse import unquote, urljoin, urlsplit
import uuid


LOCAL_ACCOUNT = "jarvis_local"
LOCAL_CALENDAR = "jarvis-local"
MAX_INPUT = 16384


class CalendarError(RuntimeError):
    pass


def _text(value, limit, field, *, empty=False):
    if not isinstance(value, str) or len(value) > limit or (not empty and not value.strip()) or any(unicodedata.category(character).startswith("C") and character not in "\n\t" for character in value):
        raise CalendarError("Invalid " + field + ".")
    return value.strip()


def _identifier(value, field):
    value = _text(value, 200, field)
    if any(character in value for character in "\r\n\t\\") or value in (".", ".."):
        raise CalendarError("Invalid " + field + ".")
    return value


def _instant(value, field):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d(?::\d\d)?(?:Z|[+-]\d\d:\d\d)", value):
        raise CalendarError(field + " requires an ISO8601 timestamp with an explicit UTC offset.")
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if result.utcoffset() is None or abs(result.utcoffset()) > timedelta(hours=14):
            raise ValueError()
        return result
    except ValueError:
        raise CalendarError("Invalid " + field + ".") from None


def validate_event(payload):
    required = {"account_id", "calendar_id", "title", "start", "end"}
    optional = {"description", "location", "reminder_minutes"}
    if not isinstance(payload, dict) or not required <= payload.keys() or payload.keys() - required - optional:
        raise CalendarError("Provide account_id, calendar_id, title, start and end; invitations and recurrence are not supported.")
    start, end = _instant(payload["start"], "start"), _instant(payload["end"], "end")
    if end <= start or end - start > timedelta(days=31):
        raise CalendarError("Event end must follow its start, within 31 days.")
    reminder = payload.get("reminder_minutes")
    if reminder is not None and (type(reminder) is not int or not 0 <= reminder <= 10080):
        raise CalendarError("Reminder must be between 0 and 10080 minutes before the event.")
    return {"account_id": _identifier(payload["account_id"], "account id"),
            "calendar_id": _identifier(payload["calendar_id"], "calendar id"),
            "title": _text(payload["title"], 200, "title"), "start": start.isoformat(), "end": end.isoformat(),
            "description": _text(payload.get("description", ""), 2000, "description", empty=True),
            "location": _text(payload.get("location", ""), 300, "location", empty=True), "reminder_minutes": reminder}


def _ical(event, identifier):
    try:
        from icalendar import Alarm, Calendar, Event
    except ImportError:
        raise CalendarError("Run calendar_control.py with the J.A.R.V.I.S Python environment.") from None
    calendar = Calendar()
    calendar.add("prodid", "-//Noctalia JARVIS//Calendar//EN")
    calendar.add("version", "2.0")
    component = Event()
    component.add("uid", identifier)
    component.add("dtstamp", datetime.now(timezone.utc))
    component.add("summary", event["title"])
    component.add("dtstart", _instant(event["start"], "start").astimezone(timezone.utc))
    component.add("dtend", _instant(event["end"], "end").astimezone(timezone.utc))
    for field in ("description", "location"):
        if event[field]:
            component.add(field, event[field])
    if event["reminder_minutes"] is not None:
        alarm = Alarm()
        alarm.add("action", "DISPLAY")
        alarm.add("description", event["title"])
        alarm.add("trigger", -timedelta(minutes=event["reminder_minutes"]))
        component.add_component(alarm)
    calendar.add_component(component)
    return calendar.to_ical()


def _configuration():
    try:
        result = subprocess.run([str(Path.home() / ".local/bin/noctalia"), "config", "export", "merged", "--credentials", "keep"],
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=5, check=True)
        if len(result.stdout) > 4 * 1024 * 1024:
            raise ValueError()
        return tomllib.loads(result.stdout.decode("utf-8"))
    except (OSError, ValueError, subprocess.SubprocessError):
        raise CalendarError("Noctalia calendar configuration could not be read.") from None


def _credential(account_id, account):
    source = account.get("credential_source", "secret-service")
    if source == "file":
        path = account.get("password_file", "")
        if not isinstance(path, str) or not os.path.isabs(path):
            raise CalendarError("The configured calendar password file is invalid.")
        try:
            descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
            with os.fdopen(descriptor, "rb") as stream:
                details = os.fstat(stream.fileno())
                if not stat.S_ISREG(details.st_mode) or not 0 < details.st_size <= 65536:
                    raise CalendarError("The configured calendar password file is invalid.")
                password = stream.read(65537)
            if password.endswith(b"\n"):
                password = password[:-1]
                if password.endswith(b"\r"):
                    password = password[:-1]
        except OSError:
            raise CalendarError("The configured calendar password file is unavailable.") from None
    elif source == "secret-service":
        attributes = {"application": "noctalia", "scope": "calendar", "owner": account_id, "name": "password", "version": "1", "xdg:schema": "dev.noctalia.Secret"}
        try:
            import secretstorage
            with closing(secretstorage.dbus_init()) as connection:
                matches = []
                for item in secretstorage.search_items(connection, attributes):
                    matches.append(item)
                    if len(matches) > 1:
                        raise CalendarError("Multiple calendar credentials match. Review the account in Noctalia Settings.")
                if not matches:
                    raise CalendarError("Connect this calendar account in Noctalia Settings first.")
                item = matches[0]
                if item.is_locked():
                    raise CalendarError("Unlock the desktop keyring, then retry. J.A.R.V.I.S never asks for your password.")
                actual = item.get_attributes()
                if any(actual.get(key) != value for key, value in attributes.items()):
                    raise CalendarError("The calendar credential identity could not be verified.")
                password = item.get_secret()
        except CalendarError:
            raise
        except Exception:
            raise CalendarError("The calendar credential is unavailable. Check Noctalia Settings and the desktop keyring.") from None
    else:
        raise CalendarError("This calendar credential source is unsupported.")
    if not isinstance(password, bytes) or not 0 < len(password) <= 65536 or b"\0" in password:
        raise CalendarError("The configured calendar credential is invalid.")
    try:
        return password.decode("utf-8")
    except UnicodeDecodeError:
        raise CalendarError("The configured calendar credential has an unsupported encoding.") from None


def _endpoint(value, account):
    if not isinstance(value, str) or len(value) > 4096 or any(character.isspace() or ord(character) < 32 for character in value):
        raise CalendarError("The calendar server address is invalid.")
    parsed = urlsplit(value)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username is not None or parsed.password is not None or parsed.fragment:
        raise CalendarError("CalDAV requires a verified HTTPS server address without embedded credentials.")
    root = urlsplit("https://caldav.icloud.com/" if account.get("provider") == "icloud" else account.get("server_url", ""))
    if account.get("provider") == "icloud":
        allowed = re.fullmatch(r"(?:p\d+-)?caldav\.icloud\.com", parsed.hostname) and parsed.port in (None, 443)
    else:
        allowed = parsed.hostname == root.hostname and (parsed.port or 443) == (root.port or 443)
    if not allowed:
        raise CalendarError("The calendar server redirected outside its configured trusted host.")
    return value


@contextmanager
def _client(account_id, account):
    try:
        import caldav
    except ImportError:
        raise CalendarError("Run calendar_control.py with the J.A.R.V.I.S Python environment.") from None
    root = "https://caldav.icloud.com/" if account.get("provider") == "icloud" else account.get("server_url", "")
    root = _endpoint(root, account)
    username = account.get("username")
    if not isinstance(username, str) or not username:
        raise CalendarError("The calendar account has no configured username.")
    password = _credential(account_id, account)
    certificate = account.get("client_cert_file")
    if certificate and account.get("client_key_file"):
        certificate = (certificate, account["client_key_file"])
    client = caldav.DAVClient(url=root, username=username, password=password, timeout=8, ssl_verify_cert=True,
                             ssl_cert=certificate, require_tls=True, enable_rfc6764=False, rate_limit_handle=False)
    client.session.trust_env = False
    original_request = client.session.request
    def guarded_request(method, url, *args, **kwargs):
        kwargs["allow_redirects"] = False
        for attempt in range(4):
            url = _endpoint(str(url), account)
            response = original_request(method, url, *args, **kwargs)
            if response.status_code not in (301, 302, 303, 307, 308):
                return response
            next_url = urljoin(url, response.headers.get("Location", ""))
            response.close()
            if attempt == 3 or not next_url or next_url == url or response.status_code == 303:
                raise CalendarError("The calendar server returned an unsupported redirect.")
            url = _endpoint(next_url, account)
        raise CalendarError("The calendar server returned too many redirects.")
    client.session.request = guarded_request
    try:
        yield client
    finally:
        client.close()


class CalendarControl:
    def __init__(self, config=None, local_root=None):
        config = _configuration() if config is None else config
        self.local_root = Path(local_root) if local_root is not None else Path.home() / ".local/share/noctalia-jarvis/calendar"
        accounts = config.get("calendar", {}).get("account", {})
        self.configured = dict(accounts) if isinstance(accounts, dict) else {}
        self.configured.setdefault(LOCAL_ACCOUNT, {"type": "vdir", "name": "J.A.R.V.I.S Local", "path": str(self.local_root), "calendars": []})

    def accounts(self):
        return {"accounts": [{"id": identifier, "name": _text(account.get("name") or identifier, 200, "account name"),
                               "type": account.get("type", "unknown"), "writable": account.get("type") in ("vdir", "caldav")}
                              for identifier, account in sorted(self.configured.items()) if isinstance(account, dict)][:64]}

    def _account(self, identifier):
        identifier = _identifier(identifier, "account id")
        account = self.configured.get(identifier)
        if not isinstance(account, dict) or account.get("type") not in ("vdir", "caldav"):
            raise CalendarError("Choose a configured local or CalDAV account; ICS and native Google accounts are read-only.")
        return account

    def _local(self, account_id, account):
        root = Path(account.get("path") or Path.home() / ".local/share/calendars").expanduser().resolve()
        default = account_id == LOCAL_ACCOUNT and root == self.local_root.expanduser().resolve()
        result = {LOCAL_CALENDAR: (root / LOCAL_CALENDAR, "J.A.R.V.I.S Local")} if default else {}
        visited = 0
        if root.is_dir():
            for directory, names, files in os.walk(root, followlinks=False):
                visited += 1
                path = Path(directory)
                depth = len(path.relative_to(root).parts)
                names[:] = sorted(name for name in names if not name.startswith(".") and not name.endswith(".tmp")) if depth < 4 else []
                if visited > 256:
                    raise CalendarError("The local calendar directory is too large to inspect safely.")
                if any(name.lower().endswith(".ics") for name in files) or "displayname" in files:
                    identifier = path.name if path == root else path.relative_to(root).as_posix()
                    name = identifier
                    try:
                        descriptor = os.open(path / "displayname", os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
                        with os.fdopen(descriptor, "rb") as stream:
                            if stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                                name = stream.read(1024).decode("utf-8").strip()[:200] or identifier
                    except (OSError, UnicodeError):
                        pass
                    result[identifier] = (path, _text(name, 200, "calendar name"))
                    names[:] = []
        selected = account.get("calendars", [])
        return {identifier: value for identifier, value in result.items() if not selected or identifier in selected}

    def _remote(self, client, account):
        values = client.get_calendars()
        if len(values) > 64:
            raise CalendarError("This account has too many calendars; narrow its selection in Noctalia Settings.")
        result = {}
        for calendar in values:
            address = _endpoint(str(calendar.url), account)
            identifier = "".join(unquote(urlsplit(address).path.rstrip("/").rsplit("/", 1)[-1]).split())
            if not identifier or (account.get("calendars") and identifier not in account["calendars"]):
                continue
            identifier = _identifier(identifier, "calendar id")
            if identifier in result:
                raise CalendarError("Calendar identifiers are ambiguous; select a different account.")
            result[identifier] = calendar
        return result

    def calendars(self, account_id):
        account = self._account(account_id)
        if account["type"] == "vdir":
            values = [{"id": identifier, "name": name, "account_id": account_id, "writable": True}
                      for identifier, (_, name) in self._local(account_id, account).items()]
        else:
            try:
                with _client(account_id, account) as client:
                    values = [{"id": identifier, "name": _text(calendar.get_display_name() or identifier, 200, "calendar name"),
                               "account_id": account_id, "writable": None}
                              for identifier, calendar in self._remote(client, account).items()]
            except CalendarError:
                raise
            except Exception:
                raise CalendarError("CalDAV discovery failed. Check the account in Noctalia Settings; no events were changed.") from None
        return {"calendars": values}

    def create_event(self, payload):
        event = validate_event(payload)
        account = self._account(event["account_id"])
        identifier = str(uuid.uuid4()) + "@noctalia-jarvis"
        data = _ical(event, identifier)
        if account["type"] == "vdir":
            collection = self._local(event["account_id"], account).get(event["calendar_id"])
            if collection is None:
                raise CalendarError("Choose a calendar from this account's calendar list.")
            path = collection[0]
            if event["account_id"] == LOCAL_ACCOUNT and event["calendar_id"] == LOCAL_CALENDAR and path.parent == self.local_root.expanduser().resolve():
                path.mkdir(parents=True, exist_ok=True, mode=0o700)
            root = Path(account.get("path") or Path.home() / ".local/share/calendars").expanduser().resolve()
            if path.is_symlink() or not path.resolve().is_relative_to(root):
                raise CalendarError("The local calendar directory could not be verified.")
            directory = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            temporary = ".jarvis-" + uuid.uuid4().hex
            filename = identifier.split("@", 1)[0] + ".ics"
            try:
                descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
                with os.fdopen(descriptor, "wb") as stream:
                    stream.write(data)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.link(temporary, filename, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
                os.fsync(directory)
            finally:
                try:
                    os.unlink(temporary, dir_fd=directory)
                except FileNotFoundError:
                    pass
                os.close(directory)
        else:
            writing = False
            try:
                with _client(event["account_id"], account) as client:
                    calendar = self._remote(client, account).get(event["calendar_id"])
                    if calendar is None:
                        raise CalendarError("Choose a calendar from this account's calendar list.")
                    writing = True
                    calendar.add_event(data.decode("utf-8"), no_overwrite=True, increase_seqno=False)
            except CalendarError:
                if not writing:
                    raise
                raise CalendarError("Creation could not be confirmed. Check your calendar before retrying; do not create the event again automatically.") from None
            except Exception:
                message = "Creation could not be confirmed. Check your calendar before retrying; do not create the event again automatically." if writing else "CalDAV discovery failed; no event was submitted. Check Noctalia Settings."
                raise CalendarError(message) from None
        return {"created": True, "id": identifier, **event}


def main(arguments=None):
    arguments = list(sys.argv[1:] if arguments is None else arguments)
    logging.disable(logging.CRITICAL)
    try:
        control = CalendarControl()
        if arguments == ["accounts"]:
            result = control.accounts()
        elif len(arguments) == 2 and arguments[0] == "calendars":
            result = control.calendars(arguments[1])
        elif arguments == ["create"]:
            text = sys.stdin.read(MAX_INPUT + 1)
            if len(text) > MAX_INPUT:
                raise CalendarError("The calendar request is too large.")
            result = control.create_event(json.loads(text))
        else:
            raise CalendarError("Use accounts, calendars ACCOUNT, or create with a JSON request on stdin.")
        print(json.dumps(result, ensure_ascii=True))
        return 0
    except Exception as error:
        message = str(error) if isinstance(error, CalendarError) else "Calendar operation failed; check Noctalia Settings."
        print(json.dumps({"error": message}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
