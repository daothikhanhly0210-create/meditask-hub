"""Environment configuration for the STT microservice."""

import os

from dotenv import load_dotenv

load_dotenv()

STT_MODEL_PATH = os.getenv("STT_MODEL_PATH", "./models/phowhisper-small-ct2")
HOST = os.getenv("HOST", "0.0.0.0")
PORT = int(os.getenv("PORT", "8001"))

# CPU inference tuning (used when the WhisperModel is created at startup)
CPU_THREADS = int(os.getenv("CPU_THREADS", "4"))

# Domain vocabulary hints, comma-separated (e.g. "ca nhập viện,cấp cứu")
STT_HOTWORDS = os.getenv("STT_HOTWORDS", "")
