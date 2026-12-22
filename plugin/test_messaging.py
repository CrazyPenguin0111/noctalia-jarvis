import base64
from copy import deepcopy
from email import message_from_bytes
import json
import threading
import unittest
from unittest.mock import Mock, patch

import messaging


class FakeAuth:
    def __init__(self, provider):
        self.account = {"id": provider + "-one", "provider": provider, "label": "Personal " + provider,
                        "address": "sender@example.com", "status": "connected",
                        "capabilities": ["email" if provider in {"gmail", "outlook"} else "chat"],
                        "auth": {"token": "private-dummy-token"}}
        if provider == "beeper":
            self.account.update(beeper_account_id="discordgo", network="Discord")
        self.accesses = 0

    def list_accounts(self):
        return [deepcopy(self.account)]

    def load_account(self, identifier):
        if identifier != self.account["id"]:
            raise ValueError("private-dummy-token")
        return deepcopy(self.account)

    def access_token(self, identifier):
        self.accesses += 1
        return "private-dummy-token"


class FakeTransport:
    def __init__(self, provider):
        self.provider = provider
        self.calls = []
        self.send_error = None
        self.send_response = {"gmail": (200, {"id": "sent-1"}), "outlook": (202, None),
                              "teams": (201, {"id": "sent-2"}),
                              "beeper": (200, {"chatID": "!chat:example.org", "pendingMessageID": "pending-1"})}[provider]
        self.chat = {"id": "!chat:example.org", "accountID": "discordgo", "title": "Friend",
                     "type": "single", "participants": {"items": [{"id": "@friend:example.org"}]}}
        if provider == "teams":
            self.chat = {"id": "19:chat@thread.v2", "chatType": "oneOnOne", "topic": None,
                         "members": [{"id": "member-1", "displayName": "Colleague"}]}
        self.items = None

    def request(self, method, host, path, token, payload=None):
        self.calls.append((method, host, path, token, deepcopy(payload)))
        if method == "POST":
            if self.send_error:
                raise self.send_error
            return deepcopy(self.send_response)
        if path.startswith("/v1/chats?") or path.startswith("/v1/chats/search?") or path.startswith("/v1.0/me/chats?"):
            key = "items" if self.provider == "beeper" else "value"
            return 200, {key: deepcopy(self.items if self.items is not None else [self.chat])}
        return 200, deepcopy(self.chat)


