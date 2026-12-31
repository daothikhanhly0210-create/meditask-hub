"""FastAPI application for the Speech-to-Text microservice.

Protocol v2 over ``/ws/transcribe``:

1. Client connects, then immediately sends ``{"type": "auth", "token": ...}``
   (a short-lived token minted by the Next.js app; see ``app/auth.py``).
   Anonymous access only works when explicitly enabled for local dev.
2. Server replies ``{"type": "ready", ...}``; only then should the client
   stream binary PCM16/mono/16kHz audio.
3. For every transcribed chunk the server sends
   ``{"type": "segment", "seq", "startMs", "endMs", "text", "confidence",
   "isFinal": true}``. ``seq`` lets the client de-duplicate after a
   reconnect; the timestamps are offsets into the recording.
4. Client ends the recording with ``{"type": "stop"}``. The server
   transcribes whatever partial chunk remains, then sends
   ``{"type": "done", ...}`` and closes — so the last words are never lost
   just because they did not fill a whole chunk.
5. Errors arrive as ``{"type": "error", "code", "message"}`` with a generic
   message; internal details stay in the server log.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from contextlib import asynccontextmanager
from difflib import SequenceMatcher
from typing import Any

import numpy as np
from fastapi import FastAPI, WebSocket, WebSocketDisconnect

from .auth import verify_token
from .config import (
    IDLE_TIMEOUT_SECONDS,
    MAX_CONCURRENT_SESSIONS,
    MAX_FRAME_BYTES,
    MAX_SESSION_SECONDS,
    SPEAKER_BUFFER_SECONDS,
    STT_ALLOW_ANONYMOUS,
    STT_ENGINE,
    STT_SHARED_SECRET,
)
from .sherpa_engine import (
    SherpaSession,
    is_sherpa_loaded,
    load_sherpa_model,
    unload_sherpa_model,
)
from .speaker import (
    RollingAudioBuffer,
    SpeakerLabeler,
    is_speaker_loaded,
    load_speaker_model,
)
from .stt_service import (
    TranscriptionResult,
    get_transcribe_lock,
    is_model_loaded,
    is_silent,
    load_model,
    transcribe_chunk,
    unload_model,
)

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
logger = logging.getLogger(__name__)

PROTOCOL_VERSION = 2
SAMPLE_RATE = 16_000
BYTES_PER_SAMPLE = 2
BYTES_PER_MS = SAMPLE_RATE * BYTES_PER_SAMPLE // 1000  # 32
CHUNK_SECONDS = 4
CHUNK_BYTES = SAMPLE_RATE * BYTES_PER_SAMPLE * CHUNK_SECONDS  # 128_000 bytes

# Re-use a short tail of the previous window as acoustic context. Kept small
# (0.3s) so the extra audio barely affects inference time.
CONTEXT_BYTES = int(SAMPLE_RATE * BYTES_PER_SAMPLE * 0.3)  # 9_600 bytes = 0.3s

# Only the last few characters of the previous transcript are fed back as
# initial_prompt; passing the whole history would slow decoding down. The
# tail we keep is bounded too, so a multi-hour meeting does not grow it.
PROMPT_CHARS = 150
TAIL_CHARS = 500

AUTH_TIMEOUT_SECONDS = 5
# Warn the client once transcription falls this far behind real time, so the
# secretary sees "đang chậm" instead of silently accumulating delay.
LAG_WARNING_MS = 8_000

_active_sessions = 0


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Model init is blocking; keep it off the event loop so startup stays sane.
    if STT_ENGINE == "sherpa":
        await asyncio.to_thread(load_sherpa_model)
        await asyncio.to_thread(load_speaker_model)
    elif STT_ENGINE == "phowhisper":
        await asyncio.to_thread(load_model)
    else:
        raise ValueError(
            f"Unknown STT_ENGINE={STT_ENGINE!r}; expected 'phowhisper' or 'sherpa'"
        )
    if STT_ALLOW_ANONYMOUS:
        logger.warning(
            "STT_ALLOW_ANONYMOUS is on: anyone who can reach this service "
            "can transcribe. Never enable this outside local development."
        )
    elif not STT_SHARED_SECRET:
        logger.warning(
            "STT_SHARED_SECRET is not set: every WebSocket client will be "
            "rejected until it is configured."
        )
    try:
        yield
    finally:
        if STT_ENGINE == "sherpa":
            unload_sherpa_model()
        else:
            unload_model()


app = FastAPI(title="STT Service", version="0.2.0", lifespan=lifespan)


@app.get("/health")
async def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "service": "stt",
        "protocol": PROTOCOL_VERSION,
        "engine": STT_ENGINE,
        "modelLoaded": is_sherpa_loaded() if STT_ENGINE == "sherpa" else is_model_loaded(),
        "activeSessions": _active_sessions,
        "speakerLabeling": is_speaker_loaded(),
    }


# Words Vietnamese speakers legitimately repeat for emphasis ("rất rất",
# "lắm lắm"); a one-word overlap of these at a chunk boundary is kept.
_REPEATABLE_WORDS = {"rất", "lắm", "luôn", "mãi", "nữa"}


def _normalize_word(word: str) -> str:
    return word.strip(".,!?;:…\"'()[]{}").lower()


def _strip_repeat(previous: str, current: str) -> str:
    """Drop words repeated at the boundary of two consecutive chunks.

    Pure string work: compare the tail of the previous transcript with the
    head of the new one at word level, ignoring case and punctuation, and
    trim only when they form a real overlap at the two edges. A one-word
    overlap counts too (the context window often repeats exactly one word,
    e.g. "...hôm nay có." / "có ba ca..."), except for words that are
    legitimately repeated for emphasis.
    """
    if not previous or not current:
        return current

    old_words = previous[-PROMPT_CHARS:].split()
    new_words = current.split()
    if not old_words or not new_words:
        return current

    old_norm = [_normalize_word(word) for word in old_words]
    new_norm = [_normalize_word(word) for word in new_words]
    match = SequenceMatcher(None, old_norm, new_norm, autojunk=False).find_longest_match(
        0, len(old_norm), 0, len(new_norm)
    )
    if match.size >= 1 and match.a + match.size == len(old_norm) and match.b == 0:
        if match.size == 1 and new_norm[0] in _REPEATABLE_WORDS:
            return current
        return " ".join(new_words[match.size :])
    return current


async def _send_error(websocket: WebSocket, code: str, message: str) -> None:
    try:
        await websocket.send_json({"type": "error", "code": code, "message": message})
    except Exception:  # noqa: BLE001 - the socket may already be gone
        pass


async def _authenticate(websocket: WebSocket) -> dict[str, Any] | None:
    """Wait for the client's auth message. Returns claims, or ``None`` for
    anonymous local-dev sessions. Raises ``PermissionError`` on failure."""
    if STT_ALLOW_ANONYMOUS:
        return None
    if not STT_SHARED_SECRET:
        raise PermissionError("STT_SHARED_SECRET is not configured")

    try:
        raw = await asyncio.wait_for(
            websocket.receive_text(), timeout=AUTH_TIMEOUT_SECONDS
        )
        message = json.loads(raw)
    except (asyncio.TimeoutError, ValueError) as exc:
        raise PermissionError("missing or invalid auth message") from exc

    if not isinstance(message, dict) or message.get("type") != "auth":
        raise PermissionError("first message must be auth")
    claims = verify_token(STT_SHARED_SECRET, str(message.get("token", "")))
    if claims is None:
        raise PermissionError("invalid or expired token")
    return claims


async def _sherpa_loop(websocket: WebSocket, meeting_id: str | None) -> None:
    """Streaming loop for the sherpa engine: partials while speaking,
    final segments on endpoint (trailing silence) and on stop."""
    session = SherpaSession()
    buffer = RollingAudioBuffer(max_seconds=SPEAKER_BUFFER_SECONDS)
    labeler = SpeakerLabeler() if is_speaker_loaded() else None
    seq = 0
    received_bytes = 0

    async def emit(events: list) -> None:
        nonlocal seq
        for event in events:
            if event.kind == "partial":
                await websocket.send_json(
                    {
                        "type": "partial",
                        "seq": seq + 1,
                        "startMs": event.start_ms,
                        "endMs": event.end_ms,
                        "text": event.text,
                        "confidence": None,
                        "isFinal": False,
                    }
                )
            else:
                seq += 1
                speaker_id, similarity = None, None
                if labeler is not None:
                    audio = buffer.slice(event.start_ms, event.end_ms)
                    # Embedding runs after the final exists, off the event
                    # loop, so receiving audio/ASR is never blocked by it.
                    speaker_id, similarity = await asyncio.to_thread(
                        labeler.label, audio
                    )
                await websocket.send_json(
                    {
                        "type": "segment",
                        "seq": seq,
                        "startMs": event.start_ms,
                        "endMs": event.end_ms,
                        "text": event.text,
                        "confidence": None,
                        "isFinal": True,
                        "speakerId": speaker_id,
                        "speakerSimilarity": (
                            round(similarity, 3) if similarity is not None else None
                        ),
                    }
                )

    while True:
        try:
            message = await asyncio.wait_for(
                websocket.receive(), timeout=IDLE_TIMEOUT_SECONDS
            )
        except asyncio.TimeoutError:
            await _send_error(
                websocket, "idle_timeout", "Kết nối bị đóng vì không nhận được âm thanh."
            )
            await websocket.close(code=1001)
            return
        if message["type"] == "websocket.disconnect":
            return
        data = message.get("bytes")
        if data is not None:
            if len(data) > MAX_FRAME_BYTES:
                await _send_error(websocket, "frame_too_large", "Đoạn âm thanh quá lớn.")
                await websocket.close(code=1009)
                return
            received_bytes += len(data)
            if received_bytes > MAX_SESSION_SECONDS * BYTES_PER_MS * 1000:
                await _send_error(
                    websocket,
                    "session_too_long",
                    "Phiên ghi âm đã vượt quá thời lượng cho phép.",
                )
                await websocket.close(code=1009)
                return
            # Inference is a few ms per 100ms frame; keep it off the loop so
            # ping/stop handling stays responsive on a busy meeting.
            buffer.append(data)
            events = await asyncio.to_thread(session.feed, data)
            await emit(events)
            continue
        try:
            control = json.loads(message.get("text") or "")
        except ValueError:
            continue
        if not isinstance(control, dict):
            continue
        if control.get("type") == "stop":
            events = await asyncio.to_thread(session.finish)
            await emit(events)
            await websocket.send_json(
                {
                    "type": "done",
                    "segments": seq,
                    "durationMs": session.audio_ms,
                    "meetingId": meeting_id,
                }
            )
            await websocket.close(code=1000)
            return
        if control.get("type") == "ping":
            await websocket.send_json({"type": "pong"})


@app.websocket("/ws/transcribe")
async def transcribe_ws(websocket: WebSocket) -> None:
    """Stream PCM16/mono/16kHz audio in, emit transcript segments out."""
    global _active_sessions
    await websocket.accept()

    # Check-and-increment with no await in between, so two simultaneous
    # connections cannot both slip past the limit on one event loop.
    if _active_sessions >= MAX_CONCURRENT_SESSIONS:
        await _send_error(
            websocket, "busy", "Máy chủ đang gỡ băng một cuộc họp khác."
        )
        await websocket.close(code=1013)
        return
    _active_sessions += 1

    buffer = bytearray()
    context = bytearray()
    tail_text = ""
    seq = 0
    processed_ms = 0
    received_bytes = 0
    lag_ms = 0.0
    lag_warned = False
    meeting_id: str | None = None

    async def transcribe_window(chunk: bytes) -> None:
        """Transcribe one chunk (full or the final partial) and emit it."""
        nonlocal context, tail_text, seq, processed_ms, lag_ms, lag_warned
        window = bytes(context) + chunk
        audio = np.frombuffer(window, dtype="<i2").astype(np.float32) / 32768.0

        started = time.perf_counter()
        if is_silent(audio):
            result = TranscriptionResult(text="")
        else:
            async with get_transcribe_lock():
                result = await transcribe_chunk(
                    audio,
                    initial_prompt=tail_text[-PROMPT_CHARS:] if tail_text else None,
                )
        elapsed_ms = (time.perf_counter() - started) * 1000

        text = _strip_repeat(tail_text, result.text)
        if text:
            tail_text = f"{tail_text} {text}".strip()[-TAIL_CHARS:]

        chunk_ms = len(chunk) // BYTES_PER_MS
        seq += 1
        await websocket.send_json(
            {
                "type": "segment",
                "seq": seq,
                "startMs": processed_ms,
                "endMs": processed_ms + chunk_ms,
                "text": text,
                "confidence": result.confidence,
                "isFinal": True,
            }
        )
        processed_ms += chunk_ms
        context = bytearray(window[-CONTEXT_BYTES:])

        # The client sends in real time, so any chunk that takes longer to
        # transcribe than it lasts pushes the transcript further behind.
        lag_ms = max(0.0, lag_ms + elapsed_ms - chunk_ms)
        if lag_ms > LAG_WARNING_MS and not lag_warned:
            lag_warned = True
            logger.warning("Transcription lagging %.0fms behind real time", lag_ms)
            await websocket.send_json(
                {"type": "warning", "code": "lagging", "lagMs": round(lag_ms)}
            )
        elif lag_ms <= LAG_WARNING_MS / 2:
            lag_warned = False

    try:
        try:
            claims = await _authenticate(websocket)
        except PermissionError as exc:
            logger.warning("Rejected STT client %s: %s", websocket.client, exc)
            await _send_error(
                websocket, "unauthorized", "Phiên ghi âm chưa được xác thực."
            )
            await websocket.close(code=4401)
            return
        if claims is not None:
            meeting_id = str(claims["meetingId"])
        logger.info(
            "WebSocket client connected: %s (meeting=%s)",
            websocket.client,
            meeting_id or "anonymous",
        )
        await websocket.send_json(
            {
                "type": "ready",
                "protocol": PROTOCOL_VERSION,
                "sampleRate": SAMPLE_RATE,
                "chunkMs": 100 if STT_ENGINE == "sherpa" else CHUNK_SECONDS * 1000,
                "meetingId": meeting_id,
                "engine": STT_ENGINE,
            }
        )

        if STT_ENGINE == "sherpa":
            await _sherpa_loop(websocket, meeting_id)
            return

        while True:
            try:
                message = await asyncio.wait_for(
                    websocket.receive(), timeout=IDLE_TIMEOUT_SECONDS
                )
            except asyncio.TimeoutError:
                await _send_error(
                    websocket,
                    "idle_timeout",
                    "Kết nối bị đóng vì không nhận được âm thanh.",
                )
                await websocket.close(code=1001)
                return

            if message["type"] == "websocket.disconnect":
                break

            data = message.get("bytes")
            if data is not None:
                if len(data) > MAX_FRAME_BYTES:
                    await _send_error(
                        websocket, "frame_too_large", "Đoạn âm thanh quá lớn."
                    )
                    await websocket.close(code=1009)
                    return
                received_bytes += len(data)
                if received_bytes > MAX_SESSION_SECONDS * BYTES_PER_MS * 1000:
                    await _send_error(
                        websocket,
                        "session_too_long",
                        "Phiên ghi âm đã vượt quá thời lượng cho phép.",
                    )
                    await websocket.close(code=1009)
                    return
                buffer.extend(data)
                while len(buffer) >= CHUNK_BYTES:
                    chunk = bytes(buffer[:CHUNK_BYTES])
                    del buffer[:CHUNK_BYTES]
                    await transcribe_window(chunk)
                continue

            # Text frames are control messages.
            try:
                control = json.loads(message.get("text") or "")
            except ValueError:
                continue
            if not isinstance(control, dict):
                continue
            if control.get("type") == "stop":
                # Flush the partial tail so the last words survive.
                if buffer:
                    chunk = bytes(buffer)
                    buffer.clear()
                    await transcribe_window(chunk)
                await websocket.send_json(
                    {
                        "type": "done",
                        "segments": seq,
                        "durationMs": processed_ms,
                        "meetingId": meeting_id,
                    }
                )
                await websocket.close(code=1000)
                return
            if control.get("type") == "ping":
                await websocket.send_json({"type": "pong"})
            # An "auth" frame in anonymous mode, or anything unknown, is
            # ignored rather than killing a recording in progress.
    except WebSocketDisconnect:
        logger.info("WebSocket client disconnected (meeting=%s)", meeting_id)
    except Exception:  # noqa: BLE001 - report generically, then close
        logger.exception("WebSocket transcription failed (meeting=%s)", meeting_id)
        await _send_error(
            websocket, "internal", "Gỡ băng gặp lỗi, vui lòng thử lại."
        )
        try:
            await websocket.close(code=1011)
        except Exception:  # noqa: BLE001 - socket may already be gone
            pass
    finally:
        _active_sessions -= 1
        logger.info("WebSocket connection closed (meeting=%s)", meeting_id)
