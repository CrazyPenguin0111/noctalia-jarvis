"""Account-based CLI adapters that return plans without desktop execution."""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess

from actions import validate_actions


PROVIDERS = {"openai": "ChatGPT", "google": "Google Gemini", "claude": "Claude"}
INSTALL_DIR = Path.home() / ".local/share/noctalia-jarvis/ai-cli"
BIN_DIR = INSTALL_DIR / "bin"
LOGIN_DIR = Path.home() / ".local/state/noctalia-jarvis/provider-login"
_COMMANDS = {"openai": "codex", "google": "gemini", "claude": "claude"}
_ACCOUNT_ENV_EXCLUSIONS = {
    "OPENAI_API_KEY", "OPENAI_BASE_URL", "CODEX_API_KEY", "CODEX_ACCESS_TOKEN",
    "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL",
    "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX",
    "CLAUDE_CODE_USE_FOUNDRY", "ANTHROPIC_BEDROCK_BASE_URL", "ANTHROPIC_VERTEX_PROJECT_ID",
    "ANTHROPIC_FOUNDRY_API_KEY", "ANTHROPIC_FOUNDRY_BASE_URL", "ANTHROPIC_FOUNDRY_RESOURCE",
    "GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_GENAI_USE_VERTEXAI",
    "GOOGLE_APPLICATION_CREDENTIALS", "GOOGLE_GEMINI_BASE_URL", "CLAUDECODE",
}
_GEMINI_SETTINGS = {
    "tools": {"core": [], "allowed": [], "discoveryCommand": "", "callCommand": "", "useRipgrep": False},
    "mcp": {"allowed": [], "serverCommand": ""},
    "admin": {"secureModeEnabled": True, "mcp": {"enabled": False}, "extensions": {"enabled": False}, "skills": {"enabled": False}},
    "hooksConfig": {"enabled": False},
    "skills": {"enabled": False},
    "context": {"fileName": [], "includeDirectories": [], "includeDirectoryTree": False, "loadMemoryFromIncludeDirectories": False},
    "advanced": {"ignoreLocalEnv": True},
    "security": {"disableYoloMode": True, "disableAlwaysAllow": True, "auth": {"selectedType": "oauth-personal"}},
    "privacy": {"usageStatisticsEnabled": False},
    "telemetry": {"enabled": False},
    "useWriteTodos": False,
    "model": {"maxSessionTurns": 3},
}
_GEMINI_POLICY = '[[rule]]\ntoolName = "*"\ndecision = "deny"\npriority = 999\n'


def _provider(provider: str) -> str:
    if not isinstance(provider, str) or provider not in PROVIDERS:
        raise ValueError("Choose ChatGPT, Google Gemini, or Claude.")
    return provider


def _binary(provider: str) -> str | None:
    name = _COMMANDS[_provider(provider)]
    installed = BIN_DIR / name
    if provider != "openai" and installed.is_file() and os.access(installed, os.X_OK):
        return str(installed)
    return shutil.which(name)


def _environment(provider: str) -> dict[str, str]:
    _provider(provider)
    environment = {key: value for key, value in os.environ.items() if key not in _ACCOUNT_ENV_EXCLUSIONS}
    environment["PATH"] = os.pathsep.join([str(INSTALL_DIR / "node/bin"), str(BIN_DIR), environment.get("PATH", "/usr/bin:/bin")])
    environment["NO_COLOR"] = "1"
    environment["DISABLE_AUTOUPDATER"] = "1"
    environment["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
    return environment


def _google_files(directory: Path) -> tuple[Path, Path]:
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    settings = directory / "gemini-settings.json"
    policy = directory / "gemini-deny-tools.toml"
    settings.write_text(json.dumps(_GEMINI_SETTINGS), encoding="utf-8")
    policy.write_text(_GEMINI_POLICY, encoding="utf-8")
    settings.chmod(0o600)
    policy.chmod(0o600)
    return settings, policy


def login_environment(provider: str) -> dict[str, str]:
    environment = _environment(provider)
    if provider == "google":
        settings, _ = _google_files(LOGIN_DIR / "google")
        environment["GEMINI_CLI_SYSTEM_SETTINGS_PATH"] = str(settings)
    return environment


def login_argv(provider: str) -> list[str]:
    provider = _provider(provider)
    executable = _binary(provider)
    if executable is None:
        raise RuntimeError(f"{PROVIDERS[provider]}'s official CLI is not installed.")
    if provider == "openai":
        return [executable, "login"]
    if provider == "claude":
        return [executable, "auth", "login"]
    _, policy = _google_files(LOGIN_DIR / "google")
    return [executable, "--extensions", "none", "--admin-policy", str(policy)]


def _status(command: list[str], provider: str):
    try:
        return subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              timeout=8, check=False, env=_environment(provider))
    except (OSError, subprocess.TimeoutExpired):
        return None


