"""The sieve of a library original gives the same answer as searching it."""

import random
import unittest

from ols_platform.tuning import transfer as T


@unittest.skipIf(T._np is None, "numpy is not installed")
class SieveTests(unittest.TestCase):
    def setUp(self):
        T._SIEVES.clear()
        T._SIEVE_ASKED.clear()

    def test_same_answers_as_searching(self):
        rng = random.Random(5)
        other = bytes(rng.randrange(256) for _ in range(20000)) + b"\xff" * 3000 + bytes(8000) + bytes(
            rng.randrange(4) for _ in range(9001))
        asked = wrong = 0
        for round_ in range(600):
            size = rng.choice((8, 9, 15, 24, 24, 31, 64))
            start = rng.randrange(len(other) - size)
            window = bytearray(other[start:start + size])
            if round_ % 2:  # mostly absent: one byte changed somewhere
                window[rng.randrange(size)] ^= 1 << rng.randrange(8)
            window = bytes(window)
            at = rng.choice((None, start, max(0, start - 3)))
            asked += 1
            wrong += T.in_original("root", "sha", other, window, at) != (window in other)
        self.assertEqual(wrong, 0)
        self.assertIn(("root", "sha"), T._SIEVES)  # the sieve was really used
        self.assertTrue(T.in_original("root", "sha", other, other[-8:]))
        self.assertTrue(T.in_original("root", "sha", other, other[:5]))  # shorter than a piece: searched

    def test_a_small_or_seldom_asked_original_is_searched(self):
        self.assertTrue(T.in_original("root", "klein", b"abcdefghij" * 10, b"cdefghijab"))
        self.assertNotIn(("root", "klein"), T._SIEVES)


if __name__ == "__main__":
    unittest.main()
