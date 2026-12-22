"""Persistent user timers with private metadata and ordinary desktop notifications."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import fcntl
import html
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import tempfile
import time
import unicodedata


PREFIX = "noctalia-jarvis-schedule-"
MAX_SECONDS = 366 * 24 * 60 * 60
MAX_ACTIVE = 100
KEEP_TERMINAL = 100
STATUSES = {"arming", "scheduled", "firing", "fired", "cancelled", "failed"}
ACTIVE = {"arming", "scheduled", "firing"}
NOTICE = "Local notification; sound follows desktop notification settings and DND. Does not wake the computer."


def _identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{12}", value):
        raise ValueError("Schedule ID must be exactly 12 lowercase hexadecimal characters.")
    return value


def _label(value):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 160 or any(unicodedata.category(character).startswith("C") for character in value):
        raise ValueError("Label must contain 1 to 160 characters without control characters.")
    return value.strip()


def _instant(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?(?:Z|[+-]\d{2}:\d{2})", value):
        raise ValueError("Alarm time must be ISO 8601 with an explicit offset, for example 2027-01-01T08:00:00-05:00.")
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        raise ValueError("Alarm timestamp is invalid.") from None


def _now():
    return datetime.now(timezone.utc)


def _directory(path, private=False):
    path = Path(path).absolute()
    for part in reversed((path, *path.parents)):
        if part.exists() or part.is_symlink():
            if not stat.S_ISDIR(part.lstat().st_mode):
                raise RuntimeError("Schedule directory cannot contain a symlink or non-directory: " + str(part))
        else:
            part.mkdir(mode=0o700)
    details = path.stat()
    if details.st_uid != os.getuid() or details.st_mode & 0o022:
        raise RuntimeError("Schedule directory must be owned by this user and not writable by others: " + str(path))
    if private:
        path.chmod(0o700)
    return path


def _owned_file(path, maximum=8192):
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        details = os.fstat(descriptor)
        if not stat.S_ISREG(details.st_mode) or details.st_uid != os.getuid() or details.st_nlink != 1 or details.st_mode & 0o077 or details.st_size > maximum:
            raise RuntimeError("Schedule files must be private, owned regular files.")
        with os.fdopen(descriptor, "r", encoding="utf-8", closefd=False) as stream:
            value = stream.read(maximum + 1)
        if len(value) > maximum:
            raise RuntimeError("Schedule file is too large.")
        return value
    finally:
        os.close(descriptor)


def _write(path, value):
    if path.exists() or path.is_symlink():
        _owned_file(path)
    descriptor, temporary = tempfile.mkstemp(prefix=".schedule-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(value)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _unit_argument(value):
    if any(unicodedata.category(character).startswith("C") for character in value):
        raise ValueError("The helper path contains unsupported characters.")
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%") + '"'


class ScheduleControl:
    def __init__(self, home=None, script=None):
        self.home = Path(home) if home is not None else Path.home()
        self.state_directory = _directory(self.home / ".local/state/noctalia-jarvis/schedules", private=True)
        self.unit_directory = _directory(self.home / ".config/systemd/user")
        self.script = Path(script) if script is not None else Path(__file__).resolve()
        if not self.script.is_absolute():
            raise ValueError("The schedule helper path must be absolute.")
        _unit_argument(str(self.script))

    @contextmanager
    def locked(self):
        _directory(self.state_directory, private=True)
        descriptor = os.open(self.state_directory / "schedule.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            details = os.fstat(descriptor)
            if not stat.S_ISREG(details.st_mode) or details.st_uid != os.getuid() or details.st_nlink != 1:
                raise RuntimeError("Invalid schedule lock.")
            os.fchmod(descriptor, 0o600)
            deadline = time.monotonic() + 5
            while True:
                try:
                    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise RuntimeError("Schedule controls are busy. Please retry.")
                    time.sleep(0.05)
            yield
        finally:
            os.close(descriptor)

    def _path(self, identifier):
        return self.state_directory / (_identifier(identifier) + ".json")

    def _read(self, identifier):
        try:
            job = json.loads(_owned_file(self._path(identifier)))
        except FileNotFoundError:
            raise ValueError("No JARVIS schedule has that ID.") from None
        except (ValueError, UnicodeError):
            raise RuntimeError("Schedule metadata is unreadable.") from None
        if not isinstance(job, dict) or job.get("id") != identifier or job.get("kind") not in {"timer", "alarm"} or job.get("status") not in STATUSES:
            raise RuntimeError("Schedule metadata is invalid.")
        _label(job.get("label"))
        _instant(job.get("due_at"))
        _instant(job.get("created_at"))
        return job

    def _save(self, job):
        _write(self._path(job["id"]), json.dumps(job, ensure_ascii=True))

    def _jobs(self):
        return [self._read(path.stem) for path in self.state_directory.iterdir() if re.fullmatch(r"[0-9a-f]{12}\.json", path.name)]

    def _run(self, arguments, timeout=10):
        try:
            result = subprocess.run(arguments, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout, check=False)
        except (OSError, subprocess.SubprocessError):
            raise RuntimeError("The local schedule or notification service is unavailable.") from None
        if result.returncode:
            raise RuntimeError("Local command failed: " + " ".join((result.stderr or result.stdout or arguments[0]).split())[:400])
        return result

    def _systemctl(self, *arguments):
        return self._run(["/usr/bin/systemctl", "--user", "--no-pager", *arguments])

    def _wait_for_notifications(self):
        deadline = time.monotonic() + 20
        while True:
            try:
                result = self._run(["/usr/bin/busctl", "--user", "--timeout=1s", "call", "org.freedesktop.DBus",
                                    "/org/freedesktop/DBus", "org.freedesktop.DBus", "NameHasOwner", "s",
                                    "org.freedesktop.Notifications"], timeout=2)
                if result.stdout.strip() == "b true":
                    return
            except RuntimeError:
                pass
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError("Desktop notifications are not ready; the schedule remains pending for a bounded retry.")
            time.sleep(min(1, remaining))

    def _units(self, job):
        name = PREFIX + job["id"]
        calendar = _instant(job["due_at"]).strftime("%Y-%m-%d %H:%M:%S UTC")
        header = "[Unit]\nDescription=JARVIS scheduled notification " + job["id"] + "\n"
        service = (header + "StartLimitIntervalSec=300\nStartLimitBurst=5\n\n[Service]\nType=oneshot\n"
                   "ExecStart=:/usr/bin/python3 -I " + _unit_argument(str(self.script)) + " fire " + job["id"] + "\n"
                   "Environment=DBUS_SESSION_BUS_ADDRESS=unix:path=%t/bus\nUMask=0077\nNoNewPrivileges=yes\n"
                   "TimeoutStartSec=90\nRestart=on-failure\nRestartSec=5s\n")
        timer = (header + "\n[Timer]\nOnCalendar=" + calendar + "\nPersistent=true\nWakeSystem=false\n"
                 "AccuracySec=1s\nRandomizedDelaySec=0\nUnit=" + name + ".service\n\n[Install]\nWantedBy=timers.target\n")
        return {self.unit_directory / (name + ".service"): service, self.unit_directory / (name + ".timer"): timer}

    def _cleanup(self, job):
        try:
            _directory(self.unit_directory)
            paths = list(self._units(job))
            header = "[Unit]\nDescription=JARVIS scheduled notification " + job["id"] + "\n"
            present = []
            for path in paths:
                if path.exists() or path.is_symlink():
                    if not _owned_file(path).startswith(header):
                        raise RuntimeError("Refusing to remove a unit not owned by this schedule.")
                    present.append(path)
            if present:
                unit = PREFIX + job["id"] + ".timer"
                self._systemctl("disable", "--now", unit)
                self._systemctl("clean", "--what=state", unit)
                for path in present:
                    path.unlink()
                self._systemctl("daemon-reload")
            return ""
        except (OSError, RuntimeError, ValueError):
            return "Schedule is inactive in JARVIS, but its private systemd units could not be fully cleaned up."

    def _prune(self, jobs):
        terminal = sorted((job for job in jobs if job["status"] not in ACTIVE), key=lambda job: job["created_at"], reverse=True)
        for job in terminal[KEEP_TERMINAL:]:
            if not any(path.exists() or path.is_symlink() for path in self._units(job)):
                self._path(job["id"]).unlink()

    def _schedule(self, kind, due, label):
        label = _label(label)
        now = _now()
        if due <= now or due - now > timedelta(days=5 * 366):
            raise ValueError("Alarm must be in the future and within five years.")
        due = due.replace(microsecond=0) + (timedelta(seconds=1) if due.microsecond else timedelta())
        for executable in ("/usr/bin/systemctl", "/usr/bin/notify-send", "/usr/bin/python3", "/usr/bin/busctl"):
            if not os.access(executable, os.X_OK):
                raise RuntimeError("Required local program is unavailable: " + executable)
        with self.locked():
            jobs = self._jobs()
            if sum(job["status"] in ACTIVE for job in jobs) >= MAX_ACTIVE:
                raise RuntimeError("At most 100 active JARVIS schedules are supported. Cancel one first.")
            self._prune(jobs)
            for attempt in range(10):
                identifier = secrets.token_hex(6)
                name = PREFIX + identifier
                if not any(path.exists() or path.is_symlink() for path in (self._path(identifier), self.unit_directory / (name + ".timer"), self.unit_directory / (name + ".service"))):
                    break
            else:
                raise RuntimeError("Could not allocate a schedule ID.")
            job = {"id": identifier, "kind": kind, "label": label, "due_at": due.isoformat(),
                   "created_at": now.isoformat(), "status": "arming", "notification": "pending"}
            self._save(job)
            try:
                for path, content in self._units(job).items():
                    _write(path, content)
            except OSError:
                job.update(status="failed", error="Could not write the private schedule units.")
                self._save(job)
                raise
        try:
            self._systemctl("daemon-reload")
            self._systemctl("enable", "--now", name + ".timer")
            self._systemctl("is-active", "--quiet", name + ".timer")
            with self.locked():
                job = self._read(identifier)
                if job["status"] != "arming":
                    raise RuntimeError("Schedule was cancelled before activation finished.")
                job["status"] = "scheduled"
                self._save(job)
        except (OSError, RuntimeError, ValueError) as error:
            with self.locked():
                job = self._read(identifier)
                if job["status"] == "arming":
                    job.update(status="failed", error=str(error)[:400])
                    self._save(job)
            self._cleanup(job)
            raise
        return {"ok": True, "job": job, "notice": NOTICE}

    def timer(self, seconds, label):
        if isinstance(seconds, bool) or not re.fullmatch(r"[0-9]{1,8}", str(seconds)) or not 1 <= int(seconds) <= MAX_SECONDS:
            raise ValueError("Timer length must be whole seconds from 1 to 31622400.")
        return self._schedule("timer", _now() + timedelta(seconds=int(seconds)), label)

    def alarm(self, timestamp, label):
        return self._schedule("alarm", _instant(timestamp), label)

    def list(self):
        with self.locked():
            jobs = sorted(self._jobs(), key=lambda job: job["due_at"])
        return {"ok": True, "jobs": jobs, "systemd_status_checked": False,
                "notice": NOTICE + " Stored records; external changes to systemd units are not rechecked here."}

    def cancel(self, identifier):
        with self.locked():
            job = self._read(_identifier(identifier))
            if job["status"] == "firing":
                if _now() - _instant(job.get("attempted_at")) < timedelta(seconds=60):
                    raise RuntimeError("This notification is already being delivered and cannot be recalled.")
                active = self._systemctl("show", "--property=ActiveState", "--value", PREFIX + job["id"] + ".service")
                if active.stdout.strip() not in {"inactive", "failed"}:
                    raise RuntimeError("The notification service is still active; cancellation was not confirmed.")
                job["notification"] = "delivery_unknown"
            if job["status"] in {"arming", "scheduled", "firing"}:
                job.update(status="cancelled", finished_at=_now().isoformat())
                self._save(job)
        warning = self._cleanup(job)
        return {"ok": True, "job": job, "warning": warning}

    def fire(self, identifier):
        with self.locked():
            job = self._read(_identifier(identifier))
            if job["status"] == "arming":
                raise RuntimeError("Schedule activation is still being confirmed; retry shortly.")
            if job["status"] != "scheduled" or _now() < _instant(job["due_at"]):
                return {"ok": True, "job": job, "fired": False}
        self._wait_for_notifications()
        with self.locked():
            job = self._read(identifier)
            if job["status"] != "scheduled" or _now() < _instant(job["due_at"]):
                return {"ok": True, "job": job, "fired": False}
            job.update(status="firing", attempted_at=_now().isoformat(), notification="attempted")
            self._save(job)
        try:
            self._run(["/usr/bin/notify-send", "--app-name=J.A.R.V.I.S", "--urgency=normal", "--expire-time=0",
                       "--icon=alarm", "--hint=string:sound-name:alarm-clock-elapsed", "--",
                       "Timer finished" if job["kind"] == "timer" else "Alarm", html.escape(job["label"])])
            job.update(status="fired", notification="submitted")
        except RuntimeError as error:
            job.update(status="failed", notification="failed", error=str(error)[:400])
        with self.locked():
            job["finished_at"] = _now().isoformat()
            self._save(job)
        warning = self._cleanup(job)
        return {"ok": job["status"] == "fired", "job": job, "fired": job["status"] == "fired", "warning": warning}


def dispatch(arguments, control=None):
    if not (arguments == ["list"] or len(arguments) == 2 and arguments[0] in {"cancel", "fire"}
            or len(arguments) == 3 and arguments[0] in {"timer", "alarm"}):
        raise ValueError("Usage: schedule_control.py timer SECONDS LABEL | alarm ISO8601_WITH_OFFSET LABEL | list | cancel ID | fire ID")
    control = control or ScheduleControl()
    return getattr(control, arguments[0])(*arguments[1:])


def main(arguments=None):
    try:
        result = dispatch(list(sys.argv[1:] if arguments is None else arguments))
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        result = {"ok": False, "error": " ".join(str(error).split())[:500]}
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
