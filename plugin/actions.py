"""Bounded desktop actions for J.A.R.V.I.S.; callers handle confirmation."""

from __future__ import annotations

import configparser
import ipaddress
import os
from pathlib import Path
import re
import shutil
import subprocess
import unicodedata
from urllib.parse import quote_plus, unquote, urlsplit


CONFIRM_ACTIONS = frozenset({"website", "search", "launch", "clipboard", "music"})
MAX_ACTIONS = 6
_ENUMS = {
    "media": frozenset({"play", "pause", "toggle", "next", "previous", "stop"}),
    "music": frozenset(client + ":" + action for client in ("spotify", "youtube-music", "auto")
                       for action in ("play", "pause", "toggle", "next", "previous", "stop")),
    "mute": frozenset({"toggle"}),
    "dnd": frozenset({"on", "off", "toggle"}),
    "nightlight": frozenset({"on", "off", "toggle"}),
    "theme": frozenset({"dark", "light", "auto"}),
    "open_folder": frozenset(
        {"home", "documents", "downloads", "music", "pictures", "videos"}
    ),
}
_APP_FILES = {
    "firefox": ("firefox.desktop", "org.mozilla.firefox.desktop"),
    "zen": ("zen.desktop", "app.zen_browser.zen.desktop"),
    "chromium": ("chromium.desktop", "org.chromium.Chromium.desktop"),
    "chrome": ("google-chrome.desktop", "com.google.Chrome.desktop"),
    "kitty": ("kitty.desktop",),
    "alacritty": ("Alacritty.desktop", "alacritty.desktop"),
    "foot": ("foot.desktop",),
    "nautilus": ("org.gnome.Nautilus.desktop",),
    "dolphin": ("org.kde.dolphin.desktop",),
    "thunar": ("thunar.desktop",),
    "kate": ("org.kde.kate.desktop",),
    "vscode": ("code.desktop", "com.visualstudio.code.desktop"),
    "spotify": ("spotify.desktop", "com.spotify.Client.desktop"),
    "youtube-music": ("youtube-music-desktop-app.desktop",),
    "discord": ("discord.desktop", "com.discordapp.Discord.desktop"),
    "steam": ("steam.desktop", "com.valvesoftware.Steam.desktop"),
    "calculator": ("org.gnome.Calculator.desktop", "org.kde.kcalc.desktop"),
}
_APP_ALIASES = {
    "browser": ("zen", "firefox", "chromium", "chrome"),
    "terminal": ("kitty", "alacritty", "foot"),
    "file-manager": ("nautilus", "dolphin", "thunar"),
    "files": ("nautilus", "dolphin", "thunar"),
    "editor": ("kate", "vscode"),
}


def _has_controls(value: str, allow_lines: bool = False) -> bool:
    return any(
        unicodedata.category(character) in {"Cc", "Cf", "Cs"}
        and not (allow_lines and character in "\n\r\t")
        for character in value
    )


def _desktop_dirs() -> list[Path]:
    data_home = os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local/share"))
    data_dirs = os.environ.get("XDG_DATA_DIRS", "/usr/local/share:/usr/share")
    roots = [data_home, *data_dirs.split(":"), "/var/lib/flatpak/exports/share"]
    roots.append(str(Path.home() / ".local/share/flatpak/exports/share"))
    return list(dict.fromkeys(Path(root) / "applications" for root in roots if root))


def _app_catalog() -> dict[str, Path]:
    if not shutil.which("gio"):
        return {}
    catalog = {}
    directories = _desktop_dirs()
    for nickname, filenames in _APP_FILES.items():
        for filename in filenames:
            candidate = next(
                (directory / filename for directory in directories if (directory / filename).is_file()),
                None,
            )
            if candidate is None:
                continue
            entry = configparser.ConfigParser(interpolation=None, strict=False)
            try:
                entry.read(candidate, encoding="utf-8")
                section = entry["Desktop Entry"]
                if section.get("Type") != "Application" or section.getboolean("Hidden", fallback=False):
                    continue
                if not section.get("Exec") and not section.getboolean("DBusActivatable", fallback=False):
                    continue
            except (OSError, UnicodeError, configparser.Error, KeyError, ValueError):
                continue
            catalog[nickname] = candidate
            break
    for alias, candidates in _APP_ALIASES.items():
        match = next((catalog[name] for name in candidates if name in catalog), None)
        if match is not None:
            catalog[alias] = match
    return catalog


