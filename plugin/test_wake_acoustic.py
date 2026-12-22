import math
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import wake_acoustic

try:
    import numpy as np
except ImportError:
    np = None


class FakeSession:
    def __init__(self, kind, score=0.9):
        self.kind = kind
        self.score = score
        self.calls = []
        self.fail = False

    def get_inputs(self):
        return [mock.Mock(name="input", shape=[1, 16, 96])]

    def run(self, _, arguments):
        if self.fail:
            raise RuntimeError("private inference details")
        value = next(iter(arguments.values()))
        self.calls.append(value.copy())
        if self.kind == "mel":
            return [np.zeros((1, 1, value.shape[1] // 160 - 3, 32), dtype=np.float32)]
        if self.kind == "embedding":
            return [np.zeros((value.shape[0], 1, 1, 96), dtype=np.float32)]
        return [np.array([[self.score]], dtype=np.float32)]


@unittest.skipIf(np is None, "NumPy not installed")
class AcousticWakeVerifierTests(unittest.TestCase):
    def setUp(self):
        self.sessions = tuple(FakeSession(kind) for kind in ("mel", "embedding", "classifier"))
        self.identity = mock.patch.object(wake_acoustic, "_model_identity", return_value=())
        self.loader = mock.patch.object(wake_acoustic, "_load_models", return_value=(
            np, self.sessions, np.zeros((16, 96), dtype=np.float32),
        ))
        self.identity.start()
        self.loader.start()
        self.addCleanup(self.identity.stop)
        self.addCleanup(self.loader.stop)
        self.verifier = wake_acoustic.AcousticWakeVerifier("/not/used")

    def frames(self, count):
        self.verifier.feed(bytes(wake_acoustic.FRAME_BYTES * count))

    def test_initial_state(self):
        self.assertTrue(self.verifier.available)
        self.assertEqual(self.verifier.reason, "ready")
        self.assertEqual(self.verifier.diagnostics["frames"], 0)
        self.assertFalse(self.verifier.matches(0, 1))

    def test_first_five_scores_are_suppressed(self):
        self.frames(5)
        self.assertEqual([window.score for window in self.verifier._windows], [0] * 5)
        self.assertFalse(self.verifier.matches(0, .4))
        self.frames(1)
        self.assertGreater(self.verifier.diagnostics["last_score"], .5)
        self.assertTrue(self.verifier.matches(.1, .48))

    def test_chunks_preserve_split_pcm_samples_and_exact_frame_clock(self):
        audio = np.arange(1280 * 8 + 1, dtype=np.int16).astype("<i2").tobytes()
        offset = 0
        for size in (1, 7, 2501, 321, 8193, len(audio)):
            self.verifier.feed(audio[offset:offset + size])
            offset += size
        self.assertTrue(self.verifier.available)
        self.assertEqual(self.verifier.diagnostics["frames"], 8)
        self.assertEqual(self.verifier.diagnostics["processed_seconds"], .64)
        self.assertEqual(bytes(self.verifier._pending), audio[-2:])
        np.testing.assert_array_equal(self.sessions[0].calls[0], np.arange(1280, dtype=np.float32)[None, :])
        np.testing.assert_array_equal(self.sessions[0].calls[1], np.arange(800, 2560, dtype=np.float32)[None, :])

    def test_empty_and_alias_feed(self):
        self.verifier.accept_audio(b"")
        self.verifier.accept_audio(memoryview(bytes(wake_acoustic.FRAME_BYTES)))
        self.assertEqual(self.verifier.diagnostics["frames"], 1)

    def test_logical_windows_have_exact_sample_endpoints(self):
        self.frames(20)
        window = self.verifier._windows[-1]
        self.assertEqual(window.end, 1.6)
        self.assertAlmostEqual(window.start, .32)
        self.assertAlmostEqual(window.end - window.start, 1.28)

    def test_mel_and_embedding_shapes_match_upstream(self):
        self.frames(20)
        self.assertEqual(self.sessions[0].calls[0].shape, (1, 1280))
        self.assertTrue(all(value.shape == (1, 1760) for value in self.sessions[0].calls[1:]))
        self.assertTrue(all(value.shape == (1, 76, 32, 1) for value in self.sessions[1].calls))
        self.assertTrue(all(value.shape == (1, 16, 96) for value in self.sessions[2].calls))
        self.assertEqual(self.verifier._raw.size, 1760)
        self.assertEqual(self.verifier._mel.shape, (76, 32))
        self.assertEqual(self.verifier._features.shape, (16, 96))

    def set_windows(self, windows, current=10):
        self.verifier._samples = int(current * 16000)
        self.verifier._windows.clear()
        self.verifier._windows.extend(wake_acoustic.ScoreWindow(*window) for window in windows)

    def test_matches_requires_threshold_and_near_phrase_end(self):
        self.set_windows([(8.72, 10, .5)])
        self.assertTrue(self.verifier.matches(9, 9.2))
        self.assertFalse(self.verifier.matches(9, 9.19))
        self.set_windows([(8.56, 9.84, .5)])
        self.assertTrue(self.verifier.matches(9, 10))
        self.set_windows([(8.55, 9.83, .9)])
        self.assertFalse(self.verifier.matches(9, 10))
        self.set_windows([(8.72, 10, .499999)])
        self.assertFalse(self.verifier.matches(9, 10))

    def test_padded_greeting_start_does_not_require_full_window_coverage(self):
        self.set_windows([(8.88, 10.16, .9)], current=11)
        self.assertTrue(self.verifier.matches(6.48, 10.02))

    def test_streaming_match_needs_two_consecutive_stronger_frames(self):
        for scores, expected in (((.75, .75), True), ((.9, .749999), False),
                                  ((.5, .5), False), ((.99, .99), True)):
            with self.subTest(scores=scores):
                self.set_windows([(8.64, 9.92, scores[0]), (8.72, 10.0, scores[1])])
                self.assertEqual(self.verifier.matches_streaming(9.2, 10.0), expected)
        self.set_windows([(8.72, 10.0, .99)])
        self.assertFalse(self.verifier.matches_streaming(9.2, 10.0))

    def test_lower_prefix_threshold_is_opt_in_and_still_requires_two_frames(self):
        self.set_windows([(8.64, 9.92, .60), (8.72, 10.0, .60)])
        self.assertFalse(self.verifier.matches_streaming(9.2, 10.0))
        self.assertTrue(self.verifier.matches_streaming(9.2, 10.0, score_threshold=.525))
        self.assertFalse(self.verifier.matches_streaming(9.2, 10.0, score_threshold=.625))
        self.set_windows([(8.64, 9.92, .499999), (8.72, 10.0, .99)])
        self.assertFalse(self.verifier.matches_streaming(9.2, 10.0, score_threshold=.5))
        self.set_windows([(8.72, 10.0, .99)])
        self.assertFalse(self.verifier.matches_streaming(9.2, 10.0, score_threshold=.5))

    def test_optional_streaming_threshold_fails_closed_when_invalid(self):
        self.set_windows([(8.64, 9.92, .99), (8.72, 10.0, .99)])
        for threshold in (None, False, True, "0.5", math.nan, math.inf, .499999, 1.000001):
            with self.subTest(threshold=threshold):
                self.assertIs(self.verifier.matches_streaming(9.2, 10.0, score_threshold=threshold), False)

    def test_stronger_alias_proof_requires_two_fresh_frames_at_point_nine(self):
        self.set_windows([(8.64, 9.92, .9), (8.72, 10.0, .9)])
        self.assertTrue(self.verifier.matches_streaming(9.68, 10.0, score_threshold=.9))
        self.assertFalse(self.verifier.matches_streaming(9.68, 10.0, score_threshold=1.0))
        self.set_windows([(8.64, 9.92, .899999), (8.72, 10.0, .99)])
        self.assertFalse(self.verifier.matches_streaming(9.68, 10.0, score_threshold=.9))
        self.assertTrue(self.verifier.matches_streaming(9.68, 10.0, score_threshold=.5))
        self.set_windows([(8.24, 9.52, .99), (8.32, 9.60, .99)])
        self.assertFalse(self.verifier.matches_streaming(9.68, 10.0, score_threshold=.9))

    def test_lower_streaming_threshold_does_not_change_final_rescue_or_stale_frame_rules(self):
        self.set_windows([(8.64, 9.92, .5), (8.72, 10.0, .5)])
        self.assertTrue(self.verifier.matches_streaming(9.2, 10.0, score_threshold=.5))
        self.assertTrue(self.verifier.matches(9.2, 10.0))
        self.assertFalse(self.verifier.matches_streaming(9.2, 10.0))
        self.set_windows([(7.44, 8.72, .6), (7.52, 8.80, .6)])
        self.assertFalse(self.verifier.matches_streaming(9.68, 10.0, score_threshold=.5))
        self.assertFalse(self.verifier.matches_streaming(8.0, 8.8, score_threshold=.5))

    def test_streaming_match_rejects_gaps_and_intervening_low_scores(self):
        self.set_windows([(8.56, 9.84, .99), (8.72, 10.0, .99)])
        self.assertFalse(self.verifier.matches_streaming(9.2, 10.0))
        self.set_windows([(8.56, 9.84, .99), (8.64, 9.92, .1), (8.72, 10.0, .99)])
        self.assertFalse(self.verifier.matches_streaming(9.2, 10.0))

    def test_streaming_match_rejects_stale_hits_and_unbounded_intervals(self):
        self.set_windows([(7.44, 8.72, .99), (7.52, 8.80, .99)])
        self.assertFalse(self.verifier.matches_streaming(9.2, 10.0))
        self.assertFalse(self.verifier.matches_streaming(8.0, 8.8))
        self.assertFalse(self.verifier.matches_streaming(7.0, 10.0))
        self.assertTrue(self.verifier.matches_streaming(7.7, 10.0))
        self.assertFalse(self.verifier.matches_streaming(7.699999, 10.0))

    def test_streaming_match_never_counts_a_frame_outside_the_candidate_interval(self):
        self.set_windows([(8.64, 9.92, .99), (8.72, 10.0, .99)])
        self.assertTrue(self.verifier.matches_streaming(9.92, 10.0))
        self.assertFalse(self.verifier.matches_streaming(9.920001, 10.0))
        self.assertFalse(self.verifier.matches_streaming(9.2, 9.99))

    def test_fresh_candidate_probe_excludes_earlier_sustained_events(self):
        self.set_windows([(8.24, 9.52, .99), (8.32, 9.60, .99)])
        self.assertFalse(self.verifier.matches_streaming(10.0 - .32, 10.0))
        self.set_windows([(8.4, 9.68, .75), (8.48, 9.76, .75)])
        self.assertTrue(self.verifier.matches_streaming(10.0 - .32, 10.0))

    def test_streaming_match_validates_times_and_disabled_state(self):
        self.set_windows([(8.64, 9.92, .99), (8.72, 10.0, .99)])
        for start, end in ((True, 10), (9, False), (None, 10), (9, "10"),
                           (math.nan, 10), (9, math.inf), (-1, 10), (10, 10), (9, 10.1)):
            with self.subTest(start=start, end=end):
                self.assertIs(self.verifier.matches_streaming(start, end), False)
        self.verifier.available = False
        self.assertFalse(self.verifier.matches_streaming(9, 10))

    def test_old_hit_cannot_match_later_phrase_with_long_greeting(self):
        self.set_windows([(4.72, 6, .99)], current=11)
        self.assertFalse(self.verifier.matches(2, 10))

    def test_non_overlapping_window_rejected(self):
        self.set_windows([(9, 10.28, .99)], current=11)
        self.assertFalse(self.verifier.matches(8, 8.9))

    def test_malformed_times_rejected(self):
        self.frames(20)
        for start, end in ((True, 1), (0, False), (None, 1), (0, "1"),
                           (math.nan, 1), (0, math.inf), (-1, 1), (1, 1), (1, .5), (0, 1.7)):
            with self.subTest(start=start, end=end):
                self.assertIs(self.verifier.matches(start, end), False)

    def test_history_bounded_and_expired_phrase_rejected(self):
        self.frames(600)
        self.assertLessEqual(len(self.verifier._windows), 438)
        self.assertGreaterEqual(self.verifier._windows[0].end, 48 - 35)
        self.assertFalse(self.verifier.matches(1, 2))
        self.assertTrue(self.verifier.matches(47, 48))

    def test_reset_clears_clock_remainders_evidence_and_warmup(self):
        self.frames(10)
        self.verifier.feed(b"x")
        self.verifier.reset()
        self.assertEqual(self.verifier.diagnostics["frames"], 0)
        self.assertEqual(self.verifier.diagnostics["retained_windows"], 0)
        self.assertFalse(self.verifier._pending)
        self.assertFalse(self.verifier.matches(0, .8))
        self.frames(5)
        self.assertEqual(self.verifier.diagnostics["last_score"], 0)

    def test_instances_share_sessions_not_pcm_or_evidence(self):
        other = wake_acoustic.AcousticWakeVerifier("/not/used")
        self.frames(10)
        self.assertIs(self.verifier._sessions, other._sessions)
        self.assertIsNot(self.verifier._features, other._features)
        self.assertEqual(other.diagnostics["frames"], 0)
        self.assertFalse(other.matches(0, .8))

    def test_inference_failure_disables_and_removes_prior_hits(self):
        self.frames(10)
        self.sessions[1].fail = True
        self.frames(1)
        self.assertFalse(self.verifier.available)
        self.assertEqual(self.verifier.reason, "inference_error")
        self.assertFalse(self.verifier.matches(0, .8))
        self.assertFalse(self.verifier._windows)
        self.assertNotIn("private", repr(self.verifier.diagnostics))
        self.verifier.reset()
        self.assertFalse(self.verifier.available)

    def test_invalid_input_fails_closed(self):
        self.verifier.feed("not pcm")
        self.assertFalse(self.verifier.available)

    def test_invalid_model_scores_fail_closed(self):
        for score in (math.nan, math.inf, -.1, 1.1):
            with self.subTest(score=score):
                verifier = wake_acoustic.AcousticWakeVerifier("/not/used")
                self.sessions[2].score = score
                verifier.feed(bytes(wake_acoustic.FRAME_BYTES))
                self.assertFalse(verifier.available)
                self.assertFalse(verifier.matches(0, .08))

    def test_load_error_is_sanitized_and_optional(self):
        with mock.patch.object(wake_acoustic, "_load_models", side_effect=ImportError("private path")):
            verifier = wake_acoustic.AcousticWakeVerifier("/not/used")
        self.assertFalse(verifier.available)
        verifier.feed(bytes(5000))
        verifier.reset()
        self.assertFalse(verifier.matches(0, 1))
        self.assertNotIn("private", repr(verifier.diagnostics))


class AcousticAssetsTests(unittest.TestCase):
    def test_missing_assets_are_optional(self):
        with tempfile.TemporaryDirectory() as directory:
            verifier = wake_acoustic.AcousticWakeVerifier(directory)
        self.assertFalse(verifier.available)
        self.assertFalse(verifier.matches(0, 1))

    def test_asset_manifest_is_pinned_to_official_release(self):
        self.assertEqual(len(wake_acoustic.MODEL_HASHES), 3)
        self.assertTrue(wake_acoustic.MODEL_SOURCE.startswith("https://github.com/dscripka/openWakeWord/releases/download/v0.5.1/"))
        for filename, digest in wake_acoustic.MODEL_HASHES.items():
            self.assertEqual(Path(filename).suffix, ".onnx")
            self.assertRegex(digest, r"^[0-9a-f]{64}$")

    def test_empty_asset_rejected_before_loading(self):
        with tempfile.TemporaryDirectory() as directory:
            for filename in wake_acoustic.MODEL_HASHES:
                (Path(directory) / filename).touch()
            with self.assertRaises(ValueError):
                wake_acoustic._model_identity(Path(directory))


if __name__ == "__main__":
    unittest.main()
