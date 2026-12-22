"""Local wake-word detection with uninterrupted PCM command capture.

WakeListener(runtime).capture(should_continue, on_wake, on_level, stop_event,
start_process, stop_process) blocks until a command finishes or capture is
cancelled. The backend owns the worker thread and subprocess lifecycle.
start_process receives a command list and Popen keyword arguments;
stop_process receives the resulting process. should_continue returns whether
the current generation may still record. on_wake must return True to accept
the wake event. on_level receives a 0..1 meter value only after waking.
stop_event finishes an accepted utterance; cancellation returns None.
The returned bytes are mono 16-bit 16-kHz PCM, including the wake phrase.
Streaming activation requires independent local transcription of the buffered
prefix confirming "Hey Jarvis", proposed by either a fresh sustained acoustic
match or stable exact leading Vosk words spanning 300 ms. The lexical route
does not grant any spelling or greeting aliases. The observed
"Hey Javas" transcription also requires two same-event acoustic frames at 0.90.
Candidate
settling and retries are bounded from that acoustic event, not an earlier
tentative greeting. Without a prefix transcriber, the detector requires the
exact leading pair in audio-spaced partial observations spanning 300 ms.
Partial text alone cannot wake the listener. Its buffered audio
starts before the segment's first partial words, not after the wake detection;
partial evidence has no word confidences and cannot permit greeting aliases.
Up to 35 seconds of audio are retained locally. The finalized fallback trims
to 250 ms before the phrase and requires confidence of at least 0.80 for both
words. A separate,
time-correlated acoustic verifier may rescue a literal "hey" at 0.50 with
"jarvis" at 0.80, or the observed "a" transcription at 0.80 with "jarvis" at
0.90. The second-pass greeting alias still requires "jarvis" at 0.90. Literal "hey"
may span consecutive final results with a pause of at most 1.2 seconds. Decoder
scores are not calibrated probabilities. The backend confirms the phrase again.
Completed capture bytes have immutable metadata in listener.last_evidence;
cancelled or failed captures leave that attribute unset.
The same microphone stays open for up to five seconds awaiting a command;
processed audio, not decoder scheduling delays, determines trailing silence.
"""

from __future__ import annotations

import array
from collections import deque
from dataclasses import dataclass
import json
import math
import os
import re
import selectors
import shutil
import subprocess
import tempfile
import time
import wave

from preferences import DEFAULT_WAKE_SENSITIVITY, wake_sensitivity


TIMING_TOLERANCE = 1e-9


@dataclass(frozen=True)
class WakeEvidence:
    greeting: str
    phrase_start: float
    phrase_end: float
    greeting_confidence: float | None
    name_confidence: float | None
    acoustically_verified: bool
    prefix_confirmed: bool = False
    name_alias_confirmed: bool = False
    lexical_prefix_confirmed: bool = False

    @property
    def _valid_prefix_metadata(self):
        values = (self.phrase_start, self.phrase_end)
        return (self.acoustically_verified is True and self.lexical_prefix_confirmed is False and self.greeting == "hey"
                and self.greeting_confidence is None and self.name_confidence is None
                and all(isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
                        for value in values)
                and 0 <= self.phrase_start < self.phrase_end)

    @property
    def exact_prefix_confirmed(self):
        return self.prefix_confirmed is True and self.name_alias_confirmed is False and self._valid_prefix_metadata

    @property
    def strong_alias_prefix_confirmed(self):
        return self.name_alias_confirmed is True and self.prefix_confirmed is False and self._valid_prefix_metadata

    @property
    def lexical_prefix_verified(self):
        values = (self.phrase_start, self.phrase_end)
        return (self.lexical_prefix_confirmed is True and self.prefix_confirmed is False
                and self.name_alias_confirmed is False and self.acoustically_verified is False
                and self.greeting == "hey" and self.greeting_confidence is None and self.name_confidence is None
                and all(isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
                        for value in values)
                and 0 <= self.phrase_start < self.phrase_end)

    @property
    def verified_prefix(self):
        return self.exact_prefix_confirmed or self.strong_alias_prefix_confirmed or self.lexical_prefix_verified

    @property
    def allows_name_alias(self):
        return self.exact_prefix_confirmed or self.strong_alias_prefix_confirmed

    @property
    def allows_greeting_alias(self):
        if (self.prefix_confirmed is not False or self.name_alias_confirmed is not False
                or self.lexical_prefix_confirmed is not False):
            return False
        values = (self.phrase_start, self.phrase_end, self.greeting_confidence, self.name_confidence)
        if not all(isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) for value in values):
            return False
        if self.acoustically_verified is not True or not 0 <= self.phrase_start < self.phrase_end:
            return False
        if not 0.90 <= self.name_confidence <= 1.0:
            return False
        return ((self.greeting == "hey" and 0.50 <= self.greeting_confidence <= 1.0)
                or (self.greeting == "a" and 0.80 <= self.greeting_confidence <= 1.0))


