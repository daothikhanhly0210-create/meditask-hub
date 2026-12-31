"""Short-lived HMAC tokens for the STT WebSocket.

Token format (issued by the Next.js app after it has checked the user's
``meeting:record`` permission, verified here with the same shared secret)::

    base64url(JSON claims) "." base64url(HMAC-SHA256(secret, claims_b64))

Required claims: ``sub`` (user id), ``meetingId`` and ``exp`` (unix seconds).
Tokens are deliberately short-lived: a token that leaks from a log or a
browser tab is useless within minutes, and long-lived tokens are rejected
even if their signature is valid.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from typing import Any

# A meeting token only has to survive connecting (and reconnecting) to one
# recording session, so cap its lifetime well below a working day.
MAX_TOKEN_TTL_SECONDS = 3600


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


def mint_token(
    secret: str,
    *,
    subject: str,
    meeting_id: str,
    ttl_seconds: int = 300,
    now: int | None = None,
) -> str:
    """Create a token. Used by tests and the local mint script; in production
    the Next.js server mints the equivalent token."""
    issued_at = int(time.time()) if now is None else now
    claims = {
        "sub": subject,
        "meetingId": meeting_id,
        "iat": issued_at,
        "exp": issued_at + ttl_seconds,
    }
    payload = _b64url_encode(
        json.dumps(claims, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    )
    signature = hmac.new(
        secret.encode("utf-8"), payload.encode("ascii"), hashlib.sha256
    ).digest()
    return f"{payload}.{_b64url_encode(signature)}"


def verify_token(
    secret: str, token: str, *, now: int | None = None
) -> dict[str, Any] | None:
    """Return the claims when ``token`` is valid, otherwise ``None``."""
    if not secret or not token or token.count(".") != 1:
        return None

    payload, _, signature = token.partition(".")
    expected = hmac.new(
        secret.encode("utf-8"), payload.encode("ascii"), hashlib.sha256
    ).digest()
    try:
        provided = _b64url_decode(signature)
        claims = json.loads(_b64url_decode(payload))
    except (ValueError, UnicodeDecodeError):
        return None

    if not hmac.compare_digest(expected, provided):
        return None
    if not isinstance(claims, dict):
        return None

    subject = claims.get("sub")
    meeting_id = claims.get("meetingId")
    expires_at = claims.get("exp")
    if not isinstance(subject, str) or not subject:
        return None
    if not isinstance(meeting_id, str) or not meeting_id:
        return None
    if not isinstance(expires_at, int):
        return None

    current = int(time.time()) if now is None else now
    if expires_at <= current or expires_at - current > MAX_TOKEN_TTL_SECONDS:
        return None
    return claims
