import array
import builtins
import importlib.util
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock
import wave

import backend


class AssistantTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="jarvis-backend-test-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        for setting in ("STATE_DIR", "CONFIG_DIR", "RUNTIME_DIR"):
            directory = self.directory / setting.lower()
            directory.mkdir()
            self.patch(f"backend.{setting}", directory)
        self.patch("backend.atomic_json")
        self.patch("backend.radio_playback_active", return_value=False)
        self.assistant = backend.Assistant()
        self.assistant.state["voice_enabled"] = False

    def patch(self, target, *arguments, **keywords):
        patcher = mock.patch(target, *arguments, **keywords)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def add_exchange(self, question="A saved question", answer="A saved answer"):
        with mock.patch.object(self.assistant, "model_reply", return_value={"reply": answer, "actions": []}) as model_reply:
            with mock.patch("backend.available_actions", return_value="Supported desktop actions"):
                self.assistant.ask(self.assistant.generation, question)
        return model_reply

    def test_stale_update_cannot_overwrite_cancelled_state(self):
        generation = self.assistant.generation
        self.assistant.cancel()
        snapshot = self.assistant.snapshot()
        with self.assertRaises(backend.Cancelled):
            self.assistant.update(generation, phase="speaking", reply="Stale reply")
        self.assertEqual(self.assistant.snapshot(), snapshot)

    def test_stale_spawn_never_creates_a_process(self):
        popen = self.patch("backend.subprocess.Popen")
        generation = self.assistant.generation
        self.assistant.cancel()
        with self.assertRaises(backend.Cancelled):
            self.assistant.spawn(["unused"], generation)
        popen.assert_not_called()

    def test_worker_cancellation_does_not_restore_an_old_reply(self):
        thread = self.patch("backend.threading.Thread")

        def target(generation):
            self.assistant.update(generation, reply="Old reply")

        self.assistant.run(target)
        worker = thread.call_args.kwargs["target"]
        self.assistant.cancel()
        snapshot = self.assistant.snapshot()
        worker()
        self.assertEqual(self.assistant.snapshot(), snapshot)

    def test_worker_failure_after_cancellation_does_not_report_an_error(self):
        thread = self.patch("backend.threading.Thread")

        def target(generation):
            raise RuntimeError("An obsolete worker failed")

        self.assistant.run(target)
        worker = thread.call_args.kwargs["target"]
        self.assistant.cancel()
        worker()
        self.assertEqual(self.assistant.state["phase"], "idle")
        self.assertEqual(self.assistant.state["error"], "")

    def test_active_worker_failure_changes_state_to_error(self):
        thread = self.patch("backend.threading.Thread")

        def target(generation):
            raise RuntimeError("A useful error")

        self.assistant.run(target)
        thread.call_args.kwargs["target"]()
        self.assertEqual(self.assistant.state["phase"], "error")
        self.assertEqual(self.assistant.state["error"], "A useful error")

    def test_busy_phases_reject_a_second_request(self):
        thread = self.patch("backend.threading.Thread")
        for phase in ("listening", "transcribing", "thinking", "working", "speaking", "confirming"):
            with self.subTest(phase=phase):
                self.assistant.state["phase"] = phase
                with self.assertRaisesRegex(ValueError, "busy"):
                    self.assistant.request("ask", "A second question")
        thread.assert_not_called()

    def test_cancel_clears_pending_actions_and_terminates_active_processes(self):
        active_process = mock.Mock()
        self.assistant.processes.add(active_process)
        self.assistant.pending = [{"kind": "open_app", "value": "browser"}]
        self.assistant.pending_reply = "Opening the browser."
        self.assistant.state.update(phase="confirming", pending={"label": "Open browser"})
        finish_process = self.patch("backend.Assistant.finish_process")
        generation = self.assistant.generation
        self.assistant.cancel()
        self.assertEqual(self.assistant.generation, generation + 1)
        self.assertTrue(self.assistant.recording_stop.is_set())
        self.assertEqual(self.assistant.pending, [])
        self.assertEqual(self.assistant.pending_reply, "")
        self.assertIsNone(self.assistant.state["pending"])
        self.assertEqual(self.assistant.state["phase"], "idle")
        finish_process.assert_called_once_with(active_process)

    def test_cancelled_ask_does_not_append_stale_history(self):
        original_update = self.assistant.update
        generation = self.assistant.generation

        def cancel_after_initial_update(active_generation=None, **values):
            original_update(active_generation, **values)
            if values.get("transcript") == "Obsolete question":
                self.assistant.cancel()

        self.assistant.update = cancel_after_initial_update
        with self.assertRaises(backend.Cancelled):
            self.assistant.ask(generation, "Obsolete question")
        self.assertEqual(self.assistant.history, [])
        self.assertEqual(self.assistant.state["history"], [])

    def test_requested_action_waits_for_approval(self):
        actions = [{"kind": "open_app", "value": "browser"}]
        self.patch("backend.CONFIRM_ACTIONS", {"open_app"})
        self.patch("backend.available_actions", return_value="Supported desktop actions")
        self.patch("backend.validate_actions", return_value=actions)
        self.patch("backend.describe_actions", return_value="Open browser")
        self.patch("backend.Assistant.model_reply", return_value={"reply": "Ready.", "actions": actions})
        complete = self.patch("backend.Assistant.complete_actions")
        self.assistant.ask(self.assistant.generation, "Open the browser")
        self.assertEqual(self.assistant.state["phase"], "confirming")
        self.assertEqual(self.assistant.pending, actions)
        self.assertEqual(self.assistant.state["pending"]["actions"], actions)
        complete.assert_not_called()

    def test_approval_consumes_pending_action_only_once(self):
        thread = self.patch("backend.threading.Thread")
        actions = [{"kind": "open_app", "value": "browser"}]
        complete = self.patch("backend.Assistant.complete_actions")
        self.assistant.pending = actions
        self.assistant.pending_reply = "Ready."
        self.assistant.state["phase"] = "confirming"
        self.assistant.request("approve")
        thread.call_args.kwargs["target"]()
        complete.assert_called_once_with(self.assistant.generation, actions, "Ready.")
        self.assertEqual(self.assistant.pending, [])
        with self.assertRaisesRegex(ValueError, "No action"):
            self.assistant.request("approve")

    def test_rejection_cannot_execute_pending_actions(self):
        complete = self.patch("backend.Assistant.complete_actions")
        self.assistant.pending = [{"kind": "open_app", "value": "browser"}]
        self.assistant.state["phase"] = "confirming"
        self.assistant.request("reject")
        self.assertEqual(self.assistant.pending, [])
        self.assertEqual(self.assistant.state["phase"], "idle")
        self.assertEqual(self.assistant.state["reply"], "Action cancelled.")
        with self.assertRaisesRegex(ValueError, "No action"):
            self.assistant.request("approve")
        complete.assert_not_called()

    def test_stale_completion_cannot_execute_an_action(self):
        execute = self.patch("backend.execute_action")
        generation = self.assistant.generation
        self.assistant.cancel()
        with self.assertRaises(backend.Cancelled):
            self.assistant.complete_actions(generation, [{"kind": "open_app", "value": "browser"}], "Ready.")
        execute.assert_not_called()

    def test_stop_during_recording_preserves_request_generation(self):
        self.assistant.state["phase"] = "listening"
        generation = self.assistant.generation
        self.assistant.request("stop")
        self.assertTrue(self.assistant.recording_stop.is_set())
        self.assertEqual(self.assistant.generation, generation)
        self.assertEqual(self.assistant.state["phase"], "listening")

    def test_stop_outside_recording_cancels_the_request(self):
        self.assistant.state["phase"] = "thinking"
        generation = self.assistant.generation
        self.assistant.request("stop")
        self.assertEqual(self.assistant.generation, generation + 1)
        self.assertEqual(self.assistant.state["phase"], "idle")

    def mock_recording(self, on_last_chunk):
        self.patch("backend.shutil.which", return_value="/mock/pw-record")
        process = mock.Mock()
        process.poll.return_value = None
        self.patch("backend.Assistant.spawn", return_value=process)
        self.patch("backend.Assistant.finish_process")
        selector = self.patch("backend.selectors.DefaultSelector").return_value
        selector.select.return_value = [True]
        audio_chunk = array.array("h", [1500] * 1600).tobytes()
        read_count = 0

        def read_audio(*arguments):
            nonlocal read_count
            read_count += 1
            if read_count == 3:
                on_last_chunk()
            return audio_chunk

        self.patch("backend.os.read", side_effect=read_audio)
        speech = mock.Mock()
        self.patch("backend.Assistant.speech_runtime", return_value=speech)
        return speech

    def test_stop_after_speech_transcribes_captured_audio(self):
        speech = self.mock_recording(lambda: self.assistant.request("stop"))

        def transcribe(path):
            with wave.open(str(path), "rb") as recording:
                self.assertEqual(recording.getframerate(), 16000)
                self.assertEqual(recording.getnchannels(), 1)
                self.assertEqual(recording.getnframes(), 4800)
            return "What time is it"

        speech.transcribe.side_effect = transcribe
        ask = self.patch("backend.Assistant.ask")
        generation = self.assistant.generation
        self.assistant.listen(generation)
        speech.transcribe.assert_called_once()
        ask.assert_called_once_with(generation, "What time is it")

    def test_cancel_during_recording_does_not_transcribe(self):
        speech = self.mock_recording(self.assistant.cancel)
        ask = self.patch("backend.Assistant.ask")
        generation = self.assistant.generation
        with self.assertRaises(backend.Cancelled):
            self.assistant.listen(generation)
        speech.transcribe.assert_not_called()
        ask.assert_not_called()
        self.assertEqual(self.assistant.state["phase"], "idle")

    def test_invalid_questions_do_not_start_workers(self):
        thread = self.patch("backend.threading.Thread")
        for text in (None, 15, "", "  ", "x" * 12001):
            with self.subTest(text_type=type(text).__name__):
                with self.assertRaises(ValueError):
                    self.assistant.request("ask", text)
        thread.assert_not_called()

    def handle_request(self, raw):
        handler = object.__new__(backend.RequestHandler)
        handler.connection = mock.Mock()
        handler.rfile = io.BytesIO(raw)
        handler.wfile = io.BytesIO()
        handler.server = SimpleNamespace(assistant=self.assistant)
        handler.handle()
        return json.loads(handler.wfile.getvalue())

    def test_malformed_socket_requests_return_errors(self):
        cases = (b"not json\n", b"[]\n", b"{}\n", b'{"command":"ask","text":null}\n', b"x" * 65537)
        for raw in cases:
            with self.subTest(size=len(raw)):
                response = self.handle_request(raw)
                self.assertIn("request_error", response)
                self.assertEqual(self.assistant.state["phase"], "idle")

    def test_socket_status_returns_a_snapshot(self):
        response = self.handle_request(b'{"command":"status"}\n')
        self.assertEqual(response, self.assistant.snapshot())
        self.assertNotIn("request_error", response)

    def test_wake_recording_strips_direct_address_before_asking(self):
        speech = mock.Mock()
        self.patch("backend.Assistant.speech_runtime", return_value=speech)
        ask = self.patch("backend.Assistant.ask")
        generation = self.assistant.generation
        for transcript in ("Hey Jarvis, open the browser", "HEY JARVIS: open the browser", "Hey, Jarvis! open the browser"):
            with self.subTest(transcript=transcript):
                speech.transcribe.return_value = transcript
                ask.reset_mock()
                self.assistant.process_recording(generation, bytes(16000), from_wake=True)
                ask.assert_called_once_with(generation, "open the browser")

    def test_standalone_wake_phrase_returns_idle_without_reopening_microphone(self):
        speech = mock.Mock()
        speech.transcribe.return_value = "Hey Jarvis"
        self.patch("backend.Assistant.speech_runtime", return_value=speech)
        listen = self.patch("backend.Assistant.listen")
        ask = self.patch("backend.Assistant.ask")
        generation = self.assistant.generation
        self.assistant.process_recording(generation, bytes(16000), from_wake=True)
        listen.assert_not_called()
        ask.assert_not_called()
        self.assertEqual(self.assistant.state["phase"], "idle")
        self.assertEqual(self.assistant.state["title"], "No request heard")
        self.assertIn("Hey Jarvis", self.assistant.state["reply"])
        self.assertFalse(self.assistant.recording_stop.is_set())

    def test_streaming_wake_still_requires_independent_exact_address_confirmation(self):
        from wake import WakeEvidence
        speech = mock.Mock()
        self.patch("backend.Assistant.speech_runtime", return_value=speech)
        ask = self.patch("backend.Assistant.ask")
        evidence = WakeEvidence("hey", 0.0, 1.5, None, None, True)
        for transcript in ("", "A Jarvis open the browser", "hey javascript open the browser",
                           "jarvis open the browser", "say hey jarvis open the browser"):
            with self.subTest(transcript=transcript):
                speech.transcribe.return_value = transcript
                self.assistant.process_recording(self.assistant.generation, bytes(16000),
                                                 from_wake=True, wake_evidence=evidence)
                self.assertEqual(self.assistant.state["phase"], "idle")
                self.assertEqual(self.assistant.state["transcript"], "")
                ask.assert_not_called()
        speech.transcribe.return_value = "Hey Jarvis play some music"
        self.assistant.process_recording(self.assistant.generation, bytes(16000),
                                         from_wake=True, wake_evidence=evidence)
        ask.assert_called_once_with(self.assistant.generation, "play some music")

    def test_acoustically_verified_greeting_can_survive_second_pass_a_substitution(self):
        from wake import WakeEvidence
        speech = mock.Mock()
        speech.transcribe.return_value = "A Jarvis, what time is it"
        self.patch("backend.Assistant.speech_runtime", return_value=speech)
        ask = self.patch("backend.Assistant.ask")
        for greeting, confidence in (("hey", 0.55), ("a", 0.95)):
            evidence = WakeEvidence(greeting=greeting, phrase_start=0.1, phrase_end=0.9,
                                    greeting_confidence=confidence, name_confidence=1.0,
                                    acoustically_verified=True)
            with self.subTest(greeting=greeting):
                ask.reset_mock()
                self.assistant.process_recording(self.assistant.generation, bytes(16000),
                                                 from_wake=True, wake_evidence=evidence)
                ask.assert_called_once_with(self.assistant.generation, "what time is it")

    def test_exact_verified_prefix_allows_observed_second_pass_name_spelling(self):
        from wake import WakeEvidence
        speech = mock.Mock()
        self.patch("backend.Assistant.speech_runtime", return_value=speech)
        ask = self.patch("backend.Assistant.ask")
        evidence = WakeEvidence("hey", 0.0, 1.5, None, None, True, prefix_confirmed=True)
        for transcript in ("Hey Javas, set a timer for ten minutes", "HEY, JAVAS! set a timer for ten minutes"):
            with self.subTest(transcript=transcript):
                speech.transcribe.return_value = transcript
                ask.reset_mock()
                self.assistant.process_recording(self.assistant.generation, bytes(16000),
                                                 from_wake=True, wake_evidence=evidence)
                ask.assert_called_once_with(self.assistant.generation, "set a timer for ten minutes")

    def test_lexically_confirmed_wake_requires_exact_full_recording_address(self):
        from wake import WakeEvidence
        speech = mock.Mock()
        self.patch("backend.Assistant.speech_runtime", return_value=speech)
        ask = self.patch("backend.Assistant.ask")
        evidence = WakeEvidence("hey", 0.0, 1.5, None, None, False, lexical_prefix_confirmed=True)
        for transcript in ("", "Javas set a timer", "Jarvis set a timer", "Hey Javas set a timer",
                           "A Jarvis set a timer", "hey javascript set a timer",
                           "say hey jarvis set a timer", "hello jarvis set a timer"):
            with self.subTest(transcript=transcript):
                speech.transcribe.return_value = transcript
                self.assistant.process_recording(self.assistant.generation, bytes(16000),
                                                 from_wake=True, wake_evidence=evidence)
                self.assertEqual(self.assistant.state["phase"], "idle")
                self.assertEqual(self.assistant.state["transcript"], "")
                ask.assert_not_called()
        speech.transcribe.return_value = "Hey, Jarvis! set a timer"
        self.assistant.process_recording(self.assistant.generation, bytes(16000),
                                         from_wake=True, wake_evidence=evidence)
        ask.assert_called_once_with(self.assistant.generation, "set a timer")

    def test_lexically_confirmed_wake_is_discarded_when_transcription_is_cancelled(self):
        from wake import WakeEvidence
        speech = mock.Mock()
        self.patch("backend.Assistant.speech_runtime", return_value=speech)
        ask = self.patch("backend.Assistant.ask")
        evidence = WakeEvidence("hey", 0.0, 1.5, None, None, False, lexical_prefix_confirmed=True)

        def cancel_during_transcription(recording):
            self.assistant.cancel()
            return "Hey Jarvis set a timer"

        speech.transcribe.side_effect = cancel_during_transcription
        generation = self.assistant.generation
        with self.assertRaises(backend.Cancelled):
            self.assistant.process_recording(generation, bytes(16000), from_wake=True, wake_evidence=evidence)
        ask.assert_not_called()
        self.assertEqual(self.assistant.state["phase"], "idle")

    def test_name_spelling_recovery_requires_valid_independent_prefix_provenance(self):
        from wake import WakeEvidence
        speech = mock.Mock()
        speech.transcribe.return_value = "Hey Javas, set a timer"
        self.patch("backend.Assistant.speech_runtime", return_value=speech)
        ask = self.patch("backend.Assistant.ask")
        baseline = dict(greeting="hey", phrase_start=0.0, phrase_end=1.5, greeting_confidence=None,
                        name_confidence=None, acoustically_verified=True, prefix_confirmed=True)
        invalid = [None, SimpleNamespace(exact_prefix_confirmed=True), SimpleNamespace(allows_name_alias=True)]
        for changes in ({"prefix_confirmed": False}, {"prefix_confirmed": 1},
                        {"name_alias_confirmed": True}, {"name_alias_confirmed": 1},
                        {"lexical_prefix_confirmed": True}, {"lexical_prefix_confirmed": 1},
                        {"acoustically_verified": False}, {"acoustically_verified": 1},
                        {"greeting": "a"}, {"greeting_confidence": 1.0}, {"name_confidence": 1.0},
                        {"phrase_start": float("nan")}, {"phrase_start": True}, {"phrase_end": 0.0}):
            invalid.append(WakeEvidence(**(baseline | changes)))
        for evidence in invalid:
            with self.subTest(evidence=evidence):
                self.assistant.process_recording(self.assistant.generation, bytes(16000),
                                                 from_wake=True, wake_evidence=evidence)
                self.assertEqual(self.assistant.state["phase"], "idle")
                self.assertEqual(self.assistant.state["transcript"], "")
        ask.assert_not_called()

    def test_strong_acoustic_name_correction_survives_full_transcription(self):
        from wake import WakeEvidence
        speech = mock.Mock()
        self.patch("backend.Assistant.speech_runtime", return_value=speech)
        ask = self.patch("backend.Assistant.ask")
        evidence = WakeEvidence("hey", 0.0, 1.5, None, None, True, name_alias_confirmed=True)
        self.assertFalse(evidence.exact_prefix_confirmed)
        for name in ("Jarvis", "Javas"):
            with self.subTest(name=name):
                speech.transcribe.return_value = "Hey " + name + ", set a timer"
                ask.reset_mock()
                self.assistant.process_recording(self.assistant.generation, bytes(16000),
                                                 from_wake=True, wake_evidence=evidence)
                ask.assert_called_once_with(self.assistant.generation, "set a timer")

    def test_strong_acoustic_name_correction_requires_valid_provenance(self):
        from wake import WakeEvidence
        speech = mock.Mock()
        speech.transcribe.return_value = "Hey Javas, set a timer"
        self.patch("backend.Assistant.speech_runtime", return_value=speech)
        ask = self.patch("backend.Assistant.ask")
        baseline = dict(greeting="hey", phrase_start=0.0, phrase_end=1.5, greeting_confidence=None,
                        name_confidence=None, acoustically_verified=True, name_alias_confirmed=True)
        for changes in ({"name_alias_confirmed": False}, {"name_alias_confirmed": 1},
                        {"prefix_confirmed": True}, {"prefix_confirmed": 1},
                        {"lexical_prefix_confirmed": True}, {"lexical_prefix_confirmed": 1},
                        {"acoustically_verified": False}, {"acoustically_verified": 1},
                        {"greeting": "a"}, {"greeting_confidence": 1.0}, {"name_confidence": 1.0},
                        {"phrase_start": float("nan")}, {"phrase_start": True}, {"phrase_end": 0.0}):
            with self.subTest(changes=changes):
                evidence = WakeEvidence(**(baseline | changes))
                self.assistant.process_recording(self.assistant.generation, bytes(16000),
                                                 from_wake=True, wake_evidence=evidence)
                self.assertEqual(self.assistant.state["phase"], "idle")
                self.assertEqual(self.assistant.state["transcript"], "")
        ask.assert_not_called()

    def test_verified_prefix_never_authorizes_other_names_bare_commands_or_mentions(self):
        from wake import WakeEvidence
        speech = mock.Mock()
        self.patch("backend.Assistant.speech_runtime", return_value=speech)
        ask = self.patch("backend.Assistant.ask")
        for evidence in (WakeEvidence("hey", 0.0, 1.5, None, None, True, prefix_confirmed=True),
                         WakeEvidence("hey", 0.0, 1.5, None, None, True, name_alias_confirmed=True)):
            for transcript in ("set a timer", "Javas set a timer", "a javas set a timer",
                               "hey javascript set a timer", "hey java set a timer", "hey jarvey set a timer",
                               "tell me hey javas set a timer", "hello javas set a timer"):
                with self.subTest(transcript=transcript, evidence=evidence):
                    speech.transcribe.return_value = transcript
                    self.assistant.process_recording(self.assistant.generation, bytes(16000),
                                                     from_wake=True, wake_evidence=evidence)
                    self.assertEqual(self.assistant.state["phase"], "idle")
        ask.assert_not_called()

    def test_confirmed_prefix_name_recovery_cannot_survive_cancellation(self):
        from wake import WakeEvidence
        speech = mock.Mock()
        speech.transcribe.return_value = "Hey Javas set a timer"
        self.patch("backend.Assistant.speech_runtime", return_value=speech)
        ask = self.patch("backend.Assistant.ask")
        evidence = WakeEvidence("hey", 0.0, 1.5, None, None, True, prefix_confirmed=True)
        generation = self.assistant.generation
        self.assistant.cancel()
        with self.assertRaises(backend.Cancelled):
            self.assistant.process_recording(generation, bytes(16000), from_wake=True, wake_evidence=evidence)
        speech.transcribe.assert_not_called()
        ask.assert_not_called()

    def test_confirmed_prefix_name_recovery_rejects_cancellation_during_transcription(self):
        from wake import WakeEvidence
        speech = mock.Mock()

        def cancel_during_transcription(recording):
            self.assistant.cancel()
            return "Hey Javas set a timer"

        speech.transcribe.side_effect = cancel_during_transcription
        self.patch("backend.Assistant.speech_runtime", return_value=speech)
        ask = self.patch("backend.Assistant.ask")
        for evidence in (WakeEvidence("hey", 0.0, 1.5, None, None, True, prefix_confirmed=True),
                         WakeEvidence("hey", 0.0, 1.5, None, None, True, name_alias_confirmed=True)):
            with self.subTest(evidence=evidence):
                generation = self.assistant.generation
                speech.transcribe.reset_mock()
                with self.assertRaises(backend.Cancelled):
                    self.assistant.process_recording(generation, bytes(16000), from_wake=True, wake_evidence=evidence)
                speech.transcribe.assert_called_once()
        ask.assert_not_called()

    def test_greeting_substitution_needs_valid_acoustic_evidence(self):
        from wake import WakeEvidence
        speech = mock.Mock()
        speech.transcribe.return_value = "a jarvis open the browser"
        self.patch("backend.Assistant.speech_runtime", return_value=speech)
        ask = self.patch("backend.Assistant.ask")
        baseline = dict(greeting="hey", phrase_start=0.1, phrase_end=0.9,
                        greeting_confidence=0.6, name_confidence=1.0, acoustically_verified=True)
        invalid = [None, SimpleNamespace(allows_greeting_alias=True)]
        for changes in ({"acoustically_verified": False}, {"acoustically_verified": 1},
                        {"name_confidence": 0.89}, {"greeting_confidence": 0.49},
                        {"greeting": "a", "greeting_confidence": 0.79}, {"greeting": "hi"},
                        {"phrase_start": float("nan")}, {"phrase_end": 0.05}):
            invalid.append(WakeEvidence(**(baseline | changes)))
        for evidence in invalid:
            with self.subTest(evidence=evidence):
                self.assistant.process_recording(self.assistant.generation, bytes(16000),
                                                 from_wake=True, wake_evidence=evidence)
                self.assertEqual(self.assistant.state["phase"], "idle")
                self.assertEqual(self.assistant.state["transcript"], "")
        ask.assert_not_called()

    def test_acoustic_evidence_never_authorizes_bare_name_other_greetings_or_mentions(self):
        from wake import WakeEvidence
        speech = mock.Mock()
        self.patch("backend.Assistant.speech_runtime", return_value=speech)
        ask = self.patch("backend.Assistant.ask")
        evidence = WakeEvidence(greeting="a", phrase_start=0.1, phrase_end=0.9,
                                greeting_confidence=1.0, name_confidence=1.0, acoustically_verified=True)
        for transcript in ("jarvis open the browser", "hi jarvis", "hello jarvis", "okay jarvis",
                           "a javascript", "a jarvison", "tell me about a jarvis", "ajarvis"):
            with self.subTest(transcript=transcript):
                speech.transcribe.return_value = transcript
                self.assistant.process_recording(self.assistant.generation, bytes(16000),
                                                 from_wake=True, wake_evidence=evidence)
                self.assertEqual(self.assistant.state["phase"], "idle")
        ask.assert_not_called()

    def test_acoustic_wake_without_request_does_not_send_anything_to_ai(self):
        from wake import WakeEvidence
        speech = mock.Mock()
        speech.transcribe.return_value = "a jarvis"
        self.patch("backend.Assistant.speech_runtime", return_value=speech)
        ask = self.patch("backend.Assistant.ask")
        listen = self.patch("backend.Assistant.listen")
        evidence = WakeEvidence(greeting="a", phrase_start=0.1, phrase_end=0.9,
                                greeting_confidence=1.0, name_confidence=1.0, acoustically_verified=True)
        self.assistant.process_recording(self.assistant.generation, bytes(16000),
                                         from_wake=True, wake_evidence=evidence)
        self.assertEqual(self.assistant.state["title"], "No request heard")
        ask.assert_not_called()
        listen.assert_not_called()

    def test_acoustic_evidence_cannot_outlive_its_capture_generation(self):
        from wake import WakeEvidence
        speech = mock.Mock()
        speech.transcribe.return_value = "a jarvis open the browser"
        self.patch("backend.Assistant.speech_runtime", return_value=speech)
        ask = self.patch("backend.Assistant.ask")
        generation = self.assistant.generation
        evidence = WakeEvidence(greeting="a", phrase_start=0.1, phrase_end=0.9,
                                greeting_confidence=1.0, name_confidence=1.0, acoustically_verified=True)
        self.assistant.cancel()
        with self.assertRaises(backend.Cancelled):
            self.assistant.process_recording(generation, bytes(16000), from_wake=True, wake_evidence=evidence)
        speech.transcribe.assert_not_called()
        ask.assert_not_called()

    def test_finish_after_wake_phrase_never_clears_stop_or_starts_new_recording(self):
        speech = mock.Mock()
        speech.transcribe.return_value = "Hey Jarvis"
        self.patch("backend.Assistant.speech_runtime", return_value=speech)
        listen = self.patch("backend.Assistant.listen")
        ask = self.patch("backend.Assistant.ask")
        self.assistant.state["phase"] = "listening"
        self.assistant.request("stop")
        self.assistant.process_recording(self.assistant.generation, bytes(16000), from_wake=True)
        listen.assert_not_called()
        ask.assert_not_called()
        self.assertTrue(self.assistant.recording_stop.is_set())
        self.assertEqual(self.assistant.state["phase"], "idle")

    def test_unconfirmed_wake_transcript_silently_discards_background_words(self):
        speech = mock.Mock()
        speech.transcribe.return_value = "unrelated background words"
        self.patch("backend.Assistant.speech_runtime", return_value=speech)
        listen = self.patch("backend.Assistant.listen")
        ask = self.patch("backend.Assistant.ask")
        generation = self.assistant.generation
        self.assistant.process_recording(generation, bytes(16000), from_wake=True)
        listen.assert_not_called()
        ask.assert_not_called()
        self.assertEqual(self.assistant.state["phase"], "idle")
        self.assertEqual(self.assistant.state["transcript"], "")
        self.assertEqual(self.assistant.state["error"], "")
        self.assertGreater(self.assistant.wake_resume_at, 0)

    def test_ambient_mentions_and_empty_transcripts_never_start_followup_listening(self):
        speech = mock.Mock()
        self.patch("backend.Assistant.speech_runtime", return_value=speech)
        listen = self.patch("backend.Assistant.listen")
        ask = self.patch("backend.Assistant.ask")
        for transcript in (
            "", "I was talking about Jarvis open the browser", "javascript open the browser", "hello service",
            "Jarvis", "Jarvis open the browser", "Hello Jarvis", "Okay Jarvis", "OK Jarvis",
            "hey", "hey Jarvison", "tell me about hey jarvis", "heyjarvis",
        ):
            with self.subTest(transcript=transcript):
                speech.transcribe.return_value = transcript
                self.assistant.process_recording(self.assistant.generation, bytes(16000), from_wake=True)
                self.assertEqual(self.assistant.state["phase"], "idle")
        listen.assert_not_called()
        ask.assert_not_called()

    def test_manual_recording_does_not_require_a_wake_word(self):
        speech = mock.Mock()
        speech.transcribe.return_value = "explain JavaScript"
        self.patch("backend.Assistant.speech_runtime", return_value=speech)
        ask = self.patch("backend.Assistant.ask")
        self.assistant.process_recording(self.assistant.generation, bytes(16000))
        ask.assert_called_once_with(self.assistant.generation, "explain JavaScript")

    def test_cancel_sets_wake_cooldown_before_stopping_playback(self):
        self.patch("backend.time.monotonic", return_value=20)
        process = mock.Mock()
        self.assistant.processes.add(process)

        def finish_process(active_process):
            self.assertEqual(active_process, process)
            self.assertEqual(self.assistant.wake_resume_at, 21.2)

        self.patch("backend.Assistant.finish_process", side_effect=finish_process)
        self.assistant.cancel()

    def test_playback_completion_delays_wake_rearming(self):
        self.assistant.state["voice_enabled"] = True
        self.patch("backend.time.monotonic", return_value=20)
        self.patch("backend.Assistant.speech_runtime", return_value=mock.Mock())
        self.patch("backend.Assistant.spawn", return_value=mock.Mock(returncode=0))
        self.patch("backend.Assistant.finish_process")
        self.assistant.say(self.assistant.generation, "At your service.")
        self.assertEqual(self.assistant.wake_resume_at, 21.2)

    def test_failed_voice_output_still_delays_wake_rearming(self):
        self.assistant.state["voice_enabled"] = True
        self.patch("backend.time.monotonic", return_value=20)
        self.patch("backend.Assistant.speech_runtime", side_effect=RuntimeError("Audio unavailable"))
        self.assistant.say(self.assistant.generation, "At your service.")
        self.assertEqual(self.assistant.wake_resume_at, 21.2)

    def mock_interruptible_playback(self):
        self.assistant.state.update(voice_enabled=True, wake_enabled=True)
        runtime = self.patch("backend.Assistant.speech_runtime", return_value=mock.Mock()).return_value
        listener = self.patch("backend.SpeechInterruptListener").return_value
        process = mock.Mock(returncode=0)
        process.poll.return_value = None

        def spawn(*arguments, **options):
            self.assistant.processes.add(process)
            return process

        def finish(active_process):
            self.assistant.processes.discard(active_process)
            active_process.poll.return_value = 0

        self.patch("backend.Assistant.spawn", side_effect=spawn)
        self.patch("backend.Assistant.finish_process", side_effect=finish)
        return runtime, listener, process

    def test_voice_stop_cancels_only_current_playback_preserving_text_and_error(self):
        self.add_exchange()
        runtime, listener, process = self.mock_interruptible_playback()
        self.assistant.state["error"] = "Existing notice"
        before_history = list(self.assistant.history)
        before_reply = self.assistant.state["reply"]
        generation = self.assistant.generation
        accepted = []

        def start(should_continue, on_stop, *arguments):
            self.assertTrue(should_continue())
            accepted.extend([on_stop(), on_stop()])

        listener.start.side_effect = start
        with self.assertRaises(backend.Cancelled):
            self.assistant.say(generation, before_reply)
        self.assertEqual(accepted, [True, False])
        self.assertEqual(self.assistant.generation, generation + 1)
        self.assertEqual(self.assistant.state["phase"], "idle")
        self.assertEqual(self.assistant.state["reply"], before_reply)
        self.assertEqual(self.assistant.state["error"], "Existing notice")
        self.assertEqual(self.assistant.history, before_history)
        self.assertFalse(self.assistant.processes)
        listener.close.assert_called_once()

    def test_normal_playback_closes_interrupt_listener(self):
        runtime, listener, process = self.mock_interruptible_playback()
        self.assistant.say(self.assistant.generation, "An answer.")
        listener.start.assert_called_once()
        listener.close.assert_called_once()
        process.wait.assert_called_once_with(timeout=150)
        self.assertFalse(self.assistant.processes)

    def test_wake_disabled_does_not_prepare_or_start_interrupt_microphone(self):
        runtime, listener, process = self.mock_interruptible_playback()
        self.assistant.state["wake_enabled"] = False
        with mock.patch("backend.SpeechInterruptListener") as factory:
            self.assistant.say(self.assistant.generation, "An answer.")
        factory.assert_not_called()
        listener.start.assert_not_called()
        process.wait.assert_called_once()

    def test_disabling_wake_during_playback_disables_continuation_and_voice_stop(self):
        runtime, listener, process = self.mock_interruptible_playback()
        generation = self.assistant.generation

        def start(should_continue, on_stop, *arguments):
            self.assertTrue(should_continue())
            self.assistant.request("toggle-wake")
            self.assertFalse(should_continue())
            self.assertFalse(on_stop())

        listener.start.side_effect = start
        self.assistant.say(generation, "An answer.")
        self.assertEqual(self.assistant.generation, generation)
        process.wait.assert_called_once()

    def test_stale_voice_stop_cannot_cancel_a_newer_request(self):
        runtime, listener, process = self.mock_interruptible_playback()
        self.assistant.say(self.assistant.generation, "An answer.")
        should_continue, on_stop = listener.start.call_args.args[:2]
        self.assistant.cancel()
        self.assistant.state.update(phase="thinking", reply="A newer reply", error="A newer notice")
        snapshot = self.assistant.snapshot()
        self.assertFalse(should_continue())
        self.assertFalse(on_stop())
        self.assertEqual(self.assistant.snapshot(), snapshot)

    def test_finished_playback_callback_cannot_cancel(self):
        runtime, listener, process = self.mock_interruptible_playback()
        generation = self.assistant.generation
        self.assistant.say(generation, "An answer.")
        should_continue, on_stop = listener.start.call_args.args[:2]
        self.assertFalse(should_continue())
        self.assertFalse(on_stop())
        self.assertEqual(self.assistant.generation, generation)

    def test_voice_stop_requires_speaking_phase_and_owned_live_player(self):
        process = mock.Mock()
        process.poll.return_value = None
        self.assistant.state["wake_enabled"] = True
        generation = self.assistant.generation
        self.assistant.processes.add(process)
        for phase in ("idle", "thinking", "working", "confirming", "listening"):
            self.assistant.state["phase"] = phase
            self.assertFalse(self.assistant.cancel(expected_generation=generation, playback=process, preserve_error=True))
        self.assistant.state["phase"] = "speaking"
        process.poll.return_value = 0
        self.assertFalse(self.assistant.cancel(expected_generation=generation, playback=process, preserve_error=True))
        process.poll.return_value = None
        self.assistant.processes.clear()
        self.assertFalse(self.assistant.cancel(expected_generation=generation, playback=process, preserve_error=True))
        self.assertEqual(self.assistant.generation, generation)

    def test_interrupt_decoder_failure_does_not_suppress_voice_playback(self):
        runtime, listener, process = self.mock_interruptible_playback()
        self.assistant.state["error"] = "Existing notice"
        with mock.patch("backend.SpeechInterruptListener", side_effect=RuntimeError("No decoder")):
            self.assistant.say(self.assistant.generation, "An answer.")
        process.wait.assert_called_once()
        self.assertEqual(self.assistant.state["error"], "Existing notice")

    def test_interrupt_capture_failure_does_not_suppress_voice_playback(self):
        runtime, listener, process = self.mock_interruptible_playback()
        listener.start.side_effect = RuntimeError("No microphone")
        self.assistant.say(self.assistant.generation, "An answer.")
        process.wait.assert_called_once()
        self.assertGreaterEqual(listener.close.call_count, 1)
        self.assertEqual(self.assistant.state["error"], "")

    def test_playback_error_always_closes_interrupt_listener(self):
        runtime, listener, process = self.mock_interruptible_playback()
        process.returncode = 1
        self.assistant.say(self.assistant.generation, "An answer.")
        listener.close.assert_called_once()
        self.assertFalse(self.assistant.processes)
        self.assertIn("voice unavailable", self.assistant.state["error"])

    def test_playback_timeout_always_closes_interrupt_listener(self):
        runtime, listener, process = self.mock_interruptible_playback()
        process.wait.side_effect = backend.subprocess.TimeoutExpired("pw-play", 150)
        self.assistant.say(self.assistant.generation, "An answer.")
        listener.close.assert_called_once()
        self.assertFalse(self.assistant.processes)

    def test_cancel_during_playback_always_closes_interrupt_listener(self):
        runtime, listener, process = self.mock_interruptible_playback()
        process.wait.side_effect = lambda **options: self.assistant.cancel()
        with self.assertRaises(backend.Cancelled):
            self.assistant.say(self.assistant.generation, "An answer.")
        listener.close.assert_called_once()
        self.assertFalse(self.assistant.processes)

    def test_wake_loop_waits_for_playback_cooldown(self):
        self.assistant.state.update(wake_enabled=True, phase="idle")
        self.assistant.wake_resume_at = 21.2
        self.patch("backend.time.monotonic", return_value=21)
        self.assistant.shutdown_event = mock.Mock()
        self.assistant.shutdown_event.wait.side_effect = [False, True]
        listener = self.patch("wake.WakeListener")
        self.assistant.wake_loop()
        listener.assert_not_called()

    def test_wake_loop_resumes_after_playback_cooldown(self):
        self.assistant.state.update(wake_enabled=True, phase="idle")
        self.assistant.wake_resume_at = 21.2
        self.patch("backend.time.monotonic", side_effect=[21, 21, 21.3, 21.3])
        self.assistant.shutdown_event = mock.Mock()
        self.assistant.shutdown_event.wait.side_effect = [False, False, True]
        listener = self.patch("wake.WakeListener").return_value
        listener.capture.return_value = None
        self.patch("backend.Assistant.speech_runtime")
        self.assistant.wake_loop()
        listener.capture.assert_called_once()

    def test_wake_readiness_waits_for_first_audio_callback(self):
        self.assistant.state.update(wake_enabled=True, wake_listening=True, phase="idle")
        self.assistant.shutdown_event = mock.Mock()
        self.assistant.shutdown_event.wait.side_effect = [False, True]
        self.assistant.shutdown_event.is_set.return_value = False
        listener = self.patch("wake.WakeListener").return_value

        def load_runtime():
            self.assertFalse(self.assistant.state["wake_listening"])
            return mock.Mock()

        self.patch("backend.Assistant.speech_runtime", side_effect=load_runtime)

        def capture(should_continue, on_wake, *arguments, on_ready):
            self.assertFalse(self.assistant.state["wake_listening"])
            self.assertTrue(should_continue())
            self.assertTrue(on_ready())
            self.assertTrue(self.assistant.state["wake_listening"])
            self.assertTrue(on_wake())
            self.assertFalse(self.assistant.state["wake_listening"])
            return None

        listener.capture.side_effect = capture
        self.assistant.wake_loop()
        self.assertFalse(self.assistant.state["wake_listening"])

    def test_wake_startup_without_audio_never_publishes_ready(self):
        self.assistant.state.update(wake_enabled=True, phase="idle")
        self.assistant.shutdown_event = mock.Mock()
        self.assistant.shutdown_event.wait.side_effect = [False, True]
        self.assistant.shutdown_event.is_set.return_value = False
        listener = self.patch("wake.WakeListener").return_value
        self.patch("backend.Assistant.speech_runtime")

        def capture(*arguments, on_ready):
            self.assertFalse(self.assistant.state["wake_listening"])
            raise RuntimeError("No microphone audio")

        listener.capture.side_effect = capture
        self.assistant.wake_loop()
        self.assertFalse(self.assistant.state["wake_listening"])
        self.assertEqual(self.assistant.state["phase"], "error")

    def test_wake_readiness_rechecks_state_before_publishing(self):
        for reason in ("generation", "disabled", "active", "radio", "shutdown", "stop"):
            with self.subTest(reason=reason):
                self.assistant.state.update(wake_enabled=True, wake_listening=False, phase="idle", radio_playing=False)
                self.assistant.shutdown_event = mock.Mock()
                self.assistant.shutdown_event.wait.side_effect = [False, True]
                self.assistant.shutdown_event.is_set.return_value = False

                def capture(*arguments, on_ready):
                    if reason == "generation":
                        self.assistant.generation += 1
                    elif reason == "disabled":
                        self.assistant.state["wake_enabled"] = False
                    elif reason == "active":
                        self.assistant.state["phase"] = "thinking"
                    elif reason == "radio":
                        self.assistant.state["radio_playing"] = True
                    elif reason == "shutdown":
                        self.assistant.shutdown_event.is_set.return_value = True
                    else:
                        self.assistant.recording_stop.set()
                    self.assertFalse(on_ready())
                    self.assertFalse(self.assistant.state["wake_listening"])
                    return None

                with mock.patch("wake.WakeListener") as listener, mock.patch.object(self.assistant, "speech_runtime"):
                    listener.return_value.capture.side_effect = capture
                    self.assistant.wake_loop()
                    listener.return_value.capture.assert_called_once()
                self.assertFalse(self.assistant.state["wake_listening"])

    def test_radio_probe_is_cached_and_does_not_change_wake_preference(self):
        self.assistant.state.update(wake_enabled=True, wake_listening=True)
        clock = self.patch("backend.time.monotonic", return_value=10)
        probe = self.patch("backend.radio_playback_active", return_value=True)
        self.assertTrue(self.assistant.radio_is_active())
        self.assertTrue(self.assistant.radio_is_active())
        probe.assert_called_once()
        self.assertFalse(self.assistant.state["wake_listening"])
        self.assertTrue(self.assistant.state["wake_enabled"])
        clock.return_value = 11
        probe.return_value = False
        self.assertFalse(self.assistant.radio_is_active())
        self.assertEqual(self.assistant.wake_resume_at, 12.2)
        self.assertTrue(self.assistant.state["wake_enabled"])

    def test_wake_microphone_stays_off_during_radio_playback(self):
        self.assistant.state.update(wake_enabled=True, phase="idle")
        self.patch("backend.radio_playback_active", return_value=True)
        self.assistant.shutdown_event = mock.Mock()
        self.assistant.shutdown_event.wait.side_effect = [False, True]
        listener = self.patch("wake.WakeListener")
        self.assistant.wake_loop()
        listener.assert_not_called()
        self.assertTrue(self.assistant.state["radio_playing"])
        self.assertFalse(self.assistant.state["wake_listening"])

    def test_radio_start_interrupts_idle_wake_capture(self):
        self.assistant.state.update(wake_enabled=True, phase="idle")
        clock = self.patch("backend.time.monotonic", return_value=10)
        probe = self.patch("backend.radio_playback_active", return_value=False)
        self.assistant.shutdown_event = mock.Mock()
        self.assistant.shutdown_event.wait.side_effect = [False, True]
        self.assistant.shutdown_event.is_set.return_value = False
        listener = self.patch("wake.WakeListener").return_value
        self.patch("backend.Assistant.speech_runtime")

        def capture(should_continue, on_wake, *arguments, **options):
            self.assertTrue(should_continue())
            clock.return_value = 11
            probe.return_value = True
            self.assertFalse(should_continue())
            self.assertFalse(on_wake())
            return None

        listener.capture.side_effect = capture
        self.assistant.wake_loop()
        self.assertEqual(self.assistant.state["phase"], "idle")

    def test_manual_talk_is_still_available_while_radio_is_active(self):
        self.assistant.state.update(radio_playing=True, phase="idle")
        with mock.patch.object(self.assistant, "run") as worker:
            self.assistant.request("listen")
        worker.assert_called_once_with(self.assistant.listen)

    def test_idle_wake_capture_stops_when_a_request_becomes_active(self):
        self.assistant.state.update(wake_enabled=True, phase="idle")
        self.assistant.shutdown_event = mock.Mock()
        self.assistant.shutdown_event.wait.side_effect = [False, True]
        self.assistant.shutdown_event.is_set.return_value = False
        listener = self.patch("wake.WakeListener").return_value
        self.patch("backend.Assistant.speech_runtime")

        def capture(should_continue, *arguments, **options):
            self.assertTrue(should_continue())
            self.assistant.state["phase"] = "thinking"
            self.assertFalse(should_continue())
            return None

        listener.capture.side_effect = capture
        self.assistant.wake_loop()

    def test_wake_toggle_persists_both_preferences(self):
        self.assistant.state.update(wake_enabled=False, voice_enabled=True)
        self.assistant.request("toggle-wake")
        self.assertTrue(self.assistant.state["wake_enabled"])
        backend.atomic_json.assert_called_with(
            backend.STATE_DIR / "preferences.json",
            {"voice_enabled": True, "wake_enabled": True, "wake_sensitivity": 50, "preferred_name": "", "provider": "openai", "models": self.assistant.state["models"], "system_access_enabled": False, "system_access_mode": "approve"},
        )
        self.assistant.request("toggle-voice")
        backend.atomic_json.assert_called_with(
            backend.STATE_DIR / "preferences.json",
            {"voice_enabled": False, "wake_enabled": True, "wake_sensitivity": 50, "preferred_name": "", "provider": "openai", "models": self.assistant.state["models"], "system_access_enabled": False, "system_access_mode": "approve"},
        )

    def test_wake_enable_recovers_microphone_error_state(self):
        self.assistant.state.update(wake_enabled=False, phase="error", error="Microphone error")
        self.assistant.request("toggle-wake")
        self.assertEqual(self.assistant.state["phase"], "idle")
        self.assertEqual(self.assistant.state["error"], "")

    def test_wake_loop_never_starts_microphone_while_speaking(self):
        self.assistant.state.update(wake_enabled=True, phase="speaking")
        self.assistant.shutdown_event = mock.Mock()
        self.assistant.shutdown_event.wait.side_effect = [False, True]
        listener = self.patch("wake.WakeListener")
        self.assistant.wake_loop()
        listener.assert_not_called()

    def test_wake_loop_discards_audio_after_generation_changes(self):
        self.assistant.state.update(wake_enabled=True, phase="idle")
        self.assistant.shutdown_event = mock.Mock()
        self.assistant.shutdown_event.wait.side_effect = [False, True]
        self.assistant.shutdown_event.is_set.return_value = False
        listener = self.patch("wake.WakeListener").return_value
        self.patch("backend.Assistant.speech_runtime")
        process_recording = self.patch("backend.Assistant.process_recording")

        def capture(should_continue, on_wake, *arguments, **options):
            self.assertTrue(should_continue())
            self.assistant.cancel()
            self.assertFalse(should_continue())
            return bytes(16000)

        listener.capture.side_effect = capture
        self.assistant.wake_loop()
        process_recording.assert_not_called()
        self.assertEqual(self.assistant.state["phase"], "idle")

    def test_disabling_wake_stops_idle_capture(self):
        self.assistant.state.update(wake_enabled=True, phase="idle")
        self.assistant.shutdown_event = mock.Mock()
        self.assistant.shutdown_event.wait.side_effect = [False, True]
        self.assistant.shutdown_event.is_set.return_value = False
        listener = self.patch("wake.WakeListener").return_value
        self.patch("backend.Assistant.speech_runtime")

        def capture(should_continue, on_wake, *arguments, **options):
            self.assertTrue(should_continue())
            self.assistant.request("toggle-wake")
            self.assertFalse(should_continue())
            return None

        listener.capture.side_effect = capture
        self.assistant.wake_loop()
        self.assertFalse(self.assistant.state["wake_listening"])

    def test_provider_selection_rejects_unknown_values_without_state_changes(self):
        snapshot = self.assistant.snapshot()
        for provider in (None, [], {}, "", "OpenAI", "unknown", "google;echo"):
            with self.subTest(provider=provider):
                with self.assertRaises(ValueError):
                    self.assistant.request("set-provider", provider)
                self.assertEqual(self.assistant.snapshot(), snapshot)

    def test_busy_provider_change_is_rejected(self):
        for phase in ("listening", "thinking", "speaking", "confirming"):
            with self.subTest(phase=phase):
                self.assistant.state["phase"] = phase
                with self.assertRaisesRegex(ValueError, "current request"):
                    self.assistant.request("set-provider", "google")
                self.assertEqual(self.assistant.state["provider_id"], "openai")

    def test_provider_change_clears_previous_conversation_and_persists_selection(self):
        history = [{"role": "user", "content": "Previous provider conversation"}]
        self.assistant.history = list(history)
        self.assistant.state.update(history=history, transcript="Previous question", reply="Previous answer")
        self.assistant.state["accounts"] = {"google": {"authenticated": True}}
        generation = self.assistant.generation
        self.assistant.request("set-provider", "google")
        self.assertEqual(self.assistant.generation, generation + 1)
        self.assertTrue(self.assistant.recording_stop.is_set())
        self.assertEqual(self.assistant.history, [])
        self.assertEqual(self.assistant.state["history"], [])
        self.assertEqual(self.assistant.state["transcript"], "")
        self.assertEqual(self.assistant.state["reply"], "")
        self.assertEqual(self.assistant.state["provider_id"], "google")
        self.assertTrue(self.assistant.state["api_configured"])
        self.assertEqual(backend.atomic_json.call_args.args[1]["provider"], "google")

    def test_startup_does_not_restore_other_provider_history(self):
        (backend.STATE_DIR / "preferences.json").write_text(json.dumps({"provider": "google"}))
        (backend.STATE_DIR / "status.json").write_text(json.dumps({
            "provider_id": "openai", "history": [{"role": "user", "content": "Private earlier question"}],
        }))
        restored = backend.Assistant()
        self.assertEqual(restored.state["provider_id"], "google")
        self.assertEqual(restored.history, [])
        self.assertEqual(restored.state["transcript"], "")

    def test_model_setting_validates_names_before_mutation(self):
        snapshot = self.assistant.snapshot()
        for model in (None, [], {}, 42, "-unsafe", "model name", "model\nnext", "$(command)", "x" * 121):
            with self.subTest(model=model):
                with self.assertRaises(ValueError):
                    self.assistant.request("set-model", model)
                self.assertEqual(self.assistant.snapshot(), snapshot)

    def test_model_change_while_busy_is_rejected(self):
        self.assistant.state["phase"] = "thinking"
        old_model = self.assistant.state["model"]
        with self.assertRaisesRegex(ValueError, "current request"):
            self.assistant.request("set-model", "alternate-model")
        self.assertEqual(self.assistant.state["model"], old_model)

    def test_model_settings_are_per_provider_and_preserve_current_history(self):
        history = [{"role": "user", "content": "Keep this conversation"}]
        self.assistant.history = list(history)
        self.assistant.state["history"] = list(history)
        self.assistant.memory.append("user", "Keep this conversation")
        self.assistant.request("set-model", "openai/test-model:latest")
        self.assertEqual(self.assistant.history, history)
        self.assertEqual(self.assistant.state["history"], history)
        self.assertEqual(self.assistant.state["model"], "openai/test-model:latest")
        self.assistant.request("set-provider", "google")
        self.assistant.request("set-model", "gemini-test-model")
        self.assistant.request("set-provider", "openai")
        self.assertEqual(self.assistant.state["model"], "openai/test-model:latest")
        self.assertEqual(self.assistant.state["models"]["google"], "gemini-test-model")
        persisted = backend.atomic_json.call_args.args[1]
        self.assertEqual(persisted["models"]["openai"], "openai/test-model:latest")
        self.assertEqual(persisted["models"]["google"], "gemini-test-model")

    def test_empty_model_selects_provider_default(self):
        self.assistant.request("set-model", "alternate-model")
        self.assistant.request("set-model", "")
        self.assertEqual(self.assistant.state["model"], "")
        self.assertEqual(self.assistant.state["models"]["openai"], "")

    def test_model_change_recovers_error_state_for_wake_listening(self):
        self.assistant.state.update(phase="error", error="Unavailable model", wake_enabled=True)
        self.assistant.request("set-model", "working-model")
        self.assertEqual(self.assistant.state["phase"], "idle")
        self.assertEqual(self.assistant.state["error"], "")
        self.assertTrue(self.assistant.state["wake_enabled"])

    def test_startup_restores_per_provider_models(self):
        models = {"openai": "custom-openai", "google": "custom-gemini", "claude": "custom-claude"}
        (backend.STATE_DIR / "preferences.json").write_text(json.dumps({"provider": "google", "models": models}))
        restored = backend.Assistant()
        self.assertEqual(restored.state["models"], models)
        self.assertEqual(restored.state["model"], "custom-gemini")

    def test_new_chat_archives_messages_and_open_restores_them(self):
        self.add_exchange()
        original_id = self.assistant.state["conversation_id"]
        original_history = list(self.assistant.state["history"])
        generation = self.assistant.generation
        self.assistant.request("new-chat")
        self.assertNotEqual(self.assistant.state["conversation_id"], original_id)
        self.assertEqual(self.assistant.generation, generation + 1)
        self.assertTrue(self.assistant.recording_stop.is_set())
        self.assertEqual(self.assistant.history, [])
        self.assertEqual(self.assistant.state["history"], [])
        self.assertEqual(self.assistant.state["transcript"], "")
        self.assertEqual(self.assistant.state["reply"], "")
        summaries = {session["id"]: session for session in self.assistant.state["conversations"]}
        self.assertEqual(summaries[original_id]["message_count"], 2)
        self.assertFalse(summaries[original_id]["active"])
        self.assistant.request("open-conversation", original_id)
        self.assertEqual(self.assistant.state["conversation_id"], original_id)
        self.assertEqual(self.assistant.history, original_history)
        self.assertEqual(self.assistant.state["history"], original_history)
        self.assertEqual(self.assistant.state["transcript"], "A saved question")
        self.assertEqual(self.assistant.state["reply"], "A saved answer")

    def test_conversation_switch_rejects_busy_phases_without_mutation(self):
        identifier = self.assistant.state["conversation_id"]
        for phase in ("listening", "transcribing", "thinking", "working", "speaking", "confirming"):
            for command in ("new-chat", "open-conversation"):
                with self.subTest(phase=phase, command=command):
                    self.assistant.state["phase"] = phase
                    snapshot = self.assistant.snapshot()
                    with self.assertRaisesRegex(ValueError, "current request"):
                        self.assistant.request(command, identifier)
                    self.assertEqual(self.assistant.snapshot(), snapshot)
                    self.assertEqual(self.assistant.memory.active_session()["id"], identifier)

    def test_invalid_and_unknown_conversation_ids_do_not_change_sessions(self):
        self.add_exchange()
        snapshot = self.assistant.snapshot()
        generation = self.assistant.generation
        for identifier in (None, [], {}, 42, "", "ABCDEF123456", "a" * 11, "a" * 13, "../state.json", "000000000000"):
            with self.subTest(identifier=identifier):
                with self.assertRaises(ValueError):
                    self.assistant.request("open-conversation", identifier)
                self.assertEqual(self.assistant.snapshot(), snapshot)
                self.assertEqual(self.assistant.generation, generation)

    def test_open_conversation_restores_its_provider_model_and_account_state(self):
        self.assistant.request("set-model", "saved-openai-model")
        self.add_exchange("OpenAI question", "OpenAI answer")
        original_id = self.assistant.state["conversation_id"]
        self.assistant.request("set-provider", "google")
        self.assistant.request("set-model", "saved-gemini-model")
        self.add_exchange("Google question", "Google answer")
        google_id = self.assistant.state["conversation_id"]
        self.assistant.state["accounts"] = {"openai": {"authenticated": True}}
        self.assistant.request("open-conversation", original_id)
        self.assertEqual(self.assistant.state["provider_id"], "openai")
        self.assertEqual(self.assistant.config["provider"], "openai")
        self.assertEqual(self.assistant.state["model"], "saved-openai-model")
        self.assertTrue(self.assistant.state["api_configured"])
        self.assertEqual(self.assistant.state["reply"], "OpenAI answer")
        self.assertEqual(self.assistant.state["models"]["google"], "saved-gemini-model")
        persisted = backend.atomic_json.call_args.args[1]
        self.assertEqual(persisted["provider"], "openai")
        self.assertEqual(persisted["models"]["openai"], "saved-openai-model")
        self.assistant.request("open-conversation", google_id)
        self.assertEqual(self.assistant.state["provider_id"], "google")
        self.assertEqual(self.assistant.state["model"], "saved-gemini-model")
        self.assertEqual(self.assistant.state["reply"], "Google answer")
        self.assertNotIn("OpenAI question", str(self.assistant.state["history"]))

    def test_model_change_updates_active_session_without_archiving_or_erasing_it(self):
        self.add_exchange()
        original = self.assistant.memory.active_session()
        self.assistant.request("set-model", "updated-model")
        current = self.assistant.memory.active_session()
        self.assertEqual(current["id"], original["id"])
        self.assertEqual(current["messages"], original["messages"])
        self.assertEqual(current["model"], "updated-model")
        self.assertEqual(len(self.assistant.state["conversations"]), 1)
        self.assertEqual(self.assistant.state["conversations"][0]["model"], "updated-model")

    def test_clear_erases_only_active_messages_without_an_archived_copy(self):
        self.add_exchange("Keep archived question", "Keep archived answer")
        archived_id = self.assistant.state["conversation_id"]
        self.assistant.request("new-chat")
        self.add_exchange("Erase active question", "Erase active answer")
        current_id = self.assistant.state["conversation_id"]
        self.assistant.request("clear")
        self.assertEqual(self.assistant.state["conversation_id"], current_id)
        self.assertEqual(self.assistant.state["conversation_message_count"], 0)
        self.assertEqual(self.assistant.memory.active_session()["messages"], [])
        summaries = {session["id"]: session for session in self.assistant.state["conversations"]}
        self.assertEqual(set(summaries), {archived_id, current_id})
        self.assertEqual(summaries[current_id]["message_count"], 0)
        self.assertEqual(summaries[archived_id]["message_count"], 2)
        self.assistant.request("open-conversation", archived_id)
        self.assertEqual(self.assistant.state["reply"], "Keep archived answer")
        self.assistant.request("open-conversation", current_id)
        self.assertEqual(self.assistant.state["history"], [])
        self.assertEqual(self.assistant.state["reply"], "")

    def test_ui_history_and_store_outlive_bounded_model_context(self):
        for number in range(26):
            model_reply = self.add_exchange(f"Question {number}", f"Answer {number}")
        session = self.assistant.memory.active_session()
        self.assertEqual(len(session["messages"]), 52)
        self.assertEqual(self.assistant.state["conversation_message_count"], 52)
        self.assertEqual(self.assistant.state["history"], session["messages"][-50:])
        self.assertEqual(self.assistant.history, session["messages"][-12:])
        prompt = model_reply.call_args.args[1]
        context = json.loads(prompt.split("\n\nConversation: ", 1)[1].split("\n\nLatest user request: ", 1)[0])
        self.assertEqual(context, session["messages"][-14:-2])
        self.assertEqual(len(context), 12)
        self.assistant.request("new-chat")
        self.assistant.request("open-conversation", session["id"])
        self.assertEqual(self.assistant.history, session["messages"][-12:])
        self.assertEqual(self.assistant.state["history"], session["messages"][-50:])

    def test_restart_restores_active_saved_conversation_without_status_file(self):
        self.add_exchange()
        original_id = self.assistant.state["conversation_id"]
        self.assertFalse((backend.STATE_DIR / "status.json").exists())
        restored = backend.Assistant()
        self.assertEqual(restored.state["conversation_id"], original_id)
        self.assertEqual(restored.state["history"], self.assistant.state["history"])
        self.assertEqual(restored.state["reply"], "A saved answer")

    def test_account_refresh_is_single_flight_and_uses_current_provider(self):
        thread = self.patch("backend.threading.Thread")
        list_accounts = self.patch("backend.providers.list_accounts", return_value={
            "openai": {"authenticated": False}, "google": {"authenticated": True},
        })
        self.assistant.request("accounts")
        self.assistant.request("accounts")
        thread.assert_called_once()
        self.assertTrue(self.assistant.accounts_refreshing)
        self.assistant.request("set-provider", "google")
        thread.call_args.kwargs["target"]()
        list_accounts.assert_called_once_with()
        self.assertTrue(self.assistant.state["api_configured"])
        self.assertEqual(self.assistant.state["provider_id"], "google")
        self.assertFalse(self.assistant.accounts_refreshing)

    def test_account_refresh_failure_releases_single_flight_flag(self):
        thread = self.patch("backend.threading.Thread")
        self.patch("backend.providers.list_accounts", side_effect=RuntimeError("Sensitive diagnostic"))
        self.assistant.refresh_accounts()
        thread.call_args.kwargs["target"]()
        self.assertFalse(self.assistant.accounts_refreshing)
        self.assertIn("Could not refresh", self.assistant.state["auth_notice"])
        self.assertNotIn("Sensitive diagnostic", self.assistant.state["auth_notice"])

    def test_login_opens_owned_terminal_flow_without_switching_provider(self):
        self.patch("backend.providers.login_argv", return_value=["gemini"])
        self.patch("backend.shutil.which", return_value="/mock/kitty")
        process = self.patch("backend.subprocess.Popen").return_value
        process.wait.return_value = 0
        thread = self.patch("backend.threading.Thread")
        refresh = self.patch("backend.Assistant.refresh_accounts")
        self.assistant.request("login", "google")
        command = backend.subprocess.Popen.call_args.args[0]
        self.assertEqual(command[0], "/mock/kitty")
        self.assertEqual(command[-3:], [backend.sys.executable, str(backend.PLUGIN_DIR / "auth_login.py"), "google"])
        self.assertNotIn("shell", backend.subprocess.Popen.call_args.kwargs)
        self.assertTrue(backend.subprocess.Popen.call_args.kwargs["start_new_session"])
        self.assertEqual(self.assistant.state["provider_id"], "openai")
        self.assertIs(self.assistant.login_process, process)
        thread.call_args.kwargs["target"]()
        refresh.assert_called_once_with()
        self.assertIsNone(self.assistant.login_process)

    def test_existing_login_window_prevents_duplicate_launch(self):
        self.patch("backend.providers.login_argv", return_value=["codex", "login"])
        self.patch("backend.shutil.which", return_value="/mock/kitty")
        popen = self.patch("backend.subprocess.Popen")
        existing = mock.Mock()
        existing.poll.return_value = None
        self.assistant.login_process = existing
        with self.assertRaisesRegex(ValueError, "existing sign-in"):
            self.assistant.request("login", "openai")
        popen.assert_not_called()

    def model_process(self, stdout=b'{"reply":"An answer","actions":[]}', stderr=b"", returncode=0):
        request = {
            "argv": ["mock-provider", "request"], "cwd": str(backend.RUNTIME_DIR),
            "env": {"PROVIDER_TEST": "1"}, "stdin": b"Encoded prompt",
        }
        build = self.patch("backend.providers.build_request", return_value=request)
        parsed = {"reply": "An answer", "actions": []}
        parse = self.patch("backend.providers.parse_response", return_value=parsed)
        self.patch("backend.providers.extract_usage", return_value=None)
        process = mock.Mock()
        process.returncode = returncode

        def spawn(command, generation, **options):
            options["stdout"].write(stdout)
            options["stderr"].write(stderr)
            return process

        self.patch("backend.Assistant.spawn", side_effect=spawn)
        finish = self.patch("backend.Assistant.finish_process")
        return process, build, parse, finish

    def test_model_reply_routes_selected_provider_and_model_through_adapter(self):
        self.assistant.request("set-provider", "google")
        self.assistant.request("set-model", "gemini-test-model")
        process, build, parse, finish = self.model_process()
        result = self.assistant.model_reply(self.assistant.generation, "A question")
        self.assertEqual(build.call_args.args[:2], ("google", "A question"))
        self.assertEqual(build.call_args.kwargs["model"], "gemini-test-model")
        process.communicate.assert_called_once_with(b"Encoded prompt", timeout=150)
        self.assertEqual(parse.call_args.args[:2], ("google", '{"reply":"An answer","actions":[]}'))
        self.assertEqual(result, {"reply": "An answer", "actions": []})
        finish.assert_called_once_with(process)

    def test_known_signed_out_provider_fails_before_starting_cli(self):
        self.assistant.state["accounts"] = {"openai": {"authenticated": False, "configured": False}}
        process, build, parse, finish = self.model_process()
        with self.assertRaisesRegex(RuntimeError, "settings and sign in"):
            self.assistant.model_reply(self.assistant.generation, "A question")
        build.assert_not_called()
        process.communicate.assert_not_called()
        parse.assert_not_called()
        finish.assert_not_called()

    def test_configured_provider_with_unknown_auth_status_can_answer(self):
        self.assistant.state["accounts"] = {"openai": {"authenticated": None, "configured": True}}
        process, build, parse, finish = self.model_process()
        result = self.assistant.model_reply(self.assistant.generation, "A question")
        self.assertEqual(result["reply"], "An answer")
        build.assert_called_once()
        parse.assert_called_once()
        finish.assert_called_once_with(process)

    def test_model_cli_error_uses_provider_error_mapping_and_cleans_up(self):
        process, build, parse, finish = self.model_process(stdout=b"Provider output", stderr=b"Login needed", returncode=1)
        error_message = self.patch("backend.providers.error_message", return_value="Sign in again.")
        with self.assertRaisesRegex(RuntimeError, "Sign in again"):
            self.assistant.model_reply(self.assistant.generation, "A question")
        error_message.assert_called_once_with("openai", "Login neededProvider output")
        parse.assert_not_called()
        finish.assert_called_once_with(process)

    def test_model_timeout_cleans_up_and_reports_selected_provider(self):
        self.assistant.request("set-provider", "claude")
        process, build, parse, finish = self.model_process()
        process.communicate.side_effect = backend.subprocess.TimeoutExpired("mock-provider", 150)
        with self.assertRaisesRegex(RuntimeError, "Claude.*too long"):
            self.assistant.model_reply(self.assistant.generation, "A question")
        parse.assert_not_called()
        finish.assert_called_once_with(process)

    def test_cancelled_model_request_never_parses_stale_output(self):
        process, build, parse, finish = self.model_process()
        process.communicate.side_effect = lambda *arguments, **options: self.assistant.cancel()
        generation = self.assistant.generation
        with self.assertRaises(backend.Cancelled):
            self.assistant.model_reply(generation, "A question")
        parse.assert_not_called()
        finish.assert_called_once_with(process)

    def test_model_stdout_size_limit_rejects_oversized_output(self):
        process, build, parse, finish = self.model_process(stdout=b"x" * 1048577)
        with self.assertRaisesRegex(RuntimeError, "too much output"):
            self.assistant.model_reply(self.assistant.generation, "A question")
        parse.assert_not_called()
        finish.assert_called_once_with(process)

    def test_completed_request_records_actual_usage_without_inventing_quotas(self):
        self.model_process(stdout=b"Provider usage response")
        backend.providers.extract_usage.return_value = {
            "input_tokens": 123, "output_tokens": 25, "cached_tokens": 100,
            "total_tokens": 148, "cost_usd": 0.004,
        }
        self.patch("backend.time.monotonic", side_effect=[100.0, 102.5])
        self.assistant.model_reply(self.assistant.generation, "A question")
        backend.providers.extract_usage.assert_called_once_with("openai", "Provider usage response")
        usage = self.assistant.state["usage"]
        self.assertEqual(usage, self.assistant.memory.usage_stats())
        for scope in (usage["total"], usage["today"], usage["providers"]["openai"]):
            self.assertEqual(scope["requests"], 1)
            self.assertEqual(scope["successful"], 1)
            self.assertEqual(scope["failed"], 0)
            self.assertEqual(scope["duration_seconds"], 2.5)
            self.assertEqual(scope["input_tokens"], 123)
            self.assertEqual(scope["output_tokens"], 25)
            self.assertEqual(scope["cached_tokens"], 100)
            self.assertEqual(scope["total_tokens"], 148)
            self.assertEqual(scope["token_reports"], 1)
            self.assertEqual(scope["cost_usd"], 0.004)
            self.assertEqual(scope["cost_reports"], 1)
            self.assertNotIn("quota", scope)
            self.assertNotIn("remaining", scope)
        self.assertEqual(usage["providers"]["google"]["requests"], 0)

    def test_unreported_usage_stays_unknown_across_conversation_changes_and_restart(self):
        self.model_process()
        self.assistant.model_reply(self.assistant.generation, "A question")
        total = self.assistant.state["usage"]["total"]
        self.assertEqual(total["requests"], 1)
        self.assertEqual(total["token_reports"], 0)
        self.assertEqual(total["cost_reports"], 0)
        for field in ("input_tokens", "output_tokens", "cached_tokens", "total_tokens", "cost_usd"):
            self.assertIsNone(total[field])
        self.assistant.request("new-chat")
        self.assistant.request("set-provider", "google")
        self.assistant.request("clear")
        self.assertEqual(self.assistant.state["usage"]["total"], total)
        restored = backend.Assistant()
        self.assertEqual(restored.state["usage"]["total"], total)

    def test_auth_and_spawn_failures_do_not_count_a_provider_request(self):
        process, build, parse, finish = self.model_process()
        self.assistant.state["accounts"] = {"openai": {"authenticated": False, "configured": False}}
        with self.assertRaises(RuntimeError):
            self.assistant.model_reply(self.assistant.generation, "A question")
        self.assertEqual(self.assistant.state["usage"]["total"]["requests"], 0)
        self.assistant.state["accounts"] = {}
        backend.Assistant.spawn.side_effect = OSError("Cannot start provider")
        with self.assertRaises(OSError):
            self.assistant.model_reply(self.assistant.generation, "A question")
        self.assertEqual(self.assistant.state["usage"]["total"]["requests"], 0)
        backend.providers.extract_usage.assert_not_called()
        finish.assert_not_called()

    def test_failed_request_and_timeout_are_counted_for_their_provider(self):
        process, build, parse, finish = self.model_process(returncode=1)
        self.patch("backend.providers.error_message", return_value="Provider failed")
        with self.assertRaisesRegex(RuntimeError, "Provider failed"):
            self.assistant.model_reply(self.assistant.generation, "A question")
        self.assistant.request("set-provider", "claude")
        process.communicate.side_effect = backend.subprocess.TimeoutExpired("mock-provider", 150)
        with self.assertRaisesRegex(RuntimeError, "too long"):
            self.assistant.model_reply(self.assistant.generation, "A question")
        usage = self.assistant.state["usage"]
        self.assertEqual(usage["total"]["requests"], 2)
        self.assertEqual(usage["total"]["failed"], 2)
        self.assertEqual(usage["total"]["successful"], 0)
        self.assertEqual(usage["providers"]["openai"]["failed"], 1)
        self.assertEqual(usage["providers"]["claude"]["failed"], 1)

    def test_cancelled_request_updates_usage_without_touching_new_conversation(self):
        process, build, parse, finish = self.model_process()
        self.assistant.state["phase"] = "thinking"

        def cancel_and_change(*arguments, **options):
            self.assistant.cancel()
            self.assistant.request("new-chat")

        process.communicate.side_effect = cancel_and_change
        old_identifier = self.assistant.state["conversation_id"]
        with self.assertRaises(backend.Cancelled):
            self.assistant.model_reply(self.assistant.generation, "A question")
        self.assertNotEqual(self.assistant.state["conversation_id"], old_identifier)
        self.assertEqual(self.assistant.state["phase"], "idle")
        self.assertEqual(self.assistant.state["error"], "")
        self.assertEqual(self.assistant.state["history"], [])
        self.assertEqual(self.assistant.state["usage"]["total"]["requests"], 1)
        self.assertEqual(self.assistant.state["usage"]["total"]["failed"], 1)
        parse.assert_not_called()
        finish.assert_called_once_with(process)

    def test_lightweight_client_does_not_require_provider_adapters(self):
        original_import = builtins.__import__

        def without_providers(name, globals=None, locals=None, fromlist=(), level=0):
            if name == "providers":
                raise ModuleNotFoundError("No module named 'providers'")
            return original_import(name, globals, locals, fromlist, level)

        specification = importlib.util.spec_from_file_location("jarvis_backend_without_providers", backend.__file__)
        isolated_backend = importlib.util.module_from_spec(specification)
        connection = mock.Mock()
        connection.makefile.return_value = io.BytesIO(b'{"phase":"idle"}\n')
        with mock.patch("builtins.__import__", side_effect=without_providers):
            specification.loader.exec_module(isolated_backend)
            with mock.patch.object(isolated_backend.socket, "socket", return_value=connection):
                response = isolated_backend.client("status")
        self.assertEqual(response, {"phase": "idle"})
        connection.sendall.assert_called_once_with(b'{"command": "status", "text": ""}\n')
        connection.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