def list_accounts() -> dict:
    accounts = {}
    for provider, label in PROVIDERS.items():
        executable = _binary(provider)
        account = {"label": label, "installed": bool(executable), "authenticated": False,
                   "configured": False, "detected": False, "status": "CLI not installed"}
        accounts[provider] = account
        if executable is None:
            continue
        account["status"] = "Not signed in"
        if provider == "google":
            google_home = Path(os.environ.get("GEMINI_CLI_HOME", str(Path.home()))) / ".gemini"
            detected = (google_home / "oauth_creds.json").is_file() or (google_home / "google_accounts.json").is_file()
            account.update(configured=detected, detected=detected)
            if detected:
                account.update(authenticated=None, status="Login detected; not verified")
            continue
        command = [executable, "login", "status"] if provider == "openai" else [executable, "auth", "status"]
        result = _status(command, provider)
        if result is None:
            account.update(authenticated=None, status="Could not check sign-in; try Refresh")
            continue
        if provider == "openai":
            output = (result.stdout + result.stderr).lower()
            logged_in = result.returncode == 0 and "logged in" in output and "not logged in" not in output
            if logged_in and "api key" in output:
                account.update(status="API-key login detected; sign in with ChatGPT")
                continue
        else:
            try:
                status = json.loads(result.stdout)
                logged_in = status.get("loggedIn") is True and status.get("authMethod") in {"claude.ai", "oauth_token"}
            except (ValueError, AttributeError):
                account.update(authenticated=None, status="Could not check sign-in; try Refresh")
                continue
        if logged_in:
            account.update(authenticated=True, configured=True, detected=True, status="Signed in (CLI status)")
    return accounts


def error_message(provider: str, detail: str | bytes = "") -> str:
    label = PROVIDERS[_provider(provider)]
    if isinstance(detail, bytes):
        detail = detail.decode("utf-8", errors="replace")
    text = str(detail).lower()
    if any(word in text for word in ("unauthorized", "not logged in", "not signed in", "authentication", "oauth", "login", "log in", "sign in", "autherror", "auth_error", "invalid api key")):
        return f"Sign in to {label} from J.A.R.V.I.S Settings, then try again."
    if any(word in text for word in ("rate limit", "usage limit", "quota", "resource_exhausted", "429", "credit")):
        return f"{label}'s usage limit was reached. Try again later or choose another account."
    if any(word in text for word in ("model not found", "model_not_found", "unknown model", "invalid model", "not have access", "unsupported model")):
        return f"That model is unavailable for your {label} account. Choose Provider default in Settings."
    return f"{label} could not answer. Check your sign-in and connection, then try again."


def build_request(provider: str, prompt: str, schema_path, output_path, model: str = "") -> dict:
    provider = _provider(provider)
    executable = _binary(provider)
    if executable is None:
        raise RuntimeError(f"{PROVIDERS[provider]}'s official CLI is not installed.")
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("A nonempty assistant prompt is required.")
    if not isinstance(model, str) or (model and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,119}(?:\[[A-Za-z0-9]+\])?", model)):
        raise ValueError("Model must be a model ID or alias without spaces or command options.")
    schema_path, output_path = Path(schema_path).resolve(), Path(output_path).resolve()
    directory = output_path.parent
    environment = _environment(provider)
    if provider == "openai":
        argv = [executable, "exec", "--ignore-user-config", "--sandbox", "read-only", "--ephemeral",
                "--skip-git-repo-check", "--no-subagents", "--color", "never", "--json",
                "-c", 'approval_policy="never"', "-c", 'web_search="disabled"',
                "-c", "features.shell_tool=false", "-c", "features.apps=false",
                "--output-schema", str(schema_path), "--output-last-message", str(output_path)]
        if model:
            argv.extend(["--model", model])
        argv.append("-")
    else:
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        if provider == "claude":
            argv = [executable, "--print", "--safe-mode", "--tools", "", "--disallowedTools", "mcp__*",
                    "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
                    "--disable-slash-commands", "--setting-sources", "", "--settings",
                    '{"disableAllHooks":true,"autoMemoryEnabled":false}',
                    "--permission-mode", "dontAsk", "--no-session-persistence", "--max-turns", "3",
                    "--output-format", "json", "--json-schema", json.dumps(schema)]
        else:
            settings, policy = _google_files(directory)
            environment["GEMINI_CLI_SYSTEM_SETTINGS_PATH"] = str(settings)
            environment["NO_BROWSER"] = "1"
            argv = [executable, "--extensions", "none", "--admin-policy", str(policy),
                    "--output-format", "json", "--prompt", "Return only the JSON object requested in stdin. Do not use tools."]
            prompt += "\n\nReturn exactly one JSON object matching this schema, with no markdown or surrounding prose:\n" + json.dumps(schema)
        if model:
            argv.extend(["--model", model])
    return {"argv": argv, "stdin": prompt.encode("utf-8"), "env": environment, "cwd": str(directory)}


