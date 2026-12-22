import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import memory


class ConversationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.store = memory.ConversationStore(self.directory)

    def reload(self, **kwargs):
        return memory.ConversationStore(self.directory, **kwargs)

    def test_private_permissions_and_persistent_active_session(self):
        session = self.store.append("user", "Hello JARVIS")
        self.assertRegex(session["id"], r"^[a-f0-9]{12}$")
        self.assertEqual(self.store.directory.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.store.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.reload().active_session(), session)
        self.assertEqual(list(self.store.directory.glob(".state-*")), [])

    def test_legacy_history_is_migrated_only_once(self):
        with tempfile.TemporaryDirectory() as directory:
            legacy = [{"role": "system", "content": "Ignored"}, {"role": "user", "content": "Old question"}, {"role": "assistant", "content": "Old answer"}]
            store = memory.ConversationStore(directory, legacy, "google", "flash")
            self.assertEqual(store.active_session()["messages"], legacy[1:])
            self.assertEqual(store.active_session()["title"], "Old question")
            store.clear_active()
            restored = memory.ConversationStore(directory, legacy)
            self.assertEqual(restored.active_session()["messages"], [])
            self.assertEqual(restored.active_session()["provider"], "google")

    def test_new_open_and_set_model_preserve_session_metadata(self):
        original = self.store.append("user", "First topic")
        newer = self.store.new("claude", "sonnet")
        self.assertNotEqual(newer["id"], original["id"])
        self.store.append("user", "Second topic")
        self.assertEqual(self.store.set_model("opus")["model"], "opus")
        self.assertEqual(self.store.open(original["id"]), original)
        summaries = self.store.summaries()
        self.assertEqual(sum(summary["active"] for summary in summaries), 1)
        self.assertEqual(summaries[0]["message_count"], 1)
        self.assertEqual(self.reload().active_session()["id"], original["id"])

    def test_clear_active_erases_messages_without_an_archive_copy(self):
        original = self.store.append("user", "PRIVATE PHRASE")
        self.store.append("assistant", "PRIVATE ANSWER")
        cleared = self.store.clear_active()
        self.assertEqual(cleared["id"], original["id"])
        self.assertEqual(cleared["messages"], [])
        self.assertEqual(len(self.store.summaries()), 1)
        self.assertNotIn("PRIVATE", self.store.path.read_text())

    def test_messages_content_and_titles_are_bounded(self):
        session = self.store.append("user", "word " * 3000)
        self.assertEqual(len(session["messages"][0]["content"]), 12000)
        self.assertLessEqual(len(session["title"]), 90)
        first_title = session["title"]
        for index in range(105):
            self.store.append("assistant", str(index))
        session = self.store.active_session()
        self.assertEqual(len(session["messages"]), 100)
        self.assertEqual(session["messages"][0]["content"], "5")
        self.assertEqual(session["title"], first_title)

    def test_sessions_are_bounded_and_active_retained(self):
        original = self.store.active_session()["id"]
        for index in range(52):
            newest = self.store.new("openai", "gpt-" + str(index))
        self.assertEqual(len(self.store.summaries()), 50)
        self.assertEqual(self.store.active_session()["id"], newest["id"])
        with self.assertRaises(ValueError):
            self.store.open(original)

    def test_returned_values_are_copies(self):
        self.store.append("user", "Keep me")
        session = self.store.active_session()
        session["messages"].clear()
        self.store.summaries()[0]["title"] = "Changed"
        self.store.usage_stats()["total"]["requests"] = 500
        self.assertEqual(self.store.active_session()["messages"][0]["content"], "Keep me")
        self.assertEqual(self.store.usage_stats()["total"]["requests"], 0)

    def test_invalid_identifiers_models_roles_and_providers_rejected(self):
        for identifier in ("../state", "x" * 12, None, "a" * 12):
            with self.subTest(identifier=identifier), self.assertRaises(ValueError):
                self.store.open(identifier)
        for model in (None, "--tools", "$(x)", "model name", "a" * 121):
            with self.subTest(model=model), self.assertRaises(ValueError):
                self.store.set_model(model)
        for role, content in (("system", "x"), ("user", " "), ("assistant", None)):
            with self.assertRaises(ValueError):
                self.store.append(role, content)
        with self.assertRaises(ValueError):
            self.store.new("other")

    def test_corrupt_file_is_preserved(self):
        self.store.path.write_text("not json")
        with self.assertRaisesRegex(RuntimeError, "preserved"):
            self.reload()
        self.assertEqual(self.store.path.read_text(), "not json")

    def test_symlink_storage_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "target"
            target.mkdir()
            (Path(directory) / "memory").symlink_to(target, target_is_directory=True)
            with self.assertRaises(RuntimeError):
                memory.ConversationStore(directory)

    def test_atomic_failure_preserves_original_and_cleans_temporary(self):
        before = self.store.path.read_bytes()
        with patch.object(memory.os, "replace", side_effect=OSError("unavailable")):
            with self.assertRaises(OSError):
                self.store.append("user", "Not saved")
        self.assertEqual(self.store.path.read_bytes(), before)
        self.assertEqual(list(self.store.directory.glob(".state-*")), [])

    def test_existing_empty_store_does_not_remigrate_legacy(self):
        data = json.loads(self.store.path.read_text())
        data["sessions"] = []
        self.store.path.write_text(json.dumps(data))
        restored = self.reload(legacy_history=[{"role": "user", "content": "Old content"}])
        self.assertEqual(restored.active_session()["messages"], [])


class UsageTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.store = memory.ConversationStore(self.directory)

    def test_unknown_tokens_and_cost_are_not_fabricated(self):
        statistics = self.store.record_request("openai", "", False, 1.5)
        for scope in (statistics["total"], statistics["today"], statistics["providers"]["openai"]):
            self.assertEqual(scope["requests"], 1)
            self.assertEqual(scope["failed"], 1)
            self.assertEqual(scope["successful"], 0)
            self.assertEqual(scope["duration_seconds"], 1.5)
            self.assertEqual(scope["token_reports"], 0)
            self.assertIsNone(scope["total_tokens"])
            self.assertIsNone(scope["cost_usd"])

    def test_reported_counts_aggregate_without_double_counting_cache(self):
        usage = {"input_tokens": 100, "output_tokens": 10, "cached_tokens": 60, "total_tokens": 110, "cost_usd": 0.02}
        self.store.record_request("claude", "sonnet", True, 2, usage)
        self.store.record_request("openai", "", True, 3, {"input_tokens": 30, "output_tokens": 0, "total_tokens": 30})
        total = self.store.usage_stats()["total"]
        self.assertEqual(total["requests"], 2)
        self.assertEqual(total["successful"], 2)
        self.assertEqual(total["input_tokens"], 130)
        self.assertEqual(total["output_tokens"], 10)
        self.assertEqual(total["cached_tokens"], 60)
        self.assertEqual(total["total_tokens"], 140)
        self.assertEqual(total["token_reports"], 2)
        self.assertEqual(total["cost_reports"], 1)
        self.assertEqual(total["cost_usd"], 0.02)
        restored = memory.ConversationStore(self.directory)
        self.assertEqual(restored.usage_stats()["total"], total)

    def test_zero_is_reported_and_partial_metrics_stay_unknown(self):
        total = self.store.record_request("google", "", True, 0, {"output_tokens": 0, "cost_usd": 0})["total"]
        self.assertEqual(total["output_tokens"], 0)
        self.assertEqual(total["cost_usd"], 0)
        self.assertIsNone(total["input_tokens"])
        self.assertIsNone(total["total_tokens"])
        self.assertEqual(total["token_reports"], 1)
        self.assertEqual(total["cost_reports"], 1)

    def test_bad_numeric_reports_are_ignored(self):
        for value in (True, -1, "5", float("nan"), float("inf"), 10 ** 1000):
            usage = {field: value for field in memory.TOKEN_FIELDS}
            usage["cost_usd"] = value
            self.store.record_request("openai", "", False, 0, usage)
        total = self.store.usage_stats()["total"]
        self.assertEqual(total["requests"], 6)
        self.assertEqual(total["token_reports"], 0)
        self.assertEqual(total["cost_reports"], 0)
        self.assertIsNone(total["total_tokens"])

    def test_day_rollover_occurs_on_read_and_keeps_lifetime_totals(self):
        self.store.record_request("openai", "", True, 1, {"total_tokens": 25})
        with patch.object(memory, "date") as date_mock:
            date_mock.today.return_value.isoformat.return_value = "2099-01-01"
            statistics = self.store.usage_stats()
        self.assertEqual(statistics["today"]["date"], "2099-01-01")
        self.assertEqual(statistics["day"], "2099-01-01")
        self.assertEqual(statistics["today"]["requests"], 0)
        self.assertIsNone(statistics["today"]["total_tokens"])
        self.assertEqual(statistics["total"]["total_tokens"], 25)
        self.assertEqual(statistics["providers"]["openai"]["total_tokens"], 25)

    def test_invalid_request_metadata_is_rejected(self):
        for duration in (-1, None, True, float("nan"), float("inf")):
            with self.subTest(duration=duration), self.assertRaises(ValueError):
                self.store.record_request("openai", "", True, duration)
        with self.assertRaises(ValueError):
            self.store.record_request("openai", "", "yes", 1)

    def test_parallel_requests_are_not_lost(self):
        def record():
            for index in range(5):
                self.store.record_request("openai", "", True, 1, {"total_tokens": index})
        threads = [threading.Thread(target=record) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(self.store.usage_stats()["total"]["requests"], 20)
        self.assertEqual(self.store.usage_stats()["total"]["total_tokens"], 40)


if __name__ == "__main__":
    unittest.main()
