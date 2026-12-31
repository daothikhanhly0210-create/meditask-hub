#!/usr/bin/env python3
"""Mint a short-lived STT token for local testing.

In production the Next.js server mints these after checking the user's
``meeting:record`` permission; this script exists so ``test_ws.py`` and
manual checks can authenticate the same way::

    STT_SHARED_SECRET=... python scripts/mint_token.py --meeting-id BB-2026-001
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.auth import mint_token  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--meeting-id", required=True)
    parser.add_argument("--user-id", default="local-test")
    parser.add_argument("--ttl-seconds", type=int, default=300)
    args = parser.parse_args()

    secret = os.getenv("STT_SHARED_SECRET", "")
    if not secret:
        print("STT_SHARED_SECRET is not set", file=sys.stderr)
        return 1
    print(
        mint_token(
            secret,
            subject=args.user_id,
            meeting_id=args.meeting_id,
            ttl_seconds=args.ttl_seconds,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