class WakeWordDetector:
    def __init__(self, recognizer, verifier=None, transcribe_prefix=None, prefix_threshold=0.75):
        if (not isinstance(prefix_threshold, (int, float)) or isinstance(prefix_threshold, bool)
                or not math.isfinite(prefix_threshold) or not 0.5 <= prefix_threshold <= 0.75):
            raise ValueError("Choose a prefix acoustic threshold between 0.5 and 0.75.")
        self.recognizer = recognizer
        self.verifier = verifier
        self.transcribe_prefix = transcribe_prefix
        self.prefix_threshold = float(prefix_threshold)
        self.detected = False
        self.keyword_start = None
        self.keyword_end = None
        self.has_command = False
        self.pending_greeting = None
        self.evidence = None
        self.audio_bytes = 0
        self.segment_start = 0.0
        self.partial_origin = None
        self.last_nonzero_audio = None
        self._reset_partial()
        self._reset_prefix()
        self._reset_lexical()

    def _reset_partial(self):
        self.partial_first = None
        self.partial_last = None
        self.partial_observations = 0
        self.partial_expired = False

    def _reset_prefix(self):
        self.prefix_candidate_at = None
        self.prefix_origin = None
        self.prefix_retry_at = 0.0
        self.prefix_attempts = 0
        self.prefix_expired = False
        self.prefix_armed = True
        self.prefix_quiet_since = None
        self.prefix_strong_verified = False
        self.prefix_event_contiguous = False

    def _reset_lexical(self):
        self.lexical_first = None
        self.lexical_last = None
        self.lexical_observations = 0
        self.lexical_origin = None
        self.lexical_attempts = 0
        self.lexical_retry_at = 0.0
        self.lexical_expired = False

    def discard_detection(self):
        self.detected = False
        self.keyword_start = None
        self.keyword_end = None
        self.has_command = False
        self.pending_greeting = None
        self.evidence = None
        self.segment_start = self.audio_bytes / 32000
        self.partial_origin = None
        self._reset_partial()
        self._reset_prefix()
        self.prefix_armed = False
        self._reset_lexical()
        self.lexical_expired = True

    def _remember_partial_origin(self):
        if self.partial_origin is not None:
            return
        try:
            raw = self.recognizer.PartialResult()
            if not isinstance(raw, str) or len(raw) > 16384:
                return
            result = json.loads(raw)
            text = result.get("partial")
            if isinstance(text, str) and text.strip() and len(text) <= 4096:
                self.partial_origin = max(self.segment_start, self.audio_bytes / 32000 - 3.0)
        except (ValueError, TypeError, AttributeError, RuntimeError):
            pass

    def _accept_confirmed_prefix(self):
        streaming_match = getattr(self.verifier, "matches_streaming", None)
        if not callable(streaming_match):
            return False
        current = self.audio_bytes / 32000
        try:
            fresh_match = streaming_match(max(0.0, current - 0.32), current,
                                          score_threshold=self.prefix_threshold) is True
        except Exception:
            self.verifier = None
            return False
        if (self.prefix_candidate_at is not None
                and (self.prefix_expired or current - self.prefix_candidate_at > 1.5 + TIMING_TOLERANCE)):
            self.prefix_expired = True
            self.prefix_candidate_at = None
        if (self.prefix_candidate_at is None and self.prefix_quiet_since is not None
                and current - self.prefix_quiet_since >= 0.4 - TIMING_TOLERANCE):
            self.prefix_armed = True
        if not fresh_match:
            if self.prefix_quiet_since is None:
                self.prefix_quiet_since = current
            self.prefix_event_contiguous = False
        else:
            self.prefix_quiet_since = None
        if self.prefix_candidate_at is None:
            if not self.prefix_armed or not fresh_match:
                return False
            self.prefix_candidate_at = current
            self.prefix_origin = (self.partial_origin if self.partial_origin is not None
                                  else max(self.segment_start, current - 3.0))
            if (self.pending_greeting is not None
                    and 0 <= current - self.pending_greeting["end"] <= 3.0 + TIMING_TOLERANCE):
                self.prefix_origin = min(self.prefix_origin, self.pending_greeting["start"])
            self.prefix_retry_at = current + 0.2
            self.prefix_attempts = 0
            self.prefix_expired = False
            self.prefix_armed = False
            self.prefix_strong_verified = False
            self.prefix_event_contiguous = True
        if (not self.prefix_strong_verified and self.prefix_event_contiguous
                and current - self.prefix_candidate_at <= 0.32 + TIMING_TOLERANCE):
            try:
                self.prefix_strong_verified = streaming_match(max(0.0, current - 0.32), current,
                                                              score_threshold=0.90) is True
            except Exception:
                self.verifier = None
                return False
        if current < self.prefix_retry_at - TIMING_TOLERANCE:
            return False
        self.prefix_attempts += 1
        try:
            transcript = self.transcribe_prefix(self.prefix_origin)
            address = (re.match(r"^hey[\s,.:;!?-]+(jarvis|javas)\b[\s,.:;!?-]*", transcript.strip(), re.IGNORECASE)
                       if isinstance(transcript, str) and len(transcript) <= 12000 else None)
        except Exception:
            self.prefix_expired = True
            return False
        alias_confirmed = address is not None and address.group(1).casefold() == "javas"
        if address is None or (alias_confirmed and not self.prefix_strong_verified):
            self.prefix_expired = self.prefix_attempts >= 3
            self.prefix_retry_at = current + 0.4
            return False
        self.detected = True
        self.keyword_start = self.prefix_origin
        self.keyword_end = current
        self.has_command = bool(transcript.strip()[address.end():].strip())
        self.evidence = WakeEvidence("hey", self.keyword_start, self.keyword_end, None, None, True,
                                     prefix_confirmed=not alias_confirmed, name_alias_confirmed=alias_confirmed)
        return True

    def _accept_partial(self):
        streaming_match = getattr(self.verifier, "matches_streaming", None)
        if not callable(streaming_match):
            self._reset_partial()
            return False
        current = self.audio_bytes / 32000
        try:
            raw = self.recognizer.PartialResult()
            if not isinstance(raw, str) or len(raw) > 16384:
                raise ValueError("invalid_partial")
            result = json.loads(raw)
            text = result.get("partial")
            if not isinstance(text, str) or len(text) > 4096:
                raise ValueError("invalid_partial")
            tokens = text.casefold().split()
            if len(tokens) > 512:
                raise ValueError("invalid_partial")
            if tokens and self.partial_origin is None:
                self.partial_origin = max(self.segment_start, current - 3.0)
            if tokens[:2] != ["hey", "jarvis"]:
                self._reset_partial()
                return False
        except (ValueError, TypeError, AttributeError, RuntimeError):
            self._reset_partial()
            return False
        if self.partial_first is None:
            self.partial_first = self.partial_last = current
            self.partial_observations = 1
            return False
        if current - self.partial_first > 1.5 + TIMING_TOLERANCE:
            self.partial_expired = True
        if self.partial_expired or current - self.partial_last < 0.08 - TIMING_TOLERANCE:
            return False
        self.partial_last = current
        self.partial_observations += 1
        if self.partial_observations < 3 or current - self.partial_first < 0.3 - TIMING_TOLERANCE:
            return False
        try:
            if streaming_match(max(self.segment_start, self.partial_first - 0.8), current) is not True:
                return False
        except Exception:
            self.verifier = None
            self._reset_partial()
            return False
        has_command = len(tokens) > 2
        self.detected = True
        self.keyword_start = self.partial_origin
        self.keyword_end = self.partial_first
        self.has_command = has_command
        self.evidence = WakeEvidence("hey", self.keyword_start, self.keyword_end, None, None, True)
        return True

    def _accept_lexical_prefix(self):
        current = self.audio_bytes / 32000
        if (self.prefix_attempts and self.prefix_candidate_at is not None
                and self.prefix_candidate_at >= self.segment_start - TIMING_TOLERANCE):
            self.lexical_expired = True
        if self.lexical_expired or self.last_nonzero_audio is None or current - self.last_nonzero_audio > 3.0:
            return False
        try:
            raw = self.recognizer.PartialResult()
            if not isinstance(raw, str) or len(raw) > 16384:
                raise ValueError("invalid_partial")
            result = json.loads(raw)
            text = result.get("partial")
            if not isinstance(text, str) or len(text) > 4096:
                raise ValueError("invalid_partial")
            tokens = text.casefold().split()
            if len(tokens) > 512:
                raise ValueError("invalid_partial")
            if tokens[:2] != ["hey", "jarvis"]:
                if self.lexical_origin is not None:
                    self.lexical_expired = True
                else:
                    self._reset_lexical()
                return False
        except (ValueError, TypeError, AttributeError, RuntimeError):
            self.lexical_expired = True
            return False
        if self.lexical_first is None:
            self.lexical_first = self.lexical_last = current
            self.lexical_observations = 1
            return False
        if current - self.lexical_first > 1.5 + TIMING_TOLERANCE:
            self.lexical_expired = True
            return False
        if current - self.lexical_last < 0.08 - TIMING_TOLERANCE:
            return False
        self.lexical_last = current
        self.lexical_observations += 1
        if self.lexical_observations < 3 or current - self.lexical_first < 0.3 - TIMING_TOLERANCE:
            return False
        if self.prefix_candidate_at is not None and not self.prefix_expired:
            return False
        if self.lexical_origin is None:
            self.lexical_origin = (self.partial_origin if self.partial_origin is not None
                                   else max(self.segment_start, current - 3.0))
        if current < self.lexical_retry_at - TIMING_TOLERANCE:
            return False
        self.lexical_attempts += 1
        try:
            transcript = self.transcribe_prefix(self.lexical_origin)
            address = (re.match(r"^hey[\s,.:;!?-]+jarvis\b[\s,.:;!?-]*", transcript.strip(), re.IGNORECASE)
                       if isinstance(transcript, str) and len(transcript) <= 12000 else None)
        except Exception:
            self.lexical_expired = True
            return False
        if address is None:
            self.lexical_expired = self.lexical_attempts >= 3
            self.lexical_retry_at = current + 0.4
            return False
        self.detected = True
        self.keyword_start = self.lexical_origin
        self.keyword_end = current
        self.has_command = bool(transcript.strip()[address.end():].strip())
        self.evidence = WakeEvidence("hey", self.keyword_start, self.keyword_end, None, None, False,
                                     lexical_prefix_confirmed=True)
        return True

    def acoustic_match(self, start, end):
        if self.verifier is None:
            return False
        try:
            return self.verifier.matches(start, end) is True
        except Exception:
            self.verifier = None
            return False

    def accept_audio(self, audio: bytes) -> bool:
        if self.detected or not audio:
            return False
        self.audio_bytes += len(audio)
        if any(audio):
            self.last_nonzero_audio = self.audio_bytes / 32000
        if self.verifier is not None:
            try:
                self.verifier.accept_audio(audio)
            except Exception:
                self.verifier = None
        finalized = self.recognizer.AcceptWaveform(audio)
        if self.transcribe_prefix is not None:
            if not finalized:
                self._remember_partial_origin()
            if self._accept_confirmed_prefix():
                return True
        if not finalized:
            if self.transcribe_prefix is not None:
                return self._accept_lexical_prefix()
            return self._accept_partial()
        self.segment_start = self.audio_bytes / 32000
        self.partial_origin = None
        self._reset_partial()
        self._reset_lexical()
        pending_greeting = self.pending_greeting
        self.pending_greeting = None
        try:
            result = json.loads(self.recognizer.Result())
            words = result.get("result", [])
            tokens = [word["word"].casefold() for word in words]
            if not tokens or tokens != result.get("text", "").casefold().split():
                return False
            for word in words:
                values = (word["conf"], word["start"], word["end"])
                if not all(
                    isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
                    for value in values
                ):
                    return False
                if not 0 <= word["conf"] <= 1 or not 0 <= word["start"] < word["end"]:
                    return False
            if tokens == ["hey"]:
                if words[0]["conf"] >= 0.80 or (self.verifier is not None and words[0]["conf"] >= 0.50):
                    self.pending_greeting = words[0]
                return False
            if tokens[:2] in (["hey", "jarvis"], ["a", "jarvis"]):
                greeting, word = words[:2]
                command_words = words[2:]
            elif tokens[0] == "jarvis" and pending_greeting is not None:
                greeting, word = pending_greeting, words[0]
                if not 0 <= word["start"] - greeting["end"] <= 1.2 + TIMING_TOLERANCE:
                    return False
                command_words = words[1:]
            else:
                return False
            greeting_confidence = greeting["conf"]
            greeting_start, greeting_end = greeting["start"], greeting["end"]
            confidence, start, end = word["conf"], word["start"], word["end"]
            if not 0 <= greeting_start < greeting_end <= start:
                return False
            if not 0.2 - TIMING_TOLERANCE <= end - start <= 1.2 + TIMING_TOLERANCE:
                return False
            greeting_token = greeting["word"].casefold()
            strict_match = greeting_token == "hey" and greeting_confidence >= 0.80 and confidence >= 0.80
            rescue_timing = start - greeting_end <= 1.2 + TIMING_TOLERANCE
            rescue_candidate = rescue_timing and (
                (greeting_token == "hey" and greeting_confidence >= 0.50 and confidence >= 0.80)
                or (greeting_token == "a" and greeting_confidence >= 0.80 and confidence >= 0.90
                    and greeting_end - greeting_start <= 1.2 + TIMING_TOLERANCE))
            if not strict_match and not rescue_candidate:
                return False
            acoustically_verified = self.acoustic_match(greeting_start, end)
            if not strict_match and not acoustically_verified:
                return False
        except (ValueError, KeyError, TypeError, AttributeError):
            return False
        self.detected = True
        self.keyword_start = greeting_start
        self.keyword_end = end
        self.has_command = bool(command_words)
        self.evidence = WakeEvidence(greeting_token, float(greeting_start), float(end),
                                     float(greeting_confidence), float(confidence), acoustically_verified)
        return True


