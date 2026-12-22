import array
from dataclasses import FrozenInstanceError, replace
import json
import math
from pathlib import Path
import threading
import unittest
from unittest import mock
import wave

from wake import RawQuietBoundary, WakeEvidence, WakeListener, WakeWordDetector, amplify_pcm, input_gain, prefix_score_threshold
from wake_acoustic import AcousticWakeVerifier, FRAME_SAMPLES, SAMPLE_RATE, ScoreWindow


class WakeWordDetectorTests(unittest.TestCase):
    def recognizer(self, text="hey jarvis", confidence=0.99, start=0.1, end=0.7):
        recognizer = mock.Mock()
        recognizer.AcceptWaveform.return_value = True
        words = [{"word": token, "conf": confidence, "start": start + 0.1, "end": end} for token in text.split()]
        if words:
            words[0].update(start=start, end=start + 0.1)
        recognizer.Result.return_value = json.dumps({"text": text, "result": words})
        return recognizer

    def segment(self, text, start, confidence=0.99):
        return json.dumps({"text": text, "result": [
            {"word": token, "conf": confidence, "start": start + index * 0.3,
             "end": start + (index + 1) * 0.3}
            for index, token in enumerate(text.split())
        ]})

    def test_partial_keyword_never_triggers(self):
        recognizer = mock.Mock()
        recognizer.AcceptWaveform.return_value = False
        recognizer.PartialResult.return_value = json.dumps({"partial": "hey jarvis"})
        detector = WakeWordDetector(recognizer)
        for attempt in range(10):
            self.assertFalse(detector.accept_audio(b"\x01\x00"))
        recognizer.PartialResult.assert_not_called()
        recognizer.Result.assert_not_called()

    def test_confident_final_keyword_is_detected_once_with_timing(self):
        recognizer = self.recognizer()
        detector = WakeWordDetector(recognizer)
        self.assertTrue(detector.accept_audio(b"\x01\x00"))
        self.assertFalse(detector.accept_audio(b"\x01\x00"))
        self.assertEqual((detector.keyword_start, detector.keyword_end), (0.1, 0.7))
        recognizer.PartialResult.assert_not_called()
        recognizer.Result.assert_called_once()

    def test_exact_wake_phrase_and_immediate_commands_are_supported(self):
        for text in ("hey jarvis", "hey jarvis open the browser", "HEY JARVIS"):
            with self.subTest(text=text):
                self.assertTrue(WakeWordDetector(self.recognizer(text)).accept_audio(b"\x01\x00"))

    def test_name_alone_and_other_greetings_never_activate(self):
        for text in ("jarvis", "jarvis open the browser", "hello jarvis", "okay jarvis", "ok jarvis", "heyjarvis"):
            for confidence in (0.50, 0.89, 0.99, 1.0):
                with self.subTest(text=text, confidence=confidence):
                    self.assertFalse(WakeWordDetector(self.recognizer(text, confidence=confidence)).accept_audio(b"\x01\x00"))

    def test_wake_phrase_requires_both_words_at_balanced_confidence_threshold(self):
        for text in ("hey jarvis", "hey jarvis open the browser"):
            for confidence in (0.0, 0.35502, 0.799999, 0.80, 0.851921, 0.90, 1.0):
                with self.subTest(text=text, confidence=confidence):
                    self.assertEqual(WakeWordDetector(self.recognizer(text, confidence=confidence)).accept_audio(b"\x01\x00"), confidence >= 0.80)

    def test_near_words_and_ambient_mentions_never_activate(self):
        for text in ("services", "javascript", "jarrett", "jared", "jarvison", "the character jarvis", "tell jarvis", "hey jarvison", "hey javascript", "tell me about hey jarvis"):
            for confidence in (0.50, 0.89, 1.0):
                with self.subTest(text=text, confidence=confidence):
                    self.assertFalse(WakeWordDetector(self.recognizer(text, confidence=confidence)).accept_audio(b"\x01\x00"))

    def test_unrelated_words_and_keyword_substrings_do_not_trigger(self):
        for transcript in ("", "services", "javascript", "jarrett", "jarvison", "open the browser", "tell me about jarvis", "the character jarvis is clever"):
            with self.subTest(transcript=transcript):
                self.assertFalse(WakeWordDetector(self.recognizer(transcript)).accept_audio(b"\x01\x00"))

    def test_hallucinated_partial_corrected_at_endpoint_does_not_trigger(self):
        recognizer = self.recognizer("javascript")
        recognizer.AcceptWaveform.side_effect = [False, True]
        recognizer.PartialResult.return_value = json.dumps({"partial": "hey jarvis"})
        detector = WakeWordDetector(recognizer)
        self.assertFalse(detector.accept_audio(b"\x01\x00"))
        self.assertFalse(detector.accept_audio(b"\x01\x00"))

    def test_low_invalid_confidence_and_implausible_timings_are_rejected(self):
        cases = (
            {"confidence": 0.49}, {"confidence": 0}, {"confidence": float("nan")},
            {"confidence": float("inf")}, {"confidence": 1.1}, {"confidence": True},
            {"start": -0.1}, {"start": float("nan")}, {"end": float("inf")},
            {"start": 1, "end": 0.5}, {"start": 0, "end": 0.1}, {"start": 0, "end": 2},
        )
        for options in cases:
            with self.subTest(options=options):
                self.assertFalse(WakeWordDetector(self.recognizer(**options)).accept_audio(b"\x01\x00"))

    def test_missing_word_metadata_and_disagreeing_final_text_are_rejected(self):
        for result in (
            {"text": "hey jarvis"},
            {"text": "hey jarvis", "result": [{"word": "hey"}, {"word": "jarvis"}]},
            {"text": "hey service", "result": [{"word": "hey", "conf": 1, "start": 0, "end": 0.1}, {"word": "jarvis", "conf": 1, "start": 0.1, "end": 0.6}]},
        ):
            recognizer = self.recognizer()
            recognizer.Result.return_value = json.dumps(result)
            self.assertFalse(WakeWordDetector(recognizer).accept_audio(b"\x01\x00"))

    def test_both_wake_words_require_valid_confidence_and_timing(self):
        for word_index in (0, 1):
            for field, value in (
                ("conf", 0.799999), ("conf", float("nan")), ("conf", True), ("conf", 1.1),
                ("start", -1), ("start", float("nan")), ("start", True),
                ("end", float("inf")), ("end", 0), ("end", "0.7"),
            ):
                with self.subTest(word_index=word_index, field=field, value=value):
                    recognizer = self.recognizer()
                    result = json.loads(recognizer.Result.return_value)
                    result["result"][word_index][field] = value
                    recognizer.Result.return_value = json.dumps(result)
                    self.assertFalse(WakeWordDetector(recognizer).accept_audio(b"\x01\x00"))

    def test_phrase_timing_starts_at_hey_even_with_a_pause_before_jarvis(self):
        recognizer = self.recognizer(start=1.0, end=2.1)
        result = json.loads(recognizer.Result.return_value)
        result["result"][1]["start"] = 1.6
        recognizer.Result.return_value = json.dumps(result)
        detector = WakeWordDetector(recognizer)
        self.assertTrue(detector.accept_audio(b"\x01\x00"))
        self.assertEqual((detector.keyword_start, detector.keyword_end), (1.0, 2.1))

    def test_rejected_final_does_not_poison_a_later_valid_wake(self):
        recognizer = self.recognizer()
        valid = recognizer.Result.return_value
        recognizer.Result.side_effect = [json.dumps({"text": "unrelated words"}), valid]
        detector = WakeWordDetector(recognizer)
        self.assertFalse(detector.accept_audio(b"\x01\x00"))
        self.assertTrue(detector.accept_audio(b"\x01\x00"))

    def test_keyword_duration_boundaries_at_absolute_timestamp_offsets(self):
        for offset in (0, 1, 10, 1000, 86400):
            for duration, accepted in ((0.199999, False), (0.2, True), (0.200001, True),
                                       (1.199999, True), (1.2, True), (1.200001, False)):
                with self.subTest(offset=offset, duration=duration):
                    recognizer = self.recognizer(confidence=0.80, start=offset + 0.1)
                    result = json.loads(recognizer.Result.return_value)
                    result["result"][1].update(start=round(offset + 0.4, 6), end=round(offset + 0.4 + duration, 6))
                    recognizer.Result.return_value = json.dumps(result)
                    self.assertEqual(WakeWordDetector(recognizer).accept_audio(b"\x01\x00"), accepted)

    def test_empty_audio_does_not_call_the_recognizer(self):
        recognizer = mock.Mock()
        self.assertFalse(WakeWordDetector(recognizer).accept_audio(b""))
        recognizer.AcceptWaveform.assert_not_called()

    def test_has_command_distinguishes_standalone_and_immediate_requests(self):
        for text in ("hey jarvis", "hey jarvis open the browser"):
            detector = WakeWordDetector(self.recognizer(text))
            self.assertFalse(detector.has_command)
            self.assertTrue(detector.accept_audio(b"\x01\x00"))
            self.assertEqual(detector.has_command, text != "hey jarvis")

    def test_split_phrase_preserves_absolute_timestamps_and_command_presence(self):
        for continuation in ("jarvis", "jarvis open the browser"):
            recognizer = self.recognizer()
            recognizer.Result.side_effect = [self.segment("hey", 10.0), self.segment(continuation, 11.2)]
            detector = WakeWordDetector(recognizer)
            self.assertFalse(detector.accept_audio(b"\x01\x00"))
            self.assertFalse(detector.has_command)
            self.assertTrue(detector.accept_audio(b"\x01\x00"))
            self.assertEqual((detector.keyword_start, detector.keyword_end), (10.0, 11.5))
            self.assertEqual(detector.has_command, continuation != "jarvis")
            self.assertIsNone(detector.pending_greeting)

    def test_split_phrase_gap_is_bounded_and_cannot_run_backwards(self):
        for start, accepted in ((1.29, False), (1.3, True), (2.5, True), (2.5001, False), (30.0, False)):
            recognizer = self.recognizer()
            recognizer.Result.side_effect = [self.segment("hey", 1.0), self.segment("jarvis", start)]
            detector = WakeWordDetector(recognizer)
            self.assertFalse(detector.accept_audio(b"\x01\x00"))
            self.assertEqual(detector.accept_audio(b"\x01\x00"), accepted)
            self.assertIsNone(detector.pending_greeting)

    def test_split_phrase_both_words_still_require_confidence(self):
        for greeting_confidence, keyword_confidence, accepted in (
            (0.80, 0.80, True), (0.799999, 1.0, False), (1.0, 0.799999, False),
            (0.738879, 0.35502, False), (1.0, 0.851921, True),
        ):
            recognizer = self.recognizer()
            recognizer.Result.side_effect = [self.segment("hey", 1.0, greeting_confidence), self.segment("jarvis", 2.0, keyword_confidence)]
            detector = WakeWordDetector(recognizer)
            self.assertFalse(detector.accept_audio(b"\x01\x00"))
            self.assertEqual(detector.accept_audio(b"\x01\x00"), accepted)

    def test_split_phrase_gap_boundaries_at_absolute_timestamp_offsets(self):
        for offset in (0, 1, 10, 1000, 86400):
            for gap, accepted in ((-0.000001, False), (0, True), (1.199999, True), (1.2, True), (1.200001, False)):
                with self.subTest(offset=offset, gap=gap):
                    greeting = {"word": "hey", "conf": 0.80, "start": round(offset + 0.1, 6), "end": round(offset + 0.4, 6)}
                    keyword = {"word": "jarvis", "conf": 0.80, "start": round(offset + 0.4 + gap, 6), "end": round(offset + 1.0 + gap, 6)}
                    recognizer = self.recognizer()
                    recognizer.Result.side_effect = [
                        json.dumps({"text": "hey", "result": [greeting]}),
                        json.dumps({"text": "jarvis", "result": [keyword]}),
                    ]
                    detector = WakeWordDetector(recognizer)
                    self.assertFalse(detector.accept_audio(b"\x01\x00"))
                    self.assertEqual(detector.accept_audio(b"\x01\x00"), accepted)

    def test_partial_segments_never_activate_or_consume_pending_final_greeting(self):
        recognizer = self.recognizer()
        recognizer.AcceptWaveform.side_effect = [True, False, False, True]
        recognizer.Result.side_effect = [self.segment("hey", 1.0), self.segment("jarvis", 2.0)]
        recognizer.PartialResult.return_value = json.dumps({"partial": "jarvis"})
        detector = WakeWordDetector(recognizer)
        for attempt in range(3):
            self.assertFalse(detector.accept_audio(b"\x01\x00"))
        self.assertTrue(detector.accept_audio(b"\x01\x00"))
        recognizer.PartialResult.assert_not_called()

    def test_intervening_final_words_clear_pending_greeting(self):
        for intervening in ("", "hello", "okay", "service", "please", "tell jarvis", "hey there"):
            recognizer = self.recognizer()
            recognizer.Result.side_effect = [self.segment("hey", 1.0), self.segment(intervening, 1.4), self.segment("jarvis", 2.0)]
            detector = WakeWordDetector(recognizer)
            for attempt in range(3):
                self.assertFalse(detector.accept_audio(b"\x01\x00"))
            self.assertIsNone(detector.pending_greeting)

    def test_other_or_embedded_greetings_never_arm_split_phrase(self):
        for greeting in ("hello", "okay", "ok", "say hey", "hey there", "a", "HEYJARVIS"):
            recognizer = self.recognizer()
            recognizer.Result.side_effect = [self.segment(greeting, 1.0), self.segment("jarvis", 2.0)]
            detector = WakeWordDetector(recognizer)
            self.assertFalse(detector.accept_audio(b"\x01\x00"))
            self.assertFalse(detector.accept_audio(b"\x01\x00"))

    def test_invalid_final_metadata_clears_pending_greeting(self):
        invalid_results = ["not json", "null", "[]", json.dumps({"text": "hey"}),
                           json.dumps({"text": "jarvis", "result": [{"word": "jarvis"}]})]
        for field, value in (("conf", float("nan")), ("conf", True), ("conf", 1.1), ("start", -1), ("end", "later")):
            result = json.loads(self.segment("jarvis", 1.5))
            result["result"][0][field] = value
            invalid_results.append(json.dumps(result))
        for invalid_result in invalid_results:
            recognizer = self.recognizer()
            recognizer.Result.side_effect = [self.segment("hey", 1.0), invalid_result, self.segment("jarvis", 2.0)]
            detector = WakeWordDetector(recognizer)
            for attempt in range(3):
                self.assertFalse(detector.accept_audio(b"\x01\x00"))
            self.assertIsNone(detector.pending_greeting)

    def test_discard_clears_pending_greeting_and_completed_detection(self):
        recognizer = self.recognizer()
        recognizer.Result.side_effect = [self.segment("hey", 1.0), self.segment("jarvis", 2.0), self.segment("hey jarvis open", 3.0)]
        detector = WakeWordDetector(recognizer)
        self.assertFalse(detector.accept_audio(b"\x01\x00"))
        detector.discard_detection()
        self.assertFalse(detector.accept_audio(b"\x01\x00"))
        self.assertTrue(detector.accept_audio(b"\x01\x00"))
        detector.discard_detection()
        self.assertFalse(detector.detected)
        self.assertFalse(detector.has_command)
        self.assertIsNone(detector.pending_greeting)
        self.assertIsNone(detector.keyword_start)
        self.assertIsNone(detector.keyword_end)