def available_actions() -> str:
    apps = ", ".join(sorted(_app_catalog())) or "none installed"
    return (
        "Desktop actions are optional: use [] for questions. At most 6 actions, each "
        "exactly {\"kind\": string, \"value\": string}. Only act on an explicit user request. "
        "Allowed kinds and values: volume: whole-number percent 0..100; brightness: "
        "whole-number percent 5..100; media: play/pause/toggle/next/previous/stop; "
        "music: PLAYER:ACTION, where PLAYER is spotify/youtube-music/auto and ACTION is "
        "play/pause/toggle/next/previous/stop. Prefer music for these local music clients, not global media keys. "
        "Play resumes the app's selected music and opens a named client if needed; it does not search songs by name. "
        "auto controls only an unambiguous running music client, not browser videos. "
        "mute: toggle; dnd: on/off/toggle; nightlight: on/off/toggle (enables or "
        "disables Noctalia's scheduled night light); theme: dark/light/auto; "
        f"launch: one installed app nickname from [{apps}]; "
        "website: one http:// or https:// URL, maximum 2048 characters, no credentials "
        "or control characters; search: a web search query, maximum 500 characters "
        "(opens results in the browser, does not read them); clipboard: requested "
        "plain text, maximum 4000 characters; open_folder: "
        "home/documents/downloads/music/pictures/videos. Launch takes a nickname "
        "only, never command arguments. Website, search, launch, clipboard, and music need "
        "the user's confirmation in the widget. Never generate shell commands, "
        "destructive actions, purchases, or unreviewed messages/emails to send. "
        "A message draft is permitted only under the dedicated Messaging instructions when provided. Do not convert "
        "unsupported actions into clipboard scripts or URLs that perform them. "
        "Do not claim an action succeeded: the local executor reports its outcome. "
        "Describe proposed actions as a plan until the executor confirms them."
    )


def _validate_url(value: str) -> None:
    if len(value) > 2048 or any(character.isspace() for character in value) or "\\" in value:
        raise ValueError("Website must be one HTTP(S) URL without spaces or backslashes.")
    if _has_controls(unquote(value)):
        raise ValueError("Website URL contains control characters.")
    try:
        parsed = urlsplit(value)
        hostname = parsed.hostname
        if parsed.scheme.lower() not in {"http", "https"} or not hostname:
            raise ValueError("Website must use http:// or https:// with a hostname.")
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("Website URLs cannot include credentials.")
        if parsed.port is not None and not 1 <= parsed.port <= 65535:
            raise ValueError("Website URL has an invalid port.")
        try:
            ipaddress.ip_address(hostname)
        except ValueError:
            ascii_hostname = hostname.rstrip(".").encode("idna").decode("ascii")
            if len(ascii_hostname) > 253 or not all(
                re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label)
                for label in ascii_hostname.split(".")
            ):
                raise ValueError("Website URL has an invalid hostname.")
    except (UnicodeError, ValueError) as error:
        raise ValueError(str(error)) from error


def validate_actions(actions: list) -> list[dict[str, str]]:
    if not isinstance(actions, list) or len(actions) > MAX_ACTIONS:
        raise ValueError(f"Actions must be a list with at most {MAX_ACTIONS} items.")
    normalized = []
    for action in actions:
        if not isinstance(action, dict) or set(action) != {"kind", "value"}:
            raise ValueError("Each action must contain only kind and value.")
        kind, value = action["kind"], action["value"]
        if not isinstance(kind, str) or not isinstance(value, str):
            raise ValueError("Action kind and value must be strings.")
        if _has_controls(kind) or _has_controls(value, allow_lines=kind == "clipboard"):
            raise ValueError("Action contains unsupported control characters.")
        kind = kind.strip().lower()
        if kind != "clipboard":
            value = value.strip()
        if kind in {"volume", "brightness"}:
            minimum = 0 if kind == "volume" else 5
            if not re.fullmatch(r"[0-9]{1,3}", value) or not minimum <= int(value) <= 100:
                raise ValueError(f"{kind.title()} must be a whole number from {minimum} to 100.")
            value = str(int(value))
        elif kind in _ENUMS:
            value = value.lower()
            if value not in _ENUMS[kind]:
                raise ValueError(f"Unsupported value for {kind}.")
        elif kind == "launch":
            value = value.lower()
            if value not in _app_catalog():
                raise ValueError("That app is not in the installed launch allowlist.")
        elif kind == "website":
            _validate_url(value)
        elif kind in {"search", "clipboard"}:
            maximum = 500 if kind == "search" else 4000
            if not value.strip() or len(value) > maximum:
                raise ValueError(f"{kind.title()} requires 1 to {maximum} characters.")
        elif kind == "message":
            from messaging_runtime import message_payload
            message_payload(value)
            if len(actions) != 1:
                raise ValueError("Review one message at a time, without other actions.")
        else:
            raise ValueError("Unsupported desktop action.")
        normalized.append({"kind": kind, "value": value})
    return normalized


