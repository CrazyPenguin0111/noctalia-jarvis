import base64
from copy import deepcopy
from email import policy
from email.parser import BytesParser
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import backend
import messaging


class MessagingIntegrationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="jarvis-messaging-integration-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        for setting in ("STATE_DIR", "CONFIG_DIR", "RUNTIME_DIR"):
            directory = self.directory / setting.lower()
            directory.mkdir(mode=0o700)
            self.patch("backend." + setting, directory)
        self.patch("backend.subprocess.Popen", side_effect=AssertionError("No live processes"))
        self.patch("messaging.HttpTransport.request", side_effect=AssertionError("No network"))
        self.patch("backend.radio_playback_active", return_value=False)
        self.patch("backend.available_actions", return_value="Bounded desktop actions")
        self.threads = self.patch("backend.threading.Thread")
        self.assistant = backend.Assistant()
        self.assistant.state["voice_enabled"] = False
        self.records = {}
        for provider in ("gmail", "outlook", "teams"):
            for number in (1, 2):
                identifier = provider + "-" + str(number)
                self.records[identifier] = {
                    "id": identifier, "provider": provider, "label": "Test " + identifier,
                    "address": identifier + "@example.invalid", "status": "connected",
                    "capabilities": ["chat" if provider == "teams" else "email"],
                }
        auth = mock.Mock()
        auth.list_accounts.side_effect = lambda: deepcopy(list(self.records.values()))
        auth.load_account.side_effect = lambda identifier: deepcopy(self.records[identifier])
        auth.access_token.side_effect = lambda identifier: "dummy-token-" + identifier
        self.transport = mock.Mock()
        self.transport.request.side_effect = self.deliver
        self.service = messaging.MessagingService(auth=auth, transport=self.transport)
        self.assistant.messaging_service = self.service
        self.chat = {"id": "19:integration@thread.v2", "chatType": "group", "topic": "Exact selected team",
                     "members": [{"id": "opaque/member==", "displayName": "Fixture colleague"}]}
        self.payload = {"account_id": "gmail-2", "recipient": "recipient@example.invalid",
                        "subject": "Exact subject", "text": "Exact body\nSecond line."}
        self.send_error = None

    def patch(self, target, *arguments, **keywords):
        patcher = mock.patch(target, *arguments, **keywords)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def deliver(self, method, host, path, token, payload=None):
        if method == "GET":
            self.assertEqual(host, "graph.microsoft.com")
            self.assertEqual(token, "dummy-token-teams-2")
            if path.startswith("/v1.0/me/chats?"):
                return 200, {"value": [deepcopy(self.chat)]}
            return 200, deepcopy(self.chat)
        self.assertEqual(method, "POST")
        persisted = json.loads(self.assistant.message_receipt_path.read_text())
        self.assertEqual(persisted["state"], "sending")
        if self.send_error:
            raise self.send_error
        if host == "gmail.googleapis.com":
            return 200, {"id": "gmail-sent-fixture"}
        if path == "/v1.0/me/sendMail":
            return 202, None
        return 201, {"id": "teams-sent-fixture"}

    def queue(self, command, text=""):
        previous = self.threads.call_count
        self.assistant.request(command, text)
        self.assertEqual(self.threads.call_count, previous + 1)
        return self.threads.call_args.kwargs["target"]

    def posts(self):
        return [call for call in self.transport.request.call_args_list if call.args[0] == "POST"]

    def plan(self, payload=None):
        payload = self.payload if payload is None else payload
        result = {"reply": "Prepared, not sent.", "actions": [{"kind": "message", "value": json.dumps(payload)}]}
        with mock.patch.object(self.assistant, "model_reply", return_value=result):
            self.queue("ask", "Send this message using the specified account.")()
        self.assertEqual(self.assistant.state["phase"], "confirming")
        self.assertEqual(self.posts(), [])
        draft = deepcopy(self.assistant.message_pending["draft"])
        self.assertEqual(draft["text"], payload["text"])
        self.assertIn(draft["sender_address"], self.assistant.state["pending"]["detail"])
        return draft, self.assistant.state["pending"]["approval_id"]

    def approve(self, identifier):
        worker = self.queue("approve", identifier)
        self.assertEqual(self.posts(), [])
        worker()
        self.assertEqual(self.assistant.state["phase"], "idle")
        self.assertEqual(len(self.posts()), 1)
        with self.assertRaises(ValueError):
            self.assistant.request("approve", identifier)
        return self.assistant.state["messaging"]["last_receipt"]

    def test_planner_gmail_uses_selected_sender_exact_mime_and_single_nonce(self):
        draft, identifier = self.plan()
        with self.assertRaises(ValueError):
            self.assistant.request("approve", "wrong-nonce")
        self.assertEqual(self.posts(), [])
        receipt = self.approve(identifier)
        method, host, path, token, payload = self.posts()[0].args
        self.assertEqual((method, host, path, token), ("POST", "gmail.googleapis.com",
                         "/gmail/v1/users/me/messages/send", "dummy-token-gmail-2"))
        message = BytesParser(policy=policy.default).parsebytes(base64.urlsafe_b64decode(payload["raw"]))
        self.assertEqual(str(message["From"]), "gmail-2@example.invalid")
        self.assertEqual(str(message["To"]), self.payload["recipient"])
        self.assertEqual(str(message["Subject"]), self.payload["subject"])
        self.assertEqual(message.get_content().replace("\r\n", "\n"), self.payload["text"] + "\n")
        self.assertEqual((receipt["state"], receipt["draft_id"], receipt["account_id"]), ("sent", draft["id"], "gmail-2"))
        self.assertEqual(receipt, json.loads(self.assistant.message_receipt_path.read_text()))
        self.assertEqual(self.assistant.history[-1]["content"], receipt["message"])

    def test_planner_outlook_preserves_body_and_reports_accepted_not_delivered(self):
        payload = {**self.payload, "account_id": "outlook-2", "text": "Literal <tag> & **text**\n  spaces  "}
        draft, identifier = self.plan(payload)
        receipt = self.approve(identifier)
        self.assertEqual(self.posts()[0].args, ("POST", "graph.microsoft.com", "/v1.0/me/sendMail",
                         "dummy-token-outlook-2", {"message": {"subject": payload["subject"],
                         "body": {"contentType": "Text", "content": payload["text"]},
                         "toRecipients": [{"emailAddress": {"address": payload["recipient"]}}]}, "saveToSentItems": True}))
        self.assertEqual(draft["sender_address"], "outlook-2@example.invalid")
        self.assertEqual(receipt["state"], "accepted")
        self.assertIn("delivery is not confirmed", receipt["message"])

    def test_system_query_and_stage_requires_separate_approval_before_teams_send(self):
        self.assistant.state["system_access_enabled"] = True
        def system_task(generation, prompt):
            self.assertEqual(self.assistant.message_system_generation, generation)
            choices = self.assistant.message_command("messaging-query", json.dumps({"account_id": "teams-2", "query": "selected"}))
            self.assertEqual(choices["chats"][0]["id"], self.chat["id"])
            staged = self.assistant.message_command("messaging-stage", json.dumps({"account_id": "teams-2",
                         "chat_id": choices["chats"][0]["id"], "text": "Exact Teams message"}))
            self.assertEqual(staged["state"], "staged")
            self.assertIsNone(self.assistant.state["pending"])
            self.assertEqual(self.posts(), [])
            return "Please review the staged message."
        with mock.patch.object(self.assistant, "system_reply", side_effect=system_task):
            self.queue("ask", "Message the existing selected Teams chat.")()
        self.assertIsNone(self.assistant.message_system_generation)
        self.assertEqual(self.assistant.state["phase"], "confirming")
        self.assertIn("Exact selected team", self.assistant.state["pending"]["detail"])
        receipt = self.approve(self.assistant.state["pending"]["approval_id"])
        self.assertEqual(self.posts()[0].args, ("POST", "graph.microsoft.com",
                         "/v1.0/chats/19%3Aintegration%40thread.v2/messages", "dummy-token-teams-2",
                         {"body": {"contentType": "text", "content": "Exact Teams message"}}))
        self.assertEqual(receipt["state"], "sent")

    def test_cancel_after_approval_invalidates_real_draft_before_delivery(self):
        draft, identifier = self.plan()
        worker = self.queue("approve", identifier)
        self.assistant.cancel()
        worker()
        self.assertEqual(self.posts(), [])
        self.assertFalse(self.assistant.message_receipt_path.exists())
        with self.assertRaises(messaging.MessagingError):
            self.service.send(draft)

    def test_uncertain_real_delivery_stays_single_use_and_persists_receipt(self):
        draft, identifier = self.plan()
        self.send_error = messaging.TransportError(uncertain=True)
        receipt = self.approve(identifier)
        self.assertEqual(receipt["state"], "uncertain")
        self.assertFalse(receipt["retry_safe"])
        self.assertEqual(json.loads(self.assistant.message_receipt_path.read_text())["state"], "uncertain")
        with self.assertRaises(messaging.MessagingError):
            self.service.send(draft)
        self.assertEqual(len(self.posts()), 1)


if __name__ == "__main__":
    unittest.main()
