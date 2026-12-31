"""Protocol/auth tests for the STT service, with the model stubbed out.

Run from stt-service/ after installing requirements + requirements-dev:

    python -m unittest discover -s tests -v
"""

from __future__ import annotations

import sys
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# Stub faster-whisper so importing the app never needs the real model.
_fake_fw = types.ModuleType("faster_whisper")
_fake_fw.WhisperModel = object  # type: ignore[attr-defined]
sys.modules.setdefault("faster_whisper", _fake_fw)

from fastapi.testclient import TestClient  # noqa: E402

from app import main  # noqa: E402
from app.auth import mint_token, verify_token  # noqa: E402
from app.stt_service import TranscriptionResult  # noqa: E402

SECRET = "test-secret"
PCM_1S = b"\x01\x00" * 16_000  # 1 second of PCM16/16kHz


async def fake_transcribe(audio, initial_prompt=None):
    return TranscriptionResult(text="khoa cấp cứu báo cáo", confidence=0.9)


class TokenTests(unittest.TestCase):
    def test_valid_token_round_trip(self):
        token = mint_token(SECRET, subject="u1", meeting_id="BB-2026-001")
        claims = verify_token(SECRET, token)
        self.assertEqual(claims["sub"], "u1")
        self.assertEqual(claims["meetingId"], "BB-2026-001")

    def test_expired_and_long_lived_tokens_rejected(self):
        expired = mint_token(
            SECRET, subject="u1", meeting_id="m", ttl_seconds=-10
        )
        self.assertIsNone(verify_token(SECRET, expired))
        long_lived = mint_token(
            SECRET, subject="u1", meeting_id="m", ttl_seconds=86_400
        )
        self.assertIsNone(verify_token(SECRET, long_lived))

    def test_wrong_secret_and_tampering_rejected(self):
        token = mint_token(SECRET, subject="u1", meeting_id="m")
        self.assertIsNone(verify_token("other-secret", token))
        payload, _, signature = token.partition(".")
        self.assertIsNone(verify_token(SECRET, f"{payload}x.{signature}"))


class WebSocketProtocolTests(unittest.TestCase):
    def setUp(self):
        self._saved = (
            main.STT_SHARED_SECRET,
            main.STT_ALLOW_ANONYMOUS,
            main.transcribe_chunk,
            main.is_silent,
        )
        main.transcribe_chunk = fake_transcribe
        main.is_silent = lambda audio: False
        self.client = TestClient(main.app)

    def tearDown(self):
        (
            main.STT_SHARED_SECRET,
            main.STT_ALLOW_ANONYMOUS,
            main.transcribe_chunk,
            main.is_silent,
        ) = self._saved

    def test_unauthenticated_client_rejected(self):
        main.STT_SHARED_SECRET = SECRET
        main.STT_ALLOW_ANONYMOUS = False
        with self.client.websocket_connect("/ws/transcribe") as ws:
            ws.send_json({"type": "auth", "token": "not-a-token"})
            message = ws.receive_json()
            self.assertEqual(message["type"], "error")
            self.assertEqual(message["code"], "unauthorized")

    def test_no_secret_fails_closed(self):
        main.STT_SHARED_SECRET = ""
        main.STT_ALLOW_ANONYMOUS = False
        with self.client.websocket_connect("/ws/transcribe") as ws:
            message = ws.receive_json()
            self.assertEqual(message["code"], "unauthorized")

    def test_authenticated_session_flushes_tail_on_stop(self):
        main.STT_SHARED_SECRET = SECRET
        main.STT_ALLOW_ANONYMOUS = False
        token = mint_token(SECRET, subject="u1", meeting_id="BB-2026-001")
        with self.client.websocket_connect("/ws/transcribe") as ws:
            ws.send_json({"type": "auth", "token": token})
            ready = ws.receive_json()
            self.assertEqual(ready["type"], "ready")
            self.assertEqual(ready["meetingId"], "BB-2026-001")

            # 2 seconds: below the 4s chunk size, so nothing is emitted yet.
            ws.send_bytes(PCM_1S * 2)
            ws.send_json({"type": "stop"})

            segment = ws.receive_json()
            self.assertEqual(segment["type"], "segment")
            self.assertEqual(segment["seq"], 1)
            self.assertEqual(segment["startMs"], 0)
            self.assertEqual(segment["endMs"], 2000)
            self.assertEqual(segment["text"], "khoa cấp cứu báo cáo")
            self.assertEqual(segment["confidence"], 0.9)

            done = ws.receive_json()
            self.assertEqual(done["type"], "done")
            self.assertEqual(done["segments"], 1)
            self.assertEqual(done["durationMs"], 2000)

    def test_full_chunks_get_sequence_and_timestamps(self):
        main.STT_SHARED_SECRET = ""
        main.STT_ALLOW_ANONYMOUS = True
        with self.client.websocket_connect("/ws/transcribe") as ws:
            self.assertEqual(ws.receive_json()["type"], "ready")
            ws.send_bytes(PCM_1S * 4)
            first = ws.receive_json()
            ws.send_bytes(PCM_1S * 4)
            second = ws.receive_json()
            ws.send_json({"type": "stop"})
            done = ws.receive_json()

        self.assertEqual((first["seq"], first["startMs"], first["endMs"]), (1, 0, 4000))
        self.assertEqual(
            (second["seq"], second["startMs"], second["endMs"]), (2, 4000, 8000)
        )
        self.assertEqual(done["durationMs"], 8000)

    def test_oversized_frame_rejected(self):
        main.STT_SHARED_SECRET = ""
        main.STT_ALLOW_ANONYMOUS = True
        with self.client.websocket_connect("/ws/transcribe") as ws:
            self.assertEqual(ws.receive_json()["type"], "ready")
            ws.send_bytes(b"\x00" * (main.MAX_FRAME_BYTES + 1))
            message = ws.receive_json()
            self.assertEqual(message["code"], "frame_too_large")

    def test_second_concurrent_session_gets_busy(self):
        main.STT_SHARED_SECRET = ""
        main.STT_ALLOW_ANONYMOUS = True
        with self.client.websocket_connect("/ws/transcribe") as first:
            self.assertEqual(first.receive_json()["type"], "ready")
            with self.client.websocket_connect("/ws/transcribe") as second:
                message = second.receive_json()
                self.assertEqual(message["code"], "busy")


class StripRepeatTests(unittest.TestCase):
    def test_one_word_overlap_with_punctuation_removed(self):
        self.assertEqual(
            main._strip_repeat(
                "xin chào đây là cuộc họp giao ban hôm nay có.",
                "có ba ca nhập viện",
            ),
            "ba ca nhập viện",
        )

    def test_multi_word_overlap_removed(self):
        self.assertEqual(
            main._strip_repeat("khoa cấp cứu báo cáo", "cấp cứu báo cáo ba ca"),
            "ba ca",
        )

    def test_legitimately_repeated_word_kept(self):
        self.assertEqual(
            main._strip_repeat("bệnh nhân đau rất", "rất nhiều"),
            "rất nhiều",
        )

    def test_no_overlap_unchanged(self):
        self.assertEqual(
            main._strip_repeat("khoa cấp cứu", "ba ca nhập viện"),
            "ba ca nhập viện",
        )


if __name__ == "__main__":
    unittest.main()
