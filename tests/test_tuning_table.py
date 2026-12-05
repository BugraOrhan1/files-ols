"""The table of a file gives exactly what searching gives."""

import random
import unittest

from ols_platform.tuning import transfer


def searched(data, chunk, lo, hi):
    found, pos = [], data.find(chunk, lo, hi)
    while pos != -1 and len(found) <= transfer.VOTE_HITS:
        found.append(pos)
        pos = data.find(chunk, pos + 1, hi)
    return found


class TableTests(unittest.TestCase):
    def setUp(self):
        rng = random.Random(3)
        block = bytes(rng.randrange(256) for _ in range(3000))
        self.data = block + bytes(500) + block[100:900] * 7 + bytes(rng.randrange(4) for _ in range(20000)) + block
        self.rng = rng

    def pieces(self):
        for _ in range(4000):
            at = self.rng.randrange(len(self.data) - 8)
            chunk = self.data[at:at + 8] if self.rng.random() < 0.8 else bytes(self.rng.randrange(256) for _ in range(8))
            lo = self.rng.randrange(len(self.data))
            yield chunk, lo, min(len(self.data), lo + self.rng.randrange(1, 30000))

    def test_the_table_answers_like_the_search(self):
        if transfer._np is None:
            self.skipTest("numpy is not installed")
        asked = 0
        for chunk, lo, hi in self.pieces():
            self.assertEqual(transfer._window_places(self.data, chunk, lo, hi), searched(self.data, chunk, lo, hi))
            asked += 1
        self.assertIn("table", transfer._file_memo(self.data))  # asked often enough: the table was made

    def test_without_numpy_it_searches(self):
        kept, transfer._np = transfer._np, None
        try:
            data = self.data + b"x"
            for chunk, lo, hi in list(self.pieces())[:300]:
                hi = min(hi, len(data))
                self.assertEqual(transfer._window_places(data, chunk, lo, hi), searched(data, chunk, lo, hi))
            self.assertNotIn("table", transfer._file_memo(data))
        finally:
            transfer._np = kept

    def test_only_a_few_tables_are_kept(self):
        if transfer._np is None:
            self.skipTest("numpy is not installed")
        files = [self.data + bytes([n]) * 9 for n in range(transfer.TABLES_KEPT + 2)]
        for data in files:
            for _ in range(len(data) // transfer.TABLE_COST + 2):
                transfer._window_places(data, data[40:48], 0, len(data))
        self.assertEqual(sum("table" in transfer._file_memo(data) for data in files), transfer.TABLES_KEPT)


if __name__ == "__main__":
    unittest.main()