def describe_actions(actions: list) -> str:
    descriptions = []
    for action in validate_actions(actions):
        kind, value = action["kind"], action["value"]
        if kind in {"volume", "brightness"}:
            description = f"Set {kind} to {value}%"
        elif kind == "clipboard":
            preview = value.replace("\r", "").replace("\n", " ↵ ").replace("\t", " ")
            description = f"Copy to clipboard: {preview[:160]}{'…' if len(preview) > 160 else ''}"
        elif kind == "website":
            description = f"Open website: {value}"
        elif kind == "search":
            description = f"Search the web: {value}"
        elif kind == "launch":
            description = f"Launch {value}"
        elif kind == "open_folder":
            description = f"Open {value} folder"
        elif kind == "nightlight":
            description = f"Scheduled night light: {value}"
        elif kind == "dnd":
            description = f"Do Not Disturb: {value}"
        else:
            description = f"{kind.title()}: {value}"
        descriptions.append(description)
    return "\n".join(descriptions)


def _run(arguments: list[str]) -> str:
    executable = shutil.which(arguments[0])
    if executable is None:
        raise RuntimeError(f"Required desktop tool is not installed: {arguments[0]}.")
    try:
        result = subprocess.run(
            [executable, *arguments[1:]],
            shell=False,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        raise RuntimeError("The desktop command timed out; its outcome is unknown.") from error
    except OSError as error:
        raise RuntimeError(f"The desktop command could not start: {error}.") from error
    output = result.stdout.strip()
    if result.returncode != 0 or output.lower().startswith("error:"):
        detail = (result.stderr.strip() or output or "No error details returned.")[:300]
        raise RuntimeError(f"Desktop action failed: {detail}")
    return output


def _folder_path(name: str) -> Path:
    if name == "home":
        return Path.home()
    if shutil.which("xdg-user-dir"):
        output = _run(["xdg-user-dir", "DOWNLOAD" if name == "downloads" else name.upper()])
        folder = Path(output)
    else:
        folder = Path.home() / name.title()
    if not folder.is_absolute() or not folder.is_dir():
        raise RuntimeError(f"The {name} folder is not available.")
    return folder


def execute_action(action: dict) -> str:
    """Run one validated action after the caller obtains required confirmation."""
    action = validate_actions([action])[0]
    kind, value = action["kind"], action["value"]
    if kind == "message":
        raise ValueError("Use the dedicated message review before sending.")
    if kind == "music":
        from music_control import MusicControl
        client, command = value.split(":")
        return MusicControl().control(command, client)["message"]
    if kind in {"volume", "brightness"}:
        arguments = ["noctalia", "msg", f"{kind}-set", f"{value}%"]
    elif kind == "media":
        arguments = ["noctalia", "msg", "media", value]
    elif kind == "mute":
        arguments = ["noctalia", "msg", "volume-mute"]
    elif kind == "dnd":
        arguments = ["noctalia", "msg", "notification-dnd-toggle"] if value == "toggle" else [
            "noctalia", "msg", "notification-dnd-set", value
        ]
    elif kind == "nightlight":
        command = {"on": "enable", "off": "disable", "toggle": "toggle"}[value]
        arguments = ["noctalia", "msg", f"nightlight-{command}"]
    elif kind == "theme":
        arguments = ["noctalia", "msg", "theme-mode-set", value]
    elif kind == "launch":
        desktop_file = _app_catalog().get(value)
        if desktop_file is None:
            raise RuntimeError("That app is no longer installed.")
        arguments = ["gio", "launch", str(desktop_file)]
    elif kind == "website":
        arguments = ["xdg-open", value]
    elif kind == "search":
        arguments = ["xdg-open", f"https://www.google.com/search?q={quote_plus(value)}"]
    elif kind == "clipboard":
        arguments = ["noctalia", "msg", "clipboard-copy", value]
    else:
        arguments = ["xdg-open", str(_folder_path(value))]
    _run(arguments)
    description = describe_actions([action])
    if kind == "clipboard":
        return "Copied the requested text to the clipboard."
    if kind in {"launch", "website", "search", "open_folder"}:
        return f"Desktop accepted: {description}."
    return f"Completed: {description}."
