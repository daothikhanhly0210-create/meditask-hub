#!/usr/bin/env python3
"""Download the pinned CTranslate2 PhoWhisper model for the STT service.

Run standalone from any directory::

    python scripts/download_model.py          # download + verify + install
    python scripts/download_model.py --check  # verify the installed model only

Model identity is pinned below: exact Hugging Face repo, subfolder,
revision (commit hash) and the SHA-256 of ``model.bin``. There is **no
fallback**: if this exact model cannot be downloaded or fails checksum
verification, the script exits non-zero and leaves any previously installed
model untouched, rather than silently substituting a different model under
the same folder name.

The download is staged first and only moved into
``models/phowhisper-small-ct2`` once every required file (including
``tokenizer.json``, so the runtime never has to call Hugging Face) is
present and the checksum matches.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path

from huggingface_hub import snapshot_download

# Resolve every path from this file so the script works from any CWD.
SERVICE_ROOT = Path(__file__).resolve().parents[1]
MODEL_DIR = SERVICE_ROOT / "models" / "phowhisper-small-ct2"
STAGING_DIR = SERVICE_ROOT / "models" / ".phowhisper-staging"

# --- Pinned model identity -------------------------------------------------
# PhoWhisper-small (VinAI) converted to CTranslate2. To change the model,
# update all four values together and rename MODEL_DIR to match; never let
# the folder name claim a different model than the one inside it.
MODEL_REPO = "quocphu/PhoWhisper-ct2-FasterWhisper"
MODEL_SUBFOLDER = "PhoWhisper-small-ct2-fasterWhisper"
MODEL_REVISION = "259886b7eab5b9dceebac333eb1ddc080968cb0a"
MODEL_BIN_SHA256 = (
    "e355a331aefac83911c6088344cb7d78e2f88718120f247d5beb47d0bf4fb807"
)
MODEL_BIN_SIZE = 483_546_977

REQUIRED_FILES = (
    "model.bin",
    "config.json",
    "tokenizer.json",
    "vocabulary.json",
    "preprocessor_config.json",
)
IDENTITY_FILE = "MODEL_IDENTITY.json"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def verify_model(directory: Path) -> list[str]:
    """Return a list of problems with ``directory``; empty means it is
    exactly the pinned model, tokenizer included."""
    problems: list[str] = []
    for name in REQUIRED_FILES:
        candidate = directory / name
        if not candidate.is_file() or candidate.stat().st_size == 0:
            problems.append(f"missing or empty: {name}")
    model_bin = directory / "model.bin"
    if model_bin.is_file() and model_bin.stat().st_size > 0:
        if model_bin.stat().st_size != MODEL_BIN_SIZE:
            problems.append(
                f"model.bin size {model_bin.stat().st_size} != pinned "
                f"{MODEL_BIN_SIZE} (a different model is installed here)"
            )
        elif _sha256(model_bin) != MODEL_BIN_SHA256:
            problems.append("model.bin sha256 does not match the pinned checksum")
    return problems


def _identity() -> dict[str, str]:
    return {
        "repo": MODEL_REPO,
        "subfolder": MODEL_SUBFOLDER,
        "revision": MODEL_REVISION,
        "modelBinSha256": MODEL_BIN_SHA256,
    }


def _report(problems: list[str]) -> None:
    print(
        f"Model check FAILED for {MODEL_REPO}/{MODEL_SUBFOLDER} "
        f"@ {MODEL_REVISION}:",
        file=sys.stderr,
    )
    for problem in problems:
        print(f"  - {problem}", file=sys.stderr)


def download() -> int:
    print(
        f"Downloading pinned model {MODEL_REPO}/{MODEL_SUBFOLDER} "
        f"@ {MODEL_REVISION} ...",
        flush=True,
    )
    try:
        cached = Path(
            snapshot_download(
                repo_id=MODEL_REPO,
                revision=MODEL_REVISION,
                allow_patterns=[f"{MODEL_SUBFOLDER}/*"],
            )
        ) / MODEL_SUBFOLDER
        if not cached.is_dir():
            raise RuntimeError(f"snapshot has no {MODEL_SUBFOLDER} folder")

        if STAGING_DIR.exists():
            shutil.rmtree(STAGING_DIR)
        STAGING_DIR.mkdir(parents=True)
        for name in REQUIRED_FILES:
            source = cached / name
            if not source.is_file():
                raise RuntimeError(f"downloaded snapshot is missing {name}")
            shutil.copy2(source, STAGING_DIR / name)
        (STAGING_DIR / IDENTITY_FILE).write_text(
            json.dumps(_identity(), indent=2) + "\n", encoding="utf-8"
        )
    except Exception as exc:  # noqa: BLE001 - report and fail, never fall back
        shutil.rmtree(STAGING_DIR, ignore_errors=True)
        print(
            f"Download FAILED for {MODEL_REPO}/{MODEL_SUBFOLDER} "
            f"@ {MODEL_REVISION}: {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        print(
            "No fallback model was substituted; any previously installed "
            "model was left untouched.",
            file=sys.stderr,
        )
        return 1

    problems = verify_model(STAGING_DIR)
    if problems:
        shutil.rmtree(STAGING_DIR, ignore_errors=True)
        _report(problems)
        print("Staged download deleted; installed model left untouched.", file=sys.stderr)
        return 1

    if MODEL_DIR.exists():
        shutil.rmtree(MODEL_DIR)
    shutil.move(str(STAGING_DIR), str(MODEL_DIR))
    print(f"Model ready at: {MODEL_DIR.resolve()}")
    print(f"  repo:     {MODEL_REPO}/{MODEL_SUBFOLDER}")
    print(f"  revision: {MODEL_REVISION}")
    print(f"  sha256:   {MODEL_BIN_SHA256}")
    return 0


def check() -> int:
    if not MODEL_DIR.is_dir():
        print(f"No model installed at {MODEL_DIR}", file=sys.stderr)
        return 1
    problems = verify_model(MODEL_DIR)
    if problems:
        _report(problems)
        return 1
    print(f"Model OK: {MODEL_REPO}/{MODEL_SUBFOLDER} @ {MODEL_REVISION}")
    print(f"  sha256: {MODEL_BIN_SHA256} (verified)")
    print(f"  tokenizer.json: present in {MODEL_DIR}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="verify the installed model against the pinned identity, "
        "without downloading anything",
    )
    args = parser.parse_args()
    return check() if args.check else download()


if __name__ == "__main__":
    raise SystemExit(main())