class MessagingTests(unittest.TestCase):
    def service(self, provider="gmail"):
        self.auth = FakeAuth(provider)
        self.transport = FakeTransport(provider)
        self.now = 1000
        self.client = messaging.MessagingService(self.auth, self.transport, clock=lambda: self.now)
        return self.client

    def payload(self, provider="gmail"):
        payload = {"account_id": provider + "-one", "text": "Exact message\nSecond line"}
        if provider in {"gmail", "outlook"}:
            payload.update(recipient="recipient@example.net", subject="Exact subject")
        else:
            payload["chat_id"] = self.transport.chat["id"]
        return payload

    def draft(self, provider="gmail"):
        client = self.service(provider)
        if provider in {"beeper", "teams"}:
            client.chats(provider + "-one")
        return client.prepare(self.payload(provider))

    def test_accounts_exposes_only_public_fields_without_token_requests(self):
        client = self.service()
        result = client.accounts()
        self.assertEqual(set(result[0]), set(messaging.PUBLIC_FIELDS))
        self.assertNotIn("private", json.dumps(result))
        self.assertEqual(self.auth.accesses, 0)
        self.assertEqual(self.transport.calls, [])

    def test_email_prepare_is_exact_and_has_no_network_side_effects(self):
        draft = self.draft()
        self.assertEqual(draft["text"], self.payload()["text"])
        self.assertEqual(draft["subject"], "Exact subject")
        self.assertEqual(draft["sender_address"], "sender@example.com")
        self.assertEqual(draft["recipient_label"], "recipient@example.net")
        self.assertIsNone(draft["chat_id"])
        self.assertEqual(draft["expires_at"], 1600)
        self.assertRegex(draft["id"], r"^[0-9a-f]{32}$")
        self.assertEqual(self.transport.calls, [])
        self.assertEqual(self.auth.accesses, 0)

    def test_gmail_sends_one_plain_mime_recipient(self):
        draft = self.draft()
        receipt = self.client.send(draft)
        method, host, path, token, payload = self.transport.calls[-1]
        self.assertEqual((method, host, path), ("POST", "gmail.googleapis.com", "/gmail/v1/users/me/messages/send"))
        message = message_from_bytes(base64.urlsafe_b64decode(payload["raw"]))
        self.assertEqual(message["From"], "sender@example.com")
        self.assertEqual(message["To"], "recipient@example.net")
        self.assertEqual(message["Subject"], "Exact subject")
        self.assertIsNone(message["Bcc"])
        self.assertIsNone(message["Cc"])
        self.assertEqual(message.get_content_type(), "text/plain")
        self.assertEqual(receipt["state"], "sent")
        self.assertEqual(receipt["message_id"], "sent-1")
        self.assertNotIn(token, json.dumps(receipt))
        with self.assertRaises(messaging.MessagingError):
            self.client.send(draft)
        self.assertEqual(len(self.transport.calls), 1)

    def test_outlook_is_accepted_not_delivered_and_has_no_sender_override(self):
        draft = self.draft("outlook")
        receipt = self.client.send(draft)
        payload = self.transport.calls[-1][4]
        self.assertEqual(receipt["state"], "accepted")
        self.assertIsNone(receipt["message_id"])
        self.assertEqual(payload["message"]["toRecipients"], [{"emailAddress": {"address": "recipient@example.net"}}])
        self.assertEqual(payload["message"]["body"], {"contentType": "Text", "content": draft["text"]})
        self.assertNotIn("from", payload["message"])
        self.assertTrue(payload["saveToSentItems"])

    def test_chat_lookup_returns_only_metadata_and_exact_selected_id(self):
        for provider in ("beeper", "teams"):
            with self.subTest(provider=provider):
                client = self.service(provider)
                self.transport.chat["lastMessage"] = {"text": "private conversation"}
                choices = client.chats(provider + "-one")
                self.assertEqual(set(choices[0]), {"id", "title", "detail"})
                self.assertNotIn("private conversation", json.dumps(choices))
                draft = client.prepare(self.payload(provider))
                self.assertEqual(draft["recipient"], choices[0]["id"])
                self.assertEqual(draft["recipient_label"], choices[0]["title"])
                self.assertTrue(all(call[0] == "GET" for call in self.transport.calls))

    def test_chat_sends_use_fixed_encoded_target_and_plain_text(self):
        for provider, state in (("beeper", "accepted"), ("teams", "sent")):
            with self.subTest(provider=provider):
                draft = self.draft(provider)
                receipt = self.client.send(draft)
                call = self.transport.calls[-1]
                self.assertEqual(call[0], "POST")
                self.assertIn("%3A", call[2])
                self.assertEqual(call[1], "127.0.0.1:23373" if provider == "beeper" else "graph.microsoft.com")
                self.assertEqual(call[4], {"text": draft["text"]} if provider == "beeper" else {"body": {"contentType": "text", "content": draft["text"]}})
                self.assertEqual(receipt["state"], state)

    def test_chat_requires_recent_discovery_and_never_guesses_names(self):
        client = self.service("beeper")
        with self.assertRaisesRegex(messaging.MessagingError, "List chats"):
            client.prepare(self.payload("beeper"))
        client.chats("beeper-one")
        for change in ({"chat_id": "Friend"}, {"recipient": "Friend"}, {"subject": "Not a chat field"}):
            with self.subTest(change=change), self.assertRaises(messaging.MessagingError):
                client.prepare(dict(self.payload("beeper"), **change))
        self.now += messaging.DRAFT_SECONDS
        with self.assertRaises(messaging.MessagingError):
            client.prepare(self.payload("beeper"))

    def test_chat_search_is_bounded_and_account_scoped(self):
        client = self.service("beeper")
        client.chats("beeper-one", "Friend & family")
        path = self.transport.calls[-1][2]
        self.assertIn("/v1/chats/search?", path)
        self.assertIn("accountIDs=discordgo", path)
        self.assertIn("query=Friend+%26+family", path)
        self.assertIn("limit=50", path)
        client = self.service("teams")
        self.assertEqual(client.chats("teams-one", "missing"), [])
        self.assertIn("$top=50", self.transport.calls[-1][2])
        self.assertNotIn("messages", self.transport.calls[-1][2])

    def test_email_header_and_recipient_injection_is_rejected(self):
        client = self.service()
        for recipient in ("Friend", "Name <friend@example.net>", "a@example.net,b@example.net", "a@example.net\r\nBcc: b@example.net", "a@localhost", "a..b@example.net", "a@-example.net", "a@exämple.net", ["a@example.net"]):
            with self.subTest(recipient=recipient), self.assertRaises(messaging.MessagingError):
                client.prepare(dict(self.payload(), recipient=recipient))
        for subject in ("Subject\nBcc: other@example.net", "\x00", "\u202eHidden", "x" * 201):
            with self.assertRaises(messaging.MessagingError):
                client.prepare(dict(self.payload(), subject=subject))
        self.assertEqual(self.transport.calls, [])

    def test_unsupported_bulk_attachments_and_invalid_text_are_rejected(self):
        client = self.service()
        for key in ("attachments", "bcc", "cc", "recipients", "from", "html", "schedule"):
            with self.subTest(key=key), self.assertRaises(messaging.MessagingError):
                client.prepare(dict(self.payload(), **{key: "anything"}))
        for text in ("", "  ", None, 3, "x" * 8001, "text\x00", "\u202eHidden"):
            with self.assertRaises(messaging.MessagingError):
                client.prepare(dict(self.payload(), text=text))
        with self.assertRaises(messaging.MessagingError):
            client.prepare(dict(self.payload(), chat_id="chat"))

    def test_wrong_account_merged_readonly_and_malformed_chats_fail_closed(self):
        changes = ({"accountID": "other"}, {"merge": {"chatIDs": ["other"]}}, {"isReadOnly": True},
                   {"id": "../other"}, {"title": "bad\nlabel"}, {"type": "broadcast"})
        for change in changes:
            with self.subTest(change=change):
                client = self.service("beeper")
                client.chats("beeper-one")
                self.transport.chat.update(change)
                with self.assertRaises(messaging.MessagingError):
                    client.prepare(self.payload("beeper"))
                self.assertTrue(all(call[0] == "GET" for call in self.transport.calls))
        client = self.service("teams")
        self.transport.chat["members"] = "invalid"
        self.assertEqual(client.chats("teams-one"), [])

    def test_provider_message_limit_is_enforced(self):
        client = self.service("beeper")
        client.chats("beeper-one")
        self.transport.chat["capabilities"] = {"maxTextLength": 5}
        with self.assertRaisesRegex(messaging.MessagingError, "length limit"):
            client.prepare(self.payload("beeper"))

    def test_opaque_participant_ids_are_preserved_without_becoming_paths(self):
        client = self.service("teams")
        self.transport.chat["members"][0]["id"] = "opaque/member+identifier=="
        self.assertEqual(len(client.chats("teams-one")), 1)
        draft = client.prepare(self.payload("teams"))
        self.assertEqual(client.send(draft)["state"], "sent")
        self.assertFalse(any("opaque" in call[2] for call in self.transport.calls))
        draft = client.prepare(self.payload("teams"))
        self.transport.chat["members"][0]["id"] = "different/member=="
        with self.assertRaisesRegex(messaging.MessagingError, "details changed"):
            client.send(draft)

    def test_draft_tampering_forgery_and_other_service_are_rejected(self):
        draft = self.draft()
        original = deepcopy(draft)
        draft["text"] = "Changed after review"
        with self.assertRaises(messaging.MessagingError):
            self.client.send(draft)
        with self.assertRaises(messaging.MessagingError):
            self.client.send(original)
        other = messaging.MessagingService(self.auth, self.transport)
        with self.assertRaises(messaging.MessagingError):
            other.send(original)
        self.assertEqual(self.transport.calls, [])

    def test_expiry_discard_and_pending_bound(self):
        draft = self.draft()
        self.now = draft["expires_at"]
        with self.assertRaises(messaging.MessagingError):
            self.client.send(draft)
        draft = self.client.prepare(self.payload())
        self.assertTrue(self.client.discard(draft))
        self.assertFalse(self.client.discard(draft))
        draft = self.client.prepare(self.payload())
        self.client.discard_all()
        with self.assertRaises(messaging.MessagingError):
            self.client.send(draft)
        for _ in range(32):
            self.client.prepare(self.payload())
        with self.assertRaisesRegex(messaging.MessagingError, "Too many"):
            self.client.prepare(self.payload())

    def test_identity_and_chat_changes_require_new_approval(self):
        draft = self.draft()
        self.auth.account["address"] = "new@example.com"
        with self.assertRaisesRegex(messaging.MessagingError, "identity changed"):
            self.client.send(draft)
        self.assertEqual(self.transport.calls, [])
        draft = self.draft("beeper")
        self.transport.chat["title"] = "Different person"
        with self.assertRaisesRegex(messaging.MessagingError, "details changed"):
            self.client.send(draft)
        self.assertTrue(all(call[0] == "GET" for call in self.transport.calls))

    def test_cancellation_gate_runs_after_validation_before_post(self):
        draft = self.draft("teams")
        checked = []
        def before_send():
            self.assertEqual(self.transport.calls[-1][0], "GET")
            checked.append(True)
            return False
        with self.assertRaisesRegex(messaging.MessagingError, "cancelled"):
            self.client.send(draft, before_send=before_send)
        self.assertEqual(checked, [True])
        self.assertTrue(all(call[0] == "GET" for call in self.transport.calls))
        with self.assertRaises(messaging.MessagingError):
            self.client.send(draft)
        draft = self.draft()
        with self.assertRaisesRegex(RuntimeError, "generation changed"):
            self.client.send(draft, before_send=Mock(side_effect=RuntimeError("generation changed")))
        self.assertEqual(self.transport.calls, [])

    def test_concurrent_send_consumes_draft_exactly_once(self):
        draft = self.draft()
        entered, release = threading.Event(), threading.Event()
        results = []
        def gate():
            entered.set()
            self.assertTrue(release.wait(2))
        worker = threading.Thread(target=lambda: results.append(self.client.send(draft, before_send=gate)))
        worker.start()
        self.assertTrue(entered.wait(2))
        with self.assertRaises(messaging.MessagingError):
            self.client.send(draft)
        release.set()
        worker.join(2)
        self.assertFalse(worker.is_alive())
        self.assertEqual(len(self.transport.calls), 1)
        self.assertEqual(results[0]["state"], "sent")

    def test_post_errors_are_redacted_uncertain_and_never_retried(self):
        for error, expected in ((messaging.TransportError(True), "uncertain"), (messaging.TransportError(False), "failed")):
            draft = self.draft()
            self.transport.send_error = error
            receipt = self.client.send(draft)
            self.assertEqual(receipt["state"], expected)
            self.assertEqual(len(self.transport.calls), 1)
            with self.assertRaises(messaging.MessagingError):
                self.client.send(draft)
        for status, expected in ((500, "uncertain"), (408, "uncertain"), (409, "uncertain"), (401, "failed"), (429, "failed"), (302, "uncertain")):
            draft = self.draft()
            self.transport.send_response = status, {"error": "private-dummy-token"}
            receipt = self.client.send(draft)
            self.assertEqual(receipt["state"], expected)
            self.assertEqual(receipt["retry_safe"], expected == "failed")
            self.assertNotIn("private-dummy-token", json.dumps(receipt))
            self.assertEqual(len(self.transport.calls), 1)

    def test_malformed_success_or_changed_beeper_destination_is_uncertain(self):
        for provider, response in (("gmail", (200, {})), ("teams", (201, {"id": "bad\nvalue"})),
                                   ("beeper", (200, {"chatID": "other", "pendingMessageID": "id"}))):
            draft = self.draft(provider)
            self.transport.send_response = response
            receipt = self.client.send(draft)
            self.assertEqual(receipt["state"], "uncertain")
            self.assertFalse(receipt["retry_safe"])

    def test_auth_errors_never_expose_underlying_secret(self):
        client = self.service()
        with self.assertRaises(messaging.MessagingError) as caught:
            client.prepare(dict(self.payload(), account_id="missing"))
        self.assertNotIn("private-dummy-token", str(caught.exception))
        draft = client.prepare(self.payload())
        self.auth.access_token = Mock(return_value="bad\r\ncredential")
        gate = Mock()
        with self.assertRaises(messaging.MessagingError):
            client.send(draft, before_send=gate)
        gate.assert_not_called()
        self.assertEqual(self.transport.calls, [])
        draft = client.prepare(self.payload())
        self.auth.access_token = Mock(side_effect=RuntimeError("private-dummy-token"))
        with self.assertRaises(messaging.MessagingError) as caught:
            client.send(draft)
        self.assertNotIn("private-dummy-token", str(caught.exception))


