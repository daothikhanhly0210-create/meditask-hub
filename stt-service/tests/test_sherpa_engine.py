"""Unit tests for the sherpa streaming session logic (stub recognizer)."""

import unittest

import numpy as np

from app.sherpa_engine import SherpaSession, postprocess_final


class StubStream:
    def __init__(self):
        self.samples = 0
        self.finished = False

    def accept_waveform(self, sample_rate, audio):
        self.samples += int(audio.size)

    def input_finished(self):
        self.finished = True


class StubRecognizer:
    """Emits a partial after speech, an endpoint after trailing silence."""

    def __init__(self):
        self.stream = StubStream()
        self.reset_count = 0

    def create_stream(self):
        return self.stream

    def is_ready(self, stream):
        return False

    def decode_stream(self, stream):
        pass

    def get_result(self, stream):
        # "Speech" is simulated by loud samples; the stub cannot see them,
        # so base the hypothesis purely on how much audio arrived.
        if stream.samples >= 16000:
            return "khoa cấp cứu báo cáo"
        if stream.samples >= 8000:
            return "khoa cấp cứu"
        return ""

    def is_endpoint(self, stream):
        return stream.samples >= 32000  # 2s fed -> pretend silence endpoint

    def reset(self, stream):
        self.reset_count += 1
        stream.samples = 0


def pcm(seconds: float) -> bytes:
    return (np.zeros(int(seconds * 16000), dtype="<i2")).tobytes()


class SherpaSessionTests(unittest.TestCase):
    def test_partial_then_final_on_endpoint(self):
        rec = StubRecognizer()
        session = SherpaSession(recognizer=rec)
        events = session.feed(pcm(0.5))
        self.assertEqual([e.kind for e in events], ["partial"])
        self.assertEqual(events[0].text, "khoa cấp cứu")
        self.assertEqual(events[0].start_ms, 0)

        events = session.feed(pcm(1.5))  # total 2s -> endpoint
        self.assertEqual([e.kind for e in events], ["final"])
        self.assertEqual(events[0].text, "Khoa cấp cứu báo cáo.")
        self.assertEqual(events[0].end_ms, 2000)
        self.assertEqual(rec.reset_count, 1)

    def test_finish_flushes_final(self):
        rec = StubRecognizer()
        session = SherpaSession(recognizer=rec)
        session.feed(pcm(1.0))
        events = session.finish()
        finals = [e for e in events if e.kind == "final"]
        self.assertTrue(finals)
        self.assertEqual(finals[-1].text, "Khoa cấp cứu báo cáo.")
        self.assertTrue(rec.stream.finished)

    def test_no_duplicate_partial(self):
        rec = StubRecognizer()
        session = SherpaSession(recognizer=rec)
        first = session.feed(pcm(0.5))
        second = session.feed(pcm(0.1))
        self.assertEqual(len(first), 1)
        self.assertEqual(second, [])


if __name__ == "__main__":
    unittest.main()


class PostprocessTests(unittest.TestCase):
    def test_itn_numbers_and_casing(self):
        self.assertEqual(
            postprocess_final(
                "tổng số lượt khám là bốn mươi bảy trong đó mười một ca nhập viện "
                "báo cáo lại trước mười sáu giờ ưu tiên trả kết quả trước chín giờ sáng"
            ),
            "Tổng số lượt khám là 47 trong đó 11 ca nhập viện "
            "báo cáo lại trước 16 giờ ưu tiên trả kết quả trước 9 giờ sáng.",
        )
