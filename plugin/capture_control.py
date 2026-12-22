"""Explicit local screenshots and silent, time-bounded screen recordings."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
import fcntl
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid


DEFAULT_SECONDS = 10
FINALIZE_SECONDS = 3
TARGETS = {"screen", "region"}


class CaptureCancelled(RuntimeError):
    pass


@contextmanager
def _capture_signals():
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    previous = {}

    def cancelled(signum, frame):
        raise CaptureCancelled("Capture cancelled.")

    try:
        for signum in (signal.SIGINT, signal.SIGTERM):
            previous[signum] = signal.getsignal(signum)
            signal.signal(signum, cancelled)
        yield
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)


def _target(value):
    if value not in TARGETS:
        raise ValueError("Capture target must be screen or region.")
    return value


def _seconds(value):
    if isinstance(value, bool) or not re.fullmatch(r"[0-9]{1,2}", str(value)):
        raise ValueError("Recording length must be a whole number from 5 to 60 seconds.")
    seconds = int(value)
    if not 5 <= seconds <= 60:
        raise ValueError("Recording length must be between 5 and 60 seconds.")
    return seconds


def _binary(name):
    candidates = [Path("/usr/bin") / name]
    if name == "noctalia":
        candidates.insert(0, Path.home() / ".local/bin/noctalia")
    for candidate in candidates:
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    raise RuntimeError(f"Required program is not installed: {name}.")


def _private_directory(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise RuntimeError("Capture directory must be a private directory owned by this user.")
    path.chmod(0o700)
    return path


def _saved_file(path):
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return False
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_size <= 0:
            return False
        os.fchmod(descriptor, 0o600)
        return True
    finally:
        os.close(descriptor)


def _write_json(path, value):
    descriptor, temporary = tempfile.mkstemp(prefix=".capture-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _read_json(path):
    try:
        with path.open(encoding="utf-8") as stream:
            value = json.loads(stream.read(16385))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _error_text(value):
    return " ".join(str(value).split())[:1200]


class CaptureControl:
    def __init__(self, home=None):
        self.home = Path(home) if home is not None else Path.home()
        self.state_directory = self.home / ".local/state/noctalia-jarvis/capture"
        self.state_path = self.state_directory / "state.json"
        self.lock_path = self.state_directory / "record.lock"

    @contextmanager
    def _record_lock(self):
        _private_directory(self.state_directory)
        descriptor = os.open(self.lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
                raise RuntimeError("Invalid recording lock.")
            os.fchmod(descriptor, 0o600)
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RuntimeError("A JARVIS short recording is already active. Wait for its timer to finish.") from None
            yield descriptor
        finally:
            os.close(descriptor)

    def _path(self, action):
        parent = self.home / ("Pictures" if action == "screenshot" else "Videos") / "JARVIS"
        _private_directory(parent)
        identifier = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:12]
        directory = _private_directory(parent / identifier)
        return directory / ("screenshot.png" if action == "screenshot" else "recording.mkv")

    def status(self):
        state = _read_json(self.state_path)
        active = False
        try:
            descriptor = os.open(self.lock_path, os.O_RDWR | os.O_NOFOLLOW)
        except OSError:
            descriptor = None
        if descriptor is not None:
            try:
                try:
                    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    active = True
            finally:
                os.close(descriptor)
        if state.get("state") == "recording" and not active:
            state["state"] = "finished_unverified"
        return {"ok": True, "action": "status", "local_only": True, "audio": False,
                "recording": active, "scope": "JARVIS-owned recordings only",
                "default_seconds": DEFAULT_SECONDS, "maximum_seconds": 60,
                "finalization_grace_seconds": FINALIZE_SECONDS, "last_recording": state}

    def screenshot(self, target="screen"):
        target = _target(target)
        executable = _binary("noctalia")
        path = self._path("screenshot")
        arguments = [executable, "msg", "screenshot-region" if target == "region" else "screenshot-fullscreen",
                     "--save-to-file", "--no-copy-to-clipboard", "--no-pipe-to-command",
                     "--no-freeze-screen", "--no-confirm-region", "--no-remember-last-region",
                     "--no-show-cursor", "--no-annotate", "--directory", str(path.parent),
                     "--filename-pattern", path.stem, "--no-append-mode-suffix", "--format", "png"]
        result = subprocess.run(arguments, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10, check=False)
        if result.returncode != 0:
            raise RuntimeError(_error_text(result.stderr or result.stdout or "Noctalia rejected the screenshot request."))
        deadline = time.monotonic() + (30 if target == "region" else 5)
        while not _saved_file(path) and time.monotonic() < deadline:
            time.sleep(0.1)
        saved = _saved_file(path)
        return {"ok": True, "action": "screenshot", "target": target, "local_only": True,
                "state": "saved" if saved else "pending", "path": str(path),
                "notice": "Saved locally; not uploaded." if saved else "Not yet saved. Complete or cancel the native region picker." if target == "region" else "Capture was requested, but no saved image was confirmed."}

    def _region(self):
        try:
            selector = _binary("slurp")
        except RuntimeError:
            raise RuntimeError("Region recording requires slurp. Use record screen, or install slurp before selecting a recording region.") from None
        result = subprocess.run([selector, "-f", "%wx%h+%x+%y"], stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, timeout=45, check=False)
        if result.returncode != 0:
            raise RuntimeError("Recording region selection was cancelled or failed.")
        geometry = result.stdout.strip()
        match = re.fullmatch(r"([0-9]{1,5})x([0-9]{1,5})\+(-?[0-9]{1,6})\+(-?[0-9]{1,6})", geometry)
        if not match or not all(1 <= int(value) <= 32768 for value in match.groups()[:2]):
            raise RuntimeError("Region selector returned an invalid capture area.")
        return geometry

    def _run_recording(self, arguments, seconds, lock_descriptor):
        with tempfile.TemporaryFile() as log, _capture_signals():
            process = None
            try:
                process = subprocess.Popen(arguments, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                           stderr=log, start_new_session=True, pass_fds=(lock_descriptor,))
                returncode = process.wait(timeout=seconds + FINALIZE_SECONDS + 5)
            except BaseException:
                if process is not None and process.poll() is None:
                    try:
                        os.killpg(process.pid, signal.SIGINT)
                    except ProcessLookupError:
                        pass
                    try:
                        process.wait(timeout=FINALIZE_SECONDS)
                    except subprocess.TimeoutExpired:
                        try:
                            os.killpg(process.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                        process.wait(timeout=2)
                raise
            log.seek(0, os.SEEK_END)
            length = log.tell()
            log.seek(max(0, length - 2400))
            message = log.read().decode("utf-8", errors="replace")
            return returncode, _error_text(message)

    def record(self, seconds=DEFAULT_SECONDS, target="screen"):
        seconds = _seconds(seconds)
        target = _target(target)
        recorder = _binary("gpu-screen-recorder")
        timer = _binary("timeout")
        with self._record_lock() as descriptor:
            geometry = self._region() if target == "region" else None
            path = self._path("record")
            arguments = [timer, "--signal=INT", f"--kill-after={FINALIZE_SECONDS}s", f"{seconds}s",
                         recorder, "-w", "region" if geometry else "screen"]
            if geometry:
                arguments.extend(["-region", geometry])
            arguments.extend(["-c", "mkv", "-k", "h264", "-q", "medium", "-f", "30",
                              "-fallback-cpu-encoding", "yes", "-exclude-metadata", "yes", "-v", "no", "-o", str(path)])
            state = {"state": "recording", "target": target, "seconds": seconds, "path": str(path),
                     "started_at": time.time(), "audio": False, "local_only": True}
            _write_json(self.state_path, state)
            try:
                returncode, message = self._run_recording(arguments, seconds, descriptor)
                saved = _saved_file(path)
                if returncode not in (0, 124) or not saved:
                    raise RuntimeError(message or "The recorder did not finish a saved video. Check capture permissions and GPU support.")
            except BaseException as error:
                state.update(state="error", error=_error_text(error), finished_at=time.time())
                _write_json(self.state_path, state)
                raise
            state.update(state="saved", finished_at=time.time())
            _write_json(self.state_path, state)
            return {"ok": True, "action": "record", **state,
                    "notice": "Silent local recording saved; not uploaded. Screen mode records the first display."}


def dispatch(arguments, control=None):
    control = control or CaptureControl()
    if arguments == ["status"]:
        return control.status()
    if arguments and arguments[0] == "screenshot" and len(arguments) <= 2:
        return control.screenshot(arguments[1] if len(arguments) == 2 else "screen")
    if arguments and arguments[0] == "record" and len(arguments) <= 3:
        seconds, target = DEFAULT_SECONDS, "screen"
        if len(arguments) == 2 and arguments[1] in TARGETS:
            target = arguments[1]
        elif len(arguments) >= 2:
            seconds = _seconds(arguments[1])
        if len(arguments) == 3:
            target = arguments[2]
        return control.record(seconds, _target(target))
    raise ValueError("Usage: capture_control.py status | screenshot [screen|region] | record [5..60] [screen|region]")


def main(arguments=None):
    try:
        result = dispatch(list(sys.argv[1:] if arguments is None else arguments))
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError, KeyboardInterrupt) as error:
        result = {"ok": False, "error": _error_text(error) or "Capture cancelled.", "local_only": True}
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
