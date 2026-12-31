"""Download the speaker-embedding model for Phase 2 labeling (manual, once).

    python scripts/download_speaker.py

Model: 3D-Speaker CAM++ speaker verification (zh-en, 16 kHz), ONNX build
from the sherpa-onnx model zoo (~28 MB), Apache-2.0 (3D-Speaker project).
Files land in models/speaker/ (gitignored). The service never downloads
at runtime; without this file speaker labeling is simply disabled.
"""

from __future__ import annotations

import sys
import urllib.request
from pathlib import Path

URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/"
    "speaker-recongition-models/"
    "3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx"
)
SERVICE_ROOT = Path(__file__).resolve().parents[1]
TARGET = (
    SERVICE_ROOT
    / "models"
    / "speaker"
    / "3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx"
)


def main() -> int:
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    print(f"Downloading {URL}\n -> {TARGET}")
    try:
        urllib.request.urlretrieve(URL, TARGET)
    except Exception as error:  # noqa: BLE001 - report and exit non-zero
        print(f"ERROR: download failed: {error}", file=sys.stderr)
        return 1
    print(f"Done: {TARGET.stat().st_size} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
