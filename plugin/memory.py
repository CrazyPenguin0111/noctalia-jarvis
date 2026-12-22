"""Private, bounded conversation history and provider-reported usage."""

from __future__ import annotations

from copy import deepcopy
from datetime import date
import json
import math
import os
from pathlib import Path
import re
import tempfile
import threading
import time
import uuid


PROVIDERS = ("openai", "google", "claude")
MAX_SESSIONS = 50
MAX_MESSAGES = 100
MAX_CONTENT = 12000
TOKEN_FIELDS = ("input_tokens", "output_tokens", "cached_tokens", "total_tokens")


def _provider(provider):
    if not isinstance(provider, str) or provider not in PROVIDERS:
        raise ValueError("Unknown conversation provider.")
    return provider


def _model(model):
    if not isinstance(model, str) or (model and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,119}(?:\[[A-Za-z0-9]+\])?", model)):
        raise ValueError("Invalid model identifier.")
    return model


def _number(value, integer=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value < 0 or value > 10 ** 18 or not math.isfinite(value) or (integer and not isinstance(value, int)):
        return None
    return value


def _scope():
    return {
        "requests": 0, "successful": 0, "failed": 0, "duration_seconds": 0.0,
        "input_tokens": None, "output_tokens": None, "cached_tokens": None,
        "total_tokens": None, "token_reports": 0, "cost_usd": None, "cost_reports": 0,
    }


def _clean_scope(value):
    result = _scope()
    if not isinstance(value, dict):
        return result
    for key in result:
        number = _number(value.get(key), key not in {"duration_seconds", "cost_usd"})
        if number is not None:
            result[key] = number
    return result


def _messages(messages):
    if not isinstance(messages, list):
        return []
    return [
        {"role": message["role"], "content": message["content"][:MAX_CONTENT]}
        for message in messages
        if isinstance(message, dict) and message.get("role") in ("user", "assistant")
        and isinstance(message.get("content"), str) and message["content"].strip()
    ][-MAX_MESSAGES:]


def _title(messages):
    for message in messages:
        if message["role"] == "user":
            return " ".join(message["content"].split())[:90]
    return "New conversation"


class ConversationStore:
    def __init__(self, state_dir, legacy_history=None, provider="openai", model=""):
        _provider(provider)
        _model(model)
        self.directory = Path(state_dir) / "memory"
        self.path = self.directory / "state.json"
        self._lock = threading.RLock()
        if self.directory.is_symlink() or self.path.is_symlink():
            raise RuntimeError("Conversation storage must not be a symbolic link.")
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.directory.chmod(0o700)
        today = date.today().isoformat()
        self._data = {
            "version": 1, "active_id": "", "sessions": [],
            "usage": {"total": _scope(), "today": _scope(), "day": today,
                      "providers": {name: _scope() for name in PROVIDERS}, "updated_at": 0.0},
        }
        existing = self.path.exists()
        if existing:
            self._load()
        if not self._data["sessions"]:
            session = self._new_session(provider, model)
            session["messages"] = _messages(legacy_history) if not existing else []
            session["title"] = _title(session["messages"])
        self._roll_day()
        self._save()

    def _load(self):
        try:
            if self.path.stat().st_size > 256 * 1024 * 1024:
                raise ValueError("Conversation storage is too large.")
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("sessions"), list):
                raise ValueError("Unsupported conversation storage.")
            sessions = []
            identifiers = set()
            for value in data["sessions"]:
                if not isinstance(value, dict) or not isinstance(value.get("id"), str) or not re.fullmatch(r"[a-f0-9]{12}", value["id"]):
                    continue
                if value["id"] in identifiers:
                    continue
                try:
                    provider = _provider(value.get("provider"))
                    model = _model(value.get("model", ""))
                except ValueError:
                    continue
                identifiers.add(value["id"])
                messages = _messages(value.get("messages"))
                sessions.append({
                    "id": value["id"], "provider": provider, "model": model,
                    "title": str(value.get("title", _title(messages)))[:90],
                    "messages": messages, "created_at": _number(value.get("created_at")) or 0.0,
                    "updated_at": _number(value.get("updated_at")) or 0.0,
                })
            sessions.sort(key=lambda session: session["updated_at"], reverse=True)
            active_id = data.get("active_id")
            active = next((session for session in sessions if session["id"] == active_id), None)
            sessions = sessions[:MAX_SESSIONS]
            if active and active not in sessions:
                sessions[-1:] = [active]
            self._data["sessions"] = sessions
            self._data["active_id"] = active["id"] if active else (sessions[0]["id"] if sessions else "")
            usage = data.get("usage", {})
            if isinstance(usage, dict):
                providers = usage.get("providers", {})
                self._data["usage"] = {
                    "total": _clean_scope(usage.get("total")), "today": _clean_scope(usage.get("today")),
                    "day": usage.get("day", ""), "updated_at": _number(usage.get("updated_at")) or 0.0,
                    "providers": {name: _clean_scope(providers.get(name)) if isinstance(providers, dict) else _scope() for name in PROVIDERS},
                }
        except (OSError, ValueError, TypeError) as error:
            raise RuntimeError("Conversation storage could not be read; the original file was preserved.") from error

    def _save(self):
        temporary_path = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.directory, prefix=".state-", delete=False) as temporary:
                temporary_path = Path(temporary.name)
                os.fchmod(temporary.fileno(), 0o600)
                json.dump(self._data, temporary, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
                temporary.flush()
                os.fsync(temporary.fileno())
            os.replace(temporary_path, self.path)
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)

    def _active(self):
        return next(session for session in self._data["sessions"] if session["id"] == self._data["active_id"])

    def _new_session(self, provider, model):
        now = time.time()
        session = {"id": uuid.uuid4().hex[:12], "title": "New conversation", "provider": provider,
                   "model": model, "created_at": now, "updated_at": now, "messages": []}
        self._data["sessions"].append(session)
        self._data["active_id"] = session["id"]
        if len(self._data["sessions"]) > MAX_SESSIONS:
            older = sorted((item for item in self._data["sessions"] if item is not session), key=lambda item: item["updated_at"], reverse=True)
            self._data["sessions"] = [session] + older[:MAX_SESSIONS - 1]
        return session

    def _roll_day(self):
        today = date.today().isoformat()
        if self._data["usage"]["day"] != today:
            self._data["usage"]["day"] = today
            self._data["usage"]["today"] = _scope()
            return True
        return False

    def active_session(self):
        with self._lock:
            return deepcopy(self._active())

    def summaries(self):
        with self._lock:
            return [
                {"id": session["id"], "title": session["title"], "provider": session["provider"],
                 "model": session["model"], "updated_at": session["updated_at"],
                 "message_count": len(session["messages"]), "active": session["id"] == self._data["active_id"]}
                for session in sorted(self._data["sessions"], key=lambda item: item["updated_at"], reverse=True)
            ]

    def new(self, provider, model=""):
        _provider(provider)
        _model(model)
        with self._lock:
            session = self._new_session(provider, model)
            self._save()
            return deepcopy(session)

    def open(self, identifier):
        if not isinstance(identifier, str) or not re.fullmatch(r"[a-f0-9]{12}", identifier):
            raise ValueError("Invalid conversation identifier.")
        with self._lock:
            session = next((item for item in self._data["sessions"] if item["id"] == identifier), None)
            if session is None:
                raise ValueError("Conversation is no longer available.")
            self._data["active_id"] = identifier
            self._save()
            return deepcopy(session)

    def append(self, role, content):
        if role not in ("user", "assistant") or not isinstance(content, str) or not content.strip():
            raise ValueError("Conversation messages need a user or assistant role and text.")
        with self._lock:
            session = self._active()
            first_user = role == "user" and not any(message["role"] == "user" for message in session["messages"])
            session["messages"].append({"role": role, "content": content[:MAX_CONTENT]})
            if first_user:
                session["title"] = _title(session["messages"])
            session["messages"] = session["messages"][-MAX_MESSAGES:]
            session["updated_at"] = time.time()
            self._save()
            return deepcopy(session)

    def clear_active(self):
        with self._lock:
            session = self._active()
            session["messages"] = []
            session["title"] = "New conversation"
            session["updated_at"] = time.time()
            self._save()
            return deepcopy(session)

    def set_model(self, model):
        _model(model)
        with self._lock:
            session = self._active()
            if session["model"] != model:
                session["model"] = model
                session["updated_at"] = time.time()
                self._save()
            return deepcopy(session)

    def usage_stats(self):
        with self._lock:
            if self._roll_day():
                self._save()
            result = deepcopy(self._data["usage"])
            result["today"]["date"] = result["day"]
            return result

    def record_request(self, provider, model, success, duration, usage=None):
        _provider(provider)
        _model(model)
        if not isinstance(success, bool) or _number(duration) is None:
            raise ValueError("Request outcome or duration is invalid.")
        usage = usage if isinstance(usage, dict) else {}
        reported = {key: value for key in TOKEN_FIELDS if (value := _number(usage.get(key), True)) is not None}
        cost = _number(usage.get("cost_usd"))
        with self._lock:
            self._roll_day()
            statistics = self._data["usage"]
            for scope in (statistics["total"], statistics["today"], statistics["providers"][provider]):
                scope["requests"] += 1
                scope["successful" if success else "failed"] += 1
                scope["duration_seconds"] += duration
                for key, value in reported.items():
                    scope[key] = (scope[key] or 0) + value
                scope["token_reports"] += bool(reported)
                if cost is not None:
                    scope["cost_usd"] = (scope["cost_usd"] or 0) + cost
                    scope["cost_reports"] += 1
            statistics["updated_at"] = time.time()
            self._save()
            return self.usage_stats()
