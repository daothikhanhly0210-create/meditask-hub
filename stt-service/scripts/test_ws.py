#!/usr/bin/env python3
"""End-to-end WebSocket test for ``/ws/transcribe``.

Default flow: generate a Vietnamese sentence with edge-tts, convert it to
PCM16/mono/16kHz WAV with pydub, stream 4-second chunks over the WebSocket and
print every transcript plus its latency/RTF.

Use ``--silence-seconds 2`` to check that silence produces no hallucinated text.
Dependencies are in requirements-dev.txt (not in the service requirements).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
import sys
import tempfile
import time
import warnings
import wave
from pathlib import Path

import edge_tts
import imageio_ffmpeg
import websockets

# ffmpeg is not installed system-wide; use the binary bundled by imageio-ffmpeg.
_ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
warnings.filterwarnings("ignore", message="Couldn't find (ffmpeg|ffprobe)")
from pydub import AudioSegment  # noqa: E402

AudioSegment.converter = _ffmpeg_exe

# Vietnamese output on a Windows console defaults to cp1252 otherwise.
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

SAMPLE_RATE = 16_000
SAMPLE_WIDTH = 2  # bytes -> 16-bit
CHUNK_SECONDS = 4
CHUNK_BYTES = SAMPLE_RATE * SAMPLE_WIDTH * CHUNK_SECONDS  # 128_000 bytes

DEFAULT_TEXT = (
    "Xin chào, đây là cuộc họp giao ban của khoa cấp cứu. "
    "Hôm nay có ba ca nhập viện."
)
DEFAULT_VOICE = "vi-VN-HoaiMyNeural"
DEFAULT_URL = "ws://localhost:8001/ws/transcribe"


def synthesize_wav(text: str, voice: str, workdir: Path) -> Path:
    """Synthesize the sentence with edge-tts, then convert it to PCM16 WAV.

    edge-tts rejects this sentence when sent as one long request, so each
    clause is synthesized separately and the resulting MP3s are concatenated.
    """
    wav_path = workdir / "speech.wav"
    clauses = [part.strip() for part in text.split(".") if part.strip()]

    print(f"[1/3] edge-tts ({voice}) -> MP3 ({len(clauses)} clause(s)) ...", flush=True)
    part_wavs: list[Path] = []
    for index, clause in enumerate(clauses, 1):
        mp3_path = workdir / f"speech_{index}.mp3"
        part_wav = workdir / f"part_{index}.wav"
        asyncio.run(edge_tts.Communicate(f"{clause}.", voice).save(str(mp3_path)))
        # Decode with ffmpeg directly: pydub's MP3 path needs ffprobe, which
        # imageio-ffmpeg does not bundle.
        subprocess.run(
            [
                _ffmpeg_exe,
                "-y",
                "-loglevel",
                "error",
                "-i",
                str(mp3_path),
                "-ar",
                str(SAMPLE_RATE),
                "-ac",
                "1",
                "-c:a",
                "pcm_s16le",
                str(part_wav),
            ],
            check=True,
        )
        part_wavs.append(part_wav)

    print("[2/3] pydub -> WAV PCM16 / mono / 16kHz ...", flush=True)
    audio = AudioSegment.from_wav(str(part_wavs[0]))
    for part_wav in part_wavs[1:]:
        audio += AudioSegment.from_wav(str(part_wav))
    audio.export(str(wav_path), format="wav")
    return wav_path


def make_silence_wav(seconds: float, workdir: Path) -> Path:
    """Write a WAV file containing only digital silence."""
    wav_path = workdir / "silence.wav"
    with wave.open(str(wav_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(SAMPLE_WIDTH)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(b"\x00" * int(SAMPLE_RATE * seconds) * SAMPLE_WIDTH)
    return wav_path


def read_pcm_chunks(wav_path: Path) -> list[bytes]:
    """Read the WAV and split it into exactly one-second PCM blocks."""
    with wave.open(str(wav_path), "rb") as wf:
        channels, width, rate = wf.getnchannels(), wf.getsampwidth(), wf.getframerate()
        if (channels, width, rate) != (1, SAMPLE_WIDTH, SAMPLE_RATE):
            raise ValueError(
                f"Expected mono/PCM16/16kHz, got {channels}ch/{width * 8}bit/{rate}Hz"
            )
        pcm = wf.readframes(wf.getnframes())

    if len(pcm) % CHUNK_BYTES:
        # Pad a short tail with silence so every frame is a full second.
        pcm += b"\x00" * (CHUNK_BYTES - len(pcm) % CHUNK_BYTES)
    return [pcm[i : i + CHUNK_BYTES] for i in range(0, len(pcm), CHUNK_BYTES)]


async def stream(url: str, chunks: list[bytes]) -> list[str]:
    """Send each PCM chunk and wait for its transcript before sending the next."""
    transcripts: list[str] = []
    latencies: list[float] = []
    print(f"[3/3] Streaming {len(chunks)} chunk(s) to {url} ...", flush=True)
    async with websockets.connect(url, max_size=None) as ws:
        for index, chunk in enumerate(chunks, 1):
            started = time.perf_counter()
            await ws.send(chunk)
            raw = await asyncio.wait_for(ws.recv(), timeout=300)
            payload = json.loads(raw)
            elapsed = time.perf_counter() - started

            if "error" in payload:
                print(f"  [{index}] ERROR after {elapsed:.2f}s: {payload['error']}")
                continue

            text = payload.get("text", "")
            transcripts.append(text)
            latencies.append(elapsed)
            rtf = elapsed / CHUNK_SECONDS
            print(f"  [{index}] {elapsed:.2f}s (RTF {rtf:.2f}) -> {text!r}")

    if latencies:
        average = sum(latencies) / len(latencies)
        print(
            f"AVG_LATENCY={average:.2f}s  AVG_RTF={average / CHUNK_SECONDS:.2f}",
            flush=True,
        )
    return transcripts


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default=DEFAULT_URL, help="WebSocket endpoint")
    parser.add_argument("--text", default=DEFAULT_TEXT, help="Vietnamese sentence to synthesize")
    parser.add_argument("--voice", default=DEFAULT_VOICE, help="edge-tts voice name")
    parser.add_argument(
        "--silence-seconds",
        type=float,
        default=0.0,
        help="Send digital silence instead of speech (hallucination check)",
    )
    args = parser.parse_args()

    with tempfile.TemporaryDirectory(prefix="stt-ws-test-", ignore_cleanup_errors=True) as tmp:
        workdir = Path(tmp)
        if args.silence_seconds > 0:
            print(f"Generating {args.silence_seconds}s of silence ...", flush=True)
            wav_path = make_silence_wav(args.silence_seconds, workdir)
        else:
            wav_path = synthesize_wav(args.text, args.voice, workdir)

        chunks = read_pcm_chunks(wav_path)
        transcripts = asyncio.run(stream(args.url, chunks))

    full = " ".join(part.strip() for part in transcripts if part.strip())
    print(f"\nFULL_TRANSCRIPT: {full or '(empty)'}")

    if args.silence_seconds > 0:
        if full:
            print("SILENCE_CHECK: FAILED - hallucinated text on silence")
            return 1
        print("SILENCE_CHECK: PASSED - no hallucination on silence")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
