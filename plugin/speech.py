"""Offline speech recognition and synthesis for the J.A.R.V.I.S. widget."""

from __future__ import annotations

import importlib.util
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import wave

from speech_text import normalize_for_speech


class SpeechRuntime:
    def __init__(self, data_dir: str | Path | None = None, voice_config_path: str | Path | None = None):
        default_data = Path.home() / ".local/share/noctalia-jarvis"
        self.data_dir = Path(data_dir or os.environ.get("JARVIS_DATA_DIR", default_data))
        self.recognition_model = self.data_dir / "models/vosk-model-small-en-us-0.15"
        self.transcription_model = self.data_dir / "models/faster-whisper-small.en"
        self.voice_model = (
            self.data_dir / "models/en_GB-northern_english_male-medium.onnx"
        )
        self.kokoro_model = self.data_dir / "models/kokoro-v1.0.onnx"
        self.kokoro_voices = self.data_dir / "models/voices-v1.0.bin"
        self.voice_config_path = Path(
            voice_config_path or Path.home() / ".config/noctalia-jarvis/voice.json"
        )
        default_voice_config = {
            "engine": "kokoro", "voice": "bm_george", "speed": 1.03,
            "language": "en-gb", "threads": 4,
        }
        self.voice_config = dict(default_voice_config)
        self.voice_config_error = ""
        try:
            if self.voice_config_path.exists():
                saved = json.loads(self.voice_config_path.read_text())
                if not isinstance(saved, dict):
                    raise ValueError("Voice settings must be a JSON object.")
                self.voice_config.update(saved)
            if self.voice_config["engine"] not in ("kokoro", "piper"):
                raise ValueError("Voice engine must be kokoro or piper.")
            if not isinstance(self.voice_config["voice"], str) or not self.voice_config["voice"]:
                raise ValueError("Choose a valid Kokoro voice name.")
            speed = float(self.voice_config["speed"])
            if not math.isfinite(speed) or not 0.5 <= speed <= 2:
                raise ValueError("Voice speed must be between 0.5 and 2.")
            self.voice_config["speed"] = speed
            self.voice_config["threads"] = min(4, max(1, int(self.voice_config["threads"])))
            if not isinstance(self.voice_config["language"], str):
                raise ValueError("Voice language must be a language code.")
        except (OSError, ValueError, TypeError, OverflowError) as error:
            self.voice_config_error = str(error)
            self.voice_config = default_voice_config
        self._recognizer_model = None
        self._whisper = None
        self._voice = None
        self._kokoro = None
        self._recognition_lock = threading.Lock()
        self._synthesis_lock = threading.Lock()

    def _whisper_ready(self):
        return bool(importlib.util.find_spec("faster_whisper") and all(
            (self.transcription_model / name).is_file()
            for name in ("model.bin", "config.json", "tokenizer.json", "vocabulary.txt")
        ))

    def diagnostics(self) -> dict:
        wake_ready = bool(
            importlib.util.find_spec("vosk")
            and (self.recognition_model / "am/final.mdl").is_file()
            and (self.recognition_model / "conf/model.conf").is_file()
        )
        whisper_ready = self._whisper_ready()
        recognition_ready = whisper_ready or wake_ready
        piper_ready = bool(
            importlib.util.find_spec("piper_tts")
            and self.voice_model.is_file()
            and self.voice_model.with_suffix(".onnx.json").is_file()
        )
        kokoro_ready = bool(
            importlib.util.find_spec("kokoro_onnx")
            and self.kokoro_model.is_file()
            and self.kokoro_voices.is_file()
        )
        configured_engine = self.voice_config["engine"]
        engine = configured_engine
        fallback = ""
        if configured_engine == "kokoro" and not kokoro_ready and piper_ready:
            engine = "piper"
            fallback = "Kokoro package or model files are missing; using the installed Piper voice."
        synthesis_ready = (kokoro_ready if engine == "kokoro" else piper_ready) and not self.voice_config_error
        voice_name = self.voice_config["voice"].removeprefix("bm_").replace("_", " ").title()
        return {
            "ready": recognition_ready and wake_ready and synthesis_ready,
            "recognition_ready": recognition_ready,
            "wake_recognition_ready": wake_ready,
            "synthesis_ready": synthesis_ready,
            "recognizer": "Whisper small.en (offline, CPU int8)" if whisper_ready else "Vosk small English (offline fallback)",
            "wake_recognizer": "Vosk small English (offline)",
            "transcription_engine": "whisper" if whisper_ready else "vosk",
            "transcription_model": str(self.transcription_model if whisper_ready else self.recognition_model),
            "transcription_notice": "" if whisper_ready else "Whisper is not installed; using the original Vosk transcription.",
            "voice": f"Kokoro {voice_name} (offline)" if engine == "kokoro" else "Piper northern English male (offline)",
            "engine": engine,
            "configured_engine": configured_engine,
            "configured_voice": self.voice_config["voice"],
            "speed": self.voice_config["speed"],
            "fallback": fallback,
            "voice_config_error": self.voice_config_error,
            "voice_config_path": str(self.voice_config_path),
            "recognition_model": str(self.recognition_model),
            "voice_model": str(self.kokoro_model if engine == "kokoro" else self.voice_model),
            "ffmpeg": shutil.which("ffmpeg"),
        }

    def _load_recognition_model(self):
        if not self.diagnostics()["wake_recognition_ready"]:
            raise RuntimeError("Offline speech recognition is not installed.")
        try:
            from vosk import Model, SetLogLevel

            SetLogLevel(-1)
            if self._recognizer_model is None:
                self._recognizer_model = Model(str(self.recognition_model))
        except Exception as error:
            raise RuntimeError("Could not load offline speech recognition.") from error
        return self._recognizer_model

    def create_wake_recognizer(self):
        """Create a full-vocabulary decoder with final word confidence and timing."""
        with self._recognition_lock:
            model = self._load_recognition_model()
            from vosk import KaldiRecognizer

            recognizer = KaldiRecognizer(model, 16000)
            recognizer.SetWords(True)
            return recognizer

    def create_wake_verifier(self):
        try:
            from wake_acoustic import AcousticWakeVerifier
            verifier = AcousticWakeVerifier(self.data_dir / "models/openwakeword")
            return verifier if verifier.available is True else None
        except Exception:
            return None

    def transcribe(self, wav_path: str | Path) -> str:
        audio_path = Path(wav_path)
        if not audio_path.is_file():
            raise RuntimeError("No recorded audio was found. Try recording again.")
        if audio_path.stat().st_size > 50 * 1024 * 1024:
            raise RuntimeError("The recording is too large. Please use a shorter request.")
        try:
            with wave.open(str(audio_path), "rb") as recording:
                if recording.getnframes() / recording.getframerate() > 120:
                    raise RuntimeError("Please keep voice requests under two minutes.")
                usable_audio = (
                    recording.getnchannels() == 1
                    and recording.getsampwidth() == 2
                    and recording.getframerate() == 16000
                    and recording.getcomptype() == "NONE"
                )
        except (wave.Error, EOFError):
            usable_audio = False

        with self._recognition_lock:
            with tempfile.TemporaryDirectory(prefix="jarvis-transcribe-") as temporary:
                if not usable_audio:
                    converter = shutil.which("ffmpeg")
                    if not converter:
                        raise RuntimeError("Install ffmpeg to convert this recording.")
                    converted_path = Path(temporary) / "recording.wav"
                    try:
                        subprocess.run(
                            [
                                converter,
                                "-nostdin",
                                "-hide_banner",
                                "-loglevel",
                                "error",
                                "-y",
                                "-i",
                                str(audio_path.resolve()),
                                "-t",
                                "120",
                                "-ac",
                                "1",
                                "-ar",
                                "16000",
                                "-c:a",
                                "pcm_s16le",
                                str(converted_path),
                            ],
                            check=True,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE,
                            timeout=30,
                        )
                    except (OSError, subprocess.SubprocessError) as error:
                        raise RuntimeError("Could not read the recorded audio.") from error
                    audio_path = converted_path

                if self._whisper_ready():
                    return self._transcribe_whisper(audio_path)
                model = self._load_recognition_model()
                from vosk import KaldiRecognizer

                recognizer = KaldiRecognizer(model, 16000)
                transcript_parts = []
                try:
                    with wave.open(str(audio_path), "rb") as recording:
                        while audio_chunk := recording.readframes(4000):
                            if recognizer.AcceptWaveform(audio_chunk):
                                transcript_parts.append(
                                    json.loads(recognizer.Result()).get("text", "")
                                )
                    transcript_parts.append(
                        json.loads(recognizer.FinalResult()).get("text", "")
                    )
                except (OSError, wave.Error, ValueError) as error:
                    raise RuntimeError("Could not transcribe the recorded audio.") from error
                return " ".join(part for part in transcript_parts if part).strip()

    def _transcribe_whisper(self, audio_path):
        try:
            from faster_whisper import WhisperModel

            if self._whisper is None:
                self._whisper = WhisperModel(str(self.transcription_model), device="cpu", compute_type="int8",
                                             cpu_threads=6, num_workers=1, local_files_only=True)
            segments, _ = self._whisper.transcribe(
                str(audio_path), language="en", task="transcribe", beam_size=5, temperature=0.0,
                condition_on_previous_text=False, vad_filter=True,
                vad_parameters={"min_speech_duration_ms": 100, "min_silence_duration_ms": 500, "speech_pad_ms": 250},
                no_speech_threshold=0.6, log_prob_threshold=-1.0, compression_ratio_threshold=2.4,
            )
            parts = []
            for segment in segments:
                scores = (segment.avg_logprob, segment.no_speech_prob, segment.compression_ratio)
                if (not all(type(score) in (float, int) and math.isfinite(score) for score in scores)
                        or segment.avg_logprob < -1.0 or segment.compression_ratio > 2.4
                        or (segment.no_speech_prob > 0.6 and segment.avg_logprob < -0.5)):
                    return ""
                if not isinstance(segment.text, str):
                    raise ValueError("Invalid transcription text.")
                parts.append(segment.text.strip())
                if sum(len(part) for part in parts) > 12000:
                    raise ValueError("Transcription exceeded the request limit.")
            return " ".join(part for part in parts if part).strip()
        except Exception as error:
            raise RuntimeError("Local Whisper transcription failed. Try again or check the installed speech model.") from error

    def synthesize(self, text: str, wav_path: str | Path) -> None:
        if len(text.strip()) > 6000:
            raise ValueError("Spoken responses must be at most 6,000 characters.")
        spoken_text = normalize_for_speech(text)
        if not spoken_text:
            raise ValueError("There is no text to speak.")
        if len(spoken_text) > 6000:
            raise ValueError("Spoken responses must be at most 6,000 characters.")

        with self._synthesis_lock:
            status = self.diagnostics()
            if self.voice_config_error:
                raise RuntimeError("Check voice.json: " + self.voice_config_error)
            if not status["synthesis_ready"]:
                raise RuntimeError("The offline voice is not installed.")
            try:
                if status["engine"] == "kokoro":
                    self._synthesize_kokoro(spoken_text, wav_path)
                else:
                    self._synthesize_piper(spoken_text, wav_path)
            except Exception as error:
                raise RuntimeError("Could not generate the spoken response: " + str(error)[:200]) from error

    def _synthesize_kokoro(self, text: str, wav_path: str | Path) -> None:
        import numpy
        import onnxruntime
        from kokoro_onnx import Kokoro

        if self._kokoro is None:
            options = onnxruntime.SessionOptions()
            options.intra_op_num_threads = self.voice_config["threads"]
            options.inter_op_num_threads = 1
            options.add_session_config_entry("session.intra_op.allow_spinning", "0")
            options.add_session_config_entry("session.inter_op.allow_spinning", "0")
            session = onnxruntime.InferenceSession(
                str(self.kokoro_model), sess_options=options,
                providers=["CPUExecutionProvider"],
            )
            self._kokoro = Kokoro.from_session(session, str(self.kokoro_voices))
        voice_name = self.voice_config["voice"]
        if voice_name not in self._kokoro.get_voices():
            raise ValueError(f"Unknown Kokoro voice: {voice_name}")
        samples, sample_rate = self._kokoro.create(
            text, voice=voice_name, speed=self.voice_config["speed"],
            lang=self.voice_config["language"], sentence_pause=0.18, clause_pause=0.08,
        )
        audio = (numpy.clip(samples, -1.0, 1.0) * 32767).astype("<i2")
        with wave.open(str(wav_path), "wb") as output:
            output.setnchannels(1)
            output.setsampwidth(2)
            output.setframerate(sample_rate)
            output.writeframes(audio.tobytes())

    def _synthesize_piper(self, text: str, wav_path: str | Path) -> None:
        from piper_tts import PiperVoice, SynthesisConfig

        if self._voice is None:
            self._voice = PiperVoice.load(self.voice_model, use_cuda=False)
        synthesis_config = SynthesisConfig(
            length_scale=1.0 / self.voice_config["speed"],
            noise_scale=0.5,
            noise_w_scale=0.333,
            sentence_silence=0.15,
        )
        with wave.open(str(wav_path), "wb") as output:
            self._voice.synthesize_wav(text, output, syn_config=synthesis_config)
