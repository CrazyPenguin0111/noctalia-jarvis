"""Explicit, scoped maintenance for the JARVIS service and native widget."""

from contextlib import ExitStack
import json
import os
from pathlib import Path
import re
import socket
import stat
import struct
import subprocess
import sys
import time
import uuid


SERVICE = "noctalia-jarvis.service"
PLUGIN = "eugene/jarvis"
ENTRY_FILES = (
    "desktop.luau", "layer.luau", "dashboard-backdrop.luau", "dashboard-header.luau",
    "dashboard-greeting.luau", "dashboard-history.luau", "dashboard-status.luau",
    "dashboard-controls.luau", "dashboard-globe.luau", "panel.luau", "bar.luau",
    "history.luau", "service.luau", "messaging.luau", "settings.luau",
)


class RuntimeControl:
    def __init__(self, plugin_directory=None, runtime_directory=None):
        self.plugin_directory = Path(plugin_directory) if plugin_directory is not None else Path(__file__).resolve().parent
        runtime = Path(runtime_directory) if runtime_directory is not None else Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
        self.socket_path = runtime / "noctalia-jarvis/assistant.sock"

    def _run(self, arguments, timeout=10):
        try:
            result = subprocess.run(arguments, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, text=True, timeout=timeout, check=False)
        except (OSError, subprocess.SubprocessError):
            raise RuntimeError("Maintenance command could not be confirmed. Check runtime status before retrying.") from None
        if result.returncode != 0:
            raise RuntimeError("Maintenance command was not accepted. Check the JARVIS user service and Noctalia.")
        return result.stdout

    def _service(self):
        output = self._run(["/usr/bin/systemctl", "--user", "--no-ask-password", "show", "--no-pager",
                            "--property=LoadState,ActiveState,SubState,MainPID", SERVICE])
        fields = dict(line.split("=", 1) for line in output.splitlines() if "=" in line)
        if fields.get("LoadState") != "loaded":
            raise RuntimeError("The JARVIS user service is not installed or could not be verified.")
        process = fields.get("MainPID", "")
        if not process.isdecimal() or fields.get("ActiveState") not in {"active", "inactive", "failed", "activating", "deactivating", "reloading"}:
            raise RuntimeError("The JARVIS user service returned an invalid status.")
        return {"active": fields["ActiveState"], "substate": fields.get("SubState", ""), "pid": int(process)}

    def _backend(self, process):
        if process <= 0:
            raise RuntimeError("The JARVIS backend is not ready.")
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(2)
            connection.connect(str(self.socket_path))
            peer_process, peer_user, _ = struct.unpack("3i", connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))
            if peer_user != os.getuid() or peer_process != process:
                raise RuntimeError("The JARVIS backend identity could not be verified.")
            connection.sendall(b'{"command":"status","text":""}\n')
            with connection.makefile("rb") as response:
                raw = response.readline(1048577)
        if len(raw) > 1048576 or not raw.endswith(b"\n"):
            raise RuntimeError("The JARVIS backend returned an invalid status.")
        value = json.loads(raw)
        if not isinstance(value, dict) or value.get("phase") not in {"idle", "error", "listening", "transcribing", "thinking", "working", "speaking", "confirming"}:
            raise RuntimeError("The JARVIS backend returned an invalid status.")
        return value

    def status(self):
        service = self._service()
        phase = None
        verified = False
        busy = None
        pending = False
        if service["active"] in {"inactive", "failed"} and service["pid"] == 0:
            busy = False
        elif service["active"] == "active":
            try:
                backend = self._backend(service["pid"])
                phase = backend["phase"]
                pending = backend.get("pending") is not None
                busy = phase not in {"idle", "error"} or pending
                verified = True
            except (OSError, ValueError, RuntimeError):
                pass
        return {"ok": True, "action": "status", "service": service["active"], "substate": service["substate"],
                "pid": service["pid"], "phase": phase, "backend_verified": verified,
                "busy": busy, "pending_approval": pending, "preferences_preserved": True}

    def _guard(self, action, confirm_busy):
        snapshot = self.status()
        if snapshot["busy"] is not False and not confirm_busy:
            message = "JARVIS is busy or awaiting approval." if snapshot["busy"] else "The current task state could not be verified."
            return {"ok": False, "action": action, "state": "confirmation_required", "requires_confirmation": True,
                    "error": message + (" Restarting interrupts the current task and voice. Confirm explicitly to continue." if action == "restart" else " Reloading closes widget dialogs; the backend task continues. Confirm explicitly to continue.")}
        return snapshot

    def restart(self, confirm_busy=False, defer=False):
        before = self._guard("restart", confirm_busy)
        if before.get("requires_confirmation"):
            return before
        if defer:
            unit = "noctalia-jarvis-restart-" + uuid.uuid4().hex
            self._run(["/usr/bin/systemd-run", "--user", "--no-ask-password", "--quiet", "--collect",
                       "--unit=" + unit, "--on-active=3s", "--timer-property=AccuracySec=1s",
                       "--property=Type=oneshot", "--property=TimeoutStartSec=30s", "--",
                       "/usr/bin/systemctl", "--user", "--no-ask-password", "restart", SERVICE])
            return {"ok": True, "action": "restart", "state": "queued", "delay_seconds": 3,
                    "unit": unit + ".timer", "preferences_preserved": True,
                    "message": "Backend restart queued; completion has not been verified."}
        self._run(["/usr/bin/systemctl", "--user", "--no-ask-password", "restart", SERVICE], timeout=25)
        deadline = time.monotonic() + 8
        while True:
            after = self.status()
            if after["backend_verified"] and after["pid"] != before["pid"]:
                return {"ok": True, "action": "restart", "state": "ready", "preferences_preserved": True,
                        "message": "JARVIS backend restarted and is responding."}
            if time.monotonic() >= deadline:
                return {"ok": False, "action": "restart", "state": "unverified",
                        "error": "Restart was requested, but backend readiness is not yet confirmed. Check runtime status before retrying."}
            time.sleep(0.25)

    def reload(self, confirm_busy=False):
        before = self._guard("reload", confirm_busy)
        if before.get("requires_confirmation"):
            return before
        executable = Path.home() / ".local/bin/noctalia"
        if not executable.is_file():
            executable = Path("/usr/bin/noctalia")
        plugins = self._run([str(executable), "msg", "plugins", "list"])
        if not any(re.fullmatch(r"eugene/jarvis \[local\] \S+ enabled(?: .*)?", line) for line in plugins.splitlines()):
            raise RuntimeError("The local JARVIS widget must already be enabled; no plugin settings were changed.")
        with ExitStack() as stack:
            directory = os.open(self.plugin_directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            stack.callback(os.close, directory)
            directory_info = os.fstat(directory)
            if directory_info.st_uid != os.getuid() or directory_info.st_mode & 0o022:
                raise RuntimeError("JARVIS widget files must be owned by this user.")
            identities = {}
            for name in ENTRY_FILES:
                descriptor = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=directory)
                stack.callback(os.close, descriptor)
                details = os.fstat(descriptor)
                if not stat.S_ISREG(details.st_mode) or details.st_uid != os.getuid() or details.st_nlink != 1 or details.st_mode & 0o022:
                    raise RuntimeError("JARVIS widget files must be regular, privately owned files.")
                identities[name] = (details.st_dev, details.st_ino)
            for name in ENTRY_FILES:
                descriptor = os.open(name, os.O_WRONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=directory)
                try:
                    details = os.fstat(descriptor)
                    if (details.st_dev, details.st_ino) != identities[name]:
                        raise RuntimeError("JARVIS widget files changed during reload. Retry after editing finishes.")
                finally:
                    os.close(descriptor)
        return {"ok": True, "action": "reload", "state": "requested", "scope": PLUGIN,
                "method": "native-script-hot-reload", "preferences_preserved": True,
                "message": "Widget reload requested. File contents, backend and desktop session are unchanged."}


def dispatch(arguments, control=None):
    valid = bool(arguments) and arguments[0] in {"status", "restart", "reload"}
    flags = arguments[1:]
    if not valid or len(flags) != len(set(flags)) or any(flag not in {"--confirm-busy", "--defer"} for flag in flags) or (arguments[0] != "restart" and "--defer" in flags) or (arguments[0] == "status" and flags):
        raise ValueError("Usage: runtime_control.py status | restart [--confirm-busy] [--defer] | reload [--confirm-busy]")
    control = control or RuntimeControl()
    if arguments[0] == "status":
        return control.status()
    if arguments[0] == "restart":
        return control.restart(confirm_busy="--confirm-busy" in flags, defer="--defer" in flags)
    return control.reload(confirm_busy="--confirm-busy" in flags)


def main(arguments=None):
    try:
        result = dispatch(sys.argv[1:] if arguments is None else arguments)
    except (OSError, ValueError, RuntimeError) as error:
        result = {"ok": False, "error": str(error)[:600]}
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
