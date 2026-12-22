"""Optional offline acoustic evidence for a separately validated wake phrase.

The streaming feature pipeline adapts openWakeWord 0.6.0 (Apache-2.0).
Model assets are the upstream 0.5.1 release (CC BY-NC-SA 4.0). Attribution,
licenses, source URLs and checksums are in the model directory's NOTICE.md.
There is no downloading, microphone access or network access in this module.

feed/accept_audio takes mono little-endian signed PCM16 at 16000 Hz. Times
refer to samples since reset, not wall time. A score's logical classifier
window is the 16 embedding steps ending at frame_end (1.28 seconds). Each
embedding also uses earlier mel context: these are classifier windows, NOT
word timestamps or an assertion that waveform support is only 1.28 seconds.
matches requires an above-threshold window ending near the phrase's end.
matches_streaming requires two consecutive stronger frames within a recent,
bounded partial-candidate interval; it does not provide word timestamps.
Its default threshold is 0.75; sensitivity may lower the threshold to 0.50 only
when the caller independently transcribes and confirms the exact wake prefix.
An explicit 0.90 threshold supplies stronger evidence for the observed "Javas"
decoding spelling; callers must keep that proof tied to the original event.
It must never be used without the caller's independent lexical phrase guard.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from functools import lru_cache
import hashlib
import math
from pathlib import Path


SAMPLE_RATE = 16000
FRAME_SAMPLES = 1280
FRAME_BYTES = FRAME_SAMPLES * 2
CLASSIFIER_SECONDS = 1.28
HISTORY_SECONDS = 35.0
SCORE_THRESHOLD = 0.5
STREAMING_SCORE_THRESHOLD = 0.75
EARLY_TOLERANCE = 0.16
LATE_TOLERANCE = 0.80
MODEL_SOURCE = "https://github.com/dscripka/openWakeWord/releases/download/v0.5.1/"
MODEL_HASHES = {
    "melspectrogram.onnx": "ba2b0e0f8b7b875369a2c89cb13360ff53bac436f2895cced9f479fa65eb176f",
    "embedding_model.onnx": "70d164290c1d095d1d4ee149bc5e00543250a7316b59f31d056cff7bd3075c1f",
    "hey_jarvis_v0.1.onnx": "94a13cfe60075b132f6a472e7e462e8123ee70861bc3fb58434a73712ee0d2cb",
}


@dataclass(frozen=True)
class ScoreWindow:
    start: float
    end: float
    score: float


def _model_identity(directory):
    identity = []
    for filename in MODEL_HASHES:
        path = directory / filename
        information = path.stat()
        if not path.is_file() or not 0 < information.st_size <= 4_000_000:
            raise ValueError("invalid_model")
        identity.append((str(path), information.st_size, information.st_mtime_ns, information.st_ino))
    return tuple(identity)


@lru_cache(maxsize=2)
def _load_models(identity):
    import numpy as np
    import onnxruntime as ort

    sessions = []
    for pathname, _, _, _ in identity:
        path = Path(pathname)
        model_bytes = path.read_bytes()
        if hashlib.sha256(model_bytes).hexdigest() != MODEL_HASHES[path.name]:
            raise ValueError("model_integrity")
        options = ort.SessionOptions()
        options.intra_op_num_threads = 1
        options.inter_op_num_threads = 1
        sessions.append(ort.InferenceSession(
            model_bytes, sess_options=options, providers=["CPUExecutionProvider"],
        ))
    mel, embedding, classifier = sessions
    if classifier.get_inputs()[0].shape != [1, 16, 96]:
        raise ValueError("model_shape")
    if embedding.get_inputs()[0].shape[1:] != [76, 32, 1]:
        raise ValueError("model_shape")
    warmup = np.random.RandomState(0).randint(-1000, 1000, SAMPLE_RATE * 4).astype(np.int16)
    spectrogram = mel.run(None, {"input": warmup[None, :].astype(np.float32)})[0].squeeze() / 10 + 2
    windows = [spectrogram[index:index + 76] for index in range(0, spectrogram.shape[0] - 75, 8)]
    features = embedding.run(None, {"input_1": np.array(windows, dtype=np.float32)[..., None]})[0].squeeze()
    if features.ndim != 2 or features.shape[1] != 96 or not np.isfinite(features).all():
        raise ValueError("model_output")
    return np, tuple(sessions), features[-16:].copy()


class AcousticWakeVerifier:
    """Capture-local streaming state; immutable model sessions are cache-shared.

    data_dir names the directory containing the three ONNX files. Missing
    dependencies/assets or invalid inference disable acoustic rescue only.
    Instances are for one capture thread. No close method is necessary.
    """

    def __init__(self, data_dir=None):
        self.available = False
        self.reason = "unavailable"
        self._windows = deque(maxlen=math.ceil(HISTORY_SECONDS * SAMPLE_RATE / FRAME_SAMPLES))
        self._pending = bytearray()
        self._samples = 0
        self._frames = 0
        self._last_score = 0.0
        self._peak_score = 0.0
        directory = Path(data_dir) if data_dir is not None else Path.home() / ".local/share/noctalia-jarvis/models/openwakeword"
        try:
            self._np, self._sessions, self._warmup = _load_models(_model_identity(directory.resolve()))
            self.available = True
            self.reason = "ready"
            self.reset()
        except Exception:
            self._disable("unavailable")

    def _disable(self, reason):
        self.available = False
        self.reason = reason
        self._windows.clear()
        self._pending = bytearray()
        self._last_score = 0.0
        self._peak_score = 0.0
        self._raw = None
        self._mel = None
        self._features = None

    def reset(self):
        self._windows.clear()
        self._pending.clear()
        self._samples = 0
        self._frames = 0
        self._last_score = 0.0
        self._peak_score = 0.0
        if self.available:
            self._raw = self._np.empty(0, dtype=self._np.int16)
            self._mel = self._np.ones((76, 32))
            self._features = self._warmup.copy()

    def _score_frame(self, frame):
        numpy = self._np
        mel_session, embedding_session, classifier_session = self._sessions
        samples = numpy.frombuffer(frame, dtype="<i2").astype(numpy.int16, copy=False)
        self._raw = numpy.concatenate((self._raw, samples))[-(FRAME_SAMPLES + 480):]
        spectrogram = mel_session.run(None, {"input": self._raw[None, :].astype(numpy.float32)})[0].squeeze() / 10 + 2
        if spectrogram.ndim != 2 or spectrogram.shape[1] != 32 or not numpy.isfinite(spectrogram).all():
            raise ValueError("model_output")
        self._mel = numpy.vstack((self._mel, spectrogram))[-76:]
        embedding = embedding_session.run(None, {"input_1": self._mel[None, :, :, None].astype(numpy.float32)})[0].squeeze()
        if embedding.shape != (96,) or not numpy.isfinite(embedding).all():
            raise ValueError("model_output")
        self._features = numpy.vstack((self._features, embedding))[-16:]
        result = classifier_session.run(None, {
            classifier_session.get_inputs()[0].name: self._features[None, :, :].astype(numpy.float32),
        })[0]
        if result.size != 1:
            raise ValueError("model_output")
        score = float(result.reshape(-1)[0])
        if not math.isfinite(score) or not 0 <= score <= 1:
            raise ValueError("model_output")
        self._samples += FRAME_SAMPLES
        self._frames += 1
        score = 0.0 if self._frames <= 5 else score
        self._last_score = score
        self._peak_score = max(self._peak_score, score)
        end = self._samples / SAMPLE_RATE
        self._windows.append(ScoreWindow(end - CLASSIFIER_SECONDS, end, score))
        while self._windows and self._windows[0].end < end - HISTORY_SECONDS:
            self._windows.popleft()

    def feed(self, pcm_bytes):
        """Accept arbitrary byte boundaries, including split PCM samples."""
        if not self.available:
            return
        try:
            if not isinstance(pcm_bytes, (bytes, bytearray, memoryview)):
                raise TypeError("invalid_pcm")
            remaining = memoryview(pcm_bytes).cast("B")
            while remaining:
                count = min(FRAME_BYTES - len(self._pending), len(remaining))
                self._pending.extend(remaining[:count])
                remaining = remaining[count:]
                if len(self._pending) == FRAME_BYTES:
                    self._score_frame(bytes(self._pending))
                    self._pending.clear()
        except Exception:
            self._disable("inference_error")

    accept_audio = feed

    def matches(self, start_seconds, end_seconds):
        if not self.available:
            return False
        if not all(isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
                   for value in (start_seconds, end_seconds)):
            return False
        current = (self._samples + len(self._pending) // 2) / SAMPLE_RATE
        if not 0 <= start_seconds < end_seconds <= current + 1e-9:
            return False
        if end_seconds < current - HISTORY_SECONDS:
            return False
        return any(
            window.score >= SCORE_THRESHOLD
            and end_seconds - EARLY_TOLERANCE - 1e-9 <= window.end <= end_seconds + LATE_TOLERANCE + 1e-9
            and window.start < end_seconds and window.end > start_seconds
            for window in self._windows
        )

    def matches_streaming(self, start_seconds, end_seconds, *, score_threshold=STREAMING_SCORE_THRESHOLD):
        if not self.available:
            return False
        if (not isinstance(score_threshold, (int, float)) or isinstance(score_threshold, bool)
                or not math.isfinite(score_threshold) or not 0.5 <= score_threshold <= 1.0):
            return False
        if not all(isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
                   for value in (start_seconds, end_seconds)):
            return False
        current = (self._samples + len(self._pending) // 2) / SAMPLE_RATE
        frame_seconds = FRAME_SAMPLES / SAMPLE_RATE
        if not 0 <= start_seconds < end_seconds <= current + 1e-9:
            return False
        if end_seconds - start_seconds > 2.3 + 1e-9 or current - end_seconds > frame_seconds + 1e-9:
            return False
        previous_end = None
        for window in self._windows:
            if (window.score < score_threshold
                    or not start_seconds - 1e-9 <= window.end <= end_seconds + 1e-9):
                previous_end = None
                continue
            if previous_end is not None and abs(window.end - previous_end - frame_seconds) <= 1e-9:
                return True
            previous_end = window.end
        return False

    @property
    def diagnostics(self):
        return {
            "available": self.available, "reason": self.reason,
            "processed_seconds": self._samples / SAMPLE_RATE,
            "frames": self._frames, "last_score": self._last_score,
            "peak_score": self._peak_score,
            "retained_windows": len(self._windows),
        }
