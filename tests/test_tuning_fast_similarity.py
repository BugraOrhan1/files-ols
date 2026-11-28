"""The fast donor comparison gives exactly the old score."""

import random
import sys
import unittest
from array import array
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ols_platform.tuning.transfer import Fingerprint, _uninformative, fast_similarity, similarity  # noqa: E402

POOL = [0, 0xFFFFFFFF, 0x41414141, 5, 7, 123456, 0xDEADBEEF, 0x00000100, 0x01010100, 0x7F7F7F7F]


class FastSimilarityTests(unittest.TestCase):
    def test_same_score_as_the_plain_comparison(self):
        rnd = random.Random(7)
        for _ in range(600):
            n, m = rnd.choice([1024, 1000, 512, 1100]), rnd.choice([1024, 900, 0, 1, 1100])
            a = array("I", [rnd.choice(POOL) if rnd.random() < .5 else rnd.getrandbits(32) for _ in range(n)])
            b = array("I", [a[i] if i < n and rnd.random() < .6 else
                            (rnd.choice(POOL) if rnd.random() < .4 else rnd.getrandbits(32)) for i in range(m)])
            donor = Fingerprint(b)
            self.assertEqual(donor.skipped, len(_uninformative(b)))
            self.assertEqual(fast_similarity(int.from_bytes(a.tobytes(), "little"), len(a), donor), similarity(a, b))

    def test_only_uniform_words_are_skipped(self):
        words = array("I", [0, 0xFFFFFFFF, 0x41414141, 0x41414142, 0x00000100, 9])
        self.assertEqual(Fingerprint(words).skipped, 3)


if __name__ == "__main__":
    unittest.main()
