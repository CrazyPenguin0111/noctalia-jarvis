import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import system_agent


class ProtocolTests(unittest.TestCase):
    def setUp(self):
        self.read_fd, self.write_fd = os.pipe()
        self.input_read, self.input_write = os.pipe()
        self.output = os.fdopen(self.read_fd, "rb", buffering=0)
        self.input = os.fdopen(self.input_write, "wb", buffering=0)
        self.progress = Mock()
        self.approve = Mock(return_value=True)
        self.check = Mock()
        self.client = system_agent._Client(Mock(stdout=self.output, stdin=self.input), self.check, self.progress, self.approve)
        self.client.thread_id = "thread-a"
        self.client.turn_id = "turn-a"
        self.client.cwd = "/tmp/workspace"
        self.client.send = Mock()
        self.params = {"threadId": "thread-a", "turnId": "turn-a", "itemId": "item-a",
                       "command": "ls -la /home/example", "cwd": "/home/example", "startedAtMs": 123}

    def tearDown(self):
        self.client.close()
        self.output.close()
        self.input.close()
        os.close(self.write_fd)
        os.close(self.input_read)

    def command(self, **overrides):
        self.params.update(overrides)
        self.client.server_request(7, "item/commandExecution/requestApproval", self.params)

    def decision(self):
        return self.client.send.call_args.args[0]["result"]["decision"]

    def add_file(self, changes=None):
        self.client.accept_item({"type": "fileChange", "id": "item-a", "changes": changes or [
            {"path": "/home/example/file.txt", "kind": {"type": "update"}, "diff": "@@ -1 +1 @@\n-old\n+new"},
        ]}, completed=False)

    def file_request(self, **overrides):
        self.params.update(overrides)
        self.client.server_request(7, "item/fileChange/requestApproval", self.params)

    def test_command_approval_contains_exact_command_and_cwd(self):
        self.command(command="printf '%s\\n' 'a b'\nls -la")
        description = self.approve.call_args.args[0]
        self.assertIn(self.params["command"], description["detail"])
        self.assertIn(self.params["cwd"], description["detail"])
        self.assertEqual(self.decision(), "accept")

    def test_reject_never_becomes_session_permission(self):
        self.approve.return_value = False
        self.command(proposedExecpolicyAmendment=["ls"], proposedNetworkPolicyAmendments=[{"host": "example.com"}])
        self.assertEqual(self.decision(), "decline")

    def test_accept_ignores_proposed_rule_amendment(self):
        self.command(proposedExecpolicyAmendment=["ls"])
        self.assertEqual(self.client.send.call_args.args[0], {"id": 7, "result": {"decision": "accept"}})

    def test_only_literal_true_authorizes(self):
        self.approve.return_value = "yes"
        self.command()
        self.assertEqual(self.decision(), "decline")

    def test_wrong_thread_denied_without_ui(self):
        self.command(threadId="other")
        self.assertEqual(self.decision(), "decline")
        self.approve.assert_not_called()

    def test_wrong_turn_denied_without_ui(self):
        self.command(turnId="other")
        self.assertEqual(self.decision(), "decline")
        self.approve.assert_not_called()

    def test_missing_command_denied(self):
        self.command(command=None)
        self.assertEqual(self.decision(), "decline")
        self.approve.assert_not_called()

    def test_remote_environment_denied(self):
        self.command(environmentId="cloud-server")
        self.assertEqual(self.decision(), "decline")

    def test_installed_native_local_environment_accepted(self):
        self.command(environmentId="local")
        self.assertEqual(self.decision(), "accept")

    def test_relative_cwd_denied(self):
        self.command(cwd="relative")
        self.assertEqual(self.decision(), "decline")

    def test_hidden_command_control_characters_denied(self):
        self.command(command="ls\u202erm -rf example")
        self.assertEqual(self.decision(), "decline")

    def test_oversized_command_is_not_truncated_and_approved(self):
        self.command(command="x" * system_agent.MAX_DETAIL)
        self.assertEqual(self.decision(), "decline")
        self.approve.assert_not_called()

    def test_interactive_stdin_denied(self):
        self.command(kind="writeStdin")
        self.assertEqual(self.decision(), "decline")

    def test_network_context_shown(self):
        self.command(networkApprovalContext={"protocol": "https", "host": "example.com"})
        self.assertIn("https: example.com", self.approve.call_args.args[0]["detail"])

    def test_duplicate_request_stops(self):
        self.command()
        with self.assertRaisesRegex(RuntimeError, "repeated"):
            self.command()
        self.assertEqual(self.approve.call_count, 1)

    def test_file_change_complete_diff_shown(self):
        self.add_file()
        self.file_request()
        self.assertEqual(self.decision(), "accept")
        self.assertIn("-old\n+new", self.approve.call_args.args[0]["detail"])
        self.assertEqual(self.approve.call_args.args[0]["paths"], ["/home/example/file.txt"])

    def test_file_change_without_diff_denied(self):
        self.file_request()
        self.assertEqual(self.decision(), "decline")
        self.approve.assert_not_called()

    def test_file_root_grant_denied(self):
        self.add_file()
        self.file_request(grantRoot="/home/example")
        self.assertEqual(self.decision(), "decline")

    def test_file_move_includes_both_paths(self):
        self.add_file([{"path": "/home/example/old", "kind": {"type": "update", "move_path": "/home/example/new"}, "diff": "+new"}])
        self.file_request()
        self.assertEqual(self.approve.call_args.args[0]["paths"], ["/home/example/old", "/home/example/new"])

    def test_empty_diff_denied(self):
        self.add_file([{"path": "/home/example/file", "kind": {"type": "delete"}, "diff": ""}])
        self.file_request()
        self.assertEqual(self.decision(), "decline")

    def test_replaced_diff_cannot_be_approved(self):
        self.add_file()
        self.add_file()
        self.file_request()
        self.assertEqual(self.decision(), "decline")

    def test_broad_permissions_always_empty(self):
        self.client.server_request(7, "item/permissions/requestApproval", dict(self.params, permissions={"network": {"enabled": True}}))
        self.assertEqual(self.client.send.call_args.args[0], {"id": 7, "result": {"permissions": {}, "scope": "turn"}})
        self.approve.assert_not_called()

    def test_unknown_request_fails_closed(self):
        with self.assertRaisesRegex(RuntimeError, "unsupported"):
            self.client.server_request(7, "item/tool/call", self.params)
        self.assertIn("error", self.client.send.call_args.args[0])
        self.approve.assert_not_called()

    def test_raw_reasoning_and_tool_output_never_forwarded(self):
        self.client.notification("item/reasoning/textDelta", dict(self.params, delta="PRIVATE"))
        self.client.accept_item({"type": "reasoning", "text": "PRIVATE"}, completed=True)
        self.client.accept_item({"type": "commandExecution", "aggregatedOutput": "SECRET"}, completed=True)
        self.assertEqual(self.client.reply, "")
        self.progress.assert_not_called()

    def test_only_final_message_returned(self):
        self.client.accept_item({"type": "agentMessage", "phase": "commentary", "text": "Working"}, completed=True)
        self.assertEqual(self.client.reply, "")
        self.client.accept_item({"type": "agentMessage", "phase": "final_answer", "text": "Done"}, completed=True)
        self.assertEqual(self.client.reply, "Done")

    def test_usage_is_cumulative_not_double_counted(self):
        params = dict(self.params, tokenUsage={"total": {"inputTokens": 10, "outputTokens": 4, "cachedInputTokens": 2, "totalTokens": 14}})
        self.client.notification("thread/tokenUsage/updated", params)
        self.client.notification("thread/tokenUsage/updated", params)
        self.assertEqual(self.client.usage, {"input_tokens": 10, "output_tokens": 4, "cached_tokens": 2, "total_tokens": 14})

    def test_invalid_usage_omitted(self):
        self.assertEqual(system_agent._usage({"inputTokens": True, "outputTokens": -1, "totalTokens": 0}), {"total_tokens": 0})

    def test_turn_completion_correlates_and_returns_final(self):
        params = {"threadId": "thread-a", "turn": {"id": "turn-a", "status": "completed", "items": [{"type": "agentMessage", "phase": "final_answer", "text": "Finished"}]}}
        self.client.notification("turn/completed", params)
        self.assertTrue(self.client.completed)
        self.assertEqual(self.client.reply, "Finished")

    def test_failed_turn_raises(self):
        with self.assertRaises(RuntimeError):
            self.client.notification("turn/completed", {"threadId": "thread-a", "turn": {"id": "turn-a", "status": "failed", "items": []}})

    def test_cancellation_after_approval_does_not_accept(self):
        self.check.side_effect = [None, RuntimeError("cancelled")]
        with self.assertRaisesRegex(RuntimeError, "cancelled"):
            self.command()
        self.client.send.assert_not_called()

    def test_timeout(self):
        self.client.deadline = time.monotonic() - 1
        with self.assertRaisesRegex(RuntimeError, "timed out"):
            self.client.read()

    def test_malformed_json_fails(self):
        os.write(self.write_fd, b"not json\n")
        with self.assertRaisesRegex(RuntimeError, "unreadable"):
            self.client.read()

    def test_oversized_line_fails(self):
        self.client.buffer = bytearray(b"x" * (system_agent.MAX_LINE + 1))
        with self.assertRaisesRegex(RuntimeError, "oversized"):
            self.client.read()

    def test_effective_policy_must_match(self):
        valid = {"thread": {"id": "thread-a"}, "approvalPolicy": "on-request", "approvalsReviewer": "user", "sandbox": {"type": "readOnly", "networkAccess": False}}
        for field, value in (("approvalPolicy", "never"), ("approvalsReviewer", "auto_review"), ("sandbox", {"type": "dangerFullAccess"}), ("sandbox", {"type": "readOnly", "networkAccess": True})):
            with self.subTest(field=field, value=value):
                invalid = dict(valid, **{field: value})
                self.client.rpc = Mock(side_effect=[{}, invalid])
                with self.assertRaisesRegex(RuntimeError, "did not enforce"):
                    self.client.start(Path("/tmp/workspace"), "")

    def test_thread_and_turn_request_explicit_policy(self):
        valid = {"thread": {"id": "thread-a"}, "approvalPolicy": "on-request", "approvalsReviewer": "user", "sandbox": {"type": "readOnly"}}
        self.client.rpc = Mock(side_effect=[{}, valid, {"turn": {"id": "turn-a"}}])
        self.client.start(Path("/tmp/workspace"), "model-test")
        self.client.completed = True
        self.client.run_turn("hello", "model-test")
        calls = self.client.rpc.call_args_list
        for position in (1, 2):
            self.assertEqual(calls[position].args[1]["approvalPolicy"], "on-request")
            self.assertEqual(calls[position].args[1]["approvalsReviewer"], "user")
        self.assertEqual(calls[2].args[1]["sandboxPolicy"], {"type": "readOnly", "networkAccess": False})

    def test_sudo_mode_keeps_human_approval_for_admin_commands(self):
        self.client.config, self.client.sandbox, self.client.instructions = system_agent._settings("sudo")
        self.client.approval_mode = "sudo"
        for approved, expected in ((True, "accept"), (False, "decline")):
            with self.subTest(approved=approved):
                self.client.approvals.clear()
                self.approve.reset_mock()
                self.approve.return_value = approved
                self.command(command="sudo --version", proposedExecpolicyAmendment=["sudo"])
                self.approve.assert_called_once()
                self.assertEqual(self.decision(), expected)
                self.assertEqual(self.client.send.call_args.args[0], {"id": 7, "result": {"decision": expected}})

    def test_sudo_thread_and_turn_preserve_reviewer_with_full_access(self):
        self.client.config, self.client.sandbox, self.client.instructions = system_agent._settings("sudo")
        self.client.approval_mode = "sudo"
        valid = {"thread": {"id": "thread-a"}, "approvalPolicy": "on-request", "approvalsReviewer": "user",
                 "sandbox": {"type": "dangerFullAccess"}}
        self.client.rpc = Mock(side_effect=[{}, valid, {"turn": {"id": "turn-a"}}])
        self.client.start(Path("/tmp/workspace"), "model-test")
        self.client.completed = True
        self.client.run_turn("hello", "model-test")
        calls = self.client.rpc.call_args_list
        for position in (1, 2):
            self.assertEqual(calls[position].args[1]["approvalPolicy"], "on-request")
            self.assertEqual(calls[position].args[1]["approvalsReviewer"], "user")
        self.assertEqual(calls[1].args[1]["sandbox"], "danger-full-access")
        self.assertEqual(calls[2].args[1]["sandboxPolicy"], {"type": "dangerFullAccess"})
        self.assertIn("full normal-user system access", calls[1].args[1]["baseInstructions"])
        self.assertNotIn("You start in a read-only", calls[1].args[1]["baseInstructions"])

    def test_sudo_mode_rejects_missing_or_automatic_reviewer(self):
        self.client.config, self.client.sandbox, self.client.instructions = system_agent._settings("sudo")
        self.client.approval_mode = "sudo"
        valid = {"thread": {"id": "thread-a"}, "approvalPolicy": "on-request", "approvalsReviewer": "user",
                 "sandbox": {"type": "dangerFullAccess"}}
        for field, value in (("approvalPolicy", "never"), ("approvalsReviewer", "auto_review"),
                             ("approvalsReviewer", None), ("sandbox", {"type": "readOnly"})):
            with self.subTest(field=field, value=value):
                self.client.rpc = Mock(side_effect=[{}, dict(valid, **{field: value})])
                with self.assertRaisesRegex(RuntimeError, "did not enforce"):
                    self.client.start(Path("/tmp/workspace"), "")