class TransportTests(unittest.TestCase):
    def connection(self, status=200, chunks=None):
        connection = Mock()
        connection.getresponse.return_value.status = status
        connection.getresponse.return_value.read1.side_effect = chunks or [b'{"id":"sent"}', b'']
        return connection

    def test_fixed_tls_endpoint_and_bearer_header(self):
        connection = self.connection()
        with patch.object(messaging.http.client, "HTTPSConnection", return_value=connection) as factory:
            result = messaging.HttpTransport().request("POST", "gmail.googleapis.com", "/gmail/v1/users/me/messages/send", "dummy-token", {"raw": "example"})
        factory.assert_called_once_with("gmail.googleapis.com", timeout=12)
        self.assertEqual(connection.request.call_args.kwargs["headers"]["Authorization"], "Bearer dummy-token")
        self.assertEqual(result, (200, {"id": "sent"}))
        connection.close.assert_called_once()

    def test_beeper_uses_fixed_loopback_not_environment_proxy(self):
        connection = self.connection()
        with patch.object(messaging.http.client, "HTTPConnection", return_value=connection) as factory:
            messaging.HttpTransport().request("GET", "127.0.0.1:23373", "/v1/chats", "dummy-token")
        factory.assert_called_once_with("127.0.0.1", 23373, timeout=12)

    def test_unapproved_hosts_and_header_injection_are_rejected_before_connect(self):
        with patch.object(messaging.http.client, "HTTPSConnection") as factory:
            for host in ("evil.example", "localhost:23373", "graph.microsoft.com.evil.example", "127.0.0.1:80"):
                with self.assertRaises(messaging.MessagingError):
                    messaging.HttpTransport().request("GET", host, "/v1/chats", "dummy")
            for token in ("bad\r\nX: injected", "", "a" * 16385):
                with self.assertRaises(messaging.MessagingError):
                    messaging.HttpTransport().request("GET", "graph.microsoft.com", "/v1.0/me/chats", token)
            factory.assert_not_called()

    def test_redirect_is_not_followed_and_error_body_not_read(self):
        for status in (302, 401, 500):
            connection = self.connection(status)
            with patch.object(messaging.http.client, "HTTPSConnection", return_value=connection):
                result = messaging.HttpTransport().request("POST", "graph.microsoft.com", "/v1.0/me/sendMail", "dummy", {})
            self.assertEqual(result, (status, None))
            connection.getresponse.return_value.read1.assert_not_called()
            self.assertEqual(connection.request.call_count, 1)

    def test_oversized_invalid_or_timed_out_response_is_uncertain_after_post(self):
        for chunks in ([b'x' * (messaging.MAX_RESPONSE + 1)], [b'not json', b''], [b'[]', b'']):
            connection = self.connection(chunks=chunks)
            with patch.object(messaging.http.client, "HTTPSConnection", return_value=connection), self.assertRaises(messaging.TransportError) as caught:
                messaging.HttpTransport().request("POST", "graph.microsoft.com", "/v1.0/me/sendMail", "dummy", {})
            self.assertTrue(caught.exception.uncertain)
            self.assertNotIn("not json", str(caught.exception))
            connection.close.assert_called_once()
        connection = self.connection()
        connection.getresponse.side_effect = TimeoutError
        with patch.object(messaging.http.client, "HTTPSConnection", return_value=connection), self.assertRaises(messaging.TransportError) as caught:
            messaging.HttpTransport().request("POST", "graph.microsoft.com", "/v1.0/me/sendMail", "dummy", {})
        self.assertTrue(caught.exception.uncertain)

    def test_connection_failure_before_post_is_not_uncertain(self):
        connection = self.connection()
        connection.connect.side_effect = OSError("private internals")
        with patch.object(messaging.http.client, "HTTPSConnection", return_value=connection), self.assertRaises(messaging.TransportError) as caught:
            messaging.HttpTransport().request("POST", "graph.microsoft.com", "/v1.0/me/sendMail", "dummy", {})
        self.assertFalse(caught.exception.uncertain)
        self.assertNotIn("private internals", str(caught.exception))
        connection.request.assert_not_called()

    def test_elapsed_deadline_before_post_never_starts_request(self):
        connection = self.connection()
        with patch.object(messaging.http.client, "HTTPSConnection", return_value=connection), \
             patch.object(messaging.time, "monotonic", side_effect=[0, 13]), \
             self.assertRaises(messaging.TransportError) as caught:
            messaging.HttpTransport().request("POST", "graph.microsoft.com", "/v1.0/me/sendMail", "dummy", {})
        self.assertFalse(caught.exception.uncertain)
        connection.request.assert_not_called()


if __name__ == "__main__":
    unittest.main()
