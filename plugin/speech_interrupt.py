"""Playback-scoped local recognition of directly addressed stop commands.

Full-vocabulary final results require a confident terminal Jarvis+stop pair.
For cancellation of playback only, an exact contiguous pair in partial text
can also match after three PCM-spaced observations spanning at least 300 ms.
Partial text has no confidence guarantee; this is a limited barge-in heuristic,
never wake evidence or authorization to execute any other request. This module
cannot execute requests, save audio/transcripts, or contact a service. The
caller must mask the literal stop phrase in synthesized output; a physical
microphone alone provides neither echo cancellation nor speaker recognition.
"""

from __future__ import annotations

import json
import math
import os
import selectors
import shutil
import subprocess
import threading


class StopPhraseDetector:
    def __init__(self, recognizer):
        self.recognizer = recognizer
        self.samples = 0
        self.detected = False
        self._reset_partial()

    def _reset_partial(self):
        self._partial_key = None
        self._partial_first = 0.0
        self._partial_last = 0.0
        self._partial_observations = 0
        self._partial_expired = False

    def _accept_partial(self):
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
            matches = [index for index in range(len(tokens) - 1) if tokens[index:index + 2] == ["jarvis", "stop"]]
            if not matches:
                self._reset_partial()
                return False
            key = tuple(tokens[:matches[-1] + 2])
        except (ValueError, TypeError, AttributeError):
            self._reset_partial()
            return False
        current = self.samples / 16000
        if key != self._partial_key:
            self._partial_key = key
            self._partial_first = self._partial_last = current
            self._partial_observations = 1
            self._partial_expired = False
            return False
        if current - self._partial_first > 1.5 + 1e-9:
            self._partial_expired = True
        if self._partial_expired or current - self._partial_last < .08 - 1e-9:
            return False
        self._partial_last = current
        self._partial_observations += 1
        if self._partial_observations >= 3 and current - self._partial_first >= .3 - 1e-9:
            self.detected = True
            return True
        return False

    def accept_audio(self, audio):
        if self.detected or not audio:
            return False
        self.samples += len(audio) // 2
        if not self.recognizer.AcceptWaveform(audio):
            return self._accept_partial()
        self._reset_partial()
        try:
            result = json.loads(self.recognizer.Result())
            words = result.get("result")
            if not isinstance(words, list) or not 2 <= len(words) <= 512:
                return False
            tokens = [word["word"].casefold() for word in words]
            if tokens[-2:] != ["jarvis", "stop"]:
                return False
            if tokens != result.get("text", "").casefold().split():
                return False
            previous_end = None
            command_start = len(words) - 2
            for index, word in enumerate(words):
                confidence, start, end = word["conf"], word["start"], word["end"]
                if not all(isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
                           for value in (confidence, start, end)):
                    return False
                if not 0 <= confidence <= 1 or not 0 <= start < end:
                    return False
                if index >= command_start and (confidence < .85 or not .05 - 1e-9 <= end - start <= 1.4 + 1e-9):
                    return False
                if previous_end is not None and start < previous_end - 1e-9:
                    return False
                if index > command_start and start > previous_end + 1:
                    return False
                previous_end = end
            if words[-1]["end"] - words[-2]["start"] > 3:
                return False
            current = self.samples / 16000
            if not current - 2 <= words[-1]["end"] <= current + .1:
                return False
        except (ValueError, TypeError, KeyError, AttributeError):
            return False
        self.detected = True
        return True


class SpeechInterruptListener:
    """Prepare a decoder, then capture only while the supplied playback lives."""

    def __init__(self, runtime):
        self.detector = StopPhraseDetector(runtime.create_wake_recognizer())
        self._stop = threading.Event()
        self._cleanup_lock = threading.Lock()
        self._process = None
        self._thread = None
        self._stop_process = None
        self._cleanup_started = False

    def start(self, should_continue, on_stop, start_process, stop_process):
        if self._thread is not None or self._stop.is_set() or not should_continue():
            return False
        if not shutil.which("pw-record"):
            return False
        self._stop_process = stop_process
        self._process = start_process(
            ["pw-record", "--raw", "--rate", "16000", "--channels", "1", "--format", "s16", "-"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0,
        )
        if self._stop.is_set() or not should_continue():
            self.close()
            return False
        self._thread = threading.Thread(
            target=self._run, args=(self._process, should_continue, on_stop),
            name="jarvis-speech-interrupt", daemon=True,
        )
        try:
            self._thread.start()
        except Exception:
            self.close()
            raise
        return True

    def _finish_microphone(self):
        with self._cleanup_lock:
            if self._process is None or self._cleanup_started:
                return
            self._cleanup_started = True
            process = self._process
        try:
            self._stop_process(process)
        except Exception:
            pass

    def _run(self, process, should_continue, on_stop):
        selector = None
        pending = b""
        try:
            selector = selectors.DefaultSelector()
            selector.register(process.stdout, selectors.EVENT_READ)
            while not self._stop.is_set() and should_continue():
                if process.poll() is not None:
                    return
                if not selector.select(timeout=.1):
                    continue
                if self._stop.is_set() or not should_continue():
                    return
                chunk = os.read(process.stdout.fileno(), 3200)
                if not chunk:
                    return
                audio = pending + chunk
                even_size = len(audio) // 2 * 2
                pending, audio = audio[even_size:], audio[:even_size]
                if not audio:
                    if pending:
                        continue
                    return
                if self.detector.accept_audio(audio):
                    if not self._stop.is_set() and should_continue():
                        on_stop()
                    return
        except Exception:
            return
        finally:
            if selector is not None:
                try:
                    selector.close()
                except Exception:
                    pass
            self._finish_microphone()
            self._close_stream(process)

    @staticmethod
    def _close_stream(process):
        if process is not None and process.stdout is not None:
            try:
                process.stdout.close()
            except Exception:
                pass

    def close(self):
        self._stop.set()
        self._finish_microphone()
        if self._thread is not None and self._thread is not threading.current_thread() and self._thread.ident is not None:
            self._thread.join(timeout=3.5)
        elif (self._thread is None or self._thread.ident is None) and self._process is not None and self._process.stdout is not None:
            self._close_stream(self._process)
