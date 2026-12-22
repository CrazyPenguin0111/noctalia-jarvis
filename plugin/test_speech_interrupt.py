import json
import math
import os
import threading
import unittest
from unittest import mock

from speech_interrupt import SpeechInterruptListener, StopPhraseDetector


def final_result(text="jarvis stop", confidence=.99):
    return {"text": text, "result": [
        {"word": word, "conf": confidence, "start": .1 + index * .3, "end": .4 + index * .3}
        for index, word in enumerate(text.split())
    ]}


class StopPhraseDetectorTests(unittest.TestCase):
    def detector(self, result=None):
        recognizer = mock.Mock()
        recognizer.AcceptWaveform.return_value = True
        recognizer.Result.return_value = json.dumps(result or final_result())
        return StopPhraseDetector(recognizer)

    def test_exact_final_phrases_only(self):
        for phrase in ("jarvis stop", "hey jarvis stop", "JARVIS STOP"):
            with self.subTest(phrase=phrase):
                detector = self.detector(final_result(phrase))
                self.assertTrue(detector.accept_audio(bytes(32000)))
                self.assertFalse(detector.accept_audio(bytes(3200)))

    def test_unrelated_ambient_and_longer_phrases_rejected(self):
        for phrase in ("stop", "jarvis", "jarvis pause", "jarrett stop", "hey stop", "hey jarvis",
                       "jarvis stop please", "jarvis stop and open files", "hey jarvis stop now"):
            with self.subTest(phrase=phrase):
                self.assertFalse(self.detector(final_result(phrase)).accept_audio(bytes(96000)))

    def test_single_partial_never_accepted(self):
        detector = self.detector()
        detector.recognizer.AcceptWaveform.return_value = False
        detector.recognizer.PartialResult.return_value = '{"partial":"jarvis stop"}'
        self.assertFalse(detector.accept_audio(bytes(32000)))
        detector.recognizer.Result.assert_not_called()
        detector.recognizer.PartialResult.assert_called_once()

    def partial_detector(self, partial="jarvis stop"):
        detector = self.detector()
        detector.recognizer.AcceptWaveform.return_value = False
        detector.recognizer.PartialResult.return_value = json.dumps({"partial": partial})
        return detector

    def test_stable_contiguous_partial_pair_requires_audio_time(self):
        for text in ("jarvis stop", "hey jarvis stop", "reply words jarvis stop more reply words"):
            detector = self.partial_detector(text)
            self.assertEqual([detector.accept_audio(bytes(3200)) for _ in range(4)], [False, False, False, True])

    def test_three_observations_can_suffice_when_pcm_spaced_long_enough(self):
        detector = self.partial_detector()
        self.assertEqual([detector.accept_audio(bytes(6400)) for _ in range(3)], [False, False, True])

    def test_many_tiny_chunks_cannot_fake_stability(self):
        detector = self.partial_detector()
        self.assertFalse(any(detector.accept_audio(bytes(2)) for _ in range(100)))
        self.assertEqual(detector._partial_observations, 1)

    def test_empty_audio_does_not_add_observations(self):
        detector = self.partial_detector()
        self.assertFalse(any(detector.accept_audio(b"") for _ in range(10)))
        detector.recognizer.PartialResult.assert_not_called()

    def test_partial_nearwords_and_spoken_echo_rewrite_do_not_match(self):
        for partial in ("stop", "jarvis", "jarrett stop", "javascript stopped", "jarvis stopped",
                        "jarvis stopping", "jarvis top", "jarvis followed by the word stop"):
            detector = self.partial_detector(partial)
            self.assertFalse(any(detector.accept_audio(bytes(3200)) for _ in range(20)))

    def test_partial_correction_and_missing_pair_reset_stability(self):
        for correction in ("jarvis stopped", "the weather is clear", ""):
            detector = self.partial_detector()
            detector.recognizer.PartialResult.side_effect = [json.dumps({"partial": text}) for text in
                ["jarvis stop", "jarvis stop", correction, "jarvis stop", "jarvis stop", "jarvis stop", "jarvis stop"]]
            self.assertEqual([detector.accept_audio(bytes(3200)) for _ in range(7)],
                             [False, False, False, False, False, False, True])

    def test_prefix_revision_resets_partial_candidate(self):
        detector = self.partial_detector()
        detector.recognizer.PartialResult.side_effect = [json.dumps({"partial": text}) for text in
            ["rain jarvis stop", "rain jarvis stop", "cloud jarvis stop", "cloud jarvis stop",
             "cloud jarvis stop now", "cloud jarvis stop more reply"]]
        self.assertEqual([detector.accept_audio(bytes(3200)) for _ in range(6)],
                         [False, False, False, False, False, True])

    def test_invalid_partial_resets_and_does_not_keep_prior_candidate(self):
        for invalid in ("broken json", "[]", '{"partial":null}', "x" * 17000,
                        json.dumps({"partial": "x" * 5000}), json.dumps({"partial": "x " * 513 + "jarvis stop"})):
            detector = self.partial_detector()
            detector.accept_audio(bytes(3200))
            detector.recognizer.PartialResult.return_value = invalid
            self.assertFalse(detector.accept_audio(bytes(3200)))
            self.assertIsNone(detector._partial_key)

    def test_expired_partial_does_not_rearm_until_corrected(self):
        detector = self.partial_detector()
        self.assertFalse(detector.accept_audio(bytes(3200)))
        self.assertFalse(detector.accept_audio(bytes(3200)))
        self.assertFalse(detector.accept_audio(bytes(64000)))
        self.assertTrue(detector._partial_expired)
        self.assertFalse(any(detector.accept_audio(bytes(3200)) for _ in range(10)))
        detector.recognizer.PartialResult.return_value = '{"partial":""}'
        detector.accept_audio(bytes(3200))
        detector.recognizer.PartialResult.return_value = '{"partial":"jarvis stop"}'
        self.assertEqual([detector.accept_audio(bytes(3200)) for _ in range(4)], [False, False, False, True])

    def test_finalization_resets_partial_candidate(self):
        detector = self.partial_detector()
        detector.recognizer.AcceptWaveform.side_effect = [False, False, True, False, False, False, False]
        detector.recognizer.Result.return_value = json.dumps(final_result("stop"))
        self.assertEqual([detector.accept_audio(bytes(3200)) for _ in range(7)],
                         [False, False, False, False, False, False, True])

    def test_both_command_words_require_high_confidence(self):
        for index in (1, 2):
            for confidence in (.84999, .85, 1.0):
                result = final_result("hey jarvis stop")
                result["result"][index]["conf"] = confidence
                self.assertEqual(self.detector(result).accept_audio(bytes(32000)), confidence >= .85)

    def test_preceding_playback_words_do_not_hide_terminal_stop(self):
        for phrase in ("the weather is clear jarvis stop", "the weather is clear hey jarvis stop"):
            result = final_result(phrase)
            for word in result["result"][:-2]:
                word["conf"] = .3
            self.assertTrue(self.detector(result).accept_audio(bytes(96000)))

    def test_invalid_leading_word_metadata_still_rejected(self):
        result = final_result("the reply jarvis stop")
        result["result"][0]["conf"] = math.nan
        self.assertFalse(self.detector(result).accept_audio(bytes(64000)))

    def test_low_confidence_optional_hey_does_not_hide_clear_required_pair(self):
        result = final_result("hey jarvis stop")
        result["result"][0]["conf"] = .55
        self.assertTrue(self.detector(result).accept_audio(bytes(32000)))

    def test_invalid_metadata_rejected(self):
        for index in (0, 1):
            for field, value in (("conf", True), ("conf", math.nan), ("conf", math.inf), ("conf", 1.1),
                                 ("start", -1), ("start", "0"), ("start", True), ("end", math.inf),
                                 ("end", 0), ("end", .11), ("end", 8)):
                with self.subTest(index=index, field=field, value=value):
                    result = final_result()
                    result["result"][index][field] = value
                    self.assertFalse(self.detector(result).accept_audio(bytes(32000)))

    def test_missing_conflicting_and_nonobject_metadata_rejected(self):
        cases = [{"text": "jarvis stop"}, {"text": "jarvis stop", "result": []},
                 {"text": "jarvis stop", "result": [1, 2]},
                 {"text": "jarvis stop", "result": [{"word": "jarvis"}, {"word": "stop"}]},
                 dict(final_result(), text="jarrett stop"), ["jarvis stop"]]
        for result in cases:
            self.assertFalse(self.detector(result).accept_audio(bytes(32000)))

    def test_overlapping_and_excessive_gaps_rejected(self):
        for start in (.2, 1.5):
            result = final_result()
            result["result"][1].update(start=start, end=start + .3)
            self.assertFalse(self.detector(result).accept_audio(bytes(64000)))

    def test_old_and_future_final_rejected(self):
        self.assertFalse(self.detector().accept_audio(bytes(128000)))
        self.assertFalse(self.detector().accept_audio(bytes(3200)))

    def test_rejected_final_does_not_poison_next_phrase(self):
        detector = self.detector(final_result("stop"))
        self.assertFalse(detector.accept_audio(bytes(16000)))
        detector.recognizer.Result.return_value = json.dumps(final_result())
        self.assertTrue(detector.accept_audio(bytes(16000)))


