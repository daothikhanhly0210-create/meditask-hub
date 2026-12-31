"""Near-realtime speaker labeling for final segments (Phase 2).

One sherpa-onnx speaker-embedding extractor (CPU) + online centroid
clustering per WebSocket session. Embeddings are computed after a final
segment exists, in a worker thread, so audio intake/ASR never blocks.

Model: 3D-Speaker CAM++ (zh-en, 16 kHz) ONNX from the sherpa-onnx model
zoo, downloaded manually with scripts/download_speaker.py. The service
never downloads it at runtime; without the model, labeling is disabled
and every segment gets speakerId=null.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Callable

import numpy as np

from .config import (
    SPEAKER_MAX,
    SPEAKER_MIN_DURATION_MS,
    SPEAKER_MODEL_PATH,
    SPEAKER_SIM_THRESHOLD,
)

logger = logging.getLogger(__name__)
_SERVICE_ROOT = Path(__file__).resolve().parents[1]
SAMPLE_RATE = 16000
# Windows for long segments: 2.5s slices so a segment containing two
# speakers does not average into one meaningless embedding.
WINDOW_SAMPLES = int(2.5 * SAMPLE_RATE)
MIN_WINDOW_SAMPLES = int(1.0 * SAMPLE_RATE)
# RMS below this (float audio in [-1, 1]) counts as near-silence.
MIN_RMS = 0.003

_extractor: Any = None


def _model_path() -> Path:
    path = Path(SPEAKER_MODEL_PATH).expanduser()
    return path if path.is_absolute() else _SERVICE_ROOT / path


def load_speaker_model() -> bool:
    """Load the embedding extractor if the model file exists."""
    global _extractor
    if _extractor is not None:
        return True
    path = _model_path()
    if not path.is_file():
        logger.warning(
            "Speaker model not found at %s; speaker labeling disabled "
            "(run scripts/download_speaker.py to enable)",
            path,
        )
        return False
    import sherpa_onnx

    config = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
        model=str(path), num_threads=1, debug=False, provider="cpu"
    )
    _extractor = sherpa_onnx.SpeakerEmbeddingExtractor(config)
    logger.info("Speaker embedding model loaded from %s (dim=%d)", path, _extractor.dim)
    return True


def is_speaker_loaded() -> bool:
    return _extractor is not None


def _embed(samples: np.ndarray) -> np.ndarray:
    stream = _extractor.create_stream()
    stream.accept_waveform(sample_rate=SAMPLE_RATE, waveform=samples)
    stream.input_finished()
    embedding = np.asarray(_extractor.compute(stream), dtype=np.float64)
    norm = np.linalg.norm(embedding)
    return embedding / norm if norm > 0 else embedding


class SpeakerLabeler:
    """Online centroid clustering for one session.

    ``embed_fn`` is injectable for tests; production uses the sherpa-onnx
    extractor loaded by load_speaker_model().
    """

    def __init__(
        self,
        embed_fn: Callable[[np.ndarray], np.ndarray] | None = None,
        threshold: float = SPEAKER_SIM_THRESHOLD,
        max_speakers: int = SPEAKER_MAX,
    ) -> None:
        self._embed_fn = embed_fn or _embed
        self.threshold = threshold
        self.max_speakers = max_speakers
        self._centroids: dict[str, np.ndarray] = {}
        self._counts: dict[str, int] = {}

    @property
    def speaker_ids(self) -> list[str]:
        return list(self._centroids)

    def _windows(self, samples: np.ndarray) -> list[np.ndarray]:
        if samples.size <= WINDOW_SAMPLES:
            return [samples]
        windows = []
        for start in range(0, samples.size, WINDOW_SAMPLES):
            window = samples[start : start + WINDOW_SAMPLES]
            if window.size >= MIN_WINDOW_SAMPLES:
                windows.append(window)
        return windows or [samples]

    def label(self, pcm16: bytes) -> tuple[str | None, float | None]:
        """Return (speakerId, similarity) for one final segment's audio."""
        samples = np.frombuffer(pcm16, dtype="<i2").astype(np.float32) / 32768.0
        duration_ms = samples.size * 1000 // SAMPLE_RATE
        if duration_ms < SPEAKER_MIN_DURATION_MS:
            return None, None
        if float(np.sqrt(np.mean(samples**2))) < MIN_RMS:
            return None, None

        embeddings = []
        for window in self._windows(samples):
            if float(np.sqrt(np.mean(window**2))) < MIN_RMS:
                continue
            embedding = np.asarray(self._embed_fn(window), dtype=np.float64)
            norm = np.linalg.norm(embedding)
            if norm > 0:
                embeddings.append(embedding / norm)
        if not embeddings:
            return None, None

        if not self._centroids:
            return self._create(embeddings), None

        # Majority vote across windows: a long segment where a second
        # speaker interjects still labels as the dominant voice.
        votes: dict[str, list[tuple[float, np.ndarray]]] = {}
        for embedding in embeddings:
            best_id, best_sim = max(
                ((sid, float(embedding @ centroid)) for sid, centroid in self._centroids.items()),
                key=lambda item: item[1],
            )
            votes.setdefault(best_id, []).append((best_sim, embedding))
        speaker_id, matched = max(votes.items(), key=lambda item: len(item[1]))
        similarity = float(np.mean([sim for sim, _ in matched]))

        if similarity < self.threshold and len(self._centroids) < self.max_speakers:
            return self._create(embeddings), similarity

        # Running-average centroid update with the matched windows only.
        count = self._counts[speaker_id]
        centroid = self._centroids[speaker_id]
        for _, embedding in matched:
            count += 1
            centroid = centroid + (embedding - centroid) / count
        norm = np.linalg.norm(centroid)
        self._centroids[speaker_id] = centroid / norm if norm > 0 else centroid
        self._counts[speaker_id] = count
        return speaker_id, similarity

    def _create(self, embeddings: list[np.ndarray]) -> str:
        speaker_id = f"spk_{len(self._centroids) + 1}"
        centroid = np.mean(embeddings, axis=0)
        norm = np.linalg.norm(centroid)
        self._centroids[speaker_id] = centroid / norm if norm > 0 else centroid
        self._counts[speaker_id] = len(embeddings)
        return speaker_id


class RollingAudioBuffer:
    """PCM16 ring buffer keyed by absolute session milliseconds.

    Timestamps come from samples actually received, so the 0.8s silence
    pad fed to the recognizer at stop (which is never received audio)
    cannot shift segment slices: endMs beyond received audio is clamped.
    """

    def __init__(self, max_seconds: int = 120) -> None:
        self._max_bytes = max_seconds * SAMPLE_RATE * 2
        self._buffer = bytearray()
        self._base_ms = 0  # session ms of buffer[0]

    def append(self, pcm16: bytes) -> None:
        self._buffer += pcm16
        overflow = len(self._buffer) - self._max_bytes
        if overflow > 0:
            overflow -= overflow % 2
            del self._buffer[:overflow]
            self._base_ms += overflow // 32  # 32 bytes per ms

    @property
    def received_ms(self) -> int:
        return self._base_ms + len(self._buffer) // 32

    def slice(self, start_ms: int, end_ms: int) -> bytes:
        start = max(start_ms, self._base_ms)
        end = min(end_ms, self.received_ms)
        if end <= start:
            return b""
        return bytes(
            self._buffer[(start - self._base_ms) * 32 : (end - self._base_ms) * 32]
        )
