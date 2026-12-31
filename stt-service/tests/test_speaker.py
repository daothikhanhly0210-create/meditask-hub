"""Unit tests for speaker labeling logic (fake embeddings) and buffer."""

import unittest

import numpy as np

from app.speaker import RollingAudioBuffer, SpeakerLabeler


def loud_pcm(seconds: float, level: int = 8000) -> bytes:
    samples = np.full(int(seconds * 16000), level, dtype="<i2")
    # Alternate sign so RMS is realistic, not DC.
    samples[1::2] = -level
    return samples.tobytes()


class FakeEmbedder:
    """Returns voice A or B embedding based on mean sample level."""

    def __call__(self, samples: np.ndarray) -> np.ndarray:
        level = float(np.mean(np.abs(samples)))
        if level > 0.35:  # loud voice A
            return np.array([1.0, 0.05, 0.0])
        return np.array([0.05, 1.0, 0.0])  # quieter voice B


class SpeakerLabelerTests(unittest.TestCase):
    def test_two_voices_get_two_ids_and_repeat_matches(self):
        labeler = SpeakerLabeler(embed_fn=FakeEmbedder(), threshold=0.70)
        first, _ = labeler.label(loud_pcm(2.0, level=16000))
        second, sim = labeler.label(loud_pcm(2.0, level=4000))
        third, sim_repeat = labeler.label(loud_pcm(2.0, level=15000))
        self.assertEqual(first, "spk_1")
        self.assertEqual(second, "spk_2")
        self.assertLess(sim, 0.70)
        self.assertEqual(third, "spk_1")
        self.assertGreater(sim_repeat, 0.90)

    def test_short_segment_is_null(self):
        labeler = SpeakerLabeler(embed_fn=FakeEmbedder())
        speaker_id, similarity = labeler.label(loud_pcm(0.4, level=16000))
        self.assertIsNone(speaker_id)
        self.assertIsNone(similarity)

    def test_silent_segment_is_null(self):
        labeler = SpeakerLabeler(embed_fn=FakeEmbedder())
        speaker_id, _ = labeler.label(bytes(16000 * 2 * 2))
        self.assertIsNone(speaker_id)

    def test_max_speakers_cap(self):
        counter = {"n": 0}

        def unique_embedder(samples):
            counter["n"] += 1
            vector = np.zeros(64)
            vector[counter["n"] % 64] = 1.0
            return vector

        labeler = SpeakerLabeler(embed_fn=unique_embedder, threshold=0.99, max_speakers=3)
        ids = [labeler.label(loud_pcm(1.0))[0] for _ in range(5)]
        self.assertEqual(len(set(ids[:3])), 3)
        self.assertEqual(len(labeler.speaker_ids), 3)


class RollingBufferTests(unittest.TestCase):
    def test_slice_clamps_flush_silence(self):
        buffer = RollingAudioBuffer(max_seconds=120)
        buffer.append(loud_pcm(2.0))  # 2000ms received
        # Final endMs includes 0.8s recognizer silence pad never received.
        audio = buffer.slice(0, 2800)
        self.assertEqual(len(audio), 2000 * 32)
        self.assertEqual(buffer.received_ms, 2000)

    def test_trimming_keeps_absolute_timestamps(self):
        buffer = RollingAudioBuffer(max_seconds=2)
        buffer.append(loud_pcm(3.0))
        self.assertEqual(buffer.received_ms, 3000)
        self.assertEqual(len(buffer.slice(0, 3000)), 2000 * 32)
        self.assertEqual(len(buffer.slice(1500, 2500)), 1000 * 32)


if __name__ == "__main__":
    unittest.main()