class WakeStreamingTests(unittest.TestCase):
    def setUp(self):
        self.recognizer = mock.Mock()
        self.recognizer.AcceptWaveform.return_value = False
        self.recognizer.PartialResult.return_value = json.dumps({"partial": "hey jarvis"})
        self.verifier = mock.Mock()
        self.verifier.matches_streaming.return_value = True
        self.detector = WakeWordDetector(self.recognizer, self.verifier)

    def feed(self, seconds=0.1):
        return self.detector.accept_audio(bytes(round(seconds * 16000) * 2))

    def partial(self, text):
        self.recognizer.PartialResult.return_value = json.dumps({"partial": text})

    def test_stable_prefix_with_acoustic_evidence_wakes_before_finalization(self):
        for text in ("hey jarvis", "hey jarvis play", "hey jarvis play some"):
            self.partial(text)
            self.assertFalse(self.feed())
        self.partial("hey jarvis play some music")
        self.assertTrue(self.feed())
        self.assertFalse(self.feed())
        self.assertTrue(self.detector.has_command)
        self.recognizer.Result.assert_not_called()
        self.verifier.matches_streaming.assert_called_once_with(0.0, 0.4)
        self.assertEqual(self.detector.evidence, WakeEvidence("hey", 0.0, 0.1, None, None, True))
        self.assertFalse(self.detector.evidence.allows_greeting_alias)
        with self.assertRaises(FrozenInstanceError):
            self.detector.evidence.name_confidence = 1.0

    def test_low_prefix_threshold_does_not_change_the_no_transcriber_path(self):
        self.detector = WakeWordDetector(self.recognizer, self.verifier, prefix_threshold=0.5)
        for attempt in range(3):
            self.assertFalse(self.feed())
        self.assertTrue(self.feed())
        self.verifier.matches_streaming.assert_called_once_with(0.0, 0.4)
        self.assertFalse(self.detector.evidence.exact_prefix_confirmed)

    def test_stability_requires_three_audio_spaced_observations(self):
        self.assertFalse(self.feed())
        self.assertFalse(self.feed(0.3))
        self.verifier.matches_streaming.assert_not_called()
        self.assertTrue(self.feed())

    def test_repeated_calls_without_enough_new_audio_cannot_wake(self):
        for attempt in range(400):
            self.assertFalse(self.detector.accept_audio(b"\x00\x00"))
            self.assertFalse(self.detector.accept_audio(b""))
        self.verifier.matches_streaming.assert_not_called()
        self.assertIsNone(self.detector.evidence)

    def test_prefix_correction_resets_stability_without_trimming_prior_words(self):
        self.assertFalse(self.feed())
        self.assertFalse(self.feed())
        self.partial("hey javascript")
        self.assertFalse(self.feed())
        self.partial("hey jarvis play")
        for attempt in range(3):
            self.assertFalse(self.feed())
        self.assertTrue(self.feed())
        self.assertEqual(self.detector.keyword_start, 0.0)
        self.assertEqual(self.detector.keyword_end, 0.4)

    def test_empty_partial_resets_stability(self):
        self.assertFalse(self.feed())
        self.assertFalse(self.feed())
        self.partial("")
        self.assertFalse(self.feed())
        self.partial("hey jarvis")
        for attempt in range(3):
            self.assertFalse(self.feed())
        self.assertTrue(self.feed())

    def test_strong_acoustic_hit_never_overrides_the_exact_leading_phrase(self):
        for text in ("jarvis", "hello jarvis", "a jarvis", "okay jarvis", "hey javascript",
                     "hey jarvison", "heyjarvis", "the character jarvis", "say hey jarvis"):
            with self.subTest(text=text):
                self.partial(text)
                for attempt in range(5):
                    self.assertFalse(self.feed())
        self.verifier.matches_streaming.assert_not_called()
        self.assertIsNone(self.detector.evidence)

    def test_acoustic_confirmation_must_be_literal_true(self):
        for verdict in (False, None, 1, mock.Mock()):
            with self.subTest(verdict=verdict):
                self.detector = WakeWordDetector(self.recognizer, self.verifier)
                self.verifier.matches_streaming.return_value = verdict
                for attempt in range(15):
                    self.assertFalse(self.feed())
                self.assertIsNone(self.detector.evidence)

    def test_streaming_candidates_expire_and_cannot_reuse_late_hits(self):
        self.verifier.matches_streaming.return_value = False
        for attempt in range(17):
            self.assertFalse(self.feed())
        self.verifier.matches_streaming.reset_mock(return_value=True)
        self.verifier.matches_streaming.return_value = True
        for attempt in range(20):
            self.assertFalse(self.feed())
        self.verifier.matches_streaming.assert_not_called()
        self.partial("hey javascript")
        self.assertFalse(self.feed())
        self.partial("hey jarvis")
        for attempt in range(3):
            self.assertFalse(self.feed())
        self.assertTrue(self.feed())

    def test_newer_command_words_do_not_extend_the_candidate_deadline(self):
        self.verifier.matches_streaming.return_value = False
        for count in range(17):
            self.partial("hey jarvis " + "word " * count)
            self.assertFalse(self.feed())
        self.verifier.matches_streaming.return_value = True
        self.partial("hey jarvis a newer request")
        self.assertFalse(self.feed())

    def test_streaming_verifier_failure_falls_back_to_confident_final(self):
        self.verifier.matches_streaming.side_effect = RuntimeError("unavailable")
        for attempt in range(5):
            self.assertFalse(self.feed())
        self.assertIsNone(self.detector.verifier)
        self.recognizer.AcceptWaveform.return_value = True
        self.recognizer.Result.return_value = WakeWordDetectorTests().segment("hey jarvis play", 0.0)
        self.assertTrue(self.feed())
        self.assertFalse(self.detector.evidence.acoustically_verified)

    def test_verifier_without_streaming_support_does_not_read_partial_guesses(self):
        del self.verifier.matches_streaming
        for attempt in range(6):
            self.assertFalse(self.feed())
        self.recognizer.PartialResult.assert_not_called()

    def test_invalid_partial_results_reset_without_activating(self):
        for raw in (None, mock.Mock(), "not json", "null", "[]", "x" * 16385,
                    json.dumps({"partial": 1}), json.dumps({"partial": "x" * 4097}),
                    json.dumps({"partial": "hey jarvis " + "word " * 511})):
            with self.subTest(raw=str(raw)[:60]):
                self.recognizer.PartialResult.return_value = raw
                for attempt in range(5):
                    self.assertFalse(self.feed())
        self.verifier.matches_streaming.assert_not_called()

    def test_final_correction_clears_tentative_wake_before_stability(self):
        self.assertFalse(self.feed())
        self.assertFalse(self.feed())
        self.recognizer.AcceptWaveform.return_value = True
        self.recognizer.Result.return_value = WakeWordDetectorTests().segment("hey javascript", 0.0)
        self.assertFalse(self.feed())
        self.recognizer.AcceptWaveform.return_value = False
        for attempt in range(3):
            self.assertFalse(self.feed())
        self.assertTrue(self.feed())
        self.assertEqual(self.detector.keyword_start, 0.3)
        self.assertEqual(self.detector.keyword_end, 0.4)

    def test_capture_origin_retains_first_word_before_later_command_partials(self):
        self.partial("")
        for attempt in range(60):
            self.assertFalse(self.feed())
        self.partial("hey")
        self.assertFalse(self.feed())
        self.partial("hey jarvis")
        for attempt in range(3):
            self.assertFalse(self.feed())
        self.partial("hey jarvis play music")
        self.assertTrue(self.feed())
        self.assertAlmostEqual(self.detector.keyword_start, 3.1)
        self.assertAlmostEqual(self.detector.keyword_end, 6.2)
        self.verifier.matches_streaming.assert_called_once_with(5.4, 6.5)

    def test_discard_clears_streaming_evidence_and_stability(self):
        for attempt in range(4):
            self.feed()
        self.assertTrue(self.detector.detected)
        self.detector.discard_detection()
        self.assertIsNone(self.detector.evidence)
        self.assertIsNone(self.detector.partial_origin)
        self.assertIsNone(self.detector.partial_first)
        for attempt in range(3):
            self.assertFalse(self.feed())
        self.assertTrue(self.feed())
        self.assertEqual(self.detector.keyword_start, 0.4)


