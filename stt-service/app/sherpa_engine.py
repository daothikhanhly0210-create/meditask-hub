"""Streaming sherpa-onnx engine (VietNote Zipformer-78M int8).

Unlike the PhoWhisper path, which transcribes fixed 4-second windows, this
engine consumes audio incrementally and emits ``partial`` hypotheses while
the speaker is still talking. A ``segment`` (final) is emitted when the
recognizer's endpoint detection sees a trailing silence, and once more on
stop after flushing ~0.8 s of silence so the last words are not lost.

Model files are downloaded manually (``scripts/download_vietnote.py``);
the service never downloads anything at runtime. The VietNote weights are
CC BY-NC-SA 4.0 — local evaluation only, see README.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from .config import (
    STT_SHERPA_ITN,
    STT_SHERPA_MODEL_DIR,
    STT_SHERPA_PUNCT_DIR,
    STT_SHERPA_THREADS,
)
from .itn import spoken_to_digits

logger = logging.getLogger(__name__)

_SERVICE_ROOT = Path(__file__).resolve().parents[1]
SAMPLE_RATE = 16_000
# Trailing silence fed on stop so the streaming decoder flushes the tail.
FLUSH_SILENCE_SECONDS = 0.8

_recognizer: Any = None
_punctuator: Any = None


def postprocess_final(text: str) -> str:
    """ITN (spoken numbers -> digits) + punctuation/casing for finals.

    Partials stay raw so the live text does not flicker; only final
    segments are normalized. Without the optional punctuation model we
    still capitalize the first letter and close the sentence.
    """
    result = text.strip()
    if not result:
        return result
    if STT_SHERPA_ITN:
        result = spoken_to_digits(result.lower())
    if _punctuator is not None:
        return _punctuator(result)
    result = result[:1].upper() + result[1:]
    if result[-1] not in ".!?…":
        result += "."
    return result


def _resolve_model_dir() -> Path:
    path = Path(STT_SHERPA_MODEL_DIR).expanduser()
    if not path.is_absolute():
        path = _SERVICE_ROOT / path
    return path


def load_sherpa_model() -> None:
    """Create the OnlineRecognizer once. Called from the FastAPI lifespan."""
    global _recognizer, _punctuator
    if _recognizer is not None:
        return
    model_dir = _resolve_model_dir()
    required = ["encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx", "tokens.txt"]
    missing = [name for name in required if not (model_dir / name).is_file()]
    if missing:
        raise FileNotFoundError(
            f"VietNote sherpa model incomplete at {model_dir} (missing {missing}). "
            "Run `python scripts/download_vietnote.py` first."
        )
    import sherpa_onnx

    started = time.perf_counter()
    logger.info(
        "Loading sherpa-onnx VietNote model from %s (threads=%d) ...",
        model_dir,
        STT_SHERPA_THREADS,
    )
    _recognizer = sherpa_onnx.OnlineRecognizer.from_transducer(
        encoder=str(model_dir / "encoder.int8.onnx"),
        decoder=str(model_dir / "decoder.int8.onnx"),
        joiner=str(model_dir / "joiner.int8.onnx"),
        tokens=str(model_dir / "tokens.txt"),
        num_threads=STT_SHERPA_THREADS,
        decoding_method="modified_beam_search",
        max_active_paths=4,
        enable_endpoint_detection=True,
        rule1_min_trailing_silence=2.4,
        rule2_min_trailing_silence=0.8,
        rule3_min_utterance_length=20.0,
    )
    logger.info("sherpa-onnx model loaded in %.2fs", time.perf_counter() - started)
    if STT_SHERPA_PUNCT_DIR:
        from .punctuate import Punctuator

        punct_dir = Path(STT_SHERPA_PUNCT_DIR).expanduser()
        if not punct_dir.is_absolute():
            punct_dir = _SERVICE_ROOT / punct_dir
        _punctuator = Punctuator(punct_dir, onnx=True, int8=(punct_dir / "model.int8.onnx").is_file())
        logger.info("Punctuation model loaded from %s", punct_dir)


def unload_sherpa_model() -> None:
    global _recognizer
    _recognizer = None
    logger.info("sherpa-onnx model unloaded")


def is_sherpa_loaded() -> bool:
    return _recognizer is not None


@dataclass(frozen=True)
class SherpaEvent:
    kind: str  # "partial" | "final"
    text: str
    start_ms: int
    end_ms: int


class SherpaSession:
    """One streaming recognition session (one WebSocket connection).

    ``recognizer`` is duck-typed (create_stream/is_ready/decode_stream/
    get_result/is_endpoint/reset) so tests can inject a stub.
    """

    def __init__(self, recognizer: Any = None) -> None:
        self._rec = recognizer if recognizer is not None else _recognizer
        if self._rec is None:
            raise RuntimeError("sherpa model is not loaded yet")
        self._stream = self._rec.create_stream()
        self._samples_fed = 0
        self._utterance_start_ms = 0
        self._last_partial = ""

    @property
    def audio_ms(self) -> int:
        return self._samples_fed * 1000 // SAMPLE_RATE

    def _decode_ready(self) -> None:
        while self._rec.is_ready(self._stream):
            self._rec.decode_stream(self._stream)

    def _maybe_final(self, events: list[SherpaEvent]) -> bool:
        """Emit a final segment if the recognizer hit an endpoint."""
        if not self._rec.is_endpoint(self._stream):
            return False
        text = self._rec.get_result(self._stream).strip()
        if text:
            events.append(
                SherpaEvent("final", postprocess_final(text), self._utterance_start_ms, self.audio_ms)
            )
        self._rec.reset(self._stream)
        self._utterance_start_ms = self.audio_ms
        self._last_partial = ""
        return True

    def feed(self, pcm16: bytes) -> list[SherpaEvent]:
        """Feed raw PCM16/mono/16kHz bytes; return partial/final events."""
        audio = np.frombuffer(pcm16, dtype="<i2").astype(np.float32) / 32768.0
        return self._feed_audio(audio)

    def _feed_audio(self, audio: np.ndarray) -> list[SherpaEvent]:
        events: list[SherpaEvent] = []
        self._stream.accept_waveform(SAMPLE_RATE, audio)
        self._samples_fed += int(audio.size)
        self._decode_ready()
        if self._maybe_final(events):
            return events
        text = self._rec.get_result(self._stream).strip()
        if text and text != self._last_partial:
            self._last_partial = text
            events.append(
                SherpaEvent("partial", text, self._utterance_start_ms, self.audio_ms)
            )
        return events

    def finish(self) -> list[SherpaEvent]:
        """Flush on stop: feed trailing silence, then emit any final text."""
        silence = np.zeros(int(FLUSH_SILENCE_SECONDS * SAMPLE_RATE), dtype=np.float32)
        events = self._feed_audio(silence)
        self._stream.input_finished()
        self._decode_ready()
        text = self._rec.get_result(self._stream).strip()
        if text:
            events.append(
                SherpaEvent("final", postprocess_final(text), self._utterance_start_ms, self.audio_ms)
            )
            self._last_partial = ""
        return events
