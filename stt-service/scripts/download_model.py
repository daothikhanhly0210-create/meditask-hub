#!/usr/bin/env python3
"""Download a CTranslate2 PhoWhisper model for the STT microservice.

Run standalone from any directory::

    python scripts/download_model.py

The model is staged first and only moved into ``models/phowhisper-medium-ct2``
once all required files are present, so a failed download never leaves a
half-written model behind.
"""

from __future__ import annotations

import gzip
import shutil
import sys
from pathlib import Path
from typing import Any, Callable

from huggingface_hub import snapshot_download

# Resolve every path from this file so the script works from any CWD.
SERVICE_ROOT = Path(__file__).resolve().parents[1]
MODEL_DIR = SERVICE_ROOT / "models" / "phowhisper-small-ct2"
STAGING_DIR = SERVICE_ROOT / "models" / ".phowhisper-staging"

PRIMARY_REPO = "quocphu/PhoWhisper-ct2-FasterWhisper"
PRIMARY_SUBFOLDER = "PhoWhisper-small-ct2-fasterWhisper"
FALLBACK_REPO = "banhchungtuongot/phowhisper-medium-vi-telephony-ct2"

# Ordered so the exact requested variant is tried first, then the same repo's
# root, then the telephony fallback. Each entry is
# (label, repo, snapshot_download kwargs, subfolder inside the snapshot).
#
# NOTE: huggingface_hub 2.x removed the ``subfolder`` argument of
# ``snapshot_download``, so the variant is selected with ``allow_patterns`` and
# the returned snapshot path is extended with the variant folder instead.
ATTEMPTS: tuple[tuple[str, str, dict[str, Any], str | None], ...] = (
    (
        "primary variant",
        PRIMARY_REPO,
        {"allow_patterns": [f"{PRIMARY_SUBFOLDER}/*"]},
        PRIMARY_SUBFOLDER,
    ),
    (
        "primary root",
        PRIMARY_REPO,
        {
            "allow_patterns": [
                "model.bin",
                "model.bin.gz",
                "config.json",
                "tokenizer.json",
                "tokenizer_config.json",
                "special_tokens_map.json",
                "vocabulary.json",
                "vocabulary.txt",
            ]
        },
        None,
    ),
    ("fallback", FALLBACK_REPO, {}, None),
)

REQUIRED_FILE = "model.bin"
OPTIONAL_FILES = (
    "config.json",
    "tokenizer.json",
    "tokenizer_config.json",
    "vocabulary.json",
    "vocabulary.txt",
    "preprocessor_config.json",
)


def _copy_into(source: Path, destination: Path) -> None:
    """Copy the contents of ``source`` into ``destination``."""
    destination.mkdir(parents=True, exist_ok=True)
    for item in source.iterdir():
        target = destination / item.name
        if item.is_dir():
            shutil.copytree(item, target, dirs_exist_ok=True)
        else:
            shutil.copy2(item, target)


def _decompress_model(directory: Path) -> None:
    """Some CT2 repos ship the weights gzip-compressed."""
    archive = directory / "model.bin.gz"
    if archive.exists() and not (directory / REQUIRED_FILE).exists():
        print("  Decompressing model.bin.gz ...", flush=True)
        with gzip.open(archive, "rb") as src, (directory / REQUIRED_FILE).open("wb") as dst:
            shutil.copyfileobj(src, dst, length=1024 * 1024)


def _validate(directory: Path) -> None:
    """Fail unless the CT2 weights are present."""
    model = directory / REQUIRED_FILE
    if not model.is_file() or model.stat().st_size == 0:
        raise RuntimeError(f"missing or empty {REQUIRED_FILE}")

    missing = [name for name in OPTIONAL_FILES if not (directory / name).exists()]
    if missing:
        print(f"  Note: optional files not found: {', '.join(missing)}", flush=True)


def _reset(directory: Path) -> None:
    if directory.exists():
        shutil.rmtree(directory)
    directory.mkdir(parents=True, exist_ok=True)


def main() -> int:
    SERVICE_ROOT.joinpath("models").mkdir(parents=True, exist_ok=True)

    for label, repo_id, kwargs, subdir in ATTEMPTS:
        print(f"Trying {label}: {repo_id} ...", flush=True)
        try:
            downloader: Callable[..., str] = snapshot_download
            cached = Path(downloader(repo_id=repo_id, **kwargs))
            if subdir:
                cached = cached / subdir
            print(f"  Cached at: {cached}", flush=True)

            _reset(STAGING_DIR)
            _copy_into(cached, STAGING_DIR)
            _decompress_model(STAGING_DIR)
            _validate(STAGING_DIR)
        except Exception as exc:  # noqa: BLE001 - try the next source
            print(f"  Failed: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
            continue

        if MODEL_DIR.exists():
            shutil.rmtree(MODEL_DIR)
        # MODEL_DIR must not exist here, otherwise shutil.move nests the
        # staging folder inside it instead of renaming it.
        shutil.move(str(STAGING_DIR), str(MODEL_DIR))

        print(f"Model ready at: {MODEL_DIR.resolve()}", flush=True)
        return 0

    if STAGING_DIR.exists():
        shutil.rmtree(STAGING_DIR)
    print("Could not download a usable CT2 model from any source.", file=sys.stderr, flush=True)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
