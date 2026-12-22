"""Explicit local account setup; cached status never performs a sign-in or request."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
import getpass
import importlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import sys
import time


STATE_DIR = Path.home() / ".local/state/noctalia-jarvis/messaging"
LIMIT = 1024 * 1024
SCOPES = {
    "gmail": ["openid", "https://www.googleapis.com/auth/userinfo.email", "https://www.googleapis.com/auth/gmail.send"],
    "outlook": ["User.Read", "Mail.Send"],
    "teams": ["User.Read", "Chat.ReadBasic", "ChatMessage.Send"],
}
GOOGLE_AUTH = "https://accounts.google.com/o/oauth2/auth"
GOOGLE_TOKEN = "https://oauth2.googleapis.com/token"
GOOGLE_PROFILE = "https://openidconnect.googleapis.com/v1/userinfo"
MICROSOFT_PROFILE = "https://graph.microsoft.com/v1.0/me?$select=id,displayName,mail,userPrincipalName"
BEEPER_ACCOUNTS = "http://127.0.0.1:23373/v1/accounts"
PUBLIC_FIELDS = ("id", "provider", "label", "address", "status", "capabilities")


class AuthError(RuntimeError):
    pass


def _text(value, maximum=320):
    if not isinstance(value, str) or not value or len(value) > maximum or any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise AuthError("Account information is invalid; reconnect the account.")
    return value


def _token(value):
    value = _text(value, 16384)
    if any(char.isspace() or ord(char) > 126 for char in value):
        raise AuthError("The access token is invalid; reconnect the account.")
    return value


def _identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{24}", value):
        raise AuthError("Choose a valid saved account ID.")
    return value


def _dependency(name, package):
    try:
        return importlib.import_module(name)
    except ImportError:
        raise AuthError(f"Setup incomplete: install {package} in the J.A.R.V.I.S Python environment.") from None


def _directory(path, create=False, private=False):
    path = Path(os.path.abspath(path))
    descriptor = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for component in path.parts[1:]:
            if create:
                try:
                    os.mkdir(component, 0o700, dir_fd=descriptor)
                except FileExistsError:
                    pass
            child = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
            info = os.fstat(descriptor)
            if info.st_uid not in (0, os.getuid()) or (info.st_mode & 0o022 and not (info.st_uid == 0 and info.st_mode & stat.S_ISVTX)):
                raise AuthError("Unsafe account directory ownership or permissions.")
        info = os.fstat(descriptor)
        if private and (info.st_uid != os.getuid() or info.st_mode & 0o077):
            raise AuthError("The messaging account directory must be owned by you with mode 0700.")
        return descriptor
    except Exception:
        os.close(descriptor)
        raise


def _regular(descriptor):
    info = os.fstat(descriptor)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1 or info.st_mode & 0o077 or info.st_size > LIMIT:
        raise AuthError("Account files must be private, owner-only regular files (mode 0600).")


def _read(directory, name):
    descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(descriptor, "rb") as source:
        _regular(source.fileno())
        payload = source.read(LIMIT + 1)
    if len(payload) > LIMIT:
        raise AuthError("Account file exceeds the size limit.")
    try:
        value = json.loads(payload)
    except (ValueError, UnicodeError):
        raise AuthError("Account file is invalid; reconnect the account.") from None
    if not isinstance(value, dict):
        raise AuthError("Account file is invalid; reconnect the account.")
    return value


def _write(directory, name, value):
    try:
        _read(directory, name)
    except FileNotFoundError:
        pass
    payload = json.dumps(value, ensure_ascii=True).encode()
    if len(payload) > LIMIT:
        raise AuthError("Account file exceeds the size limit.")
    temporary = ".write-" + secrets.token_hex(12)
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
    try:
        with os.fdopen(descriptor, "wb") as output:
            output.write(payload)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, name, src_dir_fd=directory, dst_dir_fd=directory)
        os.fsync(directory)
    finally:
        try:
            os.unlink(temporary, dir_fd=directory)
        except FileNotFoundError:
            pass


@contextmanager
def _locked():
    directory = _directory(STATE_DIR, create=True, private=True)
    try:
        descriptor = os.open(".lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=directory)
        with os.fdopen(descriptor, "rb") as lock:
            _regular(lock.fileno())
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield directory
    finally:
        os.close(directory)


def _public(record):
    if record.get("provider") not in ("gmail", "outlook", "teams", "beeper"):
        raise AuthError("Unknown saved account provider.")
    _identifier(record.get("id"))
    for field in ("label", "address", "status"):
        _text(record.get(field))
    if record["status"] != "connected":
        raise AuthError("Saved account status is invalid; reconnect the account.")
    result = {field: record.get(field) for field in PUBLIC_FIELDS}
    result["capabilities"] = ["email" if record["provider"] in ("gmail", "outlook") else "chat"]
    return result


def _load(directory, account_id):
    record = _read(directory, _identifier(account_id) + ".json")
    if record.get("id") != account_id or not isinstance(record.get("auth"), dict):
        raise AuthError("Saved account identity is invalid.")
    _public(record)
    return record


def list_accounts():
    with _locked() as directory:
        names = sorted(name[:-5] for name in os.listdir(directory) if re.fullmatch(r"[a-f0-9]{24}\.json", name))
        if len(names) > 100:
            raise AuthError("Too many saved messaging accounts.")
        return [_public(_load(directory, name)) for name in names]


def load_account(account_id):
    with _locked() as directory:
        return _load(directory, account_id)


def _config(directory):
    try:
        return _read(directory, "config.json")
    except FileNotFoundError:
        return {}


def _google_config(config):
    value = config.get("installed", {}) if isinstance(config, dict) else {}
    if not isinstance(value, dict):
        raise AuthError("Choose a Google Desktop OAuth client JSON.")
    client_id = value.get("client_id", "")
    if not isinstance(client_id, str) or not re.fullmatch(r"[A-Za-z0-9._-]+\.apps\.googleusercontent\.com", client_id) or value.get("auth_uri") != GOOGLE_AUTH or value.get("token_uri") != GOOGLE_TOKEN:
        raise AuthError("Choose an official Google Desktop OAuth client JSON with Google endpoints.")
    installed = {"client_id": client_id, "client_secret": _text(value.get("client_secret"), 4096), "auth_uri": GOOGLE_AUTH, "token_uri": GOOGLE_TOKEN, "redirect_uris": ["http://localhost"]}
    return {"installed": installed}


def configure_google(filename):
    path = Path(filename).expanduser().absolute()
    directory = _directory(path.parent)
    try:
        google = _google_config(_read(directory, path.name))
    finally:
        os.close(directory)
    with _locked() as directory:
        config = _config(directory)
        config["google"] = google
        _write(directory, "config.json", config)


def _client_id(client_id):
    if not isinstance(client_id, str) or not re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", client_id):
        raise AuthError("Enter your registered Microsoft public-client application ID (UUID).")
    return client_id.lower()


def configure_microsoft(client_id):
    client_id = _client_id(client_id)
    with _locked() as directory:
        config = _config(directory)
        config["microsoft"] = client_id.lower()
        _write(directory, "config.json", config)


def _bounded_session(session):
    session.trust_env = False
    request = session.request

    def bounded_request(*args, **kwargs):
        kwargs["timeout"] = (3, 15)
        return request(*args, **kwargs)

    session.request = bounded_request
    return session


def _session():
    return _bounded_session(_dependency("requests", "requests").Session())


def _profile(url, token):
    if url not in (GOOGLE_PROFILE, MICROSOFT_PROFILE, BEEPER_ACCOUNTS):
        raise AuthError("Unsupported identity endpoint.")
    try:
        deadline = time.monotonic() + 20
        with _session() as session, session.get(url, headers={"Authorization": "Bearer " + _token(token)}, timeout=(3, 10), allow_redirects=False, stream=True) as response:
            if response.status_code != 200:
                raise AuthError("Could not verify the account; check sign-in and service availability.")
            payload = bytearray()
            for chunk in response.iter_content(16384):
                payload.extend(chunk)
                if len(payload) > LIMIT or time.monotonic() > deadline:
                    raise AuthError("Identity response exceeds the size limit.")
            return json.loads(payload)
    except AuthError:
        raise
    except Exception:
        raise AuthError("Could not verify the account; check sign-in and service availability.") from None


def _microsoft(provider, client_id, cache_text=None, http_client=None):
    client_id = _client_id(client_id)
    msal = _dependency("msal", "msal")
    cache = msal.SerializableTokenCache()
    if cache_text:
        cache.deserialize(cache_text)
    authority = "https://login.microsoftonline.com/" + ("organizations" if provider == "teams" else "common")
    app = msal.PublicClientApplication(client_id, authority=authority, token_cache=cache, http_client=http_client or _session(), timeout=15)
    return app, cache


def _check_scopes(provider, granted):
    if granted is None and provider == "gmail":
        return
    values = granted.split() if isinstance(granted, str) else granted
    if not isinstance(values, (list, tuple)) or not all(isinstance(value, str) for value in values):
        raise AuthError("Required messaging permissions were not confirmed; reconnect and grant send access.")
    normalized = {value.removeprefix("https://graph.microsoft.com/").lower() for value in values}
    if "email" in normalized:
        normalized.add("https://www.googleapis.com/auth/userinfo.email")
    if not {value.lower() for value in SCOPES[provider]}.issubset(normalized):
        raise AuthError("Required messaging permissions were not granted; reconnect and grant send access.")


def _record(provider, address, label, auth, **extra):
    return {"id": secrets.token_hex(12), "provider": provider, "address": _text(address), "label": _text(label), "status": "connected", "capabilities": ["email" if provider in ("gmail", "outlook") else "chat"], "auth": auth, **extra}


def _save_records(records):
    def identity(record):
        key = "beeper_account_id" if record["provider"] == "beeper" else "subject"
        return record["provider"], _text(record["auth"].get(key), 1024)

    with _locked() as directory:
        existing = [_load(directory, name[:-5]) for name in os.listdir(directory) if re.fullmatch(r"[a-f0-9]{24}\.json", name)]
        indexed = {identity(record): record["id"] for record in existing}
        incoming = [identity(record) for record in records]
        if len(indexed) != len(existing) or len(set(incoming)) != len(incoming):
            raise AuthError("Duplicate account identities; remove duplicate local records before reconnecting.")
        if len(set(indexed) | set(incoming)) > 100:
            raise AuthError("Too many saved messaging accounts.")
        for record in records:
            record["id"] = indexed.get(identity(record), record["id"])
            _write(directory, record["id"] + ".json", record)


def connect(provider):
    if provider not in ("gmail", "outlook", "teams", "beeper"):
        raise AuthError("Choose gmail, outlook, teams, or beeper.")
    if not sys.stdin.isatty():
        raise AuthError("Connect accounts in an interactive terminal; tokens are never command-line arguments.")
    with _locked() as directory:
        config = _config(directory)
    if provider == "gmail" and "google" not in config:
        configure_google(input("Path to your Google Desktop OAuth JSON (chmod 600 first): ").strip())
    if provider in ("outlook", "teams") and "microsoft" not in config:
        configure_microsoft(input("Your registered Microsoft public-client application ID: ").strip())
    with _locked() as directory:
        config = _config(directory)
    stage = "preparing sign-in"
    try:
        if provider == "gmail":
            flow_class = _dependency("google_auth_oauthlib.flow", "google-auth-oauthlib").InstalledAppFlow
            flow = flow_class.from_client_config(_google_config(config["google"]), SCOPES[provider], autogenerate_code_verifier=True)
            _bounded_session(flow.oauth2session)
            try:
                stage = "completing Google sign-in"
                credentials = flow.run_local_server(host="127.0.0.1", port=0, timeout_seconds=180, authorization_prompt_message="Complete Google sign-in in the browser.", success_message="Google returned to JARVIS. Return to the setup terminal to confirm whether the account was saved.", prompt="consent", access_type="offline")
            finally:
                flow.oauth2session.close()
            stage = "verifying the Google account"
            _check_scopes(provider, credentials.granted_scopes)
            profile = _profile(GOOGLE_PROFILE, credentials.token)
            if profile.get("email_verified") is not True or not profile.get("sub") or not credentials.refresh_token or not credentials.has_scopes(SCOPES[provider]):
                raise AuthError("Google did not grant the required identity and send permissions; reconnect.")
            records = [_record(provider, profile["email"], "Gmail · " + profile["email"], {"credentials": json.loads(credentials.to_json()), "subject": profile["sub"]})]
        elif provider in ("outlook", "teams"):
            with _session() as http_client:
                app, cache = _microsoft(provider, config["microsoft"], http_client=http_client)
                stage = "completing Microsoft sign-in"
                result = app.acquire_token_interactive(scopes=SCOPES[provider], prompt="select_account", timeout=180)
                stage = "verifying the Microsoft account"
                token = _token(result.get("access_token"))
                _check_scopes(provider, result.get("scope"))
                accounts = app.get_accounts()
                if len(accounts) != 1:
                    raise AuthError("Could not identify the signed-in Microsoft account; reconnect.")
                tenant = result.get("id_token_claims", {}).get("tid")
                if provider == "teams" and (not tenant or tenant == "9188040d-6c67-4c5b-b112-36a304b66dad"):
                    raise AuthError("Teams requires a work or school Microsoft account.")
                profile = _profile(MICROSOFT_PROFILE, token)
                address = profile.get("mail") or profile.get("userPrincipalName")
                records = [_record(provider, address, provider.title() + " · " + address, {"client_id": config["microsoft"], "cache": cache.serialize(), "home_account_id": _text(accounts[0].get("home_account_id")), "subject": _text(profile.get("id"))})]
        else:
            stage = "connecting Beeper"
            token = _token(getpass.getpass("Beeper Desktop API token (Settings → Developers → Approved connections): "))
            accounts = _profile(BEEPER_ACCOUNTS, token)
            if not isinstance(accounts, list) or len(accounts) > 100:
                raise AuthError("Beeper returned an invalid account list.")
            records = []
            for account in accounts:
                if account.get("status") != "connected":
                    continue
                remote_id = _text(account.get("accountID"), 1024)
                user = account.get("user", {})
                address = user.get("email") or user.get("phoneNumber") or user.get("username") or user.get("id")
                bridge = account.get("bridge") or {}
                network = _text(account.get("network") or bridge.get("type") or "Beeper", 80)
                label = (network + " · " + address)[:240] + " · " + remote_id[:70]
                records.append(_record(provider, address, label, {"token": token, "beeper_account_id": remote_id}, beeper_account_id=remote_id, network=network))
            if not records:
                raise AuthError("Beeper has no connected chat accounts. Connect a network in Beeper first.")
        stage = "saving the account locally"
        _save_records(records)
        return [_public(record) for record in records]
    except AuthError:
        raise
    except Exception as error:
        if provider == "gmail" and isinstance(error, Warning) and hasattr(error, "old_scope") and hasattr(error, "new_scope"):
            raise AuthError("Google returned a changed permission list that the sign-in library rejected. The account was not saved.") from None
        raise AuthError("Account setup failed while " + stage + ". Check your app registration, permissions, and connection.") from None


def access_token(account_id):
    with _locked() as directory:
        record = _load(directory, account_id)
        provider, auth = record["provider"], record["auth"]
        if provider == "beeper":
            return _token(auth.get("token"))
        try:
            if provider == "gmail":
                info = dict(auth["credentials"], token_uri=GOOGLE_TOKEN)
                credentials = _dependency("google.oauth2.credentials", "google-auth-oauthlib").Credentials.from_authorized_user_info(info, SCOPES[provider])
                if not credentials.valid:
                    with _session() as session:
                        request = _dependency("google.auth.transport.requests", "google-auth-oauthlib").Request(session=session)
                        credentials.refresh(lambda *args, **kwargs: request(*args, **dict(kwargs, timeout=15)))
                _check_scopes(provider, credentials.granted_scopes)
                token = _token(credentials.token)
                auth["credentials"] = json.loads(credentials.to_json())
            else:
                with _session() as http_client:
                    app, cache = _microsoft(provider, auth["client_id"], auth["cache"], http_client=http_client)
                    accounts = [item for item in app.get_accounts() if item.get("home_account_id") == auth["home_account_id"]]
                    if len(accounts) != 1:
                        raise AuthError("Saved Microsoft identity is unavailable; reconnect the account.")
                    result = app.acquire_token_silent(SCOPES[provider], account=accounts[0])
                    token = _token((result or {}).get("access_token"))
                    if result.get("scope") is not None:
                        _check_scopes(provider, result["scope"])
                    auth["cache"] = cache.serialize()
            _write(directory, account_id + ".json", record)
            return token
        except AuthError:
            raise
        except Exception:
            raise AuthError("Account refresh failed; reconnect this account in Messaging Setup.") from None


def remove_account(account_id):
    with _locked() as directory:
        _load(directory, account_id)
        os.unlink(account_id + ".json", dir_fd=directory)
        os.fsync(directory)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Private messaging account setup; removing an account deletes local access, not provider consent.")
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("status")
    subparsers.add_parser("configure-google").add_argument("file")
    subparsers.add_parser("configure-microsoft").add_argument("client_id")
    subparsers.add_parser("connect").add_argument("provider", choices=["gmail", "outlook", "teams", "beeper"])
    subparsers.add_parser("remove").add_argument("account_id")
    args = parser.parse_args(argv)
    try:
        if args.command == "status":
            result = {"accounts": list_accounts()}
        elif args.command == "connect":
            result = {"accounts": connect(args.provider)}
        else:
            if args.command == "configure-google":
                configure_google(args.file)
            elif args.command == "configure-microsoft":
                configure_microsoft(args.client_id)
            else:
                remove_account(args.account_id)
            result = {}
        print(json.dumps({"ok": True, **result}))
        return 0
    except (AuthError, OSError, KeyboardInterrupt, EOFError) as error:
        print(json.dumps({"ok": False, "error": str(error) if isinstance(error, AuthError) else "Account setup could not complete; check private file permissions and retry."}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