class WakePrefixConfirmationTests(unittest.TestCase):
    def setUp(self):
        self.recognizer = mock.Mock()
        self.recognizer.AcceptWaveform.return_value = False
        self.recognizer.PartialResult.return_value = json.dumps({"partial": "hey job is set a timer"})
        self.verifier = mock.Mock()
        self.verifier.matches_streaming.return_value = True
        self.transcribe = mock.Mock(return_value="Hey Jarvis, set a timer")
        self.detector = WakeWordDetector(self.recognizer, self.verifier, self.transcribe)

    def feed(self, seconds=0.1):
        return self.detector.accept_audio(bytes(round(seconds * 16000) * 2))

    def scored_verifier(self, score):
        verifier = AcousticWakeVerifier.__new__(AcousticWakeVerifier)
        verifier.available = True
        verifier._samples = 0
        verifier._pending = bytearray()
        verifier._windows = []

        def accept_audio(audio):
            verifier._pending.extend(audio)
            while len(verifier._pending) >= FRAME_SAMPLES * 2:
                del verifier._pending[:FRAME_SAMPLES * 2]
                verifier._samples += FRAME_SAMPLES
                end = verifier._samples / SAMPLE_RATE
                verifier._windows.append(ScoreWindow(end - 1.28, end, score(end) if callable(score) else score))

        verifier.accept_audio = accept_audio
        return verifier

    def test_threshold_option_rejects_invalid_unbounded_and_boolean_values(self):
        for threshold in (None, False, True, "0.5", math.nan, math.inf, 0.499999, 0.750001, 1.0):
            with self.subTest(threshold=threshold), self.assertRaises(ValueError):
                WakeWordDetector(self.recognizer, self.verifier, self.transcribe, prefix_threshold=threshold)

    def test_lower_sustained_score_requires_higher_sensitivity_and_exact_prefix(self):
        self.detector = WakeWordDetector(self.recognizer, self.scored_verifier(0.6), self.transcribe)
        for attempt in range(30):
            self.assertFalse(self.feed())
        self.transcribe.assert_not_called()
        self.detector = WakeWordDetector(self.recognizer, self.scored_verifier(0.6), self.transcribe,
                                        prefix_threshold=prefix_score_threshold(95))
        for attempt in range(3):
            self.assertFalse(self.feed())
        self.assertTrue(self.feed())
        self.transcribe.assert_called_once_with(0.0)
        self.assertTrue(self.detector.evidence.exact_prefix_confirmed)

    def test_lower_sustained_score_cannot_bypass_prefix_rejection_or_retry_budget(self):
        for transcript in ("Jarvis set a timer", "Hey Javascript set a timer", "Hey Javas set a timer",
                           "Tell me about Hey Jarvis", ""):
            with self.subTest(transcript=transcript):
                self.transcribe.reset_mock()
                self.transcribe.return_value = transcript
                self.detector = WakeWordDetector(self.recognizer, self.scored_verifier(0.55), self.transcribe,
                                                prefix_threshold=prefix_score_threshold(100))
                for attempt in range(80):
                    self.assertFalse(self.feed())
                self.assertEqual(self.transcribe.call_count, 3)
                self.assertTrue(self.detector.prefix_expired)
                self.assertIsNone(self.detector.evidence)

    def test_independent_transcription_recovers_a_misdecoded_name_without_a_pause(self):
        for attempt in range(2):
            self.assertFalse(self.feed())
        self.transcribe.assert_not_called()
        self.assertTrue(self.feed())
        self.transcribe.assert_called_once_with(0.0)
        self.assertTrue(self.detector.has_command)
        self.assertEqual(self.detector.evidence, WakeEvidence("hey", 0.0, 0.3, None, None, True, True))
        self.assertFalse(self.detector.evidence.allows_greeting_alias)
        self.assertTrue(self.detector.evidence.exact_prefix_confirmed)
        self.recognizer.Result.assert_not_called()

    def test_late_acoustic_confirmation_has_its_own_settling_and_retry_budget(self):
        self.recognizer.PartialResult.return_value = json.dumps({"partial": "hey jarvis set a timer"})
        self.verifier.matches_streaming.return_value = False
        for attempt in range(25):
            self.assertFalse(self.feed())
        self.verifier.matches_streaming.return_value = True
        self.transcribe.side_effect = ["Hey", "Hey Jarvis set a timer"]
        for attempt in range(6):
            self.assertFalse(self.feed())
        self.assertTrue(self.feed())
        self.assertEqual(self.transcribe.call_count, 2)
        self.assertEqual(self.detector.keyword_start, 0.0)
        self.assertAlmostEqual(self.detector.prefix_candidate_at, 2.6)

    def test_misdecoded_or_absent_vosk_words_do_not_veto_exact_prefix_confirmation(self):
        for partial in ("a jarvis", "the job is", "hello service", "", None):
            with self.subTest(partial=partial):
                self.detector = WakeWordDetector(self.recognizer, self.verifier, self.transcribe)
                self.recognizer.PartialResult.return_value = json.dumps({"partial": partial})
                self.assertFalse(self.feed())
                self.assertFalse(self.feed())
                self.assertTrue(self.feed())
                self.assertTrue(self.detector.evidence.exact_prefix_confirmed)

    def test_finalized_greeting_is_preserved_before_following_partial_name(self):
        self.verifier.matches_streaming.return_value = False
        self.recognizer.AcceptWaveform.return_value = True
        self.recognizer.Result.return_value = json.dumps({"text": "hey", "result": [
            {"word": "hey", "conf": 0.99, "start": 0.1, "end": 0.4},
        ]})
        self.assertFalse(self.feed(0.5))
        self.recognizer.AcceptWaveform.return_value = False
        self.recognizer.PartialResult.return_value = json.dumps({"partial": "jarvis set a timer"})
        self.verifier.matches_streaming.return_value = True
        self.assertFalse(self.feed())
        self.assertFalse(self.feed())
        self.assertTrue(self.feed())
        self.transcribe.assert_called_once_with(0.1)
        self.assertEqual(self.detector.keyword_start, 0.1)

    def test_candidate_survives_finalized_greeting_without_refreshing_its_deadline(self):
        self.assertFalse(self.feed())
        self.recognizer.AcceptWaveform.return_value = True
        self.recognizer.Result.return_value = WakeWordDetectorTests().segment("hey", 0.0)
        self.assertFalse(self.feed())
        self.recognizer.AcceptWaveform.return_value = False
        self.recognizer.PartialResult.return_value = json.dumps({"partial": "jarvis set a timer"})
        self.assertTrue(self.feed())
        self.assertEqual(self.detector.prefix_candidate_at, 0.1)
        self.transcribe.assert_called_once_with(0.0)

    def test_prefix_confirmation_rejects_other_greetings_mentions_and_truthy_nontext(self):
        for transcript in ("hey javascript", "A Jarvis set a timer", "Jarvis set a timer",
                           "tell me about Hey Jarvis", "hey jarvison", "heyjarvis", "", None, True,
                           mock.Mock(), "hey jarvis " + "x" * 12000):
            with self.subTest(transcript=str(transcript)[:50]):
                self.detector = WakeWordDetector(self.recognizer, self.verifier, self.transcribe)
                self.transcribe.return_value = transcript
                for attempt in range(20):
                    self.assertFalse(self.feed())
                self.assertIsNone(self.detector.evidence)

    def test_transcription_not_tentative_words_decides_whether_a_command_started(self):
        self.transcribe.return_value = "Hey, Jarvis!"
        for attempt in range(6):
            self.feed()
        self.assertTrue(self.detector.detected)
        self.assertFalse(self.detector.has_command)

    def test_incomplete_prefix_can_retry_after_more_audio_without_restarting_capture(self):
        self.transcribe.side_effect = ["Hey", " Hey Jarvis, what is the weather? "]
        for attempt in range(6):
            self.assertFalse(self.feed())
        self.assertTrue(self.feed())
        self.assertEqual(self.transcribe.call_args_list, [mock.call(0.0), mock.call(0.0)])
        self.assertTrue(self.detector.has_command)
        self.assertEqual(self.detector.keyword_start, 0.0)

    def test_failed_prefixes_have_a_bounded_retry_budget(self):
        self.transcribe.return_value = "unrelated words"
        for attempt in range(50):
            self.assertFalse(self.feed())
        self.assertEqual(self.transcribe.call_count, 3)
        self.assertTrue(self.detector.prefix_expired)

    def test_expired_candidate_cannot_be_refreshed_by_other_high_scores_or_new_words(self):
        self.assertFalse(self.feed())
        self.assertFalse(self.feed(1.6))
        self.recognizer.PartialResult.return_value = json.dumps({"partial": "hey jarvis a newer request"})
        for attempt in range(30):
            self.assertFalse(self.feed())
        self.transcribe.assert_not_called()
        self.assertTrue(self.detector.prefix_expired)

    def test_acoustic_quiet_then_a_fresh_hit_can_rearm_after_failed_attempts(self):
        self.transcribe.return_value = "unrelated words"
        for attempt in range(15):
            self.assertFalse(self.feed())
        self.assertEqual(self.transcribe.call_count, 3)
        self.verifier.matches_streaming.return_value = False
        for attempt in range(5):
            self.assertFalse(self.feed())
        self.transcribe.return_value = "Hey Jarvis set a timer"
        self.verifier.matches_streaming.return_value = True
        self.assertFalse(self.feed())
        self.assertFalse(self.feed())
        self.assertTrue(self.feed())
        self.assertEqual(self.transcribe.call_count, 4)

    def test_one_brief_gap_cannot_rearm_the_same_acoustic_event(self):
        self.transcribe.return_value = "unrelated words"
        for attempt in range(15):
            self.assertFalse(self.feed())
        self.verifier.matches_streaming.return_value = False
        self.assertFalse(self.feed())
        self.verifier.matches_streaming.return_value = True
        self.transcribe.return_value = "Hey Jarvis set a timer"
        for attempt in range(20):
            self.assertFalse(self.feed())
        self.assertEqual(self.transcribe.call_count, 3)

    def test_fresh_event_can_rearm_exactly_when_prior_candidate_expires_after_quiet(self):
        self.assertFalse(self.feed())
        self.verifier.matches_streaming.return_value = False
        self.assertFalse(self.feed(0.1))
        self.verifier.matches_streaming.return_value = True
        self.assertFalse(self.feed(1.5))
        self.assertEqual(self.detector.prefix_candidate_at, 1.7)
        self.assertFalse(self.feed())
        self.assertTrue(self.feed())
        self.transcribe.assert_called_once_with(0.0)

    def test_discarded_detection_cannot_reuse_its_prior_acoustic_event(self):
        self.assertFalse(self.feed())
        self.assertFalse(self.feed())
        self.assertTrue(self.feed())
        self.detector.discard_detection()
        for attempt in range(20):
            self.assertFalse(self.feed())
        self.assertEqual(self.transcribe.call_count, 1)
        self.assertIsNone(self.detector.evidence)

    def test_latched_acoustic_event_does_not_need_another_hit_during_confirmation(self):
        self.assertFalse(self.feed())
        self.verifier.matches_streaming.return_value = False
        self.assertFalse(self.feed())
        self.assertTrue(self.feed())
        self.assertEqual(self.detector.prefix_candidate_at, 0.1)

    def test_acoustic_probes_are_fresh_and_bounded(self):
        self.verifier.matches_streaming.return_value = False
        for attempt in range(30):
            self.assertFalse(self.feed())
        for call in self.verifier.matches_streaming.call_args_list:
            start, end = call.args
            self.assertAlmostEqual(start, max(0.0, end - 0.32))
        self.transcribe.assert_not_called()

    def test_truthy_non_boolean_acoustic_results_do_not_authorize_prefix_transcription(self):
        for verdict in (None, 1, mock.Mock()):
            with self.subTest(verdict=verdict):
                self.detector = WakeWordDetector(self.recognizer, self.verifier, self.transcribe)
                self.verifier.matches_streaming.return_value = verdict
                for attempt in range(20):
                    self.assertFalse(self.feed())
        self.transcribe.assert_not_called()

    def test_transcriber_failure_is_not_activation_and_preserves_final_fallback(self):
        self.transcribe.side_effect = RuntimeError("decoder unavailable")
        for attempt in range(20):
            self.assertFalse(self.feed())
        self.assertEqual(self.transcribe.call_count, 1)
        self.recognizer.AcceptWaveform.return_value = True
        self.recognizer.Result.return_value = WakeWordDetectorTests().segment("hey jarvis", 0.0)
        self.assertTrue(self.feed())

    def test_ambient_mentions_cannot_pass_prefix_transcription(self):
        self.recognizer.PartialResult.return_value = json.dumps({"partial": "tell me about hey jarvis"})
        self.transcribe.return_value = "Tell me about Hey Jarvis"
        for attempt in range(20):
            self.assertFalse(self.feed())
        self.assertEqual(self.transcribe.call_count, 3)
        self.assertIsNone(self.detector.evidence)

    def test_missing_acoustic_confirmation_never_runs_prefix_transcription(self):
        self.verifier.matches_streaming.return_value = False
        for attempt in range(20):
            self.assertFalse(self.feed())
        self.transcribe.assert_not_called()

    def test_prefix_provenance_rejects_invalid_fields_and_fabricated_word_confidences(self):
        evidence = WakeEvidence("hey", 0.0, 1.0, None, None, True, True)
        self.assertTrue(evidence.exact_prefix_confirmed)
        self.assertFalse(WakeEvidence("hey", 0.0, 1.0, None, None, True).exact_prefix_confirmed)
        for field, values in {
            "greeting": ("a", "hello", None),
            "phrase_start": (True, -1.0, 1.0, math.nan, math.inf, "0"),
            "phrase_end": (True, 0.0, -1.0, math.nan, math.inf, "1"),
            "greeting_confidence": (0.99, True, 0.0),
            "name_confidence": (0.99, True, 0.0),
            "acoustically_verified": (False, 1, None),
            "prefix_confirmed": (False, 1, None),
            "name_alias_confirmed": (True, 1, None),
        }.items():
            for value in values:
                with self.subTest(field=field, value=value):
                    self.assertFalse(replace(evidence, **{field: value}).exact_prefix_confirmed)

    def test_observed_javas_spelling_requires_independent_stronger_acoustic_proof(self):
        for transcript in ("Hey, Javas!", "HEY JAVAS, set a timer"):
            with self.subTest(transcript=transcript):
                self.transcribe.reset_mock()
                self.transcribe.return_value = transcript
                self.detector = WakeWordDetector(self.recognizer, self.scored_verifier(0.9), self.transcribe,
                                                prefix_threshold=0.525)
                for attempt in range(3):
                    self.assertFalse(self.feed())
                self.assertTrue(self.feed())
                self.assertFalse(self.detector.evidence.exact_prefix_confirmed)
                self.assertTrue(self.detector.evidence.strong_alias_prefix_confirmed)
                self.assertTrue(self.detector.evidence.verified_prefix)
                self.assertTrue(self.detector.evidence.allows_name_alias)
                self.assertFalse(self.detector.evidence.allows_greeting_alias)
                self.assertEqual(self.detector.has_command, "timer" in transcript)

    def test_strong_acoustic_proof_never_accepts_bare_names_other_greetings_or_mentions(self):
        for transcript in ("Jarvis set a timer", "Javas set a timer", "Hey JavaScript set a timer",
                           "Hey Java set a timer", "Hello Javas set a timer", "a javas set a timer",
                           "Tell me about Hey Javas", "Hey JavasScript", "heyjavas", "Hey Jarvison"):
            with self.subTest(transcript=transcript):
                self.transcribe.reset_mock()
                self.transcribe.return_value = transcript
                self.detector = WakeWordDetector(self.recognizer, self.scored_verifier(0.99), self.transcribe,
                                                prefix_threshold=0.5)
                for attempt in range(30):
                    self.assertFalse(self.feed())
                self.assertEqual(self.transcribe.call_count, 3)
                self.assertIsNone(self.detector.evidence)

    def test_weaker_acoustic_event_cannot_authorize_the_javas_spelling(self):
        self.transcribe.return_value = "Hey Javas set a timer"
        self.detector = WakeWordDetector(self.recognizer, self.scored_verifier(0.899999), self.transcribe,
                                        prefix_threshold=0.5)
        for attempt in range(30):
            self.assertFalse(self.feed())
        self.assertEqual(self.transcribe.call_count, 3)
        self.assertFalse(self.detector.prefix_strong_verified)
        self.assertIsNone(self.detector.evidence)

    def test_late_stronger_hits_cannot_be_attached_to_an_older_weak_candidate(self):
        self.transcribe.return_value = "Hey Javas set a timer"
        verifier = self.scored_verifier(lambda end: 0.6 if end < 0.8 else 0.99)
        self.detector = WakeWordDetector(self.recognizer, verifier, self.transcribe, prefix_threshold=0.5)
        for attempt in range(30):
            self.assertFalse(self.feed())
        self.assertEqual(self.transcribe.call_count, 3)
        self.assertFalse(self.detector.prefix_strong_verified)
        self.assertIsNone(self.detector.evidence)

    def test_earlier_candidate_strong_proof_cannot_authorize_a_new_weak_candidate(self):
        self.transcribe.side_effect = ["unrelated words"] * 3 + ["Hey Javas set a timer"] * 3
        verifier = self.scored_verifier(lambda end: 0.99 if end < 1.3 else (0.0 if end < 2.1 else 0.6))
        self.detector = WakeWordDetector(self.recognizer, verifier, self.transcribe, prefix_threshold=0.5)
        for attempt in range(50):
            self.assertFalse(self.feed())
        self.assertEqual(self.transcribe.call_count, 6)
        self.assertFalse(self.detector.prefix_strong_verified)
        self.assertIsNone(self.detector.evidence)

    def test_same_candidate_strong_proof_remains_valid_for_bounded_transcription_retries(self):
        self.transcribe.side_effect = ["Hey", "Hey Javas set a timer"]
        verifier = self.scored_verifier(lambda end: 0.99 if end < 0.5 else 0.0)
        self.detector = WakeWordDetector(self.recognizer, verifier, self.transcribe, prefix_threshold=0.5)
        for attempt in range(7):
            self.assertFalse(self.feed())
        self.assertTrue(self.feed())
        self.assertEqual(self.transcribe.call_count, 2)
        self.assertTrue(self.detector.evidence.strong_alias_prefix_confirmed)

    def test_a_gap_between_weak_and_stronger_hits_cannot_upgrade_candidate_proof(self):
        self.transcribe.return_value = "Hey Javas set a timer"

        def acoustic_match(start, end, *, score_threshold=0.75):
            return end != 0.2 and (score_threshold < 0.9 or end >= 0.3)

        self.verifier.matches_streaming.side_effect = acoustic_match
        self.detector = WakeWordDetector(self.recognizer, self.verifier, self.transcribe, prefix_threshold=0.5)
        for attempt in range(30):
            self.assertFalse(self.feed())
        self.assertEqual(self.transcribe.call_count, 3)
        self.assertFalse(self.detector.prefix_strong_verified)

    def test_stronger_acoustic_proof_must_be_literal_true(self):
        self.transcribe.return_value = "Hey Javas set a timer"
        for verdict in (False, 1, None, mock.Mock()):
            with self.subTest(verdict=verdict):
                self.transcribe.reset_mock()
                self.verifier.matches_streaming.side_effect = lambda start, end, *, score_threshold=0.75: (
                    verdict if score_threshold == 0.9 else True)
                self.detector = WakeWordDetector(self.recognizer, self.verifier, self.transcribe,
                                                prefix_threshold=0.5)
                for attempt in range(30):
                    self.assertFalse(self.feed())
                self.assertEqual(self.transcribe.call_count, 3)
                self.assertIsNone(self.detector.evidence)

    def test_strong_alias_provenance_validates_metadata_and_mutually_exclusive_proofs(self):
        evidence = WakeEvidence("hey", 0.0, 1.0, None, None, True, name_alias_confirmed=True)
        self.assertTrue(evidence.strong_alias_prefix_confirmed)
        self.assertTrue(evidence.verified_prefix)
        self.assertTrue(evidence.allows_name_alias)
        self.assertFalse(evidence.exact_prefix_confirmed)
        for field, values in {
            "greeting": ("a", "hello", None),
            "phrase_start": (True, -1.0, 1.0, math.nan, math.inf, "0"),
            "phrase_end": (True, 0.0, -1.0, math.nan, math.inf, "1"),
            "greeting_confidence": (0.99, True, 0.0),
            "name_confidence": (0.99, True, 0.0),
            "acoustically_verified": (False, 1, None),
            "prefix_confirmed": (True, 1, None),
            "name_alias_confirmed": (False, 1, None),
        }.items():
            for value in values:
                with self.subTest(field=field, value=value):
                    invalid = replace(evidence, **{field: value})
                    self.assertFalse(invalid.strong_alias_prefix_confirmed)
                    self.assertFalse(invalid.verified_prefix)
                    self.assertFalse(invalid.allows_name_alias)

    def test_prefix_proof_flags_never_combine_with_confidence_based_greeting_rescue(self):
        evidence = WakeEvidence("a", 0.0, 1.0, 0.99, 0.99, True)
        self.assertTrue(evidence.allows_greeting_alias)
        for field in ("prefix_confirmed", "name_alias_confirmed"):
            for value in (True, 1, None):
                with self.subTest(field=field, value=value):
                    invalid = replace(evidence, **{field: value})
                    self.assertFalse(invalid.allows_greeting_alias)
                    self.assertFalse(invalid.allows_name_alias)


