import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest import mock

from speech import SpeechRuntime


class WakeVerifierRuntimeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="jarvis-speech-test-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.runtime = SpeechRuntime(self.directory, self.directory / "voice.json")

    def test_verifier_uses_runtime_model_directory_and_fresh_stream_state(self):
        verifiers = [SimpleNamespace(available=True), SimpleNamespace(available=True)]
        factory = mock.Mock(side_effect=verifiers)
        with mock.patch.dict(sys.modules, {"wake_acoustic": SimpleNamespace(AcousticWakeVerifier=factory)}):
            self.assertIs(self.runtime.create_wake_verifier(), verifiers[0])
            self.assertIs(self.runtime.create_wake_verifier(), verifiers[1])
        self.assertEqual(factory.call_args_list, [mock.call(self.directory / "models/openwakeword")] * 2)

    def test_optional_unavailable_or_failed_verifier_preserves_strict_recognition(self):
        for available in (False, None, 1, "true"):
            factory = mock.Mock(return_value=SimpleNamespace(available=available))
            with self.subTest(available=available), mock.patch.dict(
                sys.modules, {"wake_acoustic": SimpleNamespace(AcousticWakeVerifier=factory)}
            ):
                self.assertIsNone(self.runtime.create_wake_verifier())
        factory = mock.Mock(side_effect=RuntimeError("Model unavailable"))
        with mock.patch.dict(sys.modules, {"wake_acoustic": SimpleNamespace(AcousticWakeVerifier=factory)}):
            self.assertIsNone(self.runtime.create_wake_verifier())

    def test_missing_optional_module_does_not_disable_speech(self):
        with mock.patch.dict(sys.modules, {"wake_acoustic": None}):
            self.assertIsNone(self.runtime.create_wake_verifier())


class SpeechSynthesisTextTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="jarvis-speech-text-test-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.runtime = SpeechRuntime(self.directory, self.directory / "voice.json")

    def test_both_voice_engines_receive_only_the_cleaned_speech_copy(self):
        source = "**Weather:** 32°F, wind 12 mph."
        for engine in ("kokoro", "piper"):
            with self.subTest(engine=engine), mock.patch.object(
                self.runtime, "diagnostics", return_value={"synthesis_ready": True, "engine": engine}
            ), mock.patch.object(self.runtime, "_synthesize_" + engine) as synthesize:
                output = self.directory / "reply.wav"
                self.runtime.synthesize(source, output)
                synthesize.assert_called_once_with("Weather: 32 degrees Fahrenheit, wind 12 miles per hour.", output)
                self.assertEqual(source, "**Weather:** 32°F, wind 12 mph.")

    def test_empty_markup_or_expanded_oversized_text_never_reaches_voice_engine(self):
        for source in ("***", "hello " * 1001, "1 MB " * 1000):
            with self.subTest(length=len(source)), mock.patch.object(self.runtime, "diagnostics") as diagnostics:
                with self.assertRaises(ValueError):
                    self.runtime.synthesize(source, self.directory / "reply.wav")
                diagnostics.assert_not_called()


if __name__ == "__main__":
    unittest.main()
