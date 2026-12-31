"""Download the VietNote Zipformer-78M streaming int8 model for sherpa-onnx.

Manual, one-time download (the service itself never downloads at runtime):

    python scripts/download_vietnote.py

Files land in ``models/vietnote-streaming-int8/`` (encoder/decoder/joiner
int8 + tokens.txt, ~83 MB) from Kaisye/VietNote-Zipformer-78M-Streaming.

LICENSE: the model weights are CC BY-NC-SA 4.0 (non-commercial). Use for
local evaluation only until the author grants commercial use.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

REPO = "Kaisye/VietNote-Zipformer-78M-Streaming"
SERVICE_ROOT = Path(__file__).resolve().parents[1]
MODEL_DIR = SERVICE_ROOT / "models" / "vietnote-streaming-int8"
REQUIRED = ["encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx", "tokens.txt"]


PUNCT_DIR = SERVICE_ROOT / "models" / "vietnote-punct"


def main() -> int:
    import argparse

    from huggingface_hub import snapshot_download

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--punct",
        action="store_true",
        help="also download the punctuation/casing model (~206-399 MB)",
    )
    args = parser.parse_args()

    print(f"Downloading {REPO} streaming/int8 -> {MODEL_DIR} ...")
    print("NOTE: weights are CC BY-NC-SA 4.0 (non-commercial, local evaluation only).")
    patterns = ["streaming/int8/*", "tokens.txt"]
    if args.punct:
        patterns.append("punct/*")
    snapshot = Path(snapshot_download(REPO, allow_patterns=patterns))
    if args.punct:
        source_dir = snapshot / "punct"
        if not source_dir.is_dir():
            print("ERROR: punct/ not found in downloaded snapshot", file=sys.stderr)
            return 1
        if PUNCT_DIR.exists():
            shutil.rmtree(PUNCT_DIR)
        shutil.copytree(source_dir, PUNCT_DIR)
        print(f"Punctuation model -> {PUNCT_DIR}")
        print("Set STT_SHERPA_PUNCT_DIR=./models/vietnote-punct and install requirements-punct.txt")
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    for name in REQUIRED:
        source = snapshot / "streaming" / "int8" / name
        if not source.is_file():
            source = snapshot / name
        if not source.is_file():
            print(f"ERROR: {name} not found in downloaded snapshot", file=sys.stderr)
            return 1
        shutil.copyfile(source, MODEL_DIR / name)
        print(f"  {name}: {(MODEL_DIR / name).stat().st_size} bytes")
    print("Done. Set STT_ENGINE=sherpa and restart the service.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
