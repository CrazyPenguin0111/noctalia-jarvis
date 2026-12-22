import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import providers


SCHEMA = {"type": "object", "properties": {"reply": {"type": "string"}, "actions": {"type": "array"}}, "required": ["reply", "actions"]}
ANSWER = {"reply": "Ready.", "actions": [{"kind": "volume", "value": "15"}]}


class RequestTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.schema = self.directory / "schema.json"
        self.schema.write_text(json.dumps(SCHEMA), encoding="utf-8")
        self.output = self.directory / "output.json"
        binary_patch = patch.object(providers, "_binary", side_effect=lambda provider: "/bin/" + provider)
        binary_patch.start()
        self.addCleanup(binary_patch.stop)

    def request(self, provider, model=""):
        return providers.build_request(provider, "User question $(literal)", self.schema, self.output, model)

    def test_codex_retains_restricted_execution_and_stdin(self):
        request = self.request("openai", "gpt-example")
        argv = request["argv"]
        self.assertEqual(argv[:2], ["/bin/openai", "exec"])
        self.assertIn("--ignore-user-config", argv)
        self.assertIn("--json", argv)
        self.assertIn("features.shell_tool=false", argv)
        self.assertIn("features.apps=false", argv)
        self.assertIn('approval_policy="never"', argv)
        self.assertEqual(argv[argv.index("--sandbox") + 1], "read-only")
        self.assertEqual(argv[argv.index("--model") + 1], "gpt-example")
        self.assertEqual(request["stdin"], b"User question $(literal)")
        self.assertNotIn("User question $(literal)", argv)
        self.assertEqual(request["cwd"], str(self.directory))

    def test_claude_disables_builtin_and_remote_tools_but_keeps_account_auth(self):
        argv = self.request("claude", "sonnet")["argv"]
        self.assertIn("--safe-mode", argv)
        self.assertNotIn("--bare", argv)
        self.assertEqual(argv[argv.index("--tools") + 1], "")
        self.assertEqual(argv[argv.index("--disallowedTools") + 1], "mcp__*")
        self.assertIn("--strict-mcp-config", argv)
        self.assertIn("--no-session-persistence", argv)
        self.assertIn("--disable-slash-commands", argv)
        self.assertEqual(argv[argv.index("--setting-sources") + 1], "")
        settings = json.loads(argv[argv.index("--settings") + 1])
        self.assertTrue(settings["disableAllHooks"])
        self.assertEqual(json.loads(argv[argv.index("--json-schema") + 1]), SCHEMA)

    def test_google_disables_all_tools_and_uses_oauth(self):
        request = self.request("google", "flash")
        argv = request["argv"]
        self.assertEqual(argv[argv.index("--extensions") + 1], "none")
        settings = json.loads(Path(request["env"]["GEMINI_CLI_SYSTEM_SETTINGS_PATH"]).read_text())
        self.assertEqual(settings["tools"]["core"], [])
        self.assertFalse(settings["admin"]["mcp"]["enabled"])
        self.assertFalse(settings["admin"]["extensions"]["enabled"])
        self.assertFalse(settings["hooksConfig"]["enabled"])
        self.assertFalse(settings["skills"]["enabled"])
        self.assertEqual(settings["security"]["auth"]["selectedType"], "oauth-personal")
        policy = Path(argv[argv.index("--admin-policy") + 1])
        self.assertIn('toolName = "*"', policy.read_text())
        self.assertIn('decision = "deny"', policy.read_text())
        self.assertEqual(policy.stat().st_mode & 0o777, 0o600)
        self.assertIn(json.dumps(SCHEMA).encode(), request["stdin"])
        self.assertEqual(request["env"]["NO_BROWSER"], "1")

    def test_account_environment_does_not_use_inherited_api_billing(self):
        environment = {key: "do-not-expose" for key in providers._ACCOUNT_ENV_EXCLUSIONS}
        environment["PATH"] = "/usr/bin"
        with patch.dict(os.environ, environment, clear=True):
            request = self.request("openai")
        for key in providers._ACCOUNT_ENV_EXCLUSIONS:
            self.assertNotIn(key, request["env"])
        self.assertIn("/usr/bin", request["env"]["PATH"])

    def test_defaults_and_model_validation(self):
        for provider in providers.PROVIDERS:
            with self.subTest(provider=provider):
                self.assertNotIn("--model", self.request(provider)["argv"])
        for invalid in ["--tools", "sonnet --tools Bash", "$(example)", "a\n", "a" * 121, None]:
            with self.subTest(model=invalid), self.assertRaises(ValueError):
                self.request("claude", invalid)
        self.assertIn("sonnet[1m]", self.request("claude", "sonnet[1m]")["argv"])

    def test_unknown_providers_and_missing_cli(self):
        for provider in ["other", "OPENAI", "../claude", None]:
            with self.subTest(provider=provider), self.assertRaises(ValueError):
                self.request(provider)
        with patch.object(providers, "_binary", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "not installed"):
                self.request("google")

    def test_login_commands_do_not_start_processes(self):
        with patch.object(providers, "LOGIN_DIR", self.directory), patch.object(subprocess, "run") as run:
            self.assertEqual(providers.login_argv("openai"), ["/bin/openai", "login"])
            self.assertEqual(providers.login_argv("claude"), ["/bin/claude", "auth", "login"])
            google = providers.login_argv("google")
            environment = providers.login_environment("google")
        self.assertEqual(google[1:3], ["--extensions", "none"])
        self.assertTrue(Path(environment["GEMINI_CLI_SYSTEM_SETTINGS_PATH"]).is_file())
        run.assert_not_called()


