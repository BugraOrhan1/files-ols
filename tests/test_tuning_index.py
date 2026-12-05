"""Looking a pattern up through the per-file index gives exactly what searching the file gives, and a
placement kept in memory is the placement worked out again."""

import random
import unittest

from ols_platform.tuning import transfer as T


def brute(data: bytes, pattern: bytes) -> list[int]:
    out, at = [], data.find(pattern)
    while at >= 0:
        out.append(at)
        at = data.find(pattern, at + 1)
    return out


def old_unique(data: bytes, pattern: bytes, near):
    """The rule as it was written before the index (first 50 hits in file order, clearly nearest wins)."""

    if len(pattern) < 8:
        return None
    hits = brute(data, pattern)
    if not hits:
        return None
    if len(hits) == 1:
        return hits[0]
    if near is None:
        return None
    hits = hits[:50]
    hits.sort(key=lambda p: abs(p - near))
    if abs(hits[0] - near) * 4 >= abs(hits[1] - near):
        return None
    return hits[0]


class IndexTests(unittest.TestCase):
    def setUp(self):
        rnd = random.Random(3)
        data = bytearray(rnd.randbytes(200000))
        self.block = rnd.randbytes(40)
        self.copies = (1001, 50002, 50003 + 64, 120004, 180007)  # every alignment, two close together
        for at in self.copies:
            data[at:at + 40] = self.block
        data[150000:154000] = b"\xff" * 4000  # fills: words that stand in thousands of places
        data[160000:162000] = bytes(2000)
        self.data, self.rnd = bytes(data), rnd

    def patterns(self, count):
        rnd, data = self.rnd, self.data
        for _ in range(count):
            kind, size = rnd.random(), rnd.randint(8, 70)
            if kind < 0.45:
                at = rnd.randrange(len(data) - size)
                yield data[at:at + size]
            elif kind < 0.7:
                at = rnd.choice(self.copies) + rnd.randint(-10, 20)
                yield data[at:at + size]
            elif kind < 0.8:
                at = rnd.randint(149990, 154010)
                yield data[at:at + size]
            else:
                yield rnd.randbytes(size)

    def test_absent_never_denies_a_pattern_that_is_there(self):
        for pattern in self.patterns(4000):
            if T._absent(self.data, pattern):
                self.assertEqual(brute(self.data, pattern), [])

    def test_occurrences_are_the_places_a_search_finds(self):
        told = 0
        for pattern in self.patterns(4000):
            if len(pattern) < 11:
                continue
            found = T._occurrences(self.data, pattern)
            if found is not None:
                told += 1
                self.assertEqual(found, brute(self.data, pattern))
        self.assertGreater(told, 2500)

    def test_unique_answers_as_before(self):
        for pattern in self.patterns(4000):
            near = self.rnd.choice((None, 1000, 50000, 120000, self.rnd.randrange(len(self.data))))
            self.assertEqual(T._unique(self.data, pattern, near), old_unique(self.data, pattern, near))


class PlacementKeptTests(unittest.TestCase):
    def test_a_kept_placement_is_the_placement_worked_out_again(self):
        rnd = random.Random(8)
        donor = bytearray(rnd.randbytes(120000))
        edits = []
        for at in range(5000, 110000, 9000):
            orig = bytes(donor[at:at + 16])
            tuned = bytes((b + 9) % 256 for b in orig)
            edits.append([at, orig.hex(), tuned.hex(), bytes(donor[at - 24:at]).hex(), bytes(donor[at + 16:at + 40]).hex()])
        data = bytes(donor[:40000] + rnd.randbytes(8) + donor[40000:])  # this file: everything behind 40000 moved
        plain = T.place_edits(data, edits)
        first = T.place_edits_once(data, edits, ("a", 1))
        again = T.place_edits_once(data, edits, ("a", 1))
        for got in (first, again):
            self.assertEqual(bytes(got[0]), bytes(plain[0]))
            self.assertEqual(got[1], plain[1])
            self.assertEqual(got[2], plain[2])
        self.assertTrue(plain[1])
        self.assertIsNot(first[0], again[0])       # every asker its own output ...
        again[1][0]["start"] = -1                   # ... and its own lists
        self.assertEqual(T.place_edits_once(data, edits, ("a", 1))[1], plain[1])
        self.assertEqual(T.tuned_presence(data, edits, ("a", 1)), T.tuned_presence(data, edits))
        self.assertEqual(T.tuned_presence(data, edits, ("a", 1)), T.tuned_presence(data, edits))


if __name__ == "__main__":
    unittest.main()