def input_gain(sensitivity):
    return 2.0 ** ((wake_sensitivity(sensitivity) - 50) / 25)


def prefix_score_threshold(sensitivity):
    return 0.75 - max(0, wake_sensitivity(sensitivity) - 50) / 200


def amplify_pcm(audio, gain):
    if not audio or gain == 1.0:
        return audio
    samples = array.array("h", audio)
    peak = max(abs(sample) for sample in samples)
    if not peak:
        return audio
    if gain > 1.0:
        gain = max(1.0, min(gain, 32767 / peak))
    if gain == 1.0:
        return audio
    return array.array("h", (round(sample * gain) for sample in samples)).tobytes()


class RawQuietBoundary:
    def __init__(self):
        self.pending = bytearray()
        self.levels = deque(maxlen=250)
        self.signal_peak = 0.0
        self.quiet_samples = 0

    def background_rms(self):
        if len(self.levels) < 30:
            return 0.0
        noise_floor = sorted(self.levels)[len(self.levels) // 10]
        if not 0 < noise_floor <= 0.0015:
            return 0.0
        quiet_frames = sum(level <= noise_floor * 1.5 for level in self.levels)
        speech_frames = sum(level >= noise_floor * 4 for level in self.levels)
        return noise_floor if quiet_frames >= 25 and speech_frames >= 5 else 0.0

    def accept_audio(self, audio):
        self.pending.extend(audio)
        while len(self.pending) >= 640:
            samples = array.array("h", self.pending[:640])
            del self.pending[:640]
            rms = math.sqrt(sum(sample * sample for sample in samples) / len(samples)) / 32768
            peak = max(abs(sample) for sample in samples) / 32768
            self.levels.append(rms)
            self.signal_peak = max(self.signal_peak, rms)
            noise_floor = sorted(self.levels)[len(self.levels) // 10]
            quiet_limit = min(0.0015, max(2 / 32768, noise_floor * 1.5))
            peak_limit = min(0.006, max(8 / 32768, noise_floor * 6))
            contrast = rms <= 2 / 32768 or self.signal_peak >= quiet_limit * 4
            if contrast and rms <= quiet_limit and peak <= peak_limit:
                self.quiet_samples += len(samples)
            else:
                self.quiet_samples = 0
        return not self.pending and self.quiet_samples >= 24000


class WakeListener:
    def __init__(self, runtime, silence_seconds=1.5, max_command_seconds=30, pre_roll_seconds=35, command_wait_seconds=5,
                 sensitivity=DEFAULT_WAKE_SENSITIVITY):
        self.runtime = runtime
        self.gain = input_gain(sensitivity)
        self.prefix_threshold = prefix_score_threshold(sensitivity)
        self.silence_seconds = min(5.0, max(0.5, float(silence_seconds)))
        self.max_command_seconds = min(60.0, max(5.0, float(max_command_seconds)))
        self.pre_roll_bytes = int(min(35.0, max(1.0, float(pre_roll_seconds))) * 16000) * 2
        self.command_wait_seconds = min(10.0, max(2.0, float(command_wait_seconds)))
        self.last_evidence = None

    def _create_verifier(self):
        try:
            create_verifier = getattr(self.runtime, "create_wake_verifier", None)
            return create_verifier() if callable(create_verifier) else None
        except Exception:
            return None

    def capture(self, should_continue, on_wake, on_level, stop_event, start_process, stop_process, on_ready=None):
        self.last_evidence = None
        if not should_continue() or stop_event.is_set():
            return None
        if not shutil.which("pw-record"):
            raise RuntimeError("PipeWire's pw-record is required for wake-word listening.")
        recognizer = self.runtime.create_wake_recognizer()
        verifier = self._create_verifier()
        if not should_continue() or stop_event.is_set():
            return None
        process = start_process(
            ["pw-record", "--raw", "--rate", "16000", "--channels", "1", "--format", "s16", "-"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            bufsize=0,
        )
        selector = None
        pre_roll = bytearray()
        utterance = bytearray()
        awakened_at = None
        command_started = False
        command_guard_seconds = 0.0
        quiet_seconds = 0.0
        speech_threshold = 0.012
        microphone_ready = False
        pending_byte = b""
        total_bytes = 0
        completed_evidence = None
        quiet_boundary = RawQuietBoundary()

        def transcribe_prefix(start_seconds):
            if not should_continue() or stop_event.is_set():
                return ""
            buffer_start = total_bytes - len(pre_roll)
            start_bytes = int(start_seconds * 16000) * 2
            if start_bytes < buffer_start:
                return ""
            retained_start = max(buffer_start, start_bytes - 8000)
            with tempfile.TemporaryDirectory(prefix="jarvis-wake-") as temporary:
                pathname = os.path.join(temporary, "prefix.wav")
                with wave.open(pathname, "wb") as recording:
                    recording.setnchannels(1)
                    recording.setsampwidth(2)
                    recording.setframerate(16000)
                    recording.writeframes(pre_roll[retained_start - buffer_start:])
                transcript = self.runtime.transcribe(pathname)
            return transcript if should_continue() and not stop_event.is_set() else ""

        detector = WakeWordDetector(recognizer, verifier, transcribe_prefix,
                                    prefix_threshold=self.prefix_threshold)

        def completed_audio():
            nonlocal completed_evidence
            completed_evidence = detector.evidence
            return bytes(utterance)

        try:
            selector = selectors.DefaultSelector()
            selector.register(process.stdout, selectors.EVENT_READ)
            while should_continue():
                if stop_event.is_set():
                    return completed_audio() if awakened_at is not None else None
                now = time.monotonic()
                if awakened_at is not None:
                    if now - awakened_at >= self.max_command_seconds:
                        return completed_audio()
                if process.poll() is not None:
                    raise RuntimeError("Microphone closed unexpectedly. Check the default input in Noctalia Audio.")
                if not selector.select(timeout=0.1):
                    continue
                if not should_continue():
                    return None
                chunk = os.read(process.stdout.fileno(), 3200)
                if not chunk:
                    raise RuntimeError("Microphone audio stopped. Check the default input in Noctalia Audio.")
                chunk = pending_byte + chunk
                even_length = len(chunk) // 2 * 2
                pending_byte = chunk[even_length:]
                chunk = chunk[:even_length]
                if not chunk:
                    continue
                quiet = quiet_boundary.accept_audio(chunk) if awakened_at is None else False
                chunk = amplify_pcm(chunk, self.gain)
                if not microphone_ready:
                    if not should_continue() or stop_event.is_set():
                        return None
                    if on_ready is not None and on_ready() is False:
                        return None
                    microphone_ready = True
                total_bytes += len(chunk)
                now = time.monotonic()
                newly_awakened = False
                if awakened_at is None:
                    pre_roll.extend(chunk)
                    if len(pre_roll) > self.pre_roll_bytes:
                        del pre_roll[:-self.pre_roll_bytes]
                    buffer_start = total_bytes - len(pre_roll)
                    if (quiet and detector.partial_origin is not None
                            and int(detector.partial_origin * 32000) < buffer_start
                            and (detector.prefix_candidate_at is None or detector.prefix_expired)
                            and (detector.lexical_origin is None or detector.lexical_expired)):
                        if not should_continue() or stop_event.is_set():
                            return None
                        recognizer = self.runtime.create_wake_recognizer()
                        verifier = self._create_verifier()
                        if not should_continue() or stop_event.is_set():
                            return None
                        detector = WakeWordDetector(recognizer, verifier, transcribe_prefix,
                                                    prefix_threshold=self.prefix_threshold)
                        total_bytes = 0
                        pre_roll.clear()
                        continue
                    if not detector.accept_audio(chunk):
                        continue
                    buffer_start = total_bytes - len(pre_roll)
                    keyword_start = int(detector.keyword_start * 16000) * 2
                    keyword_end = int(detector.keyword_end * 16000) * 2
                    if keyword_start < buffer_start or keyword_end > total_bytes:
                        detector.discard_detection()
                        continue
                    if not should_continue() or stop_event.is_set() or not on_wake():
                        return None
                    awakened_at = time.monotonic()
                    newly_awakened = True
                    command_started = detector.has_command
                    command_guard_seconds = (0.25 if detector.evidence.verified_prefix and not command_started else 0.0)
                    retained_start = max(buffer_start, keyword_start - 8000)
                    phrase_samples = array.array("h", pre_roll[keyword_start - buffer_start:keyword_end - buffer_start])
                    phrase_rms = math.sqrt(sum(sample * sample for sample in phrase_samples) / max(1, len(phrase_samples))) / 32768
                    background_samples = array.array("h", pre_roll[retained_start - buffer_start:keyword_start - buffer_start])
                    background_rms = math.sqrt(sum(sample * sample for sample in background_samples) / max(1, len(background_samples))) / 32768
                    retained_noise_floor = quiet_boundary.background_rms() * self.gain
                    speech_threshold = min(0.012, max(0.0015, phrase_rms * 0.2, background_rms * 1.8,
                                                       retained_noise_floor * 1.35))
                    utterance.extend(pre_roll[retained_start - buffer_start:])
                    pre_roll.clear()
                else:
                    utterance.extend(chunk)
                samples = array.array("h", chunk)
                rms = math.sqrt(sum(sample * sample for sample in samples) / len(samples)) / 32768
                on_level(min(1.0, rms * 9))
                if not newly_awakened:
                    command_guard_seconds = max(0.0, command_guard_seconds - len(chunk) / 32000)
                    if rms > speech_threshold:
                        if command_guard_seconds <= TIMING_TOLERANCE:
                            command_started = True
                        quiet_seconds = 0.0
                    else:
                        quiet_seconds += len(chunk) / 32000
                    quiet_limit = self.silence_seconds if command_started else self.command_wait_seconds
                    if quiet_seconds >= quiet_limit:
                        return completed_audio()
            return None
        finally:
            if selector is not None:
                selector.close()
            try:
                stop_process(process)
            finally:
                process.stdout.close()
            self.last_evidence = completed_evidence