class WakeAcousticRescueTests(unittest.TestCase):
    def recognizer(self, text="hey jarvis", greeting_confidence=0.55, name_confidence=0.99):
        words = [{"word": token, "conf": name_confidence, "start": 1.3 + index * 0.6,
                  "end": 1.9 + index * 0.6} for index, token in enumerate(text.split())]
        if words:
            words[0].update(conf=greeting_confidence, start=1.0, end=1.3)
        if len(words) > 1:
            words[1].update(start=1.3, end=1.9)
        recognizer = mock.Mock()
        recognizer.AcceptWaveform.return_value = True
        recognizer.Result.return_value = json.dumps({"text": text, "result": words})
        return recognizer

    def verifier(self, matches=True):
        verifier = mock.Mock()
        verifier.matches.return_value = matches
        return verifier

    def test_only_observed_greetings_meeting_rescue_confidences_can_be_rescued(self):
        for greeting, confidence, accepted in (("hey", 0.499999, False), ("hey", 0.50, True),
                                               ("hey", 0.553, True), ("hey", 0.588, True),
                                               ("a", 0.799999, False), ("a", 0.80, True), ("a", 1.0, True)):
            for name_confidence in (0.799999, 0.80, 0.85, 0.899999, 0.90, 1.0):
                with self.subTest(greeting=greeting, confidence=confidence, name_confidence=name_confidence):
                    detector = WakeWordDetector(self.recognizer(greeting + " jarvis", confidence, name_confidence), self.verifier())
                    expected = accepted and name_confidence >= (0.80 if greeting == "hey" else 0.90)
                    self.assertEqual(detector.accept_audio(b"\x01\x00"), expected)
                    self.assertEqual(detector.evidence is not None, expected)
                    if expected:
                        self.assertEqual(detector.evidence.allows_greeting_alias, name_confidence >= 0.90)

    def test_sensitive_literal_phrase_requires_matching_acoustic_evidence(self):
        for greeting_confidence in (0.50, 0.70, 0.799999):
            for name_confidence in (0.80, 0.85, 0.899999):
                for verified in (False, None, 1, True):
                    with self.subTest(greeting=greeting_confidence, name=name_confidence, verified=verified):
                        detector = WakeWordDetector(
                            self.recognizer(greeting_confidence=greeting_confidence, name_confidence=name_confidence),
                            self.verifier(verified),
                        )
                        self.assertEqual(detector.accept_audio(b"\x01\x00"), verified is True)
                        if detector.evidence is not None:
                            self.assertFalse(detector.evidence.allows_greeting_alias)
                detector = WakeWordDetector(
                    self.recognizer(greeting_confidence=greeting_confidence, name_confidence=name_confidence),
                )
                self.assertFalse(detector.accept_audio(b"\x01\x00"))

    def test_sensitive_split_phrase_preserves_timing_and_acoustic_guards(self):
        for gap, within_gap in ((0.5, True), (1.2, True), (1.200001, False)):
            for verified in (False, True):
                with self.subTest(gap=gap, verified=verified):
                    recognizer = self.recognizer()
                    recognizer.Result.side_effect = [
                        json.dumps({"text": "hey", "result": [
                            {"word": "hey", "conf": 0.55, "start": 1.0, "end": 1.3},
                        ]}),
                        json.dumps({"text": "jarvis", "result": [
                            {"word": "jarvis", "conf": 0.85, "start": 1.3 + gap, "end": 1.9 + gap},
                        ]}),
                    ]
                    detector = WakeWordDetector(recognizer, self.verifier(verified))
                    self.assertFalse(detector.accept_audio(b"\x01\x00"))
                    self.assertEqual(detector.accept_audio(b"\x01\x00"), within_gap and verified)

    def test_rescue_requires_literal_true_match_not_missing_or_truthy_verifier(self):
        for greeting in ("hey", "a"):
            for verifier in (None, self.verifier(False), self.verifier(None), self.verifier(1), self.verifier(mock.Mock())):
                with self.subTest(greeting=greeting, verifier=verifier):
                    detector = WakeWordDetector(self.recognizer(greeting + " jarvis", 0.55 if greeting == "hey" else 1.0), verifier)
                    self.assertFalse(detector.accept_audio(b"\x01\x00"))
                    self.assertIsNone(detector.evidence)

    def test_stale_or_unrelated_acoustic_hits_do_not_rescue(self):
        for hit in ((0.0, 0.9), (2.0, 2.9), (1.0, 4.9)):
            with self.subTest(hit=hit):
                verifier = self.verifier()
                verifier.matches.side_effect = lambda start, end: (start, end) == hit
                detector = WakeWordDetector(self.recognizer(), verifier)
                self.assertFalse(detector.accept_audio(b"\x01\x00"))
                verifier.matches.assert_called_once_with(1.0, 1.9)

    def test_feed_and_match_errors_disable_rescue_but_preserve_strict_path(self):
        for method in ("accept_audio", "matches"):
            for confidence, accepted in ((0.55, False), (0.99, True)):
                with self.subTest(method=method, confidence=confidence):
                    verifier = self.verifier()
                    getattr(verifier, method).side_effect = RuntimeError("unavailable")
                    detector = WakeWordDetector(self.recognizer(greeting_confidence=confidence), verifier)
                    self.assertEqual(detector.accept_audio(b"\x01\x00"), accepted)
                    self.assertIsNone(detector.verifier)
                    if accepted:
                        self.assertFalse(detector.evidence.acoustically_verified)

    def test_verifier_receives_exact_pcm_continuously_across_final_results(self):
        recognizer = self.recognizer()
        valid = recognizer.Result.return_value
        recognizer.AcceptWaveform.side_effect = (False, True, False, True)
        recognizer.Result.side_effect = (json.dumps({"text": "", "result": []}), valid)
        verifier = self.verifier()
        detector = WakeWordDetector(recognizer, verifier)
        chunks = [bytes((index, 0)) for index in range(4)]
        for index, chunk in enumerate(chunks):
            self.assertEqual(detector.accept_audio(chunk), index == 3)
        self.assertEqual(verifier.accept_audio.call_args_list, [mock.call(chunk) for chunk in chunks])
        self.assertEqual(verifier.method_calls[-1], mock.call.matches(1.0, 1.9))

    def test_acoustic_hit_does_not_override_lexical_or_metadata_guards(self):
        for text in ("jarvis", "hello jarvis", "okay jarvis", "ay jarvis", "i jarvis", "hey javascript",
                     "a javascript", "the character jarvis", "tell me hey jarvis", "say a jarvis"):
            with self.subTest(text=text):
                verifier = self.verifier()
                self.assertFalse(WakeWordDetector(self.recognizer(text, 1.0), verifier).accept_audio(b"\x01\x00"))
                verifier.matches.assert_not_called()
        for field, value in (("start", float("nan")), ("end", float("inf")), ("conf", True),
                             ("conf", 1.1), ("start", 1.2), ("end", 1.4), ("end", 3.0)):
            with self.subTest(field=field, value=value):
                recognizer = self.recognizer()
                result = json.loads(recognizer.Result.return_value)
                result["result"][1][field] = value
                recognizer.Result.return_value = json.dumps(result)
                verifier = self.verifier()
                self.assertFalse(WakeWordDetector(recognizer, verifier).accept_audio(b"\x01\x00"))
                verifier.matches.assert_not_called()

    def test_only_literal_hey_can_be_rescued_across_bounded_split_finals(self):
        for greeting, gap, accepted in (("hey", 0.5, True), ("hey", 1.2, True),
                                        ("hey", 1.200001, False), ("a", 0.5, False)):
            with self.subTest(greeting=greeting, gap=gap):
                recognizer = self.recognizer()
                recognizer.Result.side_effect = [
                    json.dumps({"text": greeting, "result": [{"word": greeting, "conf": 0.55 if greeting == "hey" else 1.0,
                                                              "start": 1.0, "end": 1.3}]}),
                    json.dumps({"text": "jarvis", "result": [{"word": "jarvis", "conf": 0.99,
                                                               "start": 1.3 + gap, "end": 1.9 + gap}]}),
                ]
                detector = WakeWordDetector(recognizer, self.verifier())
                self.assertFalse(detector.accept_audio(b"\x01\x00"))
                self.assertEqual(detector.accept_audio(b"\x01\x00"), accepted)

    def test_strict_path_can_carry_verified_evidence_without_lowering_name_threshold(self):
        for name_confidence in (0.80, 0.90):
            for verified in (False, True):
                with self.subTest(name_confidence=name_confidence, verified=verified):
                    detector = WakeWordDetector(self.recognizer(greeting_confidence=0.99, name_confidence=name_confidence), self.verifier(verified))
                    self.assertTrue(detector.accept_audio(b"\x01\x00"))
                    self.assertEqual(detector.evidence.acoustically_verified, verified)
                    self.assertEqual(detector.evidence.allows_greeting_alias, verified and name_confidence >= 0.90)
                    with self.assertRaises(FrozenInstanceError):
                        detector.evidence.greeting = "a"
                    detector.discard_detection()
                    self.assertIsNone(detector.evidence)

    def test_padded_literal_hey_timing_does_not_block_observed_low_confidence_rescue(self):
        recognizer = self.recognizer()
        recognizer.Result.return_value = json.dumps({"text": "hey jarvis", "result": [
            {"word": "hey", "conf": 0.553, "start": 6.48, "end": 9.45},
            {"word": "jarvis", "conf": 1.0, "start": 9.45, "end": 10.02},
        ]})
        verifier = self.verifier()
        detector = WakeWordDetector(recognizer, verifier)
        self.assertTrue(detector.accept_audio(b"\x01\x00"))
        verifier.matches.assert_called_once_with(6.48, 10.02)
        self.assertTrue(detector.evidence.allows_greeting_alias)

    def test_rescue_gaps_and_alias_duration_remain_bounded(self):
        for greeting, duration, gap, accepted in (("hey", 3.0, 1.2, True), ("hey", 0.3, 1.200001, False),
                                                 ("a", 1.2, 0.0, True), ("a", 1.200001, 0.0, False),
                                                 ("a", 0.3, 1.200001, False)):
            with self.subTest(greeting=greeting, duration=duration, gap=gap):
                recognizer = self.recognizer()
                recognizer.Result.return_value = json.dumps({"text": greeting + " jarvis", "result": [
                    {"word": greeting, "conf": 0.55 if greeting == "hey" else 1.0, "start": 1.0, "end": 1.0 + duration},
                    {"word": "jarvis", "conf": 1.0, "start": 1.0 + duration + gap, "end": 1.6 + duration + gap},
                ]})
                self.assertEqual(WakeWordDetector(recognizer, self.verifier()).accept_audio(b"\x01\x00"), accepted)

    def test_evidence_alias_property_rejects_invalid_fields(self):
        evidence = WakeEvidence("hey", 1.0, 1.9, 0.55, 0.99, True)
        self.assertTrue(evidence.allows_greeting_alias)
        for field, value in (("greeting", "hello"), ("phrase_start", -1), ("phrase_end", 1.0),
                             ("phrase_start", True), ("phrase_end", float("nan")),
                             ("greeting_confidence", 1.1), ("greeting_confidence", 0.49),
                             ("name_confidence", 0.899999), ("name_confidence", float("inf")),
                             ("acoustically_verified", 1), ("acoustically_verified", False)):
            with self.subTest(field=field, value=value):
                self.assertFalse(replace(evidence, **{field: value}).allows_greeting_alias)


