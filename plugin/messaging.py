"""Explicit, reviewed single-recipient delivery through official messaging APIs."""

import base64
from copy import deepcopy
from email.message import EmailMessage
from email.policy import SMTP
import http.client
import json
import re
import secrets
import threading
import time
import unicodedata
from urllib.parse import quote, urlencode


MAX_TEXT = 8000
MAX_RESPONSE = 1048576
DRAFT_SECONDS = 600
PROVIDERS = {"gmail", "outlook", "teams", "beeper"}
PUBLIC_FIELDS = ("id", "provider", "label", "address", "status", "capabilities")


class MessagingError(ValueError):
    pass


class TransportError(MessagingError):
    def __init__(self, uncertain=False):
        super().__init__("The messaging service could not confirm the network request.")
        self.uncertain = uncertain


def _text(value, limit, label, multiline=False, empty=False):
    if not isinstance(value, str) or len(value) > limit or (not empty and not value.strip()):
        raise MessagingError(f"Invalid {label}.")
    for character in value:
        if unicodedata.category(character) in {"Cc", "Cs"} and not (multiline and character in "\r\n\t"):
            raise MessagingError(f"Invalid {label}.")
        if character in "\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069":
            raise MessagingError(f"Invalid {label}.")
    return value


def _identifier(value):
    value = _text(value, 512, "account or chat ID")
    if value in {".", ".."} or any(character.isspace() or character in "/\\" for character in value):
        raise MessagingError("Invalid account or chat ID.")
    return value


def _email(value):
    value = _text(value, 254, "email address")
    if not re.fullmatch(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+", value):
        raise MessagingError("Use one exact ASCII email address, without a display name.")
    local, domain = value.rsplit("@", 1)
    if len(local) > 64 or local.startswith(".") or local.endswith(".") or ".." in local or "." not in domain:
        raise MessagingError("Invalid email address.")
    if not all(re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label) for label in domain.split(".")):
        raise MessagingError("Invalid email address.")
    return value


def _credential(value):
    if not isinstance(value, str) or len(value) > 16384 or not re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", value):
        raise MessagingError("The account credential is unavailable; reconnect this account.")
    return value


class HttpTransport:
    def request(self, method, host, path, token, payload=None):
        if host not in {"127.0.0.1:23373", "gmail.googleapis.com", "graph.microsoft.com"}:
            raise MessagingError("Unsupported messaging endpoint.")
        if method not in {"GET", "POST"} or not path.startswith("/") or any(character in path for character in "\r\n"):
            raise MessagingError("Invalid messaging request.")
        token = _credential(token)
        body = None if payload is None else json.dumps(payload, ensure_ascii=True).encode()
        if body is not None and len(body) > 131072:
            raise MessagingError("The message exceeds the supported size.")
        connection = http.client.HTTPConnection("127.0.0.1", 23373, timeout=12) if host.startswith("127.") else http.client.HTTPSConnection(host, timeout=12)
        started = False
        deadline = time.monotonic() + 12
        def remaining_timeout():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError
            if connection.sock is not None:
                connection.sock.settimeout(remaining)
        try:
            connection.connect()
            remaining_timeout()
            started = True
            connection.request(method, path, body=body, headers={"Authorization": "Bearer " + token,
                               "Accept": "application/json", "Content-Type": "application/json"})
            remaining_timeout()
            response = connection.getresponse()
            if not 200 <= response.status < 300:
                return response.status, None
            chunks = []
            total = 0
            while True:
                remaining_timeout()
                chunk = response.read1(min(65536, MAX_RESPONSE + 1 - total))
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
                if total > MAX_RESPONSE:
                    raise ValueError
            raw = b"".join(chunks)
            data = json.loads(raw) if raw else None
            if data is not None and not isinstance(data, dict):
                raise ValueError
            return response.status, data
        except (OSError, ValueError, RecursionError, http.client.HTTPException):
            raise TransportError(uncertain=started and method == "POST") from None
        finally:
            connection.close()


