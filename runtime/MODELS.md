# Local speech assets

The J.A.R.V.I.S. widget uses offline English speech recognition and synthesis.
Audio stays on this machine. Speech recognition and voice generation do not
require an API key or network access after installation.

## Speech recognition

Full requests use Whisper small.en; Vosk remains the lightweight background
wake/stop detector and fallback when Whisper is not installed.

- Engine: faster-whisper 1.2.1 with CTranslate2 4.9.4, CPU int8, six threads
- Decoder dependency: PyAV 16.1.0 (PyAV 19 is incompatible with this engine's file decoder)
- Model: `models/faster-whisper-small.en/`
- Source: https://huggingface.co/Systran/faster-whisper-small.en
- Pinned revision: `d1d751a5f8271d482d14ca55d9e2deeebbae577f`
- Documentation: https://github.com/SYSTRAN/faster-whisper
- Original model: https://github.com/openai/whisper (MIT)
- Decode: English, beam size 5, deterministic temperature 0, local VAD, no prior-text conditioning

The model is loaded from local files only and reused across requests. No audio is
sent to a cloud recognizer. Silence/uncertain segments return no command. Model
errors are reported instead of silently falling back to a different guess.

SHA-256 checksums of the installed model files:

```text
62b2a45b05ee59acb4a5341b33ee35e041395d378d418a18acfe4c9e768ee37a  model.bin
666a9605530ac1f61fa8177f3702b4dacec9966749e42610839fcc32661d5fae  config.json
929c5252409436dce1b38a75d1abbcb5e132d170d8e324e4e04ed915fa2d22df  tokenizer.json
ff77588746d3a2595d32ab5b69ffd7b95ce2441ac57533cb66fc3eb575a115cf  vocabulary.txt
```

On 2026-12-20, a local Kokoro-generated request was transcribed in 1.43 seconds
including first model load. It preserved “Hey Jarvis,” Ace Combat 8 and YouTube
Music, but rendered “Paint It Blue” as “Painted Blue”; proper-name verification
through music search remains important. Four seconds of digital silence returned
an empty transcript. No microphone capture or speaker playback was used in this
synthetic test, and it does not measure real-room recognition accuracy.

### Wake/stop recognition and transcription fallback

- Engine: Vosk 0.3.45
- Model: `models/vosk-model-small-en-us-0.15/`
- Source: https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip
- Model license: Apache 2.0
- Documentation: https://alphacephei.com/vosk/models

## Spoken answers

The default voice is Kokoro's George, a British English male voice. It runs
locally with four CPU inference threads and no added echo or metallic effects.

- Engine: kokoro-onnx 0.6.1 (MIT)
- Inference runtime: onnxruntime 1.32.0, CPUExecutionProvider
- Model: `models/kokoro-v1.0.onnx`, full precision, approximately 326 MB
- Voice archive: `models/voices-v1.0.bin`, approximately 28 MB
- Model and voices: Kokoro-82M v1.0, Apache 2.0
- Model author and voice list: https://huggingface.co/hexgrad/Kokoro-82M/blob/main/VOICES.md
- ONNX release: https://github.com/thewh1teagle/kokoro-onnx/releases/tag/model-files-v1.1
- Model download: https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.1/kokoro-v1.0.onnx
- Voices download: https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.1/voices-v1.0.bin
- Engine documentation: https://github.com/thewh1teagle/kokoro-onnx

SHA-256 checksums of the downloaded artifacts:

```text
beb0d1848dee9a49da392cc3df26958d46cfa35d321edf434f52949153f0df3a  kokoro-v1.0.onnx
bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d  voices-v1.0.bin
```

Voice settings live in `~/.config/noctalia-jarvis/voice.json`:

```json
{
  "engine": "kokoro",
  "voice": "bm_george",
  "speed": 1.03,
  "language": "en-gb",
  "threads": 4
}
```

British male alternatives include `bm_fable` and `bm_lewis`. Speed accepts
0.5 through 2; inference threads are bounded to 1 through 4. Settings are
loaded when SpeechRuntime is created, so restart the assistant service after
editing them. Wake/stop recognition is independent of the voice selection.

Kokoro loads only when speech is requested. If its package or model files are
missing, the runtime uses the installed Piper voice and reports the fallback
in diagnostics. Invalid settings or a Kokoro inference error are reported
instead of silently changing voices. Set `engine` to `piper` to select the
fallback explicitly.

## Piper fallback

- Engine: Piper 1.9.2
- Model: `models/en_GB-northern_english_male-medium.onnx`
- Voice: Northern English male, 22,050 Hz
- Source: https://huggingface.co/rhasspy/piper-voices/tree/main/en/en_GB/northern_english_male/medium
- Dataset: OpenSLR 83, https://www.openslr.org/83/
- Dataset license: CC-BY-SA 4.0 International
- Original model card: `models/PIPER_MODEL_CARD.md`
- Engine documentation: https://github.com/OHF-Voice/piper1-gpl

The original model files are unmodified. They are loaded only when speech is used.

## Python environment

The isolated interpreter is `venv/bin/python` (Python 3.12).
Package versions are recorded in `requirements.txt`.
The widget's `speech.py` module defaults to this directory; `JARVIS_DATA_DIR`
can select another location with the same `models/` structure.

The generated-audio self-test passed on 2026-12-19. It synthesized an English
sentence with Piper, converted its 22,050 Hz WAV to mono 16 kHz with ffmpeg,
and recovered the sentence with Vosk. No microphone or speaker was used.

The Kokoro upgrade was also verified on 2026-12-19 with identical George,
Fable, and Lewis samples in `/tmp/jarvis-review/voice-*.wav`. All samples are
mono 16-bit PCM at 24 kHz. Approximately eight seconds of speech took 1.2 to
2.0 seconds to generate on this machine, including the first model load.
No speaker playback occurred during generation.
