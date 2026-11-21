"""FastAPI application for the Speech-to-Text microservice.

The CT2 model is loaded once at startup via the lifespan hook, then shared by
all WebSocket clients. ``/health`` intentionally keeps its original payload.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from difflib import SequenceMatcher

import numpy as np
from fastapi import FastAPI, WebSocket, WebSocketDisconnect

from .stt_service import (
    get_transcribe_lock,
    is_silent,
    load_model,
    transcribe_chunk,
    unload_model,
)

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
logger = logging.getLogger(__name__)

SAMPLE_RATE = 16_000
BYTES_PER_SAMPLE = 2
CHUNK_SECONDS = 4
CHUNK_BYTES = SAMPLE_RATE * BYTES_PER_SAMPLE * CHUNK_SECONDS  # 128_000 bytes
MAX_BUFFER_BYTES = SAMPLE_RATE * BYTES_PER_SAMPLE * 10  # 10 seconds, not 40

# Re-use a short tail of the previous window as acoustic context. Kept small
# (0.3s) so the extra audio barely affects inference time.
CONTEXT_BYTES = int(SAMPLE_RATE * BYTES_PER_SAMPLE * 0.3)  # 9_600 bytes = 0.3s

# Only the last few characters of the previous transcript are fed back as
# initial_prompt; passing the whole history would slow decoding down.
PROMPT_CHARS = 150


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Model init is blocking; keep it off the event loop so startup stays sane.
    await asyncio.to_thread(load_model)
    try:
        yield
    finally:
        unload_model()


app = FastAPI(title="STT Service", version="0.1.0", lifespan=lifespan)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "service": "stt"}


def _strip_repeat(previous: str, current: str) -> str:
    """Drop words repeated at the boundary of two consecutive chunks.

    Pure string work: compare the tail of the previous transcript with the
    head of the new one at word level, and trim only when they form a real
    overlap at the two edges.
    """
    if not previous or not current:
        return current

    old_words = previous[-PROMPT_CHARS:].split()
    new_words = current.split()
    if not old_words or not new_words:
        return current

    match = SequenceMatcher(None, old_words, new_words, autojunk=False).find_longest_match(
        0, len(old_words), 0, len(new_words)
    )
    if match.size >= 2 and match.a + match.size == len(old_words) and match.b == 0:
        return " ".join(new_words[match.size :])
    return current


@app.websocket("/ws/transcribe")
async def transcribe_ws(websocket: WebSocket) -> None:
    """Stream PCM16/mono/16kHz audio in, emit ``{"text": ...}`` per second."""
    await websocket.accept()
    buffer = bytearray()
    context = bytearray()
    last_text = ""
    logger.info("WebSocket client connected: %s", websocket.client)

    try:
        while True:
            message = await websocket.receive()

            if message["type"] == "websocket.disconnect":
                break

            data = message.get("bytes")
            if data is None:
                # Text frames are treated as control messages and ignored.
                continue

            buffer.extend(data)

            while len(buffer) >= CHUNK_BYTES:
                chunk = bytes(buffer[:CHUNK_BYTES])
                del buffer[:CHUNK_BYTES]
                window = bytes(context) + chunk

                audio = np.frombuffer(window, dtype="<i2").astype(np.float32) / 32768.0
                if is_silent(audio):
                    text = ""
                else:
                    async with get_transcribe_lock():
                        text = await transcribe_chunk(
                            audio,
                            initial_prompt=last_text[-PROMPT_CHARS:] if last_text else None,
                        )

                text = _strip_repeat(last_text, text)
                if text:
                    last_text = f"{last_text} {text}".strip()

                # Keep the tail of this window as context for the next one.
                context = bytearray(window[-CONTEXT_BYTES:])
                await websocket.send_json({"text": text})

            if len(buffer) > MAX_BUFFER_BYTES:
                logger.warning(
                    "Audio buffer overflow (%d bytes); dropping buffered audio",
                    len(buffer),
                )
                buffer.clear()
                context.clear()
                last_text = ""
    except WebSocketDisconnect:
        logger.info("WebSocket client disconnected")
    except Exception as exc:  # noqa: BLE001 - report to the client, then close
        logger.exception("WebSocket transcription failed")
        try:
            await websocket.send_json({"error": str(exc)})
        except Exception:  # noqa: BLE001 - socket may already be gone
            pass
    finally:
        logger.info("WebSocket connection closed")
