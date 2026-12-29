"""检查说话人分离前后保留的语音范围。"""
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from transcribe_engine import _speech_intervals


def speaker(start, end, name="A"):
    return SimpleNamespace(start=start, end=end, speaker=name)


class SpeechCoverageTest(unittest.TestCase):
    def test_missing_beginning_and_end(self):
        spans = _speech_intervals(1, 28, [speaker(8, 12), speaker(20, 23)])
        self.assertEqual(spans, [(1, 9), (9, 13), (13, 21), (21, 24), (24, 28)])

    def test_overlapping_speakers_share_one_boundary(self):
        spans = _speech_intervals(2, 12, [speaker(0, 6), speaker(4, 10, "B")])
        self.assertEqual(spans, [(2, 7), (7, 12)])

    def test_nested_and_short_segments_never_shorten_audio(self):
        spans = _speech_intervals(0, 8, [speaker(0.1, 7.9), speaker(1, 1.1)])
        self.assertEqual(spans, [(0, 8)])

    def test_out_of_range_segments_use_existing_fallback(self):
        self.assertEqual(_speech_intervals(2, 10, [speaker(-3, -1), speaker(9, 12)]), [])

    def test_clip_to_detected_speech(self):
        spans = _speech_intervals(1, 7, [speaker(-1, 2), speaker(2, 8, "B")])
        self.assertEqual(spans, [(1, 3), (3, 7)])