class SpeechInterruptListenerTests(unittest.TestCase):
    def setUp(self):
        self.runtime = mock.Mock()
        self.listener = SpeechInterruptListener(self.runtime)
        self.process = mock.Mock()
        self.process.poll.return_value = None
        self.stop_process = mock.Mock()
        self.listener._process = self.process
        self.listener._stop_process = self.stop_process
        self.selector = mock.Mock()
        self.selector.select.return_value = [True]

    def run_listener(self, audio=None, should_continue=None, on_stop=None):
        with mock.patch("speech_interrupt.selectors.DefaultSelector", return_value=self.selector):
            with mock.patch("speech_interrupt.os.read", side_effect=audio or [bytes(3200), b""]):
                self.listener._run(self.process, should_continue or (lambda: True), on_stop or mock.Mock())

    def test_match_stops_once_and_always_closes_owned_capture(self):
        self.listener.detector = mock.Mock()
        self.listener.detector.accept_audio.return_value = True
        on_stop = mock.Mock()
        self.run_listener(on_stop=on_stop)
        on_stop.assert_called_once_with()
        self.stop_process.assert_called_once_with(self.process)
        self.process.stdout.close.assert_called_once_with()
        self.selector.close.assert_called_once_with()

    def test_stale_after_recognition_cannot_cancel(self):
        live = True

        def recognize(audio):
            nonlocal live
            live = False
            return True

        self.listener.detector = mock.Mock()
        self.listener.detector.accept_audio.side_effect = recognize
        on_stop = mock.Mock()
        self.run_listener(should_continue=lambda: live, on_stop=on_stop)
        on_stop.assert_not_called()
        self.stop_process.assert_called_once()

    def test_stopped_worker_never_reads_or_cancels(self):
        self.listener._stop.set()
        self.listener.detector = mock.Mock()
        on_stop = mock.Mock()
        self.run_listener(on_stop=on_stop)
        self.listener.detector.accept_audio.assert_not_called()
        on_stop.assert_not_called()

    def test_microphone_exit_and_decoder_failure_are_quiet(self):
        for failure in (False, True):
            self.setUp()
            self.listener.detector = mock.Mock()
            self.listener.detector.accept_audio.side_effect = RuntimeError("private audio detail")
            if not failure:
                self.process.poll.return_value = 1
            on_stop = mock.Mock()
            self.run_listener(on_stop=on_stop)
            on_stop.assert_not_called()
            self.stop_process.assert_called_once()

    def test_odd_pcm_boundaries_preserved_and_eof_exits(self):
        self.listener.detector = mock.Mock()
        self.listener.detector.accept_audio.return_value = False
        self.run_listener(audio=[b"a", b"bc", b"d", b""])
        self.assertEqual(self.listener.detector.accept_audio.call_args_list, [mock.call(b"ab"), mock.call(b"cd")])

    def test_close_is_idempotent_and_never_joins_itself(self):
        self.listener._thread = threading.current_thread()
        self.listener.close()
        self.listener.close()
        self.stop_process.assert_called_once_with(self.process)

    def test_close_joins_worker_with_bound(self):
        thread = mock.Mock(ident=123)
        self.listener._thread = thread
        self.listener.close()
        thread.join.assert_called_once_with(timeout=3.5)

    def test_no_process_starts_when_playback_is_not_active(self):
        spawn = mock.Mock()
        self.assertFalse(self.listener.start(lambda: False, mock.Mock(), spawn, self.stop_process))
        spawn.assert_not_called()

    def test_no_process_starts_without_pw_record(self):
        spawn = mock.Mock()
        with mock.patch("speech_interrupt.shutil.which", return_value=None):
            self.assertFalse(self.listener.start(lambda: True, mock.Mock(), spawn, self.stop_process))
        spawn.assert_not_called()

    def test_playback_ending_during_capture_spawn_cleans_without_thread(self):
        should_continue = mock.Mock(side_effect=[True, False])
        spawn = mock.Mock(return_value=self.process)
        with mock.patch("speech_interrupt.shutil.which", return_value="/usr/bin/pw-record"):
            self.assertFalse(self.listener.start(should_continue, mock.Mock(), spawn, self.stop_process))
        self.assertIsNone(self.listener._thread)
        self.stop_process.assert_called_once_with(self.process)
        self.assertEqual(spawn.call_args.args[0], ["pw-record", "--raw", "--rate", "16000", "--channels", "1", "--format", "s16", "-"])

    def test_thread_start_failure_closes_capture_and_descriptor(self):
        thread = mock.Mock(ident=None)
        thread.start.side_effect = RuntimeError("Thread unavailable")
        with mock.patch("speech_interrupt.shutil.which", return_value="/usr/bin/pw-record"):
            with mock.patch("speech_interrupt.threading.Thread", return_value=thread):
                with self.assertRaises(RuntimeError):
                    self.listener.start(lambda: True, mock.Mock(), mock.Mock(return_value=self.process), self.stop_process)
        self.stop_process.assert_called_once_with(self.process)
        self.process.stdout.close.assert_called_once()
        thread.join.assert_not_called()

    def test_selector_failure_still_closes_capture(self):
        self.selector.register.side_effect = OSError("No descriptor")
        on_stop = mock.Mock()
        self.run_listener(on_stop=on_stop)
        on_stop.assert_not_called()
        self.stop_process.assert_called_once_with(self.process)
        self.process.stdout.close.assert_called_once()

    def test_descriptor_cleanup_errors_do_not_skip_microphone_stop(self):
        self.selector.close.side_effect = OSError("Already closed")
        self.process.stdout.close.side_effect = OSError("Already closed")
        self.process.poll.return_value = 0
        self.run_listener()
        self.stop_process.assert_called_once_with(self.process)

    def test_close_is_safe_from_recognition_callback(self):
        self.listener.detector = mock.Mock()
        self.listener.detector.accept_audio.return_value = True
        self.listener._thread = threading.current_thread()
        self.run_listener(on_stop=self.listener.close)
        self.assertTrue(self.listener._stop.is_set())
        self.stop_process.assert_called_once_with(self.process)

    def test_real_thread_with_private_pipe_cleans_on_close(self):
        read_descriptor, write_descriptor = os.pipe()
        reader = os.fdopen(read_descriptor, "rb", buffering=0)
        self.addCleanup(os.close, write_descriptor)
        process = mock.Mock(stdout=reader)
        process.poll.return_value = None
        listener = SpeechInterruptListener(self.runtime)
        self.addCleanup(listener.close)
        stopped = threading.Event()

        def stop_process(active_process):
            self.assertIs(active_process, process)
            process.poll.return_value = 0
            stopped.set()

        with mock.patch("speech_interrupt.shutil.which", return_value="/usr/bin/pw-record"):
            self.assertTrue(listener.start(lambda: True, mock.Mock(), mock.Mock(return_value=process), stop_process))
        listener.close()
        self.assertTrue(stopped.is_set())
        self.assertFalse(listener._thread.is_alive())
        self.assertTrue(reader.closed)


if __name__ == "__main__":
    unittest.main()
