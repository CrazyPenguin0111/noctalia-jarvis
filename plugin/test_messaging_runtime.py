import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import backend
from messaging_runtime import message_payload


class MessagingRuntimeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="jarvis-messaging-runtime-test-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        for setting in ("STATE_DIR", "CONFIG_DIR", "RUNTIME_DIR"):
            directory = self.directory / setting.lower()
            directory.mkdir()
            self.patch(f"backend.{setting}", directory)
        self.writes = self.patch("backend.atomic_json")
        self.patch("backend.radio_playback_active", return_value=False)
        self.patch("backend.subprocess.Popen", side_effect=AssertionError("No live process is allowed"))
        self.threads = self.patch("backend.threading.Thread")
        self.factory = self.patch("messaging.MessagingService", autospec=True)
        self.service = self.factory.return_value
        self.service.accounts.return_value = [{
            "id": "mail-one", "provider": "gmail", "label": "Preview mail",
            "address": "sender@example.invalid", "status": "connected", "capabilities": ["email"],
        }]
        self.service.chats.return_value = [{"id": "canonical-chat", "title": "Preview group", "detail": "Metadata only"}]
        self.draft_count = 0
        self.service.prepare.side_effect = self.build_draft
        self.service.send.side_effect = self.accept_send
        self.assistant = backend.Assistant()
        self.assistant.state["voice_enabled"] = False
        self.payload = {
            "account_id": "mail-one", "recipient": "recipient@example.invalid",
            "subject": "Review subject", "text": "Exact message.\nSecond line.",
        }

    def patch(self, target, *arguments, **keywords):
        patcher = mock.patch(target, *arguments, **keywords)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def build_draft(self, payload):
        self.draft_count += 1
        chat_id = payload.get("chat_id")
        return {
            "id": f"{self.draft_count:032x}", "account_id": payload["account_id"],
            "provider": "beeper" if chat_id else "gmail", "account_label": "Preview sending account",
            "sender_address": "sender@example.invalid", "recipient": chat_id or payload["recipient"],
            "recipient_label": "Preview group" if chat_id else payload["recipient"],
            "chat_id": chat_id, "text": payload["text"], "subject": payload.get("subject", ""),
            "created_at": 100.0, "expires_at": 700.0,
        }

    @staticmethod
    def accept_send(draft, before_send):
        before_send()
        return {"state": "accepted", "detail": "Provider accepted the message; delivery is not confirmed.", "retry_safe": False}

    def queue(self, command, text=""):
        previous = self.threads.call_count
        self.assistant.request(command, text)
        self.assertEqual(self.threads.call_count, previous + 1)
        return self.threads.call_args.kwargs["target"]

    def prepare(self, payload=None):
        self.queue("messaging-prepare", json.dumps(payload or self.payload))()
        self.assertEqual(self.assistant.state["phase"], "confirming")
        return self.assistant.state["pending"]["approval_id"]

    def activate_system_task(self):
        self.assistant.state["phase"] = "thinking"
        self.assistant.message_system_generation = self.assistant.generation

    def persisted_receipts(self):
        return [copy.deepcopy(call.args[1]) for call in self.writes.call_args_list
                if call.args[0] == self.assistant.message_receipt_path]

    def test_initialization_and_status_do_not_load_accounts_or_chats(self):
        self.factory.assert_not_called()
        self.assistant.request("status")
        self.assistant.snapshot()
        self.factory.assert_not_called()
        self.assertEqual(self.assistant.state["messaging"]["accounts"], [])
        self.assertEqual(self.threads.call_count, 0)

    def test_prepare_is_async_and_does_not_send_or_fetch_an_inbox(self):
        worker = self.queue("messaging-prepare", json.dumps(self.payload))
        self.factory.assert_not_called()
        self.assertEqual(self.assistant.state["phase"], "thinking")
        worker()
        self.service.prepare.assert_called_once_with(self.payload)
        self.service.send.assert_not_called()
        self.service.accounts.assert_not_called()
        self.service.chats.assert_not_called()
        self.assertEqual(self.assistant.state["pending"]["type"], "message")

    def test_review_contains_complete_identity_destination_subject_and_exact_text(self):
        text = "  First line\n" + "literal **text** & <tag> 32F.txt\n" * 180 + "Last line  "
        payload = {**self.payload, "text": text, "subject": "Exact subject: \"quoted\""}
        self.prepare(payload)
        review = self.assistant.state["pending"]["detail"]
        for value in ("SERVICE: gmail", "ACCOUNT: Preview sending account", "FROM: sender@example.invalid",
                      "TO: recipient@example.invalid", "DESTINATION: recipient@example.invalid",
                      'SUBJECT: Exact subject: "quoted"', "\nEXACT MESSAGE:\n" + text + "\n\n"):
            self.assertIn(value, review)
        self.assertIn("Nothing has been sent", review)
        self.assertEqual(self.assistant.message_pending["draft"]["text"], text)
        self.service.send.assert_not_called()

    def test_chat_review_contains_canonical_destination_and_no_email_subject(self):
        self.prepare({"account_id": "chat-one", "chat_id": "canonical-chat", "text": "Chat text"})
        review = self.assistant.state["pending"]["detail"]
        self.assertIn("TO: Preview group", review)
        self.assertIn("DESTINATION: canonical-chat", review)
        self.assertNotIn("SUBJECT:", review)

    def test_approval_requires_the_exact_current_nonce(self):
        identifier = self.prepare()
        pending = copy.deepcopy(self.assistant.message_pending)
        count = self.threads.call_count
        for invalid in ("", None, 42, [], "0" * 32, identifier + "extra"):
            with self.subTest(identifier=invalid):
                with self.assertRaises(ValueError):
                    self.assistant.request("approve", invalid)
                self.assertEqual(self.assistant.message_pending, pending)
                self.assertEqual(self.threads.call_count, count)
        self.service.send.assert_not_called()

    def test_approval_is_consumed_once_and_receipt_does_not_claim_delivery(self):
        identifier = self.prepare()
        worker = self.queue("approve", identifier)
        self.assertIsNone(self.assistant.message_pending)
        self.service.send.assert_not_called()
        with self.assertRaises(ValueError):
            self.assistant.request("approve", identifier)
        worker()
        self.service.send.assert_called_once()
        self.assertEqual(self.assistant.state["phase"], "idle")
        receipt = self.assistant.state["messaging"]["last_receipt"]
        self.assertEqual(receipt["state"], "accepted")
        self.assertEqual(receipt["message"], "Provider accepted the message; delivery is not confirmed.")
        self.assertEqual([entry["state"] for entry in self.persisted_receipts()], ["sending", "accepted"])
        self.assertIsNone(self.assistant.message_inflight)
        with self.assertRaises(ValueError):
            self.assistant.request("approve", identifier)

    def test_reject_invalidates_the_draft_without_sending(self):
        identifier = self.prepare()
        self.assistant.request("reject")
        self.service.discard_all.assert_called_once()
        self.assertIsNone(self.assistant.message_pending)
        self.assertIsNone(self.assistant.state["pending"])
        self.assertEqual(self.assistant.state["phase"], "idle")
        with self.assertRaises(ValueError):
            self.assistant.request("approve", identifier)
        self.service.send.assert_not_called()

    def test_cancel_invalidates_pending_and_staged_messages(self):
        identifier = self.prepare()
        self.assistant.message_staged = {"generation": self.assistant.generation, "draft": {"id": "other-draft"}}
        self.assistant.request("cancel")
        self.assertIsNone(self.assistant.message_pending)
        self.assertIsNone(self.assistant.message_staged)
        self.assertFalse(self.assistant.state["messaging"]["busy"])
        with self.assertRaises(ValueError):
            self.assistant.request("approve", identifier)
        self.service.send.assert_not_called()

    def test_cancel_before_prepare_worker_prevents_even_preparation(self):
        worker = self.queue("messaging-prepare", json.dumps(self.payload))
        self.assistant.cancel()
        snapshot = self.assistant.snapshot()
        worker()
        self.assertEqual(self.assistant.snapshot(), snapshot)
        self.factory.assert_not_called()

    def test_cancel_during_slow_prepare_discards_late_draft(self):
        prepared = self.build_draft(self.payload)

        def prepare(payload):
            self.assistant.cancel()
            return prepared

        self.service.prepare.side_effect = prepare
        self.queue("messaging-prepare", json.dumps(self.payload))()
        self.service.discard.assert_called_once_with(prepared)
        self.assertIsNone(self.assistant.message_pending)
        self.assertEqual(self.assistant.state["phase"], "idle")
        self.service.send.assert_not_called()

    def test_cancel_after_approval_before_send_worker_prevents_transport(self):
        identifier = self.prepare()
        worker = self.queue("approve", identifier)
        self.assistant.cancel()
        snapshot = self.assistant.snapshot()
        worker()
        self.assertEqual(self.assistant.snapshot(), snapshot)
        self.service.send.assert_not_called()
        self.assertEqual(self.persisted_receipts(), [])

    def test_before_send_rechecks_generation_after_slow_transport_preflight(self):
        submitted = []

        def send(draft, before_send):
            self.assistant.cancel()
            before_send()
            submitted.append(draft)

        self.service.send.side_effect = send
        identifier = self.prepare()
        self.queue("approve", identifier)()
        self.assertEqual(submitted, [])
        self.assertEqual(self.persisted_receipts(), [])
        self.assertEqual(self.assistant.state["phase"], "idle")
        self.assertEqual(self.assistant.state["error"], "")
        self.assertIsNone(self.assistant.message_inflight)

    def test_cancelled_inflight_send_preserves_accepted_receipt_without_restoring_phase(self):
        def send(draft, before_send):
            before_send()
            self.assistant.cancel()
            self.assistant.update(phase="thinking", title="New unrelated request", reply="Keep this reply")
            return {"state": "accepted", "detail": "Accepted, not delivered.", "retry_safe": False}

        self.service.send.side_effect = send
        identifier = self.prepare()
        self.queue("approve", identifier)()
        self.assertEqual(self.assistant.state["phase"], "thinking")
        self.assertEqual(self.assistant.state["title"], "New unrelated request")
        self.assertEqual(self.assistant.state["reply"], "Keep this reply")
        self.assertEqual(self.assistant.state["messaging"]["last_receipt"]["state"], "accepted")
        self.assertEqual(self.assistant.state["messaging"]["last_receipt"]["message"], "Accepted, not delivered.")
        self.assertIsNone(self.assistant.message_inflight)
        self.service.send.assert_called_once()

    def test_cancelled_inflight_exception_records_uncertain_result_without_retry(self):
        def send(draft, before_send):
            before_send()
            self.assistant.cancel()
            self.assistant.update(reply="Cancellation kept", title="At your service")
            raise TimeoutError("Mock connection loss")

        self.service.send.side_effect = send
        identifier = self.prepare()
        self.queue("approve", identifier)()
        receipt = self.assistant.state["messaging"]["last_receipt"]
        self.assertEqual(receipt["state"], "uncertain")
        self.assertIn("no retry", receipt["message"])
        self.assertEqual(self.assistant.state["phase"], "idle")
        self.assertEqual(self.assistant.state["reply"], "Cancellation kept")
        self.assertEqual(self.assistant.state["error"], "")
        self.service.send.assert_called_once()

    def test_uncertain_transport_receipt_is_preserved_and_not_promoted_to_sent(self):
        def send(draft, before_send):
            before_send()
            return {"state": "uncertain", "detail": "Check the destination before retrying.", "retry_safe": False}

        self.service.send.side_effect = send
        identifier = self.prepare()
        self.queue("approve", identifier)()
        self.assertEqual(self.assistant.state["messaging"]["last_receipt"]["state"], "uncertain")
        self.assertEqual(self.assistant.state["reply"], "Check the destination before retrying.")
        self.service.send.assert_called_once()

    def test_exception_before_send_does_not_claim_an_uncertain_submission(self):
        self.service.send.side_effect = ValueError("Identity changed before sending")
        identifier = self.prepare()
        self.queue("approve", identifier)()
        self.assertEqual(self.assistant.state["phase"], "error")
        self.assertIn("Identity changed", self.assistant.state["error"])
        self.assertEqual(self.persisted_receipts(), [])
        self.assertIsNone(self.assistant.message_inflight)

    def test_cancelled_send_cannot_overlap_a_new_approved_message(self):
        second_identifier = []

        def first_send(draft, before_send):
            before_send()
            self.assistant.cancel()
            second_identifier.append(self.prepare({**self.payload, "text": "Second reviewed message"}))
            with self.assertRaisesRegex(ValueError, "still finishing"):
                self.assistant.request("approve", second_identifier[0])
            self.assertEqual(self.assistant.state["phase"], "confirming")
            return {"state": "accepted", "detail": "First message accepted; delivery not confirmed."}

        self.service.send.side_effect = first_send
        identifier = self.prepare()
        self.queue("approve", identifier)()
        self.assertEqual(self.service.send.call_count, 1)
        self.assertEqual(self.assistant.state["pending"]["approval_id"], second_identifier[0])
        self.assertEqual(self.assistant.state["phase"], "confirming")
        self.assertIsNone(self.assistant.message_inflight)
        self.service.send.side_effect = self.accept_send
        self.queue("approve", second_identifier[0])()
        self.assertEqual(self.service.send.call_count, 2)
        self.assertEqual(self.service.send.call_args.args[0]["text"], "Second reviewed message")

    def test_staging_requires_an_active_current_system_task(self):
        for phase, marker in (("idle", None), ("thinking", None), ("working", -1), ("confirming", 0), ("speaking", 0)):
            with self.subTest(phase=phase, marker=marker):
                self.assistant.state["phase"] = phase
                self.assistant.message_system_generation = marker
                with self.assertRaises(ValueError):
                    self.assistant.request("messaging-stage", json.dumps(self.payload))
        self.service.prepare.assert_not_called()
        self.service.send.assert_not_called()

    def test_staging_never_publishes_or_sends_before_task_completion(self):
        self.activate_system_task()
        result = self.assistant.request("messaging-stage", json.dumps(self.payload))
        self.assertEqual(result["state"], "staged")
        self.assertEqual(self.assistant.state["phase"], "thinking")
        self.assertIsNone(self.assistant.message_pending)
        self.assertIsNone(self.assistant.state["pending"])
        self.service.send.assert_not_called()
        with self.assertRaises(ValueError):
            self.assistant.request("approve", "0" * 32)
        with self.assertRaisesRegex(ValueError, "already staged"):
            self.assistant.request("messaging-stage", json.dumps(self.payload))
        self.service.prepare.assert_called_once()
        self.assertTrue(self.assistant.finish_staged_message(self.assistant.generation))
        self.assertEqual(self.assistant.state["phase"], "confirming")
        self.assertIsNone(self.assistant.message_staged)
        self.service.send.assert_not_called()

    def test_system_ask_publishes_staged_message_only_after_system_reply_returns(self):
        self.assistant.state["system_access_enabled"] = True

        def system_reply(generation, prompt):
            self.assertEqual(self.assistant.message_system_generation, generation)
            result = self.assistant.request("messaging-stage", json.dumps(self.payload))
            self.assertEqual(result["state"], "staged")
            self.assertEqual(self.assistant.state["phase"], "thinking")
            self.assertIsNone(self.assistant.state["pending"])
            return "Draft is ready for your independent review."

        with mock.patch.object(self.assistant, "system_reply", side_effect=system_reply):
            complete = self.patch("backend.Assistant.complete_actions")
            self.queue("ask", "Prepare this email")()
        complete.assert_not_called()
        self.assertEqual(self.assistant.state["phase"], "confirming")
        self.assertEqual(self.assistant.state["pending"]["type"], "message")
        self.assertIsNone(self.assistant.message_system_generation)
        self.service.send.assert_not_called()

    def test_sudo_mode_still_requires_independent_message_approval(self):
        self.assistant.request("set-system-access", "sudo")

        def system_reply(generation, prompt):
            self.assertIn("separate exact-content review", prompt)
            result = self.assistant.request("messaging-stage", json.dumps(self.payload))
            self.assertEqual(result["state"], "staged")
            self.service.send.assert_not_called()
            return "Review the draft before sending."

        with mock.patch.object(self.assistant, "system_reply", side_effect=system_reply):
            self.queue("ask", "Prepare this email")()
        self.assertEqual(self.assistant.state["system_access_mode"], "sudo")
        self.assertEqual(self.assistant.state["phase"], "confirming")
        self.assertEqual(self.assistant.state["pending"]["type"], "message")
        self.assertRegex(self.assistant.state["pending"]["approval_id"], r"^[a-f0-9]{32}$")
        self.service.send.assert_not_called()

    def test_system_task_completion_during_slow_prepare_discards_stranded_stage(self):
        self.activate_system_task()
        prepared = self.build_draft(self.payload)

        def prepare(payload):
            self.assistant.message_system_generation = None
            self.assistant.update(phase="idle", reply="Task already ended")
            return prepared

        self.service.prepare.side_effect = prepare
        with self.assertRaises(ValueError):
            self.assistant.request("messaging-stage", json.dumps(self.payload))
        self.service.discard.assert_called_once_with(prepared)
        self.assertIsNone(self.assistant.message_staged)
        self.assertIsNone(self.assistant.message_pending)
        self.assertEqual(self.assistant.state["phase"], "idle")

    def test_cancel_during_system_prepare_discards_stage(self):
        self.activate_system_task()
        prepared = self.build_draft(self.payload)

        def prepare(payload):
            self.assistant.cancel()
            return prepared

        self.service.prepare.side_effect = prepare
        with self.assertRaises(ValueError):
            self.assistant.request("messaging-stage", json.dumps(self.payload))
        self.service.discard.assert_called_once_with(prepared)
        self.assertIsNone(self.assistant.message_staged)

    def test_cancelled_staged_task_cannot_publish_approval_later(self):
        self.activate_system_task()
        generation = self.assistant.generation
        self.assistant.request("messaging-stage", json.dumps(self.payload))
        self.assistant.cancel()
        with self.assertRaises(backend.Cancelled):
            self.assistant.finish_staged_message(generation)
        self.assertIsNone(self.assistant.state["pending"])
        self.service.send.assert_not_called()

    def test_failed_system_task_does_not_publish_or_send_staged_message(self):
        self.assistant.state["system_access_enabled"] = True

        def system_reply(generation, prompt):
            self.assistant.request("messaging-stage", json.dumps(self.payload))
            raise RuntimeError("Mock system task failed")

        with mock.patch.object(self.assistant, "system_reply", side_effect=system_reply):
            self.queue("ask", "Prepare an email")()
        self.assertEqual(self.assistant.state["phase"], "error")
        self.assertIsNone(self.assistant.state["pending"])
        self.assertIsNone(self.assistant.message_system_generation)
        self.service.send.assert_not_called()
        self.assistant.cancel()
        self.assertIsNone(self.assistant.message_staged)

    def test_account_refresh_is_explicit_async_and_only_loads_public_metadata(self):
        worker = self.queue("messaging-refresh")
        self.factory.assert_not_called()

        def accounts():
            self.assertTrue(self.assistant.state["messaging"]["busy"])
            return [{"id": "mail-one", "provider": "gmail", "label": "Preview", "status": "connected", "capabilities": ["email"]}]

        self.service.accounts.side_effect = accounts
        worker()
        self.service.accounts.assert_called_once()
        self.service.chats.assert_not_called()
        self.service.send.assert_not_called()
        self.assertEqual(self.assistant.state["messaging"]["accounts"][0]["id"], "mail-one")
        self.assertEqual(self.assistant.state["phase"], "idle")
        self.assertFalse(self.assistant.state["messaging"]["busy"])

    def test_chat_search_is_explicit_async_and_account_scoped(self):
        query = {"account_id": "chat-one", "query": "Preview"}
        worker = self.queue("messaging-chats", json.dumps(query))
        self.service.chats.assert_not_called()
        worker()
        self.service.chats.assert_called_once_with("chat-one", "Preview")
        self.service.accounts.assert_not_called()
        self.service.prepare.assert_not_called()
        self.service.send.assert_not_called()
        self.assertEqual(self.assistant.state["messaging"]["chat_account_id"], "chat-one")
        self.assertEqual(self.assistant.state["messaging"]["chats"], self.service.chats.return_value)
        self.assertFalse(self.assistant.state["messaging"]["busy"])

    def test_cancelled_account_refresh_cannot_publish_stale_metadata(self):
        def accounts():
            self.assistant.cancel()
            return [{"id": "stale-account"}]

        self.service.accounts.side_effect = accounts
        self.queue("messaging-refresh")()
        self.assertEqual(self.assistant.state["messaging"]["accounts"], [])
        self.assertFalse(self.assistant.state["messaging"]["busy"])
        self.assertEqual(self.assistant.state["phase"], "idle")

    def test_system_chat_query_requires_active_task_and_cancel_discards_result(self):
        payload = json.dumps({"account_id": "chat-one", "query": "Preview"})
        with self.assertRaises(ValueError):
            self.assistant.request("messaging-query", payload)
        self.activate_system_task()

        def chats(account_id, query):
            self.assistant.cancel()
            return [{"id": "stale-chat", "title": "Stale"}]

        self.service.chats.side_effect = chats
        with self.assertRaises(backend.Cancelled):
            self.assistant.request("messaging-query", payload)
        self.assertEqual(self.assistant.state["messaging"]["chats"], [])

    def test_ordinary_question_does_not_retrieve_message_account_metadata(self):
        self.assertEqual(self.assistant.message_prompt_context("What is seven times eight?"), "")
        self.factory.assert_not_called()

    def test_restart_turns_inflight_receipt_into_uncertain_without_retrying(self):
        receipt = {"state": "sending", "draft_id": "old-draft", "account_id": "mail-one", "message": "Submitting"}
        self.assistant.message_receipt_path.write_text(json.dumps(receipt))
        restarted = backend.Assistant()
        restored = restarted.state["messaging"]["last_receipt"]
        self.assertEqual(restored["state"], "uncertain")
        self.assertIn("Check the destination", restored["message"])
        self.factory.assert_not_called()
        self.service.send.assert_not_called()

    def test_payload_rejects_nonobjects_extra_fields_and_unbounded_input(self):
        values = (None, 1, [], "not JSON", "[]", "null", json.dumps({"account_id": "one", "text": "Hi", "cc": "other"}),
                  json.dumps({"account_id": "one", "text": 5}), json.dumps({"text": "Missing account"}), " " * 24001)
        for value in values:
            with self.subTest(value=str(value)[:60]):
                with self.assertRaises(ValueError):
                    message_payload(value)
        self.factory.assert_not_called()

    def test_unreviewably_large_canonical_draft_is_discarded_not_truncated(self):
        prepared = self.build_draft(self.payload)
        prepared["text"] = "X" * 24000
        self.service.prepare.side_effect = None
        self.service.prepare.return_value = prepared
        self.queue("messaging-prepare", json.dumps(self.payload))()
        self.assertEqual(self.assistant.state["phase"], "error")
        self.assertIsNone(self.assistant.message_pending)
        self.assertIsNone(self.assistant.state["pending"])
        self.service.discard.assert_called_once_with(prepared)
        self.service.send.assert_not_called()


if __name__ == "__main__":
    unittest.main()