class WakeGainTests(unittest.TestCase):
    def test_prefix_threshold_mapping_preserves_baseline_and_is_monotonic(self):
        self.assertEqual([prefix_score_threshold(value) for value in (0, 25, 50, 75, 95, 100)],
                         [0.75, 0.75, 0.75, 0.625, 0.525, 0.5])
        thresholds = [prefix_score_threshold(value) for value in range(101)]
        self.assertEqual(thresholds, sorted(thresholds, reverse=True))
        self.assertTrue(all(0.5 <= threshold <= 0.75 for threshold in thresholds))

    def test_prefix_threshold_uses_the_existing_sensitivity_validation(self):
        self.assertEqual(prefix_score_threshold("95"), 0.525)
        for value in (-1, 101, True, None, 95.0, "NaN"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                prefix_score_threshold(value)

    def test_gain_increases_monotonically_with_baseline_unchanged(self):
        self.assertEqual([input_gain(value) for value in (0, 25, 50, 75, 100)], [0.25, 0.5, 1, 2, 4])
        gains = [input_gain(value) for value in range(101)]
        self.assertEqual(gains, sorted(set(gains)))

    def test_boost_preserves_sample_count_and_polarity(self):
        source = array.array("h", [0, 100, -100, 1000, -2000]).tobytes()
        self.assertEqual(array.array("h", amplify_pcm(source, input_gain(75))).tolist(), [0, 200, -200, 2000, -4000])
        self.assertEqual(len(amplify_pcm(source, input_gain(100))), len(source))
        self.assertEqual(array.array("h", amplify_pcm(source, input_gain(0))).tolist(), [0, 25, -25, 250, -500])

    def test_default_level_and_silence_are_bit_exact(self):
        source = array.array("h", [-32768, -100, 0, 100, 32767]).tobytes()
        self.assertIs(amplify_pcm(source, input_gain(50)), source)
        self.assertEqual(amplify_pcm(b"\x00" * 3200, input_gain(100)), b"\x00" * 3200)
        self.assertEqual(amplify_pcm(b"", input_gain(100)), b"")

    def test_peak_limiter_prevents_overflow_without_flat_topping(self):
        source = array.array("h", [-20000, -10000, 0, 10000, 20000]).tobytes()
        samples = array.array("h", amplify_pcm(source, input_gain(100))).tolist()
        self.assertEqual(samples, [-32767, -16384, 0, 16384, 32767])
        full_scale = array.array("h", [-32768, -10000, 10000, 32767]).tobytes()
        self.assertEqual(amplify_pcm(full_scale, input_gain(100)), full_scale)

    def test_invalid_sensitivity_never_starts_a_microphone(self):
        runtime = mock.Mock()
        for value in (-1, 101, "NaN", True):
            with self.subTest(value=value), self.assertRaises(ValueError):
                WakeListener(runtime, sensitivity=value)
        runtime.create_wake_recognizer.assert_not_called()


class WakeLexicalPrefixTests(unittest.TestCase):
    def setUp(self):
        self.recognizer = mock.Mock()
        self.recognizer.AcceptWaveform.return_value = False
        self.recognizer.PartialResult.return_value = json.dumps({"partial": "hey jarvis"})
        self.verifier = mock.Mock()
        self.verifier.matches_streaming.return_value = False
        self.transcribe = mock.Mock(return_value="Hey Jarvis, help")
        self.detector = WakeWordDetector(self.recognizer, self.verifier, self.transcribe)

    def feed(self, seconds=0.1, amplitude=100):
        return self.detector.accept_audio(array.array("h", [amplitude] * round(seconds * 16000)).tobytes())

    def test_exact_independent_prefix_can_wake_without_acoustic_match(self):
        for attempt in range(3):
            self.assertFalse(self.feed())
        self.assertTrue(self.feed())
        self.transcribe.assert_called_once_with(0.0)
        evidence = self.detector.evidence
        self.assertTrue(evidence.lexical_prefix_verified)
        self.assertTrue(evidence.verified_prefix)
        self.assertFalse(evidence.acoustically_verified)
        self.assertFalse(evidence.exact_prefix_confirmed)
        self.assertFalse(evidence.allows_name_alias)
        self.assertFalse(evidence.allows_greeting_alias)
        with self.assertRaises(FrozenInstanceError):
            evidence.lexical_prefix_confirmed = False

    def test_unavailable_acoustic_verifier_preserves_independent_confirmation(self):
        self.detector = WakeWordDetector(self.recognizer, None, self.transcribe)
        for attempt in range(3):
            self.assertFalse(self.feed())
        self.assertTrue(self.feed())
        self.assertTrue(self.detector.evidence.lexical_prefix_verified)

    def test_failed_optional_acoustic_inference_does_not_bypass_either_decoder(self):
        self.verifier.accept_audio.side_effect = RuntimeError("unavailable")
        for attempt in range(3):
            self.assertFalse(self.feed())
        self.assertTrue(self.feed())
        self.transcribe.assert_called_once()
        self.assertFalse(self.detector.evidence.acoustically_verified)

    def test_partial_text_without_independent_transcriber_never_wakes(self):
        self.detector = WakeWordDetector(self.recognizer, self.verifier)
        for attempt in range(30):
            self.assertFalse(self.feed())
        self.transcribe.assert_not_called()

    def test_digital_silence_cannot_schedule_lexical_confirmation(self):
        for attempt in range(30):
            self.assertFalse(self.feed(amplitude=0))
        self.transcribe.assert_not_called()

    def test_leading_pair_requires_audio_spaced_observations(self):
        for attempt in range(10):
            self.assertFalse(self.feed(seconds=0.01))
        self.assertFalse(self.feed(seconds=0.11))
        self.transcribe.assert_not_called()
        self.assertTrue(self.feed(seconds=0.1))

    def test_name_aliases_greeting_aliases_and_mentions_do_not_schedule(self):
        for text in ("jarvis", "a jarvis", "hey javas", "hey javascript", "hello jarvis",
                     "tell me about hey jarvis", "hey jarvison", ""):
            with self.subTest(text=text):
                self.detector = WakeWordDetector(self.recognizer, None, self.transcribe)
                self.recognizer.PartialResult.return_value = json.dumps({"partial": text})
                for attempt in range(20):
                    self.assertFalse(self.feed())
        self.transcribe.assert_not_called()

    def test_independent_confirmation_must_use_exact_leading_address(self):
        for transcript in ("Hey Javas", "A Jarvis", "Hello Jarvis", "Tell me about Hey Jarvis", "Jarvis", "", True):
            with self.subTest(transcript=transcript):
                self.detector = WakeWordDetector(self.recognizer, None, self.transcribe)
                self.transcribe.reset_mock()
                self.transcribe.return_value = transcript
                for attempt in range(30):
                    self.assertFalse(self.feed())
                self.assertEqual(self.transcribe.call_count, 3)
                self.assertIsNone(self.detector.evidence)

    def test_transient_partial_correction_requires_fresh_stability(self):
        self.assertFalse(self.feed())
        self.assertFalse(self.feed())
        self.recognizer.PartialResult.return_value = json.dumps({"partial": "hey services"})
        self.assertFalse(self.feed())
        self.recognizer.PartialResult.return_value = json.dumps({"partial": "hey jarvis"})
        for attempt in range(3):
            self.assertFalse(self.feed())
        self.transcribe.assert_not_called()
        self.assertTrue(self.feed())

    def test_correction_after_failed_confirmation_expires_that_candidate(self):
        self.transcribe.return_value = ""
        for attempt in range(4):
            self.assertFalse(self.feed())
        self.transcribe.assert_called_once()
        self.recognizer.PartialResult.return_value = json.dumps({"partial": "hey services"})
        self.assertFalse(self.feed())
        self.recognizer.PartialResult.return_value = json.dumps({"partial": "hey jarvis"})
        self.transcribe.return_value = "Hey Jarvis"
        for attempt in range(30):
            self.assertFalse(self.feed())
        self.transcribe.assert_called_once()

    def test_retry_origin_and_budget_do_not_follow_newer_command_words(self):
        self.recognizer.PartialResult.return_value = json.dumps({"partial": "earlier words"})
        for attempt in range(20):
            self.assertFalse(self.feed())
        self.recognizer.PartialResult.return_value = json.dumps({"partial": "hey jarvis"})
        self.transcribe.return_value = "Earlier words Hey Jarvis"
        for attempt in range(4):
            self.assertFalse(self.feed())
        self.recognizer.PartialResult.return_value = json.dumps({"partial": "hey jarvis open the browser"})
        self.detector.partial_origin = 2.1
        for attempt in range(30):
            self.assertFalse(self.feed())
        self.assertEqual(self.transcribe.call_args_list, [mock.call(0.0)] * 3)
        self.assertTrue(self.detector.lexical_expired)

    def test_failed_acoustic_candidate_does_not_disable_later_finalized_segment(self):
        self.verifier.matches_streaming.return_value = True
        self.transcribe.return_value = ""
        for attempt in range(20):
            self.assertFalse(self.feed())
        self.assertEqual(self.transcribe.call_count, 3)
        self.verifier.matches_streaming.return_value = False
        self.recognizer.AcceptWaveform.return_value = True
        self.recognizer.Result.return_value = json.dumps({"text": "unrelated words", "result": []})
        self.assertFalse(self.feed())
        self.recognizer.AcceptWaveform.return_value = False
        self.transcribe.return_value = "Hey Jarvis"
        for attempt in range(3):
            self.assertFalse(self.feed())
        self.assertTrue(self.feed())
        self.assertEqual(self.transcribe.call_count, 4)
        self.assertTrue(self.detector.evidence.lexical_prefix_verified)

    def test_discarded_lexical_detection_does_not_reuse_latched_words(self):
        for attempt in range(4):
            self.feed()
        self.assertTrue(self.detector.detected)
        self.detector.discard_detection()
        for attempt in range(30):
            self.assertFalse(self.feed())
        self.transcribe.assert_called_once()
        self.assertIsNone(self.detector.evidence)

    def test_lexical_provenance_rejects_combined_flags_and_invalid_metadata(self):
        evidence = WakeEvidence("hey", 0.0, 1.0, None, None, False, lexical_prefix_confirmed=True)
        for field, values in {
            "lexical_prefix_confirmed": (False, 1, None),
            "prefix_confirmed": (True, 1, None),
            "name_alias_confirmed": (True, 1, None),
            "acoustically_verified": (True, 0, None),
            "greeting": ("a", "hello", None),
            "phrase_start": (True, -1, 1, math.nan),
            "phrase_end": (True, 0, math.inf),
            "greeting_confidence": (0.99, True, 0),
            "name_confidence": (0.99, True, 0),
        }.items():
            for value in values:
                with self.subTest(field=field, value=value):
                    invalid = replace(evidence, **{field: value})
                    self.assertFalse(invalid.lexical_prefix_verified)
                    self.assertFalse(invalid.verified_prefix)
                    self.assertFalse(invalid.allows_name_alias)
                    self.assertFalse(invalid.allows_greeting_alias)

    def test_truthy_lexical_flag_invalidates_existing_alias_permissions(self):
        for evidence in (WakeEvidence("hey", 0.0, 1.0, None, None, True, True),
                         WakeEvidence("hey", 0.0, 1.0, None, None, True, name_alias_confirmed=True),
                         WakeEvidence("a", 0.0, 1.0, 0.9, 0.99, True)):
            for value in (True, 1, None):
                with self.subTest(evidence=evidence, value=value):
                    invalid = replace(evidence, lexical_prefix_confirmed=value)
                    self.assertFalse(invalid.verified_prefix)
                    self.assertFalse(invalid.allows_name_alias)
                    self.assertFalse(invalid.allows_greeting_alias)


class RawQuietBoundaryTests(unittest.TestCase):
    def frame(self, amplitude):
        return array.array("h", [amplitude] * 320).tobytes()

    def test_background_estimate_uses_quiet_frames_inside_the_recorded_prefix(self):
        boundary = RawQuietBoundary()
        boundary.accept_audio(self.frame(30) * 40 + self.frame(180) * 70)
        self.assertAlmostEqual(boundary.background_rms(), 30 / 32768)

    def test_background_estimate_requires_half_a_second_of_low_level_evidence(self):
        boundary = RawQuietBoundary()
        boundary.accept_audio(self.frame(30) * 24 + self.frame(180) * 30)
        self.assertEqual(boundary.background_rms(), 0.0)
        boundary.accept_audio(self.frame(30))
        self.assertAlmostEqual(boundary.background_rms(), 30 / 32768)

    def test_background_estimate_rejects_silence_noise_only_and_speech_only(self):
        for amplitude in (0, 30, 60, 180):
            with self.subTest(amplitude=amplitude):
                boundary = RawQuietBoundary()
                boundary.accept_audio(self.frame(amplitude) * 100)
                self.assertEqual(boundary.background_rms(), 0.0)

    def test_background_estimate_requires_multiple_contrast_frames_not_one_click(self):
        boundary = RawQuietBoundary()
        boundary.accept_audio(self.frame(30) * 40 + self.frame(1000) * 4)
        self.assertEqual(boundary.background_rms(), 0.0)
        boundary.accept_audio(self.frame(1000))
        self.assertAlmostEqual(boundary.background_rms(), 30 / 32768)

    def test_background_estimate_rejects_high_noise_and_uses_only_recent_contrast(self):
        boundary = RawQuietBoundary()
        boundary.accept_audio(self.frame(50) * 40 + self.frame(1000) * 10)
        self.assertEqual(boundary.background_rms(), 0.0)
        boundary.accept_audio(self.frame(30) * 250)
        self.assertGreater(boundary.signal_peak, 0.02)
        self.assertEqual(boundary.background_rms(), 0.0)

    def test_boundary_requires_one_and_a_half_seconds_of_pcm_quiet(self):
        boundary = RawQuietBoundary()
        for index in range(74):
            self.assertFalse(boundary.accept_audio(self.frame(0)))
        self.assertTrue(boundary.accept_audio(self.frame(0)))

    def test_low_background_after_speech_is_quiet_without_amplification(self):
        boundary = RawQuietBoundary()
        boundary.accept_audio(self.frame(1500) * 5)
        for index in range(74):
            self.assertFalse(boundary.accept_audio(self.frame(30)))
        self.assertTrue(boundary.accept_audio(self.frame(30)))

    def test_constant_low_signal_without_noise_contrast_is_not_a_boundary(self):
        boundary = RawQuietBoundary()
        self.assertFalse(boundary.accept_audio(self.frame(30) * 300))
        self.assertEqual(len(boundary.levels), 250)

    def test_a_quiet_syllable_interrupts_the_silence_interval(self):
        boundary = RawQuietBoundary()
        boundary.accept_audio(self.frame(1500) * 5)
        self.assertFalse(boundary.accept_audio(self.frame(0) * 74))
        self.assertFalse(boundary.accept_audio(self.frame(80)))
        self.assertFalse(boundary.accept_audio(self.frame(0) * 74))
        self.assertTrue(boundary.accept_audio(self.frame(0)))

    def test_incomplete_frame_cannot_reset_before_its_speech_samples_are_checked(self):
        boundary = RawQuietBoundary()
        self.assertTrue(boundary.accept_audio(self.frame(0) * 75))
        speech = self.frame(1500)
        self.assertFalse(boundary.accept_audio(speech[:319]))
        self.assertFalse(boundary.accept_audio(speech[319:]))
        self.assertEqual(boundary.quiet_samples, 0)


class WakeCaptureTests(unittest.TestCase):
    def setUp(self):
        self.clock = 0.0
        self.active = True
        self.deadline = 15
        self.read_count = 0
        self.wake_after = 3
        self.keyword_start = 0.0
        self.keyword_end = 0.3
        self.greeting_duration = 0.05
        self.keyword_gap = 0.0
        self.has_command = False
        self.chunks = []
        self.stop_event = threading.Event()
        self.runtime = mock.Mock()
        recognizer = self.runtime.create_wake_recognizer.return_value
        recognizer.AcceptWaveform.side_effect = lambda audio: self.read_count >= self.wake_after
        recognizer.Result.side_effect = lambda: json.dumps({"text": "hey jarvis" + (" help" if self.has_command else ""), "result": [
            {"word": "hey", "conf": 0.99, "start": self.keyword_start, "end": self.keyword_start + self.greeting_duration},
            {"word": "jarvis", "conf": 0.99, "start": self.keyword_start + self.greeting_duration + self.keyword_gap, "end": self.keyword_end}
        ] + ([{"word": "help", "conf": 0.99, "start": self.keyword_end, "end": self.keyword_end + 0.1}] if self.has_command else [])})
        self.process = mock.Mock()
        self.process.poll.return_value = None
        self.process.stdout.fileno.return_value = 42
        self.start_process = mock.Mock(return_value=self.process)
        self.stop_process = mock.Mock()
        self.on_wake = mock.Mock(return_value=True)
        self.on_level = mock.Mock()
        self.on_ready = mock.Mock(return_value=True)
        self.patch("wake.shutil.which", return_value="/mock/pw-record")
        self.patch("wake.time.monotonic", side_effect=lambda: self.clock)
        self.patch("wake.os.read", side_effect=self.read_audio)
        self.selector = self.patch("wake.selectors.DefaultSelector").return_value
        self.selector.select.side_effect = self.select_audio

    def patch(self, target, **options):
        patcher = mock.patch(target, **options)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def select_audio(self, timeout):
        self.assertLessEqual(timeout, 0.1)
        self.clock += 0.1
        return [True] if self.read_count < len(self.chunks) else []

    def read_audio(self, descriptor, size):
        self.assertEqual(descriptor, 42)
        self.assertEqual(size, 3200)
        chunk = self.chunks[self.read_count]
        self.read_count += 1
        return chunk

    def audio_chunk(self, amplitude=1500):
        return array.array("h", [amplitude] * 1600).tobytes()

    def capture(self, **options):
        listener = WakeListener(self.runtime, **options)
        self.listener = listener
        return listener.capture(
            lambda: self.active and self.clock < self.deadline,
            self.on_wake,
            self.on_level,
            self.stop_event,
            self.start_process,
            self.stop_process,
            on_ready=self.on_ready,
        )

    def assert_process_closed(self):
        self.start_process.assert_called_once()
        self.stop_process.assert_called_once_with(self.process)
        self.selector.close.assert_called_once()
        self.process.stdout.close.assert_called_once()

    def test_delayed_final_keeps_early_command_and_trims_ambient_preroll(self):
        self.wake_after = 45
        self.keyword_start = 1.0
        self.keyword_end = 1.6
        before_wake = [self.audio_chunk(1000 + position) for position in range(45)]
        command = self.audio_chunk(2200)
        self.chunks = before_wake + [command] + [self.audio_chunk(0)] * 20
        result = self.capture()
        expected_prefix = b"".join(before_wake)[24000:] + command
        self.assertTrue(result.startswith(expected_prefix))
        self.assertLessEqual(len(result), len(expected_prefix) + 16 * 3200)
        self.assertEqual(self.on_wake.call_count, 1)
        self.assertLessEqual(self.on_level.call_count, 18)
        self.assertTrue(all(0 <= call.args[0] <= 1 for call in self.on_level.call_args_list))
        self.assert_process_closed()

    def test_retained_audio_includes_hey_before_a_long_gap_to_jarvis(self):
        self.wake_after = 25
        self.keyword_start = 1.0
        self.keyword_end = 2.0
        self.keyword_gap = 0.55
        self.chunks = [self.audio_chunk(1000 + position) for position in range(25)]
        self.on_wake.side_effect = lambda: self.stop_event.set() or True
        result = self.capture()
        self.assertEqual(result, b"".join(self.chunks)[24000:])
        self.assert_process_closed()

    def test_uninterrupted_command_wakes_early_and_keeps_every_command_sample(self):
        self.wake_after = 1000
        recognizer = self.runtime.create_wake_recognizer.return_value
        recognizer.PartialResult.side_effect = lambda: json.dumps({
            "partial": "hey" if self.read_count < 10 else "hey jarvis play some music",
        })
        self.runtime.create_wake_verifier.return_value.matches_streaming.return_value = True
        self.runtime.transcribe.return_value = "Hey Jarvis play some music"
        spoken = [self.audio_chunk(1500 + position * 50) for position in range(20)]
        self.chunks = spoken + [self.audio_chunk(0)] * 20
        woke_after_reads = []
        self.on_wake.side_effect = lambda: woke_after_reads.append(self.read_count) or True
        result = self.capture()
        self.assertEqual(woke_after_reads, [3])
        self.assertTrue(result.startswith(b"".join(spoken)))
        self.assertEqual(result, b"".join(self.chunks[:self.read_count]))
        self.assertLessEqual(self.read_count, 36)
        self.assertIsNone(self.listener.last_evidence.name_confidence)
        self.assertFalse(self.listener.last_evidence.allows_greeting_alias)
        self.assertTrue(self.listener.last_evidence.exact_prefix_confirmed)
        recognizer.Result.assert_not_called()
        self.assert_process_closed()

    def test_streaming_wake_still_allows_a_pause_before_the_command(self):
        self.wake_after = 1000
        recognizer = self.runtime.create_wake_recognizer.return_value
        recognizer.PartialResult.return_value = json.dumps({"partial": "hey jarvis"})
        self.runtime.create_wake_verifier.return_value.matches_streaming.return_value = True
        self.runtime.transcribe.return_value = "Hey Jarvis"
        speech = [self.audio_chunk()] * 4 + [self.audio_chunk(0)] * 30 + [self.audio_chunk(2400)] * 6
        self.chunks = speech + [self.audio_chunk(0)] * 20
        result = self.capture()
        self.assertTrue(result.startswith(b"".join(speech)))
        self.assertLessEqual(self.read_count, 56)
        self.assert_process_closed()

    def test_lexical_confirmation_without_acoustic_verifier_retains_the_complete_command(self):
        self.wake_after = 1000
        recognizer = self.runtime.create_wake_recognizer.return_value
        recognizer.PartialResult.return_value = json.dumps({"partial": "hey jarvis play music"})
        self.runtime.create_wake_verifier.return_value = None
        spoken = [self.audio_chunk(1000 + position * 50) for position in range(20)]
        self.chunks = spoken + [self.audio_chunk(0)] * 20
        woke_after_reads = []
        paths = []

        def transcribe(pathname):
            path = Path(pathname)
            paths.append(path)
            with wave.open(str(path), "rb") as recording:
                self.assertEqual(recording.readframes(recording.getnframes()), b"".join(self.chunks[:self.read_count]))
            self.on_wake.assert_not_called()
            self.on_level.assert_not_called()
            return "Hey Jarvis play music"

        self.runtime.transcribe.side_effect = transcribe
        self.on_wake.side_effect = lambda: woke_after_reads.append(self.read_count) or True
        result = self.capture()
        self.assertEqual(woke_after_reads, [4])
        self.assertTrue(result.startswith(b"".join(spoken)))
        self.assertEqual(result, b"".join(self.chunks[:self.read_count]))
        self.assertLessEqual(self.read_count, 36)
        self.assertTrue(self.listener.last_evidence.lexical_prefix_verified)
        self.assertFalse(self.listener.last_evidence.acoustically_verified)
        self.assertFalse(self.listener.last_evidence.allows_name_alias)
        self.assertFalse(self.listener.last_evidence.allows_greeting_alias)
        self.assertEqual(len(paths), 1)
        self.assertFalse(paths[0].exists())
        recognizer.Result.assert_not_called()
        self.assert_process_closed()

    def test_rejected_lexical_confirmation_never_animates_or_returns_audio(self):
        self.wake_after = 1000
        self.runtime.create_wake_recognizer.return_value.PartialResult.return_value = json.dumps({"partial": "hey jarvis play"})
        self.runtime.create_wake_verifier.return_value = None
        self.runtime.transcribe.return_value = "I said Hey Jarvis play"
        self.chunks = [self.audio_chunk()] * 30
        self.deadline = 4
        self.assertIsNone(self.capture())
        self.assertIsNone(self.listener.last_evidence)
        self.on_wake.assert_not_called()
        self.on_level.assert_not_called()
        self.assertEqual(self.runtime.transcribe.call_count, 3)
        self.assert_process_closed()

    def test_generation_cancelled_during_lexical_confirmation_cannot_wake(self):
        self.wake_after = 1000
        self.runtime.create_wake_recognizer.return_value.PartialResult.return_value = json.dumps({"partial": "hey jarvis play"})
        self.runtime.create_wake_verifier.return_value = None
        self.chunks = [self.audio_chunk()] * 30

        def cancel(pathname):
            self.active = False
            return "Hey Jarvis play music"

        self.runtime.transcribe.side_effect = cancel
        self.assertIsNone(self.capture())
        self.assertIsNone(self.listener.last_evidence)
        self.on_wake.assert_not_called()
        self.on_level.assert_not_called()
        self.assert_process_closed()

    def test_stop_during_lexical_confirmation_cannot_wake(self):
        self.wake_after = 1000
        self.runtime.create_wake_recognizer.return_value.PartialResult.return_value = json.dumps({"partial": "hey jarvis play"})
        self.runtime.create_wake_verifier.return_value = None
        self.chunks = [self.audio_chunk()] * 30

        def stop(pathname):
            self.stop_event.set()
            return "Hey Jarvis play music"

        self.runtime.transcribe.side_effect = stop
        self.assertIsNone(self.capture())
        self.assertIsNone(self.listener.last_evidence)
        self.on_wake.assert_not_called()
        self.on_level.assert_not_called()
        self.assert_process_closed()

    def test_prefix_only_tail_guard_retains_a_short_immediate_command(self):
        self.wake_after = 1000
        self.runtime.create_wake_recognizer.return_value.PartialResult.return_value = json.dumps({"partial": "hey jarvis"})
        self.runtime.create_wake_verifier.return_value.matches_streaming.return_value = True
        self.runtime.transcribe.return_value = "Hey Jarvis"
        phrase_and_command = [self.audio_chunk(1500 + position * 100) for position in range(5)]
        self.chunks = phrase_and_command + [self.audio_chunk(0)] * 60
        result = self.capture()
        self.assertTrue(result.startswith(b"".join(phrase_and_command)))
        self.assertEqual(result, b"".join(self.chunks[:self.read_count]))
        self.assertGreaterEqual(self.read_count, 55)
        self.assertLessEqual(self.read_count, 57)
        self.assertTrue(self.listener.last_evidence.exact_prefix_confirmed)
        self.assert_process_closed()

    def test_cancelled_streaming_capture_never_returns_audio_or_evidence(self):
        self.wake_after = 1000
        recognizer = self.runtime.create_wake_recognizer.return_value
        recognizer.PartialResult.return_value = json.dumps({"partial": "hey jarvis play"})
        self.runtime.create_wake_verifier.return_value.matches_streaming.return_value = True
        self.runtime.transcribe.return_value = "Hey Jarvis play"
        self.chunks = [self.audio_chunk()] * 20

        def cancel(level):
            self.active = False

        self.on_level.side_effect = cancel
        self.assertIsNone(self.capture())
        self.assertIsNone(self.listener.last_evidence)
        self.assert_process_closed()

    def test_streaming_prefix_file_contains_original_audio_and_is_deleted(self):
        self.wake_after = 1000
        recognizer = self.runtime.create_wake_recognizer.return_value
        recognizer.PartialResult.return_value = json.dumps({"partial": "hey job is play music"})
        self.runtime.create_wake_verifier.return_value.matches_streaming.return_value = True
        self.chunks = [self.audio_chunk(1000 + position * 50) for position in range(20)] + [self.audio_chunk(0)] * 20
        paths = []

        def transcribe(pathname):
            path = Path(pathname)
            paths.append(path)
            self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
            with wave.open(str(path), "rb") as recording:
                self.assertEqual((recording.getnchannels(), recording.getsampwidth(), recording.getframerate()), (1, 2, 16000))
                self.assertEqual(recording.readframes(recording.getnframes()), b"".join(self.chunks[:self.read_count]))
            self.on_wake.assert_not_called()
            return "Hey Jarvis play music"

        self.runtime.transcribe.side_effect = transcribe
        result = self.capture()
        self.assertTrue(result.startswith(b"".join(self.chunks[:20])))
        self.assertEqual(len(paths), 1)
        self.assertFalse(paths[0].exists())
        self.assertFalse(paths[0].parent.exists())
        self.assert_process_closed()

    def test_prefix_confirmation_delay_keeps_all_queued_command_audio(self):
        self.wake_after = 1000
        recognizer = self.runtime.create_wake_recognizer.return_value
        recognizer.PartialResult.return_value = json.dumps({"partial": "hey jarvis play music"})
        self.runtime.create_wake_verifier.return_value.matches_streaming.return_value = True
        self.chunks = [self.audio_chunk(1000 + position * 50) for position in range(20)] + [self.audio_chunk(0)] * 20

        def transcribe(pathname):
            self.clock += 6
            return "Hey Jarvis play music"

        self.runtime.transcribe.side_effect = transcribe
        result = self.capture(max_command_seconds=5)
        self.assertTrue(result.startswith(b"".join(self.chunks[:20])))
        self.assert_process_closed()

    def test_unconfirmed_streaming_prefix_never_animates_or_returns_a_command(self):
        self.wake_after = 1000
        recognizer = self.runtime.create_wake_recognizer.return_value
        recognizer.PartialResult.return_value = json.dumps({"partial": "hey jarvis play"})
        self.runtime.create_wake_verifier.return_value.matches_streaming.return_value = True
        self.runtime.transcribe.return_value = "Hey JavaScript"
        self.chunks = [self.audio_chunk()] * 30
        self.deadline = 4
        self.assertIsNone(self.capture())
        self.assertIsNone(self.listener.last_evidence)
        self.on_wake.assert_not_called()
        self.on_level.assert_not_called()
        self.assertEqual(self.runtime.transcribe.call_count, 3)
        self.assert_process_closed()

    def test_cancellation_during_prefix_transcription_cannot_wake(self):
        self.wake_after = 1000
        recognizer = self.runtime.create_wake_recognizer.return_value
        recognizer.PartialResult.return_value = json.dumps({"partial": "hey jarvis play"})
        self.runtime.create_wake_verifier.return_value.matches_streaming.return_value = True
        self.chunks = [self.audio_chunk()] * 30

        def cancel(pathname):
            self.active = False
            return "Hey Jarvis play music"

        self.runtime.transcribe.side_effect = cancel
        self.assertIsNone(self.capture())
        self.assertIsNone(self.listener.last_evidence)
        self.on_wake.assert_not_called()
        self.assert_process_closed()

    def test_stop_event_returns_current_utterance_without_reopening_microphone(self):
        self.chunks = [self.audio_chunk()] * 3 + [self.audio_chunk(2000), self.audio_chunk(2300)]

        def finish_after_two_chunks(level):
            if self.read_count == 4:
                self.stop_event.set()

        self.on_level.side_effect = finish_after_two_chunks
        result = self.capture()
        self.assertEqual(result, b"".join(self.chunks[:4]))
        self.assert_process_closed()

    def test_delayed_followup_keeps_the_same_microphone_open(self):
        greeting = [self.audio_chunk()] * 3
        pause = [self.audio_chunk(0)] * 30
        command = [self.audio_chunk(2200)] * 4
        self.chunks = greeting + pause + command + [self.audio_chunk(0)] * 20
        result = self.capture()
        self.assertTrue(result.startswith(b"".join(greeting + pause + command)))
        self.assertEqual(self.on_wake.call_count, 1)
        self.assert_process_closed()

    def test_wake_only_waits_five_seconds_for_a_command(self):
        self.chunks = [self.audio_chunk()] * 3 + [self.audio_chunk(0)] * 60
        result = self.capture()
        self.assertIsNotNone(result)
        self.assertGreaterEqual(self.clock, 5.2)
        self.assertLess(self.clock, 5.5)
        self.assert_process_closed()

    def test_command_already_in_final_result_uses_normal_silence_timeout(self):
        self.has_command = True
        self.chunks = [self.audio_chunk()] * 3 + [self.audio_chunk(0)] * 60
        self.assertIsNotNone(self.capture())
        self.assertGreaterEqual(self.clock, 1.7)
        self.assertLess(self.clock, 2.0)
        self.assert_process_closed()

    def test_decoder_delay_does_not_discard_queued_command_audio(self):
        self.chunks = [self.audio_chunk()] * 3 + [self.audio_chunk(2100)] * 3 + [self.audio_chunk(0)] * 20
        original_select = self.selector.select.side_effect

        def delayed_select(timeout):
            if self.read_count == 3:
                self.clock += 3
            return original_select(timeout)

        self.selector.select.side_effect = delayed_select
        result = self.capture()
        self.assertTrue(result.startswith(b"".join(self.chunks[:6])))
        self.assert_process_closed()

    def test_quiet_followup_uses_the_recognized_phrase_audio_level(self):
        greeting = [self.audio_chunk(150)] * 3
        pause = [self.audio_chunk(0)] * 10
        command = [self.audio_chunk(150)] * 35
        self.chunks = greeting + pause + command + [self.audio_chunk(0)] * 20
        result = self.capture()
        self.assertTrue(result.startswith(b"".join(greeting + pause + command)))
        self.assertLess(self.clock, 6.5)
        self.assert_process_closed()

    def test_startup_noise_inside_prefix_does_not_prevent_quiet_command_completion(self):
        self.wake_after = 1000
        recognizer = self.runtime.create_wake_recognizer.return_value
        recognizer.PartialResult.side_effect = lambda: json.dumps({
            "partial": "hey jarvis play music" if self.read_count >= 16 else "",
        })
        self.runtime.create_wake_verifier.return_value.matches_streaming.side_effect = lambda *arguments, **options: self.read_count >= 16
        self.runtime.transcribe.return_value = "Hey Jarvis play music"
        prefix = [self.audio_chunk(30)] * 8 + [self.audio_chunk(160)] * 10
        command = [self.audio_chunk(55)] * 60
        self.chunks = prefix + command + [self.audio_chunk(30)] * 30

        result = self.capture(sensitivity=95)

        expected_speech = b"".join(amplify_pcm(chunk, input_gain(95)) for chunk in prefix + command)
        self.assertIsNotNone(result)
        self.assertTrue(result.startswith(expected_speech))
        self.assertGreaterEqual(self.read_count, 93)
        self.assertLessEqual(self.read_count, 94)
        self.assertEqual(self.listener.last_evidence.phrase_start, 0.0)
        self.on_wake.assert_called_once()
        self.assert_process_closed()

    def test_background_noise_after_wake_only_does_not_start_a_phantom_command(self):
        self.wake_after = 1000
        recognizer = self.runtime.create_wake_recognizer.return_value
        recognizer.PartialResult.side_effect = lambda: json.dumps({
            "partial": "hey jarvis" if self.read_count >= 16 else "",
        })
        self.runtime.create_wake_verifier.return_value.matches_streaming.side_effect = lambda *arguments, **options: self.read_count >= 16
        self.runtime.transcribe.return_value = "Hey Jarvis"
        self.chunks = [self.audio_chunk(30)] * 8 + [self.audio_chunk(160)] * 10 + [self.audio_chunk(30)] * 60

        result = self.capture(sensitivity=95)

        self.assertIsNotNone(result)
        self.assertGreaterEqual(self.read_count, 68)
        self.assertLessEqual(self.read_count, 69)
        self.assertEqual(self.listener.last_evidence.phrase_start, 0.0)
        self.on_wake.assert_called_once()
        self.assert_process_closed()

    def test_background_estimate_is_frozen_during_command_capture(self):
        estimate = self.patch("wake.RawQuietBoundary.background_rms", return_value=0.001)
        self.has_command = True
        self.chunks = [self.audio_chunk()] * 3 + [self.audio_chunk(0)] * 20
        self.assertIsNotNone(self.capture())
        estimate.assert_called_once_with()
        self.assert_process_closed()

    def test_microphone_ready_is_published_only_once_after_valid_audio(self):
        self.chunks = [self.audio_chunk()] * 3

        def became_ready():
            self.assertEqual(self.read_count, 1)
            self.on_wake.assert_not_called()
            return True

        self.on_ready.side_effect = became_ready
        self.on_wake.side_effect = lambda: self.stop_event.set() or True
        self.capture()
        self.on_ready.assert_called_once_with()
        self.assert_process_closed()

    def test_rejected_microphone_ready_callback_closes_without_waking(self):
        self.chunks = [self.audio_chunk()] * 3
        self.on_ready.return_value = False
        self.assertIsNone(self.capture())
        self.on_wake.assert_not_called()
        self.on_level.assert_not_called()
        self.assert_process_closed()

    def test_missing_audio_never_marks_the_microphone_ready(self):
        self.deadline = 0.5
        self.assertIsNone(self.capture())
        self.on_ready.assert_not_called()
        self.assert_process_closed()

    def test_cancelled_generation_discards_an_accepted_utterance(self):
        self.chunks = [self.audio_chunk()] * 3

        def cancel(level):
            self.active = False

        self.on_level.side_effect = cancel
        self.assertIsNone(self.capture())
        self.assertIsNone(self.listener.last_evidence)
        self.assert_process_closed()

    def test_rejected_wake_event_discards_audio(self):
        self.chunks = [self.audio_chunk()] * 3
        self.on_wake.return_value = False
        self.assertIsNone(self.capture())
        self.assertIsNone(self.listener.last_evidence)
        self.on_level.assert_not_called()
        self.assert_process_closed()

    def test_no_wake_does_not_publish_levels_or_commands(self):
        self.wake_after = 1000
        self.deadline = 1
        self.chunks = [self.audio_chunk()] * 15
        self.assertIsNone(self.capture())
        self.assertIsNone(self.listener.last_evidence)
        self.on_wake.assert_not_called()
        self.on_level.assert_not_called()
        self.assert_process_closed()

    def test_stale_partial_context_recovers_after_quiet_with_one_open_microphone(self):
        self.deadline = 42
        self.wake_after = 1000
        old_recognizer = self.runtime.create_wake_recognizer.return_value
        old_recognizer.PartialResult.return_value = json.dumps({"partial": "earlier background speech"})
        fresh_recognizer = mock.Mock()
        fresh_recognizer.AcceptWaveform.return_value = False
        fresh_recognizer.PartialResult.side_effect = lambda: json.dumps({
            "partial": "hey jarvis" if self.read_count > 370 else "",
        })
        self.runtime.create_wake_recognizer.side_effect = [old_recognizer, fresh_recognizer]
        old_verifier = self.runtime.create_wake_verifier.return_value
        old_verifier.matches_streaming.return_value = False
        fresh_verifier = mock.Mock()
        fresh_verifier.matches_streaming.side_effect = lambda *arguments, **options: self.read_count >= 373
        self.runtime.create_wake_verifier.side_effect = [old_verifier, fresh_verifier]
        self.runtime.transcribe.return_value = "Hey Jarvis"
        speech = [self.audio_chunk(2200)] * 10
        self.chunks = [self.audio_chunk(1500)] * 20 + [self.audio_chunk(30)] * 350 + speech
        self.on_wake.side_effect = lambda: self.stop_event.set() or True

        result = self.capture(sensitivity=95)

        self.assertIsNotNone(result)
        self.on_wake.assert_called_once()
        self.assertEqual(self.runtime.create_wake_recognizer.call_count, 2)
        self.assertEqual(self.runtime.create_wake_verifier.call_count, 2)
        self.assertTrue(self.listener.last_evidence.exact_prefix_confirmed)
        self.assertLess(self.listener.last_evidence.phrase_end, 4)
        amplified_speech = amplify_pcm(speech[0], input_gain(95))
        self.assertIn(amplified_speech, result)
        old_recognizer.Reset.assert_not_called()
        self.assert_process_closed()

    def test_stale_partial_during_continuous_speech_does_not_reset_or_crop(self):
        self.deadline = 39
        self.wake_after = 1000
        recognizer = self.runtime.create_wake_recognizer.return_value
        recognizer.PartialResult.return_value = json.dumps({"partial": "tell me about hey jarvis"})
        self.runtime.create_wake_verifier.return_value.matches_streaming.return_value = False
        self.chunks = [self.audio_chunk(100)] * 400

        self.assertIsNone(self.capture(sensitivity=95))

        self.runtime.create_wake_recognizer.assert_called_once()
        recognizer.Reset.assert_not_called()
        self.runtime.transcribe.assert_not_called()
        self.on_wake.assert_not_called()
        self.assert_process_closed()

    def test_stale_partial_short_pause_preserves_embedded_mention_context(self):
        self.deadline = 40
        self.wake_after = 1000
        recognizer = self.runtime.create_wake_recognizer.return_value
        recognizer.PartialResult.return_value = json.dumps({"partial": "tell me about hey jarvis"})
        verifier = self.runtime.create_wake_verifier.return_value
        verifier.matches_streaming.side_effect = lambda *arguments, **options: self.read_count >= 375
        self.chunks = [self.audio_chunk(1500)] * 360 + [self.audio_chunk(0)] * 14 + [self.audio_chunk(1800)] * 25

        self.assertIsNone(self.capture())

        self.runtime.create_wake_recognizer.assert_called_once()
        self.runtime.transcribe.assert_not_called()
        self.on_wake.assert_not_called()
        self.assert_process_closed()

    def test_cancellation_during_quiet_context_recovery_cannot_wake(self):
        self.deadline = 40
        self.wake_after = 1000
        recognizer = self.runtime.create_wake_recognizer.return_value
        recognizer.PartialResult.return_value = json.dumps({"partial": "earlier background speech"})
        self.runtime.create_wake_verifier.return_value.matches_streaming.return_value = False

        def create_recognizer():
            if self.runtime.create_wake_recognizer.call_count == 2:
                self.active = False
            return recognizer

        self.runtime.create_wake_recognizer.side_effect = create_recognizer
        self.chunks = [self.audio_chunk(1500)] * 20 + [self.audio_chunk(30)] * 370

        self.assertIsNone(self.capture())

        self.assertEqual(self.runtime.create_wake_recognizer.call_count, 2)
        self.assertIsNone(self.listener.last_evidence)
        self.on_wake.assert_not_called()
        self.runtime.transcribe.assert_not_called()
        self.assert_process_closed()

    def test_existing_cancellation_does_not_load_model_or_start_recording(self):
        self.active = False
        self.assertIsNone(self.capture())
        self.runtime.create_wake_recognizer.assert_not_called()
        self.start_process.assert_not_called()

    def test_existing_stop_event_does_not_start_recording(self):
        self.stop_event.set()
        self.assertIsNone(self.capture())
        self.start_process.assert_not_called()

    def test_continuous_speech_stops_at_command_duration_limit(self):
        self.chunks = [self.audio_chunk()] * 100
        result = self.capture(max_command_seconds=5)
        self.assertIsNotNone(result)
        self.assertGreaterEqual(self.clock, 5.3)
        self.assertLess(self.clock, 5.5)
        self.assertLessEqual(len(result), 54 * 3200)
        self.assert_process_closed()

    def test_closed_microphone_raises_and_releases_process(self):
        self.process.poll.return_value = 1
        with self.assertRaisesRegex(RuntimeError, "Microphone closed"):
            self.capture()
        self.assert_process_closed()

    def test_callback_failure_releases_process(self):
        self.chunks = [self.audio_chunk()] * 3
        self.on_wake.side_effect = RuntimeError("Request cancelled")
        with self.assertRaisesRegex(RuntimeError, "Request cancelled"):
            self.capture()
        self.assertIsNone(self.listener.last_evidence)
        self.assert_process_closed()

    def test_acoustic_rescue_returns_bytes_and_capture_specific_immutable_evidence(self):
        self.chunks = [self.audio_chunk()] * 3
        self.on_level.side_effect = lambda level: self.stop_event.set()
        verifier = self.runtime.create_wake_verifier.return_value
        verifier.matches.return_value = True
        recognizer = self.runtime.create_wake_recognizer.return_value
        original_result = recognizer.Result.side_effect

        def rescued_result():
            result = json.loads(original_result())
            result["text"] = "a jarvis"
            result["result"][0]["word"] = "a"
            return json.dumps(result)

        recognizer.Result.side_effect = rescued_result
        result = self.capture()
        self.assertIsInstance(result, bytes)
        self.assertEqual(result, b"".join(self.chunks))
        evidence = self.listener.last_evidence
        self.assertEqual(evidence, WakeEvidence("a", 0.0, 0.3, 0.99, 0.99, True))
        self.assertTrue(evidence.allows_greeting_alias)
        self.assertEqual(verifier.accept_audio.call_args_list, [mock.call(chunk) for chunk in self.chunks])
        verifier.matches.assert_called_once_with(0.0, 0.3)
        self.assert_process_closed()
        self.assertIsNone(self.listener.capture(lambda: False, self.on_wake, self.on_level, self.stop_event,
                                               self.start_process, self.stop_process))
        self.assertIsNone(self.listener.last_evidence)
        self.assertTrue(evidence.allows_greeting_alias)

    def test_optional_verifier_initialization_failure_preserves_strict_capture(self):
        self.runtime.create_wake_verifier.side_effect = RuntimeError("optional model unavailable")
        self.chunks = [self.audio_chunk()] * 3
        self.on_level.side_effect = lambda level: self.stop_event.set()
        self.assertIsInstance(self.capture(), bytes)
        self.assertEqual(self.listener.last_evidence, WakeEvidence("hey", 0.0, 0.3, 0.99, 0.99, False))
        self.assert_process_closed()

    def test_runtime_without_verifier_method_preserves_strict_capture(self):
        del self.runtime.create_wake_verifier
        self.chunks = [self.audio_chunk()] * 3
        self.on_level.side_effect = lambda level: self.stop_event.set()
        self.assertIsInstance(self.capture(), bytes)
        self.assertFalse(self.listener.last_evidence.acoustically_verified)
        self.assert_process_closed()

    def test_process_cleanup_error_does_not_publish_completed_evidence(self):
        self.chunks = [self.audio_chunk()] * 3
        self.on_level.side_effect = lambda level: self.stop_event.set()
        self.stop_process.side_effect = RuntimeError("cleanup failed")
        with self.assertRaisesRegex(RuntimeError, "cleanup failed"):
            self.capture()
        self.assertIsNone(self.listener.last_evidence)
        self.process.stdout.close.assert_called_once()

    def test_odd_pipe_chunks_preserve_sample_alignment(self):
        complete_audio = self.audio_chunk() * 3
        self.chunks = [complete_audio[:3199], complete_audio[3199:6400], complete_audio[6400:]]

        def finish_after_last_chunk(level):
            if self.read_count == 3:
                self.stop_event.set()

        self.on_level.side_effect = finish_after_last_chunk
        self.assertEqual(self.capture(), complete_audio)
        self.assert_process_closed()

    def test_boost_reaches_both_detectors_and_the_same_returned_utterance(self):
        self.chunks = [self.audio_chunk(100)] * 3 + [self.audio_chunk(0)] * 2 + [self.audio_chunk(40)] * 3 + [self.audio_chunk(0)] * 20
        result = self.capture(sensitivity=75)
        self.assertEqual(result, b"".join(amplify_pcm(chunk, 2) for chunk in self.chunks[:self.read_count]))
        self.assertIn(self.audio_chunk(80) * 3, result)
        expected = [mock.call(self.audio_chunk(200))] * 3
        self.assertEqual(self.runtime.create_wake_recognizer.return_value.AcceptWaveform.call_args_list, expected)
        self.assertEqual(self.runtime.create_wake_verifier.return_value.accept_audio.call_args_list, expected)
        self.assertTrue(self.listener.last_evidence)
        self.assert_process_closed()

    def test_listener_sensitivity_wires_only_the_guarded_prefix_threshold(self):
        self.wake_after = 1000
        self.runtime.create_wake_recognizer.return_value.PartialResult.return_value = json.dumps({"partial": "hey jarvis"})
        verifier = self.runtime.create_wake_verifier.return_value
        verifier.matches_streaming.return_value = True
        self.runtime.transcribe.return_value = "Hey Jarvis help"
        self.chunks = [self.audio_chunk(100)] * 5 + [self.audio_chunk(0)] * 20
        result = self.capture(sensitivity=95)
        self.assertTrue(self.listener.last_evidence.exact_prefix_confirmed)
        self.assertAlmostEqual(self.listener.gain, input_gain(95))
        self.assertEqual(self.listener.prefix_threshold, 0.525)
        self.assertEqual(result, b"".join(amplify_pcm(chunk, input_gain(95)) for chunk in self.chunks[:self.read_count]))
        self.assertTrue(verifier.matches_streaming.call_args_list)
        self.assertEqual({call.kwargs["score_threshold"] for call in verifier.matches_streaming.call_args_list}, {0.525, 0.9})
        self.assert_process_closed()

    def test_high_sensitivity_prefix_confirmation_still_respects_cancellation(self):
        self.wake_after = 1000
        self.runtime.create_wake_verifier.return_value.matches_streaming.return_value = True
        self.chunks = [self.audio_chunk(100)] * 30

        def cancel(pathname):
            self.active = False
            return "Hey Jarvis help"

        self.runtime.transcribe.side_effect = cancel
        self.assertIsNone(self.capture(sensitivity=100))
        self.assertIsNone(self.listener.last_evidence)
        self.on_wake.assert_not_called()
        self.assert_process_closed()

    def test_strong_alias_prefix_confirmation_still_respects_cancellation(self):
        self.wake_after = 1000
        self.runtime.create_wake_verifier.return_value.matches_streaming.return_value = True
        self.chunks = [self.audio_chunk(100)] * 30

        def cancel(pathname):
            self.active = False
            return "Hey Javas help"

        self.runtime.transcribe.side_effect = cancel
        self.assertIsNone(self.capture(sensitivity=100))
        self.assertIsNone(self.listener.last_evidence)
        self.on_wake.assert_not_called()
        self.assert_process_closed()

    def test_strong_alias_wake_tail_guard_preserves_a_paused_followup(self):
        self.wake_after = 1000
        self.runtime.create_wake_recognizer.return_value.PartialResult.return_value = json.dumps({"partial": "hey jarvis"})
        self.runtime.create_wake_verifier.return_value.matches_streaming.return_value = True
        self.runtime.transcribe.return_value = "Hey Javas"
        speech = [self.audio_chunk()] * 4 + [self.audio_chunk(0)] * 30 + [self.audio_chunk(2400)] * 6
        self.chunks = speech + [self.audio_chunk(0)] * 20
        result = self.capture()
        self.assertTrue(result.startswith(b"".join(speech)))
        self.assertTrue(self.listener.last_evidence.strong_alias_prefix_confirmed)
        self.assertFalse(self.listener.last_evidence.exact_prefix_confirmed)
        self.assert_process_closed()

    def test_boost_only_processes_aligned_samples_across_odd_reads(self):
        complete_audio = self.audio_chunk(100) * 3
        self.chunks = [complete_audio[:3199], complete_audio[3199:6400], complete_audio[6400:]]
        self.on_level.side_effect = lambda level: self.stop_event.set()
        self.assertEqual(self.capture(sensitivity=100), self.audio_chunk(400) * 3)
        self.assert_process_closed()

    def test_maximum_sensitivity_does_not_accept_the_name_without_hey(self):
        recognizer = self.runtime.create_wake_recognizer.return_value
        recognizer.Result.side_effect = None
        recognizer.Result.return_value = json.dumps({"text": "jarvis", "result": [
            {"word": "jarvis", "conf": 0.99, "start": 0.0, "end": 0.3}
        ]})
        self.chunks = [self.audio_chunk(100)] * 6
        self.deadline = 1
        self.assertIsNone(self.capture(sensitivity=100))
        self.on_wake.assert_not_called()
        self.on_level.assert_not_called()
        self.assert_process_closed()

    def test_confirmed_keyword_older_than_retained_buffer_never_activates(self):
        self.wake_after = 20
        self.deadline = 3
        self.chunks = [self.audio_chunk()] * 35
        self.assertIsNone(self.capture(pre_roll_seconds=1))
        self.on_wake.assert_not_called()
        self.on_level.assert_not_called()
        self.assert_process_closed()

    def test_keyword_timestamps_beyond_captured_audio_never_activate(self):
        self.keyword_start = 10
        self.keyword_end = 10.6
        self.chunks = [self.audio_chunk()] * 3
        self.deadline = 1
        self.assertIsNone(self.capture())
        self.on_wake.assert_not_called()
        self.assert_process_closed()


if __name__ == "__main__":
    unittest.main()
