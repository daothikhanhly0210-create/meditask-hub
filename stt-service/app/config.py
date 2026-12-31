"""Environment configuration for the STT microservice."""

import os

from dotenv import load_dotenv

load_dotenv()


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


STT_MODEL_PATH = os.getenv("STT_MODEL_PATH", "./models/phowhisper-small-ct2")

# ASR engine: "phowhisper" (default, chunked faster-whisper) or "sherpa"
# (streaming sherpa-onnx OnlineRecognizer, VietNote Zipformer-78M int8).
# The VietNote weights are CC BY-NC-SA 4.0: local evaluation only until the
# author grants commercial use. See README.
STT_ENGINE = os.getenv("STT_ENGINE", "phowhisper").strip().lower()
STT_SHERPA_MODEL_DIR = os.getenv(
    "STT_SHERPA_MODEL_DIR", "./models/vietnote-streaming-int8"
)
STT_SHERPA_THREADS = int(os.getenv("STT_SHERPA_THREADS", "2"))
# Inverse text normalization on final segments ("bốn mươi bảy" -> "47").
STT_SHERPA_ITN = _env_bool("STT_SHERPA_ITN", True)
# Optional punctuation/casing model dir (VietNote punct ONNX export).
# Empty = basic sentence casing only. Needs requirements-punct.txt.
STT_SHERPA_PUNCT_DIR = os.getenv("STT_SHERPA_PUNCT_DIR", "")

# Speaker labeling (Phase 2, sherpa engine finals). Model is downloaded
# manually (scripts/download_speaker.py); missing model = labeling off.
SPEAKER_MODEL_PATH = os.getenv(
    "SPEAKER_MODEL_PATH",
    "./models/speaker/3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx",
)
SPEAKER_SIM_THRESHOLD = float(os.getenv("SPEAKER_SIM_THRESHOLD", "0.70"))
SPEAKER_MAX = int(os.getenv("SPEAKER_MAX", "12"))
SPEAKER_MIN_DURATION_MS = int(os.getenv("SPEAKER_MIN_DURATION_MS", "600"))
SPEAKER_BUFFER_SECONDS = int(os.getenv("SPEAKER_BUFFER_SECONDS", "120"))
HOST = os.getenv("HOST", "0.0.0.0")
PORT = int(os.getenv("PORT", "8001"))

# CPU inference tuning (used when the WhisperModel is created at startup)
CPU_THREADS = int(os.getenv("CPU_THREADS", "4"))

# Domain vocabulary hints, comma-separated (e.g. "ca nhập viện,cấp cứu")
STT_HOTWORDS = os.getenv("STT_HOTWORDS", "")

# --- Access control -------------------------------------------------------
# Shared secret used to verify the short-lived tokens the Next.js app mints
# for a secretary starting a recording. Without a secret the WebSocket
# refuses every client (fail closed) unless anonymous access is explicitly
# enabled for local development.
STT_SHARED_SECRET = os.getenv("STT_SHARED_SECRET", "")
STT_ALLOW_ANONYMOUS = _env_bool("STT_ALLOW_ANONYMOUS", False)

# --- Session limits -------------------------------------------------------
# One binary frame should hold a few seconds of PCM16/16kHz audio at most
# (32,000 bytes per second); anything bigger is a bug or an attack.
MAX_FRAME_BYTES = int(os.getenv("STT_MAX_FRAME_BYTES", str(256 * 1024)))
# Total audio accepted in one session, and how long the socket may sit idle.
MAX_SESSION_SECONDS = int(os.getenv("STT_MAX_SESSION_SECONDS", str(4 * 3600)))
IDLE_TIMEOUT_SECONDS = int(os.getenv("STT_IDLE_TIMEOUT_SECONDS", "180"))
# The CPU model transcribes one chunk at a time; extra sessions would only
# queue up and fall behind, so reject them honestly instead.
MAX_CONCURRENT_SESSIONS = int(os.getenv("STT_MAX_CONCURRENT_SESSIONS", "1"))