class MessagingService:
    def __init__(self, auth=None, transport=None, clock=None):
        if auth is None:
            import messaging_auth
            auth = messaging_auth
        self.auth = auth
        self.transport = transport or HttpTransport()
        self.clock = clock or time.time
        self._lock = threading.RLock()
        self._drafts = {}
        self._choices = {}

    def accounts(self):
        accounts = self.auth.list_accounts()
        if not isinstance(accounts, list) or len(accounts) > 100:
            raise MessagingError("The messaging account list is invalid.")
        return [self._public(account) for account in accounts]

    def _public(self, account):
        if not isinstance(account, dict) or account.get("provider") not in PROVIDERS:
            raise MessagingError("Unsupported messaging account.")
        result = {key: deepcopy(account.get(key)) for key in PUBLIC_FIELDS}
        _identifier(result["id"])
        _text(result["label"], 300, "sending account label")
        _text(result["address"], 320, "sending identity", empty=True)
        if result["status"] not in {"connected", "signed_out", "expired", "error", "unavailable"}:
            raise MessagingError("Invalid messaging account status.")
        capability = "email" if result["provider"] in {"gmail", "outlook"} else "chat"
        if result["capabilities"] != [capability]:
            raise MessagingError("Unsupported messaging account capability.")
        return result

    def _account(self, account_id):
        try:
            account = self.auth.load_account(_identifier(account_id))
        except Exception:
            raise MessagingError("This messaging account is unavailable; reconnect it in Settings.") from None
        public = self._public(account)
        if public["id"] != account_id or public["status"] != "connected":
            raise MessagingError("Connect the selected messaging account before continuing.")
        if public["provider"] in {"gmail", "outlook"}:
            _email(public["address"])
        if public["provider"] == "beeper":
            private = account.get("auth") if isinstance(account.get("auth"), dict) else {}
            public["beeper_account_id"] = _identifier(account.get("beeper_account_id") or private.get("beeper_account_id"))
            public["network"] = _text(account.get("network") or public["label"], 100, "Beeper network")
        return public

    def _token(self, account):
        try:
            return _credential(self.auth.access_token(account["id"]))
        except Exception:
            raise MessagingError("Sign-in needs attention; reconnect the selected messaging account.") from None

    def _request(self, account, path, token=None):
        host = "127.0.0.1:23373" if account["provider"] == "beeper" else "graph.microsoft.com"
        status, data = self.transport.request("GET", host, path, token or self._token(account))
        if status != 200 or not isinstance(data, dict):
            raise MessagingError("Could not verify the selected chat. Check sign-in and try listing chats again.")
        return data

    def _chat(self, account, raw):
        if not isinstance(raw, dict):
            raise MessagingError("Invalid chat metadata.")
        identifier = _identifier(raw.get("id"))
        if account["provider"] == "beeper":
            if raw.get("accountID") != account["beeper_account_id"] or raw.get("merge") is not None or raw.get("isReadOnly") is True:
                raise MessagingError("Choose a writable, unmerged chat belonging to the selected sending account.")
            kind = raw.get("type")
            if kind not in {"single", "group"}:
                raise MessagingError("Unsupported chat type.")
            title = _text(raw.get("title"), 300, "chat title")
            participants = raw.get("participants", {})
            members = participants.get("items", []) if isinstance(participants, dict) else []
            capabilities = raw.get("capabilities")
            maximum = capabilities.get("maxTextLength", MAX_TEXT) if isinstance(capabilities, dict) else MAX_TEXT
            detail = account["network"] + " · " + kind
        else:
            kind = raw.get("chatType")
            if kind not in {"oneOnOne", "group", "meeting"}:
                raise MessagingError("Only existing Teams chats are supported.")
            members = raw.get("members", [])
            if not isinstance(members, list) or len(members) > 500:
                raise MessagingError("Invalid chat participant metadata.")
            names = [member.get("displayName") for member in members if isinstance(member, dict) and member.get("displayName")]
            title = _text(raw.get("topic") or ", ".join(names) or "Teams chat " + identifier, 300, "chat title")
            maximum = MAX_TEXT
            detail = "Microsoft Teams · " + kind
        if not isinstance(members, list) or len(members) > 500:
            raise MessagingError("The chat participant metadata exceeds the supported size.")
        member_ids = sorted(_text(member.get("id"), 512, "chat participant ID") for member in members if isinstance(member, dict) and member.get("id"))
        maximum = min(MAX_TEXT, maximum) if isinstance(maximum, int) and not isinstance(maximum, bool) and maximum > 0 else MAX_TEXT
        return {"id": identifier, "title": title, "detail": detail, "members": member_ids, "limit": maximum}

    def _retrieve(self, account, chat_id, token=None):
        encoded = quote(chat_id, safe="")
        path = "/v1/chats/" + encoded + "?maxParticipantCount=500" if account["provider"] == "beeper" else "/v1.0/chats/" + encoded + "?$expand=members"
        target = self._chat(account, self._request(account, path, token))
        if target["id"] != chat_id:
            raise MessagingError("The chat identity changed; list chats and select the exact target again.")
        return target

    def chats(self, account_id, query=""):
        account = self._account(account_id)
        query = _text(query, 200, "chat search", empty=True)
        if account["provider"] not in {"beeper", "teams"}:
            raise MessagingError("Email requires one exact recipient address, not a chat lookup.")
        if account["provider"] == "beeper":
            parameters = {"accountIDs": account["beeper_account_id"], "limit": 50}
            if query:
                parameters["query"] = query
            path = ("/v1/chats/search?" if query else "/v1/chats?") + urlencode(parameters)
        else:
            path = "/v1.0/me/chats?$top=50&$expand=members"
        response = self._request(account, path)
        items = response.get("items" if account["provider"] == "beeper" else "value")
        if not isinstance(items, list) or len(items) > 200:
            raise MessagingError("The chat list is invalid.")
        choices = []
        for raw in items[:50]:
            try:
                target = self._chat(account, raw)
            except MessagingError:
                continue
            if query and account["provider"] == "teams" and query.casefold() not in target["title"].casefold():
                continue
            choices.append({key: target[key] for key in ("id", "title", "detail")})
        with self._lock:
            self._prune()
            self._choices[account_id] = (self.clock() + DRAFT_SECONDS, {choice["id"] for choice in choices})
            if len(self._choices) > 100:
                self._choices.pop(next(iter(self._choices)))
        return choices

    def _prune(self):
        now = self.clock()
        self._drafts = {identifier: entry for identifier, entry in self._drafts.items() if entry["draft"]["expires_at"] > now}
        self._choices = {identifier: entry for identifier, entry in self._choices.items() if entry[0] > now}

    def prepare(self, payload):
        if not isinstance(payload, dict) or set(payload) - {"account_id", "recipient", "chat_id", "text", "subject"}:
            raise MessagingError("Only one recipient, text and an optional email subject are supported.")
        account = self._account(payload.get("account_id"))
        text = _text(payload.get("text"), MAX_TEXT, "message text", multiline=True)
        subject = _text(payload.get("subject", ""), 200, "email subject", empty=True)
        target = None
        if account["provider"] in {"gmail", "outlook"}:
            if payload.get("chat_id") is not None:
                raise MessagingError("Email does not accept a chat ID.")
            recipient = _email(payload.get("recipient"))
            label = recipient
            chat_id = None
        else:
            if subject or payload.get("recipient") is not None:
                raise MessagingError("Choose an exact chat ID; chat messages have no email recipient or subject.")
            chat_id = _identifier(payload.get("chat_id"))
            with self._lock:
                self._prune()
                if chat_id not in self._choices.get(account["id"], (0, set()))[1]:
                    raise MessagingError("List chats and choose an exact returned chat ID before preparing a message.")
            target = self._retrieve(account, chat_id)
            if len(text) > target["limit"]:
                raise MessagingError("The text exceeds this chat's message length limit.")
            recipient, label = chat_id, target["title"]
        now = self.clock()
        draft = {"id": secrets.token_hex(16), "account_id": account["id"], "provider": account["provider"],
                 "account_label": account["label"], "sender_address": account["address"], "recipient": recipient,
                 "recipient_label": label, "chat_id": chat_id, "text": text, "subject": subject,
                 "created_at": now, "expires_at": now + DRAFT_SECONDS}
        with self._lock:
            self._prune()
            if len(self._drafts) >= 32:
                raise MessagingError("Too many pending drafts; discard an old draft first.")
            self._drafts[draft["id"]] = {"draft": deepcopy(draft), "account": account, "target": target}
        return draft

    def discard(self, prepared):
        identifier = prepared.get("id") if isinstance(prepared, dict) else prepared
        with self._lock:
            return self._drafts.pop(identifier, None) is not None if isinstance(identifier, str) else False

    def discard_all(self):
        with self._lock:
            self._drafts.clear()

    def send(self, prepared, before_send=None):
        with self._lock:
            self._prune()
            identifier = prepared.get("id") if isinstance(prepared, dict) else None
            entry = self._drafts.pop(identifier, None) if isinstance(identifier, str) else None
            if entry is None or prepared != entry["draft"]:
                raise MessagingError("This draft expired, changed or was already used; prepare and approve a new draft.")
        draft = entry["draft"]
        account = self._account(draft["account_id"])
        if account != entry["account"]:
            raise MessagingError("The sending identity changed; prepare and approve a new draft.")
        token = self._token(account)
        if draft["chat_id"] and self._retrieve(account, draft["chat_id"], token) != entry["target"]:
            raise MessagingError("The chat details changed; prepare and approve a new draft.")
        provider = account["provider"]
        if provider == "gmail":
            message = EmailMessage(policy=SMTP)
            message["From"], message["To"], message["Subject"] = account["address"], draft["recipient"], draft["subject"]
            message.set_content(draft["text"])
            host, path = "gmail.googleapis.com", "/gmail/v1/users/me/messages/send"
            payload = {"raw": base64.urlsafe_b64encode(message.as_bytes()).decode("ascii")}
        elif provider == "outlook":
            host, path = "graph.microsoft.com", "/v1.0/me/sendMail"
            payload = {"message": {"subject": draft["subject"], "body": {"contentType": "Text", "content": draft["text"]},
                                  "toRecipients": [{"emailAddress": {"address": draft["recipient"]}}]}, "saveToSentItems": True}
        else:
            host = "127.0.0.1:23373" if provider == "beeper" else "graph.microsoft.com"
            path = ("/v1/chats/" if provider == "beeper" else "/v1.0/chats/") + quote(draft["chat_id"], safe="") + "/messages"
            payload = {"text": draft["text"]} if provider == "beeper" else {"body": {"contentType": "text", "content": draft["text"]}}
        if before_send is not None and before_send() is False:
            raise MessagingError("Sending was cancelled before the request started.")
        receipt = {"draft_id": draft["id"], "provider": provider, "account_id": account["id"], "state": "uncertain",
                   "message_id": None, "retry_safe": False, "detail": "Delivery could not be confirmed. Check the destination before trying again."}
        try:
            status, response = self.transport.request("POST", host, path, token, payload)
        except TransportError as error:
            if not error.uncertain:
                receipt.update(state="failed", retry_safe=True, detail="The connection failed before sending began.")
            return receipt
        if status in {400, 401, 403, 404, 405, 413, 415, 422, 429}:
            receipt.update(state="failed", retry_safe=True, detail="The provider rejected the request. Check the account, recipient and permissions.")
        elif provider == "outlook" and status == 202:
            receipt.update(state="accepted", detail="Outlook accepted the email for processing; delivery is not confirmed.")
        elif isinstance(response, dict) and ((provider == "gmail" and status == 200) or (provider == "teams" and status == 201)):
            try:
                receipt.update(message_id=_identifier(response.get("id")), state="sent", detail="The provider created the sent message; recipient delivery or reading is not confirmed.")
            except MessagingError:
                pass
        elif provider == "beeper" and status == 200 and isinstance(response, dict) and response.get("chatID") == draft["chat_id"]:
            try:
                receipt.update(message_id=_identifier(response.get("pendingMessageID")), state="accepted", detail="Beeper queued the message; the connected network has not confirmed delivery.")
            except MessagingError:
                pass
        return receipt
