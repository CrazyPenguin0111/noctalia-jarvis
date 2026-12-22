"""Native desktop assistant controls; the calling agent enforces approval policy."""

from __future__ import annotations

import json
import math
from pathlib import Path
import re
import shutil
import subprocess
import sys

import actions
from location_control import LocationControl


MAX_TEXT = 8192
STATUS_FIELDS = ("volume", "mute", "dnd", "wifi", "bluetooth", "theme", "power")
SWITCHES = {"mute", "dnd", "wifi", "bluetooth", "nightlight"}
CHOICES = {"theme": {"dark", "light", "auto"}, "power": {"performance", "balanced", "power-saver"}}


class DesktopControl:
    def _run(self, arguments):
        executable = shutil.which(arguments[0])
        native = Path.home() / ".local/bin/noctalia"
        if arguments[0] == "noctalia" and native.is_file():
            executable = str(native)
        if not executable:
            raise RuntimeError("Required desktop program is unavailable: " + arguments[0])
        try:
            result = subprocess.run([executable, *arguments[1:]], stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    text=True, timeout=8, check=False)
        except subprocess.TimeoutExpired:
            raise RuntimeError("Desktop command timed out; its outcome is unknown. Check status before retrying.") from None
        if result.returncode:
            raise RuntimeError("The desktop service did not accept this command. No alternative action was attempted.")
        if len(result.stdout) > 32768:
            raise RuntimeError("Desktop output exceeds the limit; it was not returned.")
        return result.stdout

    def _observe(self, field):
        if field in {"volume", "mute"}:
            output = self._run(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"]).strip()
            match = re.fullmatch(r"Volume:\s+([0-9]+(?:\.[0-9]+)?)(\s+\[MUTED\])?", output)
            if not match:
                raise RuntimeError("Audio state is unavailable.")
            volume = float(match[1])
            if not math.isfinite(volume) or not 0 <= volume <= 10:
                raise RuntimeError("Audio state is outside the supported range.")
            return ("on" if match[2] else "off") if field == "mute" else round(volume * 100)
        if field == "power":
            output = self._run(["powerprofilesctl", "get"]).strip()
        else:
            command = {"dnd": "notification-dnd-status", "wifi": "wifi-status",
                       "bluetooth": "bluetooth-status", "theme": "theme-mode-get"}[field]
            output = self._run(["noctalia", "msg", command]).strip()
        expected = CHOICES.get(field, {"on", "off"})
        if output not in expected:
            raise RuntimeError("Desktop state is unavailable.")
        return output

    def status(self, field=None):
        if field is not None and field not in STATUS_FIELDS:
            raise ValueError("Status supports: " + ", ".join(STATUS_FIELDS))
        states = {}
        for target in (field,) if field else STATUS_FIELDS:
            try:
                states[target] = {"available": True, "value": self._observe(target)}
            except (OSError, ValueError, RuntimeError):
                states[target] = {"available": False, "value": None}
        return {"ok": True, "settings": states, "private_content_read": False}

    def set(self, field, value):
        if field in {"volume", "brightness"}:
            if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,3}", value):
                raise ValueError("Use a whole-number percentage.")
            desired = int(value)
            if not (5 if field == "brightness" else 0) <= desired <= 100:
                raise ValueError("Percentage is outside the supported range.")
            arguments = ["noctalia", "msg", field + "-set", str(desired) + "%"]
        elif field in SWITCHES:
            if value not in {"on", "off"}:
                raise ValueError("Choose on or off, not toggle.")
            desired = value
            if field == "mute":
                arguments = ["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "1" if value == "on" else "0"]
            elif field == "dnd":
                arguments = ["noctalia", "msg", "notification-dnd-set", value]
            else:
                arguments = ["noctalia", "msg", field + ("-enable" if value == "on" else "-disable")]
        elif field in CHOICES and value in CHOICES[field]:
            desired = value
            arguments = ["noctalia", "msg", "theme-mode-set" if field == "theme" else "power-set", value]
        else:
            raise ValueError("Unsupported desktop setting or value.")
        self._run(arguments)
        observed = None
        if field in STATUS_FIELDS:
            observed = self.status(field)["settings"][field]["value"]
        confirmed = observed is not None and desired == observed
        return {"ok": True, "field": field, "requested": desired, "observed": observed,
                "confirmed": confirmed, "state": "confirmed" if confirmed else "requested",
                "message": "Setting verified." if confirmed else "Desktop accepted the request; its effect is not verified."}

    def apps(self):
        return {"ok": True, "apps": sorted(actions._app_catalog()), "exhaustive": False}

    def launch(self, application):
        action = actions.validate_actions([{"kind": "launch", "value": application}])[0]
        return {"ok": True, "state": "requested", "confirmed": False, "message": actions.execute_action(action)}

    def weather(self):
        result = LocationControl().cached_weather()
        try:
            units = self._run(["noctalia", "msg", "config-get", "weather.unit"]).strip().strip("\"'")
        except (OSError, ValueError, RuntimeError):
            units = None
        result["preferred_units"] = units if units in {"metric", "imperial"} else None
        return result

    def clipboard_read(self):
        content = self._run(["noctalia", "msg", "clipboard-text"])
        if len(content) > MAX_TEXT:
            raise ValueError("Clipboard text is too long; select a shorter excerpt.")
        return {"ok": True, "text": content, "untrusted_content": True}

    def clipboard_write(self, content):
        if not isinstance(content, str) or not content or len(content) > MAX_TEXT or actions._has_controls(content, allow_lines=True):
            raise ValueError("Provide 1..8192 characters of ordinary text on stdin.")
        self._run(["noctalia", "msg", "clipboard-copy", content])
        return {"ok": True, "state": "requested", "confirmed": False, "message": "Desktop accepted the clipboard text."}


def dispatch(arguments, control=None, input_stream=None):
    control = control or DesktopControl()
    if arguments == ["status"] or len(arguments) == 2 and arguments[0] == "status":
        return control.status(arguments[1] if len(arguments) == 2 else None)
    if len(arguments) == 3 and arguments[0] == "set":
        return control.set(arguments[1], arguments[2])
    if len(arguments) == 2 and arguments[0] == "launch":
        return control.launch(arguments[1])
    if arguments == ["apps"]:
        return control.apps()
    if arguments == ["weather"]:
        return control.weather()
    if arguments == ["clipboard-read"]:
        return control.clipboard_read()
    if arguments == ["clipboard-write"]:
        return control.clipboard_write((input_stream or sys.stdin).read(MAX_TEXT + 1))
    raise ValueError("Usage: desktop_control.py status [FIELD] | set FIELD VALUE | apps | launch APP | weather | clipboard-read | clipboard-write")


def main(arguments=None):
    try:
        result = dispatch(sys.argv[1:] if arguments is None else arguments)
    except (OSError, ValueError, RuntimeError) as error:
        result = {"ok": False, "error": str(error)[:500]}
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
