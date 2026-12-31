"""Global ASR model lifecycle and non-blocking transcription helpers."""

from __future__ import annotations

import asyncio
import logging
import math
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from faster_whisper import WhisperModel

from .config import CPU_THREADS, STT_HOTWORDS, STT_MODEL_PATH

logger = logging.getLogger(__name__)

_SERVICE_ROOT = Path(__file__).resolve().parents[1]

# Single model instance shared by every WebSocket connection.
_model: WhisperModel | None = None
_lock: asyncio.Lock | None = None


def _resolve_model_path() -> Path:
    """Resolve STT_MODEL_PATH relative to the service, not the current CWD."""
    path = Path(STT_MODEL_PATH).expanduser()
    if not path.is_absolute():
        path = _SERVICE_ROOT / path
    return path


def load_model() -> None:
    """Create the CT2 model once. Called from the FastAPI lifespan."""
    global _model
    if _model is not None:
        return

    model_path = _resolve_model_path()
    if not (model_path / "model.bin").is_file():
        raise FileNotFoundError(
            f"CT2 model not found at {model_path}. "
            "Run `python scripts/download_model.py` first."
        )

    started = time.perf_counter()
    logger.info(
        "Loading STT model from %s (device=cpu, compute_type=int8, cpu_threads=%d) ...",
        model_path,
        CPU_THREADS,
    )
    _model = WhisperModel(
        str(model_path),
        device="cpu",
        compute_type="int8",
        cpu_threads=CPU_THREADS,
    )
    logger.info("STT model loaded in %.2fs", time.perf_counter() - started)
    logger.info("Domain hotwords: %s", _parse_hotwords(STT_HOTWORDS) or "(none)")


def unload_model() -> None:
    global _model, _lock
    _model = None
    _lock = None
    logger.info("STT model unloaded")


def get_model() -> WhisperModel:
    if _model is None:
        raise RuntimeError("STT model is not loaded yet")
    return _model


def is_model_loaded() -> bool:
    return _model is not None


@dataclass(frozen=True)
class TranscriptionResult:
    text: str
    # 0..1, derived from the segments' average log-probability. ``None``
    # when the model produced no segment (silence) so the UI can tell
    # "nothing said" apart from "said, but unsure".
    confidence: float | None = None


def get_transcribe_lock() -> asyncio.Lock:
    """Serialize calls into the single CT2 model and keep results ordered."""
    global _lock
    if _lock is None:
        _lock = asyncio.Lock()
    return _lock


def _parse_hotwords(raw: str) -> str | None:
    """Turn "a, b , c" into the comma-separated string faster-whisper expects."""
    words = [part.strip() for part in raw.split(",") if part.strip()]
    if not words:
        return None
    # Note: faster-whisper's `hotwords` parameter is Optional[str], not a list.
    return ", ".join(words)


def is_silent(audio: np.ndarray, threshold: float = 0.01) -> bool:
    """Cheap RMS gate: skip inference on near-silent chunks (no hallucinations)."""
    if audio.size == 0:
        return True
    rms = float(np.sqrt(np.mean(np.square(audio, dtype=np.float64))))
    return rms < threshold


async def transcribe_chunk(
    audio_np: np.ndarray,
    initial_prompt: str | None = None,
) -> TranscriptionResult:
    """Transcribe one float32 PCM chunk without blocking the event loop.

    ``initial_prompt`` should be a short tail of the previous transcript, never
    the whole history, to keep the decode context small. Segment timestamps are
    not used for trimming: with VAD enabled they collapse to near zero.
    """
    model = get_model()

    def _run() -> TranscriptionResult:
        segments, _info = model.transcribe(
            audio_np,
            language="vi",
            beam_size=1,
            vad_filter=True,
            condition_on_previous_text=True,
            initial_prompt=initial_prompt,
            # Greedy decode with a hard cap: avoids the temperature-fallback
            # loops that otherwise hallucinate for minutes on short audio.
            best_of=1,
            temperature=[0.0],
            max_new_tokens=64,
            no_speech_threshold=0.3,
            vad_parameters={"min_silence_duration_ms": 500},
            hotwords=_parse_hotwords(STT_HOTWORDS),
        )
        # Iterating the lazy generator is where inference actually happens, so
        # consume it inside the worker thread as well.
        texts: list[str] = []
        weighted_logprob = 0.0
        total_weight = 0.0
        for segment in segments:
            texts.append(segment.text)
            # Weight each segment's log-probability by how long it speaks,
            # so a long unsure stretch drags confidence down more than a
            # short one. Fall back to character count if timings collapse.
            weight = max(segment.end - segment.start, 0.0) or float(
                max(len(segment.text.strip()), 1)
            )
            weighted_logprob += segment.avg_logprob * weight
            total_weight += weight

        confidence = None
        if total_weight > 0:
            confidence = min(max(math.exp(weighted_logprob / total_weight), 0.0), 1.0)
        return TranscriptionResult(
            text="".join(texts).strip(), confidence=confidence
        )

    return await asyncio.to_thread(_run)
