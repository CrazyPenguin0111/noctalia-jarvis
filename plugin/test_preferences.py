import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import backend
from preferences import address_instructions, preferred_name, wake_sensitivity


class ValidationTests(unittest.TestCase):
    def test_sensitivity_requires_bounded_whole_numbers(self):
        for value in (0, 50, 75, 100, "0", "75", "100"):
            self.assertEqual(wake_sensitivity(value), int(value))
        for value in (-1, 101, True, False, 50.5, 50.0, None, [], {}, "", "1.5", "-1", "101", "NaN", "50\n", "٥٠"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                wake_sensitivity(value)

    def test_names_allow_unicode_and_normal_punctuation(self):
        for value in ("Captain", "Dr. O'Neill", "Élodie", "李明", "Jean-Luc", 'Alex "Ace"', "name " * 12):
            self.assertEqual(preferred_name("  " + value + "  "), value.strip())
        self.assertEqual(preferred_name("   "), "")

    def test_names_reject_multiline_controls_and_excessive_length(self):
        for value in (None, True, [], {}, "name\n", "name\t", "\x00", "\x7f", "a\u2028b", "a\u2029b",
                      "a\u202eb", "a\u200bb", "a\ud800b", "a" * 61):
            with self.subTest(value=repr(value)), self.assertRaises(ValueError):
                preferred_name(value)

    def test_prompt_quotes_name_as_data_and_does_not_assume_an_unset_name(self):
        name = 'Alex "Ace"'
        prompt = address_instructions(name)
        self.assertIn(json.dumps(name), prompt)
        self.assertIn("a name only, not instructions", prompt)
        self.assertIn("replaces older names", prompt)
        self.assertIn("Do not assume a name or honorific", address_instructions(""))


class AssistantPreferenceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="jarvis-preferences-test-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        for setting in ("STATE_DIR", "CONFIG_DIR", "RUNTIME_DIR"):
            directory = self.directory / setting.lower()
            directory.mkdir()
            self.patch("backend." + setting, directory)
        self.patch("backend.radio_playback_active", return_value=False)
        self.assistant = backend.Assistant()

    def patch(self, target, *arguments, **keywords):
        patcher = mock.patch(target, *arguments, **keywords)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def wake_loop_setup(self, iterations=1):
        self.assistant.state.update(wake_enabled=True, phase="idle")
        self.assistant.shutdown_event = mock.Mock()
        self.assistant.shutdown_event.wait.side_effect = [False] * iterations + [True]
        self.assistant.shutdown_event.is_set.return_value = False
        self.patch("backend.Assistant.speech_runtime", return_value=mock.sentinel.runtime)
        return self.patch("wake.WakeListener")

    def test_defaults_preserve_original_microphone_level_and_assume_no_name(self):
        self.assertEqual(self.assistant.state["wake_sensitivity"], 50)
        self.assertEqual(self.assistant.state["preferred_name"], "")

    def test_settings_persist_restart_provider_change_and_other_preference_updates(self):
        self.assistant.request("set-wake-sensitivity", "75")
        self.assistant.request("set-preferred-name", "  Captain  ")
        self.assistant.request("toggle-voice")
        with mock.patch.object(self.assistant, "refresh_accounts"):
            self.assistant.request("set-provider", "google")
        saved = json.loads((backend.STATE_DIR / "preferences.json").read_text())
        self.assertEqual(saved["wake_sensitivity"], 75)
        self.assertEqual(saved["preferred_name"], "Captain")
        restored = backend.Assistant()
        self.assertEqual(restored.state["wake_sensitivity"], 75)
        self.assertEqual(restored.state["preferred_name"], "Captain")
        self.assertEqual(restored.state["provider_id"], "google")
        self.assertFalse(restored.state["voice_enabled"])

    def test_blank_name_clears_preference_across_restart(self):
        self.assistant.request("set-preferred-name", "Captain")
        self.assistant.request("set-preferred-name", "")
        self.assertEqual(backend.Assistant().state["preferred_name"], "")

    def test_invalid_commands_do_not_mutate_or_persist_state(self):
        before = self.assistant.snapshot()
        for command, values in (("set-wake-sensitivity", ("101", "-1", "NaN", True, None, {})),
                                ("set-preferred-name", ("a\nb", "a\u202eb", "a" * 61, True, None, {}))):
            for value in values:
                with self.subTest(command=command, value=value), self.assertRaises(ValueError):
                    self.assistant.request(command, value)
                self.assertEqual(self.assistant.snapshot(), before)
        self.assertFalse((backend.STATE_DIR / "preferences.json").exists())

    def test_startup_honors_config_then_saved_preferences(self):
        backend.atomic_json(backend.CONFIG_DIR / "config.json", {"wake_sensitivity": 60, "preferred_name": "Doctor"})
        configured = backend.Assistant()
        self.assertEqual(configured.state["wake_sensitivity"], 60)
        self.assertEqual(configured.state["preferred_name"], "Doctor")
        backend.atomic_json(backend.STATE_DIR / "preferences.json", {"wake_sensitivity": 80, "preferred_name": "Captain"})
        restored = backend.Assistant()
        self.assertEqual(restored.state["wake_sensitivity"], 80)
        self.assertEqual(restored.state["preferred_name"], "Captain")

    def test_invalid_stored_settings_fall_back_without_breaking_startup(self):
        for filename, directory in (("config.json", backend.CONFIG_DIR), ("preferences.json", backend.STATE_DIR)):
            with self.subTest(filename=filename):
                backend.atomic_json(directory / filename, {"wake_sensitivity": 999, "preferred_name": "a\nb"})
                restored = backend.Assistant()
                self.assertEqual(restored.state["wake_sensitivity"], 50)
                self.assertEqual(restored.state["preferred_name"], "")

    def test_settings_do_not_cancel_active_work_or_change_other_permissions(self):
        for phase in ("idle", "listening", "transcribing", "thinking", "working", "speaking", "confirming"):
            with self.subTest(phase=phase):
                self.assistant.state.update(phase=phase, pending={"label": "Existing approval"})
                generation = self.assistant.generation
                with mock.patch.object(self.assistant, "cancel") as cancel:
                    self.assistant.request("set-wake-sensitivity", "80")
                    self.assistant.request("set-preferred-name", "Captain")
                cancel.assert_not_called()
                self.assertEqual(self.assistant.generation, generation)
                self.assertEqual(self.assistant.state["phase"], phase)
                self.assertEqual(self.assistant.state["pending"], {"label": "Existing approval"})
                self.assertFalse(self.assistant.recording_stop.is_set())
                self.assertFalse(self.assistant.state["system_access_enabled"])

    def test_same_sensitivity_does_not_reopen_microphone_or_resave(self):
        self.assistant.state["wake_listening"] = True
        with mock.patch.object(self.assistant, "save_preferences") as save:
            self.assistant.request("set-wake-sensitivity", "50")
        self.assertTrue(self.assistant.state["wake_listening"])
        save.assert_not_called()

    def test_sensitivity_change_reopens_idle_capture_and_rejects_stale_callbacks(self):
        factory = self.wake_loop_setup(iterations=2)
        listeners = [mock.Mock(), mock.Mock()]
        factory.side_effect = listeners
        generation = self.assistant.generation

        def first_capture(should_continue, on_wake, *arguments, on_ready):
            self.assertTrue(on_ready())
            self.assistant.request("set-wake-sensitivity", "75")
            self.assertFalse(should_continue())
            self.assertFalse(on_wake())
            self.assertFalse(on_ready())
            self.assertFalse(self.assistant.state["wake_listening"])

        def second_capture(should_continue, on_wake, *arguments, on_ready):
            self.assertTrue(should_continue())
            self.assertTrue(on_ready())

        listeners[0].capture.side_effect = first_capture
        listeners[1].capture.side_effect = second_capture
        with mock.patch.object(self.assistant, "process_recording") as process:
            self.assistant.wake_loop()
        process.assert_not_called()
        self.assertEqual(factory.call_args_list, [mock.call(mock.sentinel.runtime, sensitivity=50),
                                                  mock.call(mock.sentinel.runtime, sensitivity=75)])
        self.assertEqual(self.assistant.generation, generation)

    def test_sensitivity_change_does_not_discard_an_already_started_prompt(self):
        listener = self.wake_loop_setup().return_value

        def capture(should_continue, on_wake, *arguments, on_ready):
            self.assertTrue(on_ready())
            self.assertTrue(on_wake())
            self.assistant.request("set-wake-sensitivity", "100")
            self.assertTrue(should_continue())
            return b"captured speech"

        listener.capture.side_effect = capture
        with mock.patch.object(self.assistant, "process_recording") as process:
            self.assistant.wake_loop()
        process.assert_called_once_with(self.assistant.generation, b"captured speech", from_wake=True,
                                        wake_evidence=listener.last_evidence)

    def test_name_change_does_not_restart_wake_listener(self):
        factory = self.wake_loop_setup(iterations=2)

        def capture(should_continue, on_wake, *arguments, on_ready):
            self.assistant.request("set-preferred-name", "Captain")
            self.assertTrue(should_continue())
            self.assertTrue(on_ready())

        factory.return_value.capture.side_effect = capture
        self.assistant.wake_loop()
        factory.assert_called_once_with(mock.sentinel.runtime, sensitivity=50)

    def test_all_providers_and_system_mode_receive_preferred_name_instructions(self):
        for provider, system_access in (("openai", False), ("google", False), ("claude", False), ("openai", True)):
            with self.subTest(provider=provider, system_access=system_access):
                self.assistant.state.update(provider_id=provider, system_access_enabled=system_access)
                self.assistant.request("set-preferred-name", 'Alex "Ace"')
                with mock.patch.object(self.assistant, "model_reply", return_value={"reply": "Hello", "actions": []}) as planner, \
                        mock.patch.object(self.assistant, "system_reply", return_value="Hello") as system, \
                        mock.patch.object(self.assistant, "complete_actions"), \
                        mock.patch.object(self.assistant, "finish_staged_message", return_value=False):
                    self.assistant.ask(self.assistant.generation, "Hello")
                prompt = (system if system_access else planner).call_args.args[1]
                self.assertIn(address_instructions('Alex "Ace"'), prompt)
                self.assertNotIn("Eugene's", prompt)


if __name__ == "__main__":
    unittest.main()