def _json_payload(text: str):
    text = text.strip()
    if text.startswith("```json\n") and text.endswith("```"):
        text = text[8:-3].strip()
    elif text.startswith("```\n") and text.endswith("```"):
        text = text[4:-3].strip()
    return json.loads(text)


def _usage_number(value, integer=True):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value < 0 or value > 10 ** 18 or not math.isfinite(value) or (integer and not isinstance(value, int)):
        return None
    return value


def extract_usage(provider: str, stdout: str | bytes) -> dict:
    """Return reported counts only; cached tokens are a subset of input tokens."""
    provider = _provider(provider)
    if isinstance(stdout, bytes):
        stdout = stdout.decode("utf-8", errors="replace")
    if not isinstance(stdout, str) or len(stdout) > 1_000_000:
        return {}
    result = {}

    def add(field, value):
        number = _usage_number(value, field != "cost_usd")
        if number is not None:
            result[field] = result.get(field, 0) + number

    if provider == "openai":
        for line in stdout.splitlines():
            try:
                event = json.loads(line)
            except (ValueError, TypeError):
                continue
            if not isinstance(event, dict) or event.get("type") != "turn.completed" or not isinstance(event.get("usage"), dict):
                continue
            usage = event["usage"]
            for source, field in (("input_tokens", "input_tokens"), ("output_tokens", "output_tokens"), ("cached_input_tokens", "cached_tokens")):
                add(field, usage.get(source))
            inputs = _usage_number(usage.get("input_tokens"))
            outputs = _usage_number(usage.get("output_tokens"))
            if inputs is not None and outputs is not None:
                add("total_tokens", inputs + outputs)
        return result
    try:
        envelope = json.loads(stdout)
    except (ValueError, TypeError):
        return {}
    if not isinstance(envelope, dict):
        return {}
    if provider == "claude":
        usage = envelope.get("usage", {})
        if isinstance(usage, dict):
            add("output_tokens", usage.get("output_tokens"))
            add("cached_tokens", usage.get("cache_read_input_tokens"))
            input_parts = [_usage_number(usage.get(field)) for field in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")]
            if all(value is not None for value in input_parts):
                inputs = sum(input_parts)
                add("input_tokens", inputs)
                outputs = _usage_number(usage.get("output_tokens"))
                if outputs is not None:
                    add("total_tokens", inputs + outputs)
        add("cost_usd", envelope.get("total_cost_usd"))
    else:
        statistics = envelope.get("stats", {})
        models = statistics.get("models", {}) if isinstance(statistics, dict) else {}
        if not isinstance(models, dict):
            return {}
        for model in models.values():
            if not isinstance(model, dict) or not isinstance(model.get("tokens"), dict):
                continue
            tokens = model["tokens"]
            api = model.get("api", {})
            if isinstance(api, dict):
                requests = _usage_number(api.get("totalRequests"))
                errors = _usage_number(api.get("totalErrors"))
                if requests is not None and errors is not None and requests <= errors and not any(_usage_number(tokens.get(field)) for field in ("prompt", "candidates", "cached", "total")):
                    continue
            for source, field in (("prompt", "input_tokens"), ("candidates", "output_tokens"), ("cached", "cached_tokens"), ("total", "total_tokens")):
                add(field, tokens.get(source))
    return result


def parse_response(provider: str, stdout: str | bytes, output_path) -> dict:
    provider = _provider(provider)
    if isinstance(stdout, bytes):
        stdout = stdout.decode("utf-8", errors="replace")
    if len(stdout) > 1_000_000:
        raise RuntimeError(f"{PROVIDERS[provider]} returned an oversized response.")
    try:
        if provider == "openai":
            path = Path(output_path)
            if path.stat().st_size > 1_000_000:
                raise ValueError("Oversized response")
            payload = _json_payload(path.read_text(encoding="utf-8"))
        else:
            envelope = json.loads(stdout)
            if not isinstance(envelope, dict):
                raise ValueError("Expected result object")
            if envelope.get("error") or envelope.get("is_error"):
                raise RuntimeError(error_message(provider, json.dumps(envelope.get("error") or envelope.get("result") or envelope.get("errors"))))
            if provider == "claude":
                if envelope.get("subtype") != "success" or not isinstance(envelope.get("structured_output"), dict):
                    raise ValueError("Missing structured answer")
                payload = envelope["structured_output"]
            else:
                payload = _json_payload(envelope["response"])
        if not isinstance(payload, dict) or set(payload) != {"reply", "actions"}:
            raise ValueError("Expected reply and actions")
        if not isinstance(payload["reply"], str) or len(payload["reply"]) > 16000:
            raise ValueError("Invalid reply")
        return {"reply": payload["reply"], "actions": validate_actions(payload["actions"])}
    except (ValueError, TypeError, KeyError, OSError) as error:
        raise RuntimeError(f"{PROVIDERS[provider]} returned an invalid response. Please try again.") from error