class ResponseTests(unittest.TestCase):
    def test_openai_file_response(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "reply.json"
            path.write_text(json.dumps(ANSWER))
            self.assertEqual(providers.parse_response("openai", "", path), ANSWER)

    def test_claude_structured_response(self):
        output = json.dumps({"type": "result", "subtype": "success", "is_error": False, "structured_output": ANSWER})
        self.assertEqual(providers.parse_response("claude", output, "/unused"), ANSWER)

    def test_google_response_and_fenced_json(self):
        for response in [json.dumps(ANSWER), "```json\n" + json.dumps(ANSWER) + "\n```"]:
            output = json.dumps({"response": response}).encode()
            self.assertEqual(providers.parse_response("google", output, "/unused"), ANSWER)

    def test_error_envelope_cannot_supply_actions(self):
        output = json.dumps({"subtype": "success", "is_error": True, "result": "Not logged in SECRET", "structured_output": ANSWER})
        with self.assertRaisesRegex(RuntimeError, "Sign in") as caught:
            providers.parse_response("claude", output, "/unused")
        self.assertNotIn("SECRET", str(caught.exception))
        output = json.dumps({"error": {"message": "resource_exhausted SECRET"}, "response": json.dumps(ANSWER)})
        with self.assertRaisesRegex(RuntimeError, "usage limit"):
            providers.parse_response("google", output, "/unused")

    def test_rejects_malformed_schema_and_unknown_actions(self):
        invalid = ["not json", [], {"reply": "Hello"}, {"reply": "Hello", "actions": [], "extra": True},
                   {"reply": 5, "actions": []}, {"reply": "x" * 16001, "actions": []},
                   {"reply": "Hello", "actions": [{"kind": "shell", "value": "example"}]}]
        for payload in invalid:
            output = json.dumps({"response": json.dumps(payload)})
            with self.subTest(payload=str(payload)[:30]), self.assertRaises(RuntimeError):
                providers.parse_response("google", output, "/unused")
        with self.assertRaises(RuntimeError):
            providers.parse_response("claude", json.dumps({"subtype": "success", "result": json.dumps(ANSWER)}), "/unused")

    def test_public_errors_do_not_echo_arbitrary_output(self):
        for detail, expected in [("oauth expired SECRET", "Sign in"), ("rate limit SECRET", "usage limit"), ("model not found SECRET", "Provider default"), ("private debug SECRET", "could not answer")]:
            with self.subTest(detail=detail):
                result = providers.error_message("google", detail)
                self.assertIn(expected, result)
                self.assertNotIn("SECRET", result)


class AccountTests(unittest.TestCase):
    def test_official_status_and_unverified_google_detection(self):
        def status(command, provider):
            output = "Logged in using ChatGPT" if provider == "openai" else json.dumps({"loggedIn": True, "authMethod": "claude.ai", "private": "never return"})
            return subprocess.CompletedProcess(command, 0, output, "")

        with tempfile.TemporaryDirectory() as temporary:
            google = Path(temporary) / ".gemini"
            google.mkdir()
            credential = google / "oauth_creds.json"
            credential.touch()
            with patch.dict(os.environ, {"GEMINI_CLI_HOME": temporary}), patch.object(providers, "_binary", return_value="/bin/tool"), patch.object(providers, "_status", side_effect=status), patch.object(Path, "read_text", side_effect=AssertionError("Must not read credentials")):
                accounts = providers.list_accounts()
        self.assertTrue(accounts["openai"]["authenticated"])
        self.assertTrue(accounts["claude"]["authenticated"])
        self.assertIsNone(accounts["google"]["authenticated"])
        self.assertTrue(accounts["google"]["configured"])
        self.assertEqual(accounts["google"]["status"], "Login detected; not verified")
        self.assertNotIn("never return", json.dumps(accounts))

    def test_missing_cli_and_status_failure(self):
        with patch.object(providers, "_binary", return_value=None), patch.object(providers, "_status") as status:
            accounts = providers.list_accounts()
        self.assertTrue(all(not entry["installed"] for entry in accounts.values()))
        status.assert_not_called()
        with patch.object(providers, "_binary", return_value="/bin/tool"), patch.object(providers, "_status", return_value=None):
            accounts = providers.list_accounts()
        self.assertIsNone(accounts["openai"]["authenticated"])

    def test_api_key_login_does_not_claim_account_login(self):
        def status(command, provider):
            output = "Logged in using an API key" if provider == "openai" else json.dumps({"loggedIn": True, "authMethod": "api_key"})
            return subprocess.CompletedProcess(command, 0, output, "")

        with patch.object(providers, "_binary", return_value="/bin/tool"), patch.object(providers, "_status", side_effect=status):
            accounts = providers.list_accounts()
        self.assertFalse(accounts["openai"]["authenticated"])
        self.assertFalse(accounts["claude"]["authenticated"])


class UsageTests(unittest.TestCase):
    def test_codex_completed_turn_tokens_and_cache_are_not_double_counted(self):
        stdout = "\n".join(json.dumps(event) for event in [
            {"type": "thread.started", "usage": {"input_tokens": 9999}},
            {"type": "turn.completed", "usage": {"input_tokens": 100, "cached_input_tokens": 60, "output_tokens": 10}},
        ])
        self.assertEqual(providers.extract_usage("openai", stdout), {
            "input_tokens": 100, "cached_tokens": 60, "output_tokens": 10, "total_tokens": 110,
        })

    def test_codex_multiple_turns_sum_only_completed_usage(self):
        stdout = "not json\n" + "\n".join(json.dumps(event) for event in [
            {"type": "turn.completed", "usage": {"input_tokens": 20, "cached_input_tokens": 0, "output_tokens": 5}},
            {"type": "turn.failed", "error": {"message": "Stopped"}},
            {"type": "turn.completed", "usage": {"input_tokens": 30, "cached_input_tokens": 10, "output_tokens": 0}},
        ])
        self.assertEqual(providers.extract_usage("openai", stdout.encode()), {
            "input_tokens": 50, "cached_tokens": 10, "output_tokens": 5, "total_tokens": 55,
        })

    def test_claude_normalizes_all_input_categories_and_reported_cost(self):
        stdout = json.dumps({"type": "result", "subtype": "success", "usage": {
            "input_tokens": 20, "cache_creation_input_tokens": 30,
            "cache_read_input_tokens": 100, "output_tokens": 12,
        }, "total_cost_usd": 0.002})
        self.assertEqual(providers.extract_usage("claude", stdout), {
            "input_tokens": 150, "cached_tokens": 100, "output_tokens": 12,
            "total_tokens": 162, "cost_usd": 0.002,
        })

    def test_claude_does_not_guess_unreported_cache_fields_or_cost(self):
        stdout = json.dumps({"usage": {"input_tokens": 20, "output_tokens": 12}})
        self.assertEqual(providers.extract_usage("claude", stdout), {"output_tokens": 12})

    def test_failed_result_can_still_report_consumed_usage(self):
        stdout = json.dumps({"is_error": True, "subtype": "error_max_turns", "usage": {
            "input_tokens": 20, "cache_creation_input_tokens": 0,
            "cache_read_input_tokens": 0, "output_tokens": 0,
        }, "total_cost_usd": 0})
        self.assertEqual(providers.extract_usage("claude", stdout)["total_tokens"], 20)
        self.assertEqual(providers.extract_usage("claude", stdout)["cost_usd"], 0)

    def test_google_uses_prompt_not_uncached_input_and_preserves_total(self):
        stdout = json.dumps({"stats": {"models": {
            "flash": {"tokens": {"prompt": 100, "input": 40, "cached": 60, "candidates": 10, "thoughts": 20, "total": 130}},
            "pro": {"tokens": {"prompt": 20, "input": 20, "cached": 0, "candidates": 5, "thoughts": 0, "total": 25}},
        }}})
        self.assertEqual(providers.extract_usage("google", stdout), {
            "input_tokens": 120, "cached_tokens": 60, "output_tokens": 15, "total_tokens": 155,
        })

    def test_google_failed_only_initialized_zero_metrics_are_unreported(self):
        stdout = json.dumps({"error": {"message": "Not signed in"}, "stats": {"models": {
            "flash": {"api": {"totalRequests": 1, "totalErrors": 1}, "tokens": {"prompt": 0, "cached": 0, "candidates": 0, "total": 0}},
        }}})
        self.assertEqual(providers.extract_usage("google", stdout), {})

    def test_google_successful_zero_counts_remain_reported(self):
        stdout = json.dumps({"stats": {"models": {
            "flash": {"api": {"totalRequests": 1, "totalErrors": 0}, "tokens": {"prompt": 0, "cached": 0, "candidates": 0, "total": 0}},
        }}})
        self.assertEqual(providers.extract_usage("google", stdout)["total_tokens"], 0)

    def test_invalid_numeric_usage_is_ignored(self):
        for value in (True, -1, "20", 1.5, float("nan"), float("inf"), 10 ** 1000):
            with self.subTest(value=value):
                stdout = json.dumps({"type": "turn.completed", "usage": {"input_tokens": value, "cached_input_tokens": value, "output_tokens": value}})
                self.assertEqual(providers.extract_usage("openai", stdout), {})
        for value in (True, -1, "20", float("nan"), float("inf"), 10 ** 1000):
            with self.subTest(cost=value):
                self.assertEqual(providers.extract_usage("claude", json.dumps({"total_cost_usd": value})), {})

    def test_malformed_and_oversized_outputs_do_not_guess_usage(self):
        for provider in providers.PROVIDERS:
            for stdout in ("", "not json", "[]", "null", "{}", "x" * 1_000_001, None):
                with self.subTest(provider=provider, stdout_type=type(stdout).__name__):
                    self.assertEqual(providers.extract_usage(provider, stdout), {})
        self.assertEqual(providers.extract_usage("google", '{"stats":{"models":[]}}'), {})
        self.assertEqual(providers.extract_usage("claude", '{"usage":[]}'), {})
        with self.assertRaises(ValueError):
            providers.extract_usage("other", "{}")

    def test_partial_codex_usage_does_not_invent_total(self):
        stdout = json.dumps({"type": "turn.completed", "usage": {"input_tokens": 10}})
        self.assertEqual(providers.extract_usage("openai", stdout), {"input_tokens": 10})


if __name__ == "__main__":
    unittest.main()
