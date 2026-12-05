import unittest

from scripts.track_interview import Track, np


@unittest.skipIf(np is None, "optional NumPy tracker")
class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.frame = np.random.default_rng(42).integers(0, 256, (500, 500), dtype=np.uint8)
        self.track = Track({"kind": "person", "tile": 0, "id": "speaker", "bbox": [.3, .3, .6, .7]})
        self.track.observe(self.frame, 0)

    def test_short_gap_reacquires_translated_subject(self):
        self.assertIsNone(self.track.observe(np.zeros_like(self.frame), 1))
        target = self.track.observe(np.roll(self.frame, 7, axis=1), 2)
        self.assertEqual(target["id"], "speaker")
        self.assertAlmostEqual(target["bbox"][0], .314)

    def test_expired_track_stays_unknown(self):
        self.assertIsNone(self.track.observe(self.frame, 9))
        self.assertIsNone(self.track.observe(self.frame, 10))
