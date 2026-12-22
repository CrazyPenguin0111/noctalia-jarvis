import array
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock
import wave

from speech import SpeechRuntime


def segment(text="Hey Jarvis, play Paint It Blue on YouTube Music.", **overrides):
    values = {"text": text, "avg_logprob": -0.2, "no_speech_prob": 0.01, "compression_ratio": 1.2}
    values.update(overrides)
    return SimpleNamespace(**values)


class TranscriptionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="jarvis-transcription-test-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.runtime = SpeechRuntime(self.directory, self.directory / "voice.json")
        self.recording = self.directory / "input.wav"
        self.write_audio()
        self.model = mock.Mock()
        self.model.transcribe.side_effect = lambda *arguments, **options: (iter([segment()]), None)
        self.factory = mock.Mock(return_value=self.model)
        patcher = mock.patch.dict(sys.modules, {"faster_whisper": SimpleNamespace(WhisperModel=self.factory)})
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(self.runtime, "_whisper_ready", return_value=True)
        self.ready = patcher.start()
        self.addCleanup(patcher.stop)

    def write_audio(self, seconds=1, channels=1):
        with wave.open(str(self.recording), "wb") as recording:
            recording.setnchannels(channels)
            recording.setsampwidth(2)
            recording.setframerate(16000)
            recording.writeframes(array.array("h", [100] * (16000 * seconds * channels)).tobytes())

    def test_transcription_uses_offline_whisper_and_preserves_words_and_wake_phrase(self):
        self.assertEqual(self.runtime.transcribe(self.recording), segment().text)
        self.factory.assert_called_once_with(str(self.runtime.transcription_model), device="cpu", compute_type="int8",
                                              cpu_threads=6, num_workers=1, local_files_only=True)
        arguments, options = self.model.transcribe.call_args
        self.assertEqual(arguments, (str(self.recording),))
        self.assertEqual(options["language"], "en")
        self.assertEqual(options["task"], "transcribe")
        self.assertEqual(options["temperature"], 0)
        self.assertEqual(options["beam_size"], 5)
        self.assertTrue(options["vad_filter"])
        self.assertFalse(options["condition_on_previous_text"])
        self.assertNotIn("initial_prompt", options)
        self.assertNotIn("hotwords", options)

    def test_loaded_model_is_reused_but_transcriptions_have_no_prior_context(self):
        self.runtime.transcribe(self.recording)
        self.runtime.transcribe(self.recording)
        self.factory.assert_called_once()
        self.assertEqual(self.model.transcribe.call_count, 2)
        self.assertIsNone(self.runtime._recognizer_model)

    def test_silence_and_uncertain_decoding_never_create_partial_commands(self):
        cases = [[], [segment(), segment("uncertain", avg_logprob=-1.2)],
                 [segment(no_speech_prob=0.9, avg_logprob=-0.6)],
                 [segment(compression_ratio=3)], [segment(avg_logprob=float("nan"))]]
        for segments in cases:
            with self.subTest(segments=segments):
                self.model.transcribe.side_effect = lambda *arguments, **options: (iter(segments), None)
                self.assertEqual(self.runtime.transcribe(self.recording), "")

    def test_whisper_errors_do_not_fall_back_to_a_different_guess(self):
        def broken_decode():
            yield segment()
            raise RuntimeError("private decoder diagnostic")

        self.model.transcribe.side_effect = lambda *arguments, **options: (broken_decode(), None)
        with mock.patch.object(self.runtime, "_load_recognition_model") as fallback, self.assertRaisesRegex(RuntimeError, "Local Whisper") as error:
            self.runtime.transcribe(self.recording)
        self.assertNotIn("private decoder", str(error.exception))
        fallback.assert_not_called()

    def test_missing_whisper_assets_keep_legacy_transcription_available(self):
        self.ready.return_value = False
        recognizer = mock.Mock()
        recognizer.AcceptWaveform.return_value = True
        recognizer.Result.return_value = '{"text":"legacy words"}'
        recognizer.FinalResult.return_value = '{"text":""}'
        with mock.patch.object(self.runtime, "_load_recognition_model", return_value=mock.sentinel.vosk), \
                mock.patch.dict(sys.modules, {"vosk": SimpleNamespace(KaldiRecognizer=mock.Mock(return_value=recognizer))}):
            self.assertIn("legacy words", self.runtime.transcribe(self.recording))
        self.factory.assert_not_called()

    def test_invalid_or_oversized_recordings_never_load_the_model(self):
        self.recording.unlink()
        with self.assertRaisesRegex(RuntimeError, "No recorded audio"):
            self.runtime.transcribe(self.recording)
        self.write_audio(seconds=121)
        with self.assertRaisesRegex(RuntimeError, "under two minutes"):
            self.runtime.transcribe(self.recording)
        with self.recording.open("wb") as output:
            output.truncate(50 * 1024 * 1024 + 1)
        with self.assertRaisesRegex(RuntimeError, "too large"):
            self.runtime.transcribe(self.recording)
        self.factory.assert_not_called()

    def test_wake_decoder_remains_vosk_independently_of_whisper(self):
        recognizer = mock.Mock()
        constructor = mock.Mock(return_value=recognizer)
        with mock.patch.object(self.runtime, "_load_recognition_model", return_value=mock.sentinel.vosk), \
                mock.patch.dict(sys.modules, {"vosk": SimpleNamespace(KaldiRecognizer=constructor)}):
            self.assertIs(self.runtime.create_wake_recognizer(), recognizer)
        constructor.assert_called_once_with(mock.sentinel.vosk, 16000)
        recognizer.SetWords.assert_called_once_with(True)
        self.factory.assert_not_called()

    def test_audio_conversion_precedes_transcription_with_bounded_fixed_arguments(self):
        self.write_audio(channels=2)
        with mock.patch("speech.shutil.which", return_value="/mock/ffmpeg"), mock.patch("speech.subprocess.run") as convert:
            self.runtime.transcribe(self.recording)
        arguments = convert.call_args.args[0]
        self.assertIn(str(self.recording.resolve()), arguments)
        self.assertEqual(arguments[arguments.index("-t") + 1], "120")
        self.assertEqual(convert.call_args.kwargs["timeout"], 30)
        self.assertFalse(convert.call_args.kwargs.get("shell", False))
        self.assertEqual(self.model.transcribe.call_args.args[0], arguments[-1])


class RecognitionDiagnosticsTests(unittest.TestCase):
    def test_model_readiness_requires_local_files_and_keeps_wake_model_separate(self):
        with tempfile.TemporaryDirectory(prefix="jarvis-recognition-test-") as temporary:
            directory = Path(temporary)
            runtime = SpeechRuntime(directory, directory / "voice.json")
            runtime.transcription_model.mkdir(parents=True)
            with mock.patch("speech.importlib.util.find_spec", return_value=object()):
                self.assertFalse(runtime._whisper_ready())
                for name in ("model.bin", "config.json", "tokenizer.json", "vocabulary.txt"):
                    (runtime.transcription_model / name).touch()
                status = runtime.diagnostics()
                self.assertTrue(status["recognition_ready"])
                self.assertFalse(status["wake_recognition_ready"])
                self.assertFalse(status["ready"])
                self.assertEqual(status["transcription_engine"], "whisper")
                self.assertIn("CPU int8", status["recognizer"])
                self.assertIn("Vosk", status["wake_recognizer"])


if __name__ == "__main__":
    unittest.main()