class AccessSettingsTests(unittest.TestCase):
    def test_general_web_search_is_available_with_bounded_agentic_instructions(self):
        for mode in ("approve", "sudo"):
            config, sandbox, instructions = system_agent._settings(mode)
            self.assertEqual(config["web_search"], "live")
            self.assertEqual(config["approval_policy"], "on-request")
            self.assertEqual(config["approvals_reviewer"], "user")
            if mode == "approve":
                self.assertFalse(sandbox["networkAccess"])
            for text in ("agent, not just an action planner", "then verify the result", "never send local files",
                         "not for every question", "not actually available", "never", "Return a concise"):
                self.assertIn(text.lower(), instructions.lower())
        self.assertEqual(system_agent._CONFIG["web_search"], "live")

    def test_modes_have_separate_configs_and_preserve_approval_policy(self):
        for mode, sandbox in (("approve", "read-only"), ("sudo", "danger-full-access")):
            with self.subTest(mode=mode):
                config, _, instructions = system_agent._settings(mode)
                self.assertEqual(config["sandbox_mode"], sandbox)
                self.assertEqual(config["approval_policy"], "on-request")
                self.assertEqual(config["approvals_reviewer"], "user")
                self.assertFalse(config["features.hooks"])
                self.assertFalse(config["features.multi_agent"])
                self.assertIn("Never use sudo -S", instructions)
                config["sandbox_mode"] = "modified"
        self.assertEqual(system_agent._CONFIG["sandbox_mode"], "read-only")

    def test_admin_rules_are_private_and_only_prompt(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            system_agent._install_admin_rules(directory)
            filename = directory / "rules/administrator.rules"
            self.assertEqual(filename.stat().st_mode & 0o777, 0o600)
            self.assertEqual(filename.parent.stat().st_mode & 0o777, 0o700)
            definitions = []
            exec(filename.read_text(), {"__builtins__": {}, "prefix_rule": lambda **values: definitions.append(values)})
            self.assertEqual(len(definitions), 1)
            self.assertEqual(definitions[0]["decision"], "prompt")
            for name in ("sudo", "sudoedit", "su", "doas", "pkexec", "run0"):
                for prefix in ("", "/usr/bin/", "/bin/", "/usr/local/bin/"):
                    self.assertIn(prefix + name, definitions[0]["pattern"][0])

    def test_invalid_mode_never_starts_a_process(self):
        for mode in (None, True, "off", "auto", "never", "SUDO", []):
            with self.subTest(mode=mode):
                spawn = Mock()
                with self.assertRaises(ValueError):
                    system_agent.run("hello", "", spawn, Mock(), Mock(), Mock(), Mock(), approval_mode=mode)
                spawn.assert_not_called()


class IsolationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.home = Path(self.temporary.name)
        self.auth_home = self.home / ".codex"
        self.auth_home.mkdir()
        self.auth = self.auth_home / "auth.json"
        self.auth.write_text('{"fixture": "not credentials"}')
        self.home_patch = patch("system_agent.Path.home", return_value=self.home)
        self.home_patch.start()
        self.environment_patch = patch.dict(os.environ, {"CODEX_HOME": str(self.auth_home), "OPENAI_API_KEY": "DUMMY", "LD_PRELOAD": "DUMMY", "BASH_ENV": "/DUMMY"})
        self.environment_patch.start()

    def tearDown(self):
        self.environment_patch.stop()
        self.home_patch.stop()
        self.temporary.cleanup()

    def test_isolated_home_links_auth_without_copying_config(self):
        (self.auth_home / "config.toml").write_text("untrusted = true")
        with system_agent._isolated_home() as (directory, workspace, environment):
            self.assertTrue((directory / "auth.json").is_symlink())
            self.assertEqual(os.readlink(directory / "auth.json"), str(self.auth))
            self.assertFalse((directory / "config.toml").exists())
            self.assertEqual(directory.stat().st_mode & 0o777, 0o700)
            self.assertEqual(workspace.stat().st_mode & 0o777, 0o700)
            for name in ("OPENAI_API_KEY", "LD_PRELOAD", "BASH_ENV"):
                self.assertNotIn(name, environment)
        self.assertFalse(directory.exists())
        self.assertEqual(self.auth.read_text(), '{"fixture": "not credentials"}')

    def test_replaced_auth_link_is_preserved_not_copied_back(self):
        with self.assertRaisesRegex(RuntimeError, "retained"):
            with system_agent._isolated_home() as (directory, _, _):
                (directory / "auth.json").unlink()
                (directory / "auth.json").write_text("new dummy fixture")
        self.assertTrue(directory.exists())
        self.assertEqual(self.auth.read_text(), '{"fixture": "not credentials"}')

    def test_missing_login_fails_without_spawning(self):
        self.auth.unlink()
        spawn = Mock()
        with self.assertRaisesRegex(RuntimeError, "sign-in"):
            system_agent.run("hello", "", spawn, Mock(), Mock(), Mock(), Mock())
        spawn.assert_not_called()

    def test_invalid_model_and_prompt_fail_before_spawn(self):
        for prompt, model in (("", ""), ("hello", "model\n--unsafe"), ("x" * 64001, "")):
            with self.subTest(model=model):
                spawn = Mock()
                with self.assertRaises(ValueError):
                    system_agent.run(prompt, model, spawn, Mock(), Mock(), Mock(), Mock())
                spawn.assert_not_called()

    def test_complete_transport_with_mock_server(self):
        script = r'''
import json, sys
for line in sys.stdin:
    message=json.loads(line)
    method=message.get("method")
    if method=="initialize":
        result={}
    elif method=="thread/start":
        assert message["params"]["config"]["web_search"] == sys.argv[1]
        sandbox={"type":"dangerFullAccess"} if message["params"]["sandbox"]=="danger-full-access" else {"type":"readOnly","networkAccess":False}
        result={"thread":{"id":"thread-a"},"approvalPolicy":"on-request","approvalsReviewer":"user","sandbox":sandbox}
    elif method=="turn/start":
        print(json.dumps({"id":message["id"],"result":{"turn":{"id":"turn-a"}}}),flush=True)
        print(json.dumps({"method":"thread/tokenUsage/updated","params":{"threadId":"thread-a","turnId":"turn-a","tokenUsage":{"total":{"inputTokens":4,"outputTokens":2,"totalTokens":6}}}}),flush=True)
        print(json.dumps({"method":"turn/completed","params":{"threadId":"thread-a","turn":{"id":"turn-a","status":"completed","items":[{"type":"agentMessage","phase":"final_answer","text":"Mock completed"}]}}}),flush=True)
        continue
    else:
        continue
    print(json.dumps({"id":message["id"],"result":result}),flush=True)
'''
        commands = []
        installed_rules = []
        def spawn(argv, **options):
            commands.append(argv)
            filename = Path(options["env"]["CODEX_HOME"]) / "rules/administrator.rules"
            installed_rules.append(filename.read_text() if filename.exists() else None)
            search_mode = next(argument for argument in argv if argument.startswith("web_search="))
            return subprocess.Popen([sys.executable, "-u", "-c", script, json.loads(search_mode.split("=", 1)[1])], **options)
        def finish(process):
            process.terminate()
            process.wait(timeout=3)
            process.stdin.close()
            process.stdout.close()
        for mode in ("approve", "sudo"):
            with self.subTest(mode=mode):
                result = system_agent.run("Mock request", "", spawn, finish, Mock(), Mock(), Mock(), approval_mode=mode)
                self.assertEqual(result, {"reply": "Mock completed", "usage": {"input_tokens": 4, "output_tokens": 2, "total_tokens": 6}})
                self.assertIn("app-server", commands[-1])
                self.assertNotIn("--dangerously-bypass-approvals-and-sandbox", commands[-1])
                self.assertIn('approval_policy="on-request"', commands[-1])
                self.assertIn('web_search="live"', commands[-1])
                self.assertEqual(installed_rules[-1], system_agent._ADMIN_RULES if mode == "sudo" else None)


if __name__ == "__main__":
    unittest.main()
