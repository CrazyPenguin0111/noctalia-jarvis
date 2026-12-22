import json
from pathlib import Path
import sys
import tempfile
import threading
from types import ModuleType, SimpleNamespace
import unittest
from unittest import mock

import backend


class SystemAccessTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="jarvis-system-access-test-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        for setting in ("STATE_DIR", "CONFIG_DIR", "RUNTIME_DIR"):
            directory = self.directory / setting.lower()
            directory.mkdir()
            self.patch(f"backend.{setting}", directory)
        self.patch("backend.subprocess.Popen", side_effect=AssertionError("No live process is allowed in these tests"))
        self.assistant = backend.Assistant()
        self.assistant.state["voice_enabled"] = False
        self.adapter = ModuleType("system_agent")
        self.adapter.run = mock.Mock()
        self.patch_dict = mock.patch.dict(sys.modules, {"system_agent": self.adapter})
        self.patch_dict.start()
        self.addCleanup(self.patch_dict.stop)
        self.process = mock.Mock()
        self.spawn = self.patch("backend.Assistant.spawn", return_value=self.process)
        self.finish = self.patch("backend.Assistant.finish_process")

    def patch(self, target, *arguments, **keywords):
        patcher = mock.patch(target, *arguments, **keywords)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def test_desktop_agent_receives_native_helpers_and_multi_step_instructions(self):
        self.assistant.state["system_access_enabled"] = True
        for text in ("Play Paint It Blue from Ace Combat 8 on YouTube Music", "Show my CPU usage", "What is the weather today?"):
            with self.subTest(text=text), mock.patch.object(self.assistant, "system_reply", return_value="Done") as reply:
                self.assistant.ask(self.assistant.generation, text)
                prompt = reply.call_args.args[1]
                for instruction in ("agentic desktop assistant", "workflow end to end", "then verify the outcome",
                                    "use web search", "DESKTOP:", "lookup AND playback"):
                    self.assertIn(instruction, prompt)

    def test_agentic_adapter_keeps_selected_approval_mode(self):
        self.adapter.run.return_value = {"reply": "Matched", "usage": {}}
        self.assistant.system_reply(self.assistant.generation, "Find the requested track")
        options = self.adapter.run.call_args.kwargs
        self.assertEqual(options["approval_mode"], "approve")

    def approval_worker(self, description=None):
        description = description or {"label": "Review an action", "detail": "Complete action details"}
        published = threading.Event()
        outcome = {}
        original_update = self.assistant.update

        def observe_update(generation=None, **values):
            original_update(generation, **values)
            if values.get("phase") == "confirming":
                published.set()

        patcher = mock.patch.object(self.assistant, "update", side_effect=observe_update)
        patcher.start()
        self.addCleanup(patcher.stop)
        generation = self.assistant.generation

        def worker():
            try:
                outcome["result"] = self.assistant.request_system_approval(generation, description)
            except Exception as error:
                outcome["error"] = error

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()

        def cleanup():
            if thread.is_alive():
                self.assistant.cancel()
            thread.join(timeout=2)
            self.assertFalse(thread.is_alive(), "Approval worker did not stop")

        self.addCleanup(cleanup)
        self.assertTrue(published.wait(timeout=2), "Approval was not published")
        return SimpleNamespace(thread=thread, outcome=outcome, identifier=self.assistant.state["pending"]["approval_id"])

    def join_approval(self, approval):
        approval.thread.join(timeout=2)
        self.assertFalse(approval.thread.is_alive(), "Approval wait did not finish")
        return approval.outcome

    def responding_adapter(self, result=None):
        if result is None:
            result = {"reply": "System answer", "usage": {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15}}

        def run(**options):
            options["spawn"](["mock-system-agent"], stdout=backend.subprocess.PIPE)
            return result

        self.adapter.run.side_effect = run

    def test_system_access_defaults_off_and_only_boolean_true_restores(self):
        self.assertFalse(self.assistant.state["system_access_enabled"])
        for stored, expected in ((True, True), (False, False), ("true", False), (1, False), (None, False)):
            with self.subTest(stored=stored):
                (backend.STATE_DIR / "preferences.json").write_text(json.dumps({"system_access_enabled": stored}))
                self.assertEqual(backend.Assistant().state["system_access_enabled"], expected)

    def test_explicit_enable_and_disable_persist_without_changing_other_preferences(self):
        self.assistant.state["wake_enabled"] = True
        self.assistant.request("set-system-access", "approve")
        saved = json.loads((backend.STATE_DIR / "preferences.json").read_text())
        self.assertTrue(saved["system_access_enabled"])
        self.assertTrue(saved["wake_enabled"])
        self.assertFalse(saved["voice_enabled"])
        self.assertTrue(backend.Assistant().state["system_access_enabled"])
        self.assistant.request("set-system-access", "off")
        self.assertFalse(self.assistant.state["system_access_enabled"])
        self.assertFalse(backend.Assistant().state["system_access_enabled"])

    def test_access_mode_restores_safely_and_defaults_to_review(self):
        self.assertEqual(self.assistant.state["system_access_mode"], "approve")
        for stored, expected in (("sudo", "sudo"), ("approve", "approve"), ("never", "approve"),
                                 (None, "approve"), (True, "approve"), ({}, "approve")):
            with self.subTest(stored=stored):
                (backend.STATE_DIR / "preferences.json").write_text(json.dumps({"system_access_mode": stored}))
                self.assertEqual(backend.Assistant().state["system_access_mode"], expected)

    def test_sudo_mode_persists_and_disable_preserves_choice(self):
        self.assistant.request("set-system-access", "sudo")
        restored = backend.Assistant().state
        self.assertTrue(restored["system_access_enabled"])
        self.assertEqual(restored["system_access_mode"], "sudo")
        self.assistant.request("set-system-access", "off")
        restored = backend.Assistant().state
        self.assertFalse(restored["system_access_enabled"])
        self.assertEqual(restored["system_access_mode"], "sudo")
        self.assistant.request("set-system-access", "approve")
        self.assertEqual(backend.Assistant().state["system_access_mode"], "approve")

    def test_unknown_system_access_values_fail_without_mutating_state(self):
        snapshot = self.assistant.snapshot()
        for value in (None, True, False, 1, [], {}, "", "on", "auto", "APPROVE"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    self.assistant.request("set-system-access", value)
                self.assertEqual(self.assistant.snapshot(), snapshot)

    def test_enabling_is_rejected_while_busy(self):
        for phase in ("listening", "thinking", "working", "speaking", "confirming"):
            for mode in ("approve", "sudo"):
                with self.subTest(phase=phase, mode=mode):
                    self.assistant.state["phase"] = phase
                    with self.assertRaisesRegex(ValueError, "current request"):
                        self.assistant.request("set-system-access", mode)
                    self.assertFalse(self.assistant.state["system_access_enabled"])
                    self.assertEqual(self.assistant.state["system_access_mode"], "approve")

    def test_disabling_cancels_pending_approval_and_active_process(self):
        self.assistant.request("set-system-access", "approve")
        approval = self.approval_worker()
        generation = self.assistant.generation
        self.assistant.processes.add(self.process)
        self.assistant.request("set-system-access", "off")
        self.assertIsInstance(self.join_approval(approval)["error"], backend.Cancelled)
        self.assertEqual(self.assistant.generation, generation + 1)
        self.assertFalse(self.assistant.state["system_access_enabled"])
        self.assertEqual(self.assistant.state["phase"], "idle")
        self.assertIsNone(self.assistant.state["pending"])
        self.assertIsNone(self.assistant.system_approval)
        self.finish.assert_called_once_with(self.process)

    def test_disable_holds_request_lock_across_cancellation(self):
        self.assistant.request("set-system-access", "approve")
        original_cancel = self.assistant.cancel
        acquired = []

        def competing_request():
            locked = self.assistant.lock.acquire(blocking=False)
            acquired.append(locked)
            if locked:
                self.assistant.lock.release()

        def cancel_while_competing():
            contender = threading.Thread(target=competing_request, daemon=True)
            contender.start()
            contender.join(timeout=2)
            self.assertFalse(contender.is_alive())
            original_cancel()

        with mock.patch.object(self.assistant, "cancel", side_effect=cancel_while_competing):
            self.assistant.request("set-system-access", "off")
        self.assertEqual(acquired, [False])
        self.assertFalse(self.assistant.state["system_access_enabled"])

    def test_approval_requires_matching_nonce_and_can_be_consumed_only_once(self):
        approval = self.approval_worker()
        self.assertRegex(approval.identifier, r"^[a-f0-9]{32}$")
        self.assertEqual(self.assistant.state["pending"]["type"], "system")
        for identifier in ("", "0" * 32, None, [], 7):
            with self.subTest(identifier=identifier):
                with self.assertRaises(ValueError):
                    self.assistant.request("approve", identifier)
                self.assertFalse(self.assistant.system_approval["event"].is_set())
                self.assertEqual(self.assistant.state["phase"], "confirming")
        self.assistant.request("approve", approval.identifier)
        with self.assertRaises(ValueError):
            self.assistant.request("approve", approval.identifier)
        self.assertTrue(self.join_approval(approval)["result"])
        self.assertIsNone(self.assistant.system_approval)
        self.assertIsNone(self.assistant.state["pending"])

    def test_rejected_nonce_cannot_approve_a_later_request(self):
        previous = self.approval_worker()
        self.assistant.request("reject")
        self.assertIsInstance(self.join_approval(previous)["error"], backend.Cancelled)
        current = self.approval_worker()
        self.assertNotEqual(previous.identifier, current.identifier)
        with self.assertRaisesRegex(ValueError, "no longer current"):
            self.assistant.request("approve", previous.identifier)
        self.assertEqual(self.assistant.state["pending"]["approval_id"], current.identifier)
        self.assistant.request("approve", current.identifier)
        self.assertTrue(self.join_approval(current)["result"])

    def test_cancellation_after_click_still_invalidates_authorization(self):
        approval = self.approval_worker()
        approval_event = self.assistant.system_approval["event"]
        resume = threading.Event()
        original_check = self.assistant.check

        def check_after_cancellation(generation):
            if threading.current_thread() is approval.thread and approval_event.is_set():
                self.assertTrue(resume.wait(timeout=2))
            original_check(generation)

        with mock.patch.object(self.assistant, "check", side_effect=check_after_cancellation):
            self.assistant.request("approve", approval.identifier)
            self.assistant.cancel()
            resume.set()
            self.assertIsInstance(self.join_approval(approval)["error"], backend.Cancelled)
        self.assertIsNone(self.assistant.system_approval)
        self.assertEqual(self.assistant.state["phase"], "idle")

    def test_full_approval_details_are_preserved_at_display_limit(self):
        description = {"label": "L" * 500, "detail": "A" * 23999 + "\n" + "B" * 24000}
        approval = self.approval_worker(description)
        self.assertEqual(self.assistant.state["pending"]["label"], description["label"])
        self.assertEqual(self.assistant.state["pending"]["detail"], description["detail"])
        self.assistant.request("reject")
        self.assertIsInstance(self.join_approval(approval)["error"], backend.Cancelled)

    def test_missing_or_oversized_approval_details_fail_closed(self):
        for description in (None, [], {}, {"label": "Review", "detail": ""},
                            {"label": " ", "detail": "Reviewable"},
                            {"label": "L" * 501, "detail": "Reviewable"},
                            {"label": "Review", "detail": "D" * 48001},
                            {"label": "Review", "detail": 123}):
            with self.subTest(description_type=type(description).__name__):
                with self.assertRaises(RuntimeError):
                    self.assistant.request_system_approval(self.assistant.generation, description)
                self.assertIsNone(self.assistant.system_approval)
                self.assertIsNone(self.assistant.state["pending"])

    def test_parallel_approval_is_rejected_without_replacing_original(self):
        approval = self.approval_worker()
        with self.assertRaisesRegex(RuntimeError, "already waiting"):
            self.assistant.request_system_approval(self.assistant.generation, {"label": "Second", "detail": "Second details"})
        self.assertEqual(self.assistant.state["pending"]["approval_id"], approval.identifier)
        self.assistant.cancel()
        self.assertIsInstance(self.join_approval(approval)["error"], backend.Cancelled)

    def test_shutdown_releases_approval_without_authorizing(self):
        approval = self.approval_worker()
        self.assistant.shutdown_event.set()
        self.assertIsInstance(self.join_approval(approval)["error"], backend.Cancelled)
        self.assertIsNone(self.assistant.system_approval)
        self.assertIsNone(self.assistant.state["pending"])

    def test_approval_timeout_never_authorizes(self):
        event = mock.Mock()
        event.wait.return_value = False
        with mock.patch("backend.threading.Event", return_value=event), mock.patch("backend.time.monotonic", side_effect=[0, 301]):
            with self.assertRaisesRegex(RuntimeError, "timed out"):
                self.assistant.request_system_approval(self.assistant.generation, {"label": "Review", "detail": "Complete details"})
        self.assertIsNone(self.assistant.system_approval)
        self.assertIsNone(self.assistant.state["pending"])

    def test_only_enabled_openai_requests_use_system_route(self):
        planner = self.patch("backend.Assistant.model_reply", return_value={"reply": "Planner answer", "actions": []})
        system = self.patch("backend.Assistant.system_reply", return_value="System answer")
        self.patch("backend.available_actions", return_value="Supported actions")
        self.assistant.ask(self.assistant.generation, "Ordinary question")
        planner.assert_called_once()
        system.assert_not_called()
        self.assistant.request("set-system-access", "approve")
        self.assistant.ask(self.assistant.generation, "Explicit system request")
        system.assert_called_once()
        self.assertIn("Latest user request: Explicit system request", system.call_args.args[1])
        for helper in ("radio.py", "music_control.py", "capture_control.py", "calendar_control.py", "schedule_control.py", "runtime_control.py"):
            self.assertIn(helper, system.call_args.args[1])
            self.assertNotIn(helper, planner.call_args.args[1])
        self.assertIn("explicit tool approval", system.call_args.args[1])
        self.assertEqual(self.assistant.state["reply"], "System answer")
        for provider in ("google", "claude"):
            self.assistant.request("set-provider", provider)
            self.assistant.ask(self.assistant.generation, "Provider question")
        self.assertEqual(planner.call_count, 3)
        self.assertEqual(system.call_count, 1)

    def test_adapter_callbacks_are_generation_guarded_and_usage_is_reported(self):
        approval = self.patch("backend.Assistant.request_system_approval", return_value=True)
        description = {"label": "Review", "detail": "Complete details"}

        def run(**options):
            self.assertEqual(options["prompt"], "A system task")
            self.assertEqual(options["model"], self.assistant.state["model"])
            options["check"]()
            options["on_progress"]("P" * 300)
            self.assertEqual(self.assistant.state["title"], "P" * 200)
            self.assertTrue(options["on_approval"](description))
            process = options["spawn"](["mock-system-agent"], stdout=backend.subprocess.PIPE)
            options["finish"](process)
            return {"reply": "  Completed.  ", "usage": {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15}}

        self.adapter.run.side_effect = run
        generation = self.assistant.generation
        self.assertEqual(self.assistant.system_reply(generation, "A system task"), "Completed.")
        approval.assert_called_once_with(generation, description)
        self.spawn.assert_called_once_with(["mock-system-agent"], generation, stdout=backend.subprocess.PIPE)
        self.finish.assert_called_once_with(self.process)
        total = self.assistant.state["usage"]["total"]
        self.assertEqual(total["requests"], 1)
        self.assertEqual(total["successful"], 1)
        self.assertEqual(total["total_tokens"], 15)

    def test_sudo_prompt_removes_readonly_limits_but_keeps_admin_and_message_review(self):
        system = self.patch("backend.Assistant.system_reply", return_value="System answer")
        self.assistant.request("set-system-access", "sudo")
        self.assistant.ask(self.assistant.generation, "Inspect a file")
        prompt = system.call_args.args[1]
        self.assertIn("full normal-user access", prompt)
        self.assertIn("ordinary commands without extra approval", prompt)
        self.assertIn("Administrator commands", prompt)
        self.assertIn("explicit tool approval", prompt)
        self.assertIn("separate exact-content review", prompt)
        self.assertIn("Prepare DOES NOT SEND", prompt)
        self.assertNotIn("These commands are not permission exemptions", prompt)
        self.assertNotIn("commands outside the read-only sandbox", prompt)

    def test_selected_access_mode_reaches_adapter_without_automatic_approval(self):
        self.responding_adapter()
        approval = self.patch("backend.Assistant.request_system_approval", return_value=False)
        self.assistant.request("set-system-access", "sudo")
        self.assistant.system_reply(self.assistant.generation, "A system task")
        options = self.adapter.run.call_args.kwargs
        self.assertEqual(options["approval_mode"], "sudo")
        description = {"label": "Administrator command", "detail": "sudo --version"}
        self.assertFalse(options["on_approval"](description))
        approval.assert_called_once_with(self.assistant.generation, description)

    def test_adapter_startup_failure_does_not_count_as_provider_request(self):
        self.adapter.run.side_effect = RuntimeError("Adapter could not start")
        with self.assertRaisesRegex(RuntimeError, "could not start"):
            self.assistant.system_reply(self.assistant.generation, "A question")
        self.assertEqual(self.assistant.state["usage"]["total"]["requests"], 0)
        self.spawn.assert_not_called()

    def test_invalid_adapter_result_records_failed_launched_request(self):
        self.responding_adapter({"reply": 123})
        with self.assertRaisesRegex(RuntimeError, "unreadable"):
            self.assistant.system_reply(self.assistant.generation, "A question")
        self.assertEqual(self.assistant.state["usage"]["total"]["requests"], 1)
        self.assertEqual(self.assistant.state["usage"]["total"]["failed"], 1)

    def test_stale_adapter_callbacks_and_completion_cannot_touch_new_conversation(self):
        self.assistant.request("set-system-access", "approve")

        def run(**options):
            options["spawn"](["mock-system-agent"])
            self.assistant.cancel()
            self.assistant.request("new-chat")
            for callback in (options["check"], lambda: options["on_progress"]("Stale work"),
                             lambda: options["on_approval"]({"label": "Stale", "detail": "Stale details"}),
                             lambda: options["spawn"](["must-not-start"])):
                with self.assertRaises(backend.Cancelled):
                    callback()
            return {"reply": "Stale answer", "usage": {"total_tokens": 99}}

        self.adapter.run.side_effect = run
        self.spawn.side_effect = lambda command, generation, **options: self.assistant.check(generation) or self.process
        previous_id = self.assistant.state["conversation_id"]
        with self.assertRaises(backend.Cancelled):
            self.assistant.ask(self.assistant.generation, "An old request")
        self.assertNotEqual(self.assistant.state["conversation_id"], previous_id)
        self.assertEqual(self.assistant.state["phase"], "idle")
        self.assertEqual(self.assistant.state["reply"], "")
        self.assertEqual(self.assistant.state["error"], "")
        self.assertEqual(self.assistant.state["history"], [])
        self.assertEqual(self.assistant.memory.active_session()["messages"], [])
        self.assertIsNone(self.assistant.state["pending"])
        self.assertEqual(self.assistant.state["usage"]["total"]["failed"], 1)


if __name__ == "__main__":
    unittest.main()
