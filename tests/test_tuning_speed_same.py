"""The faster lookups give the same answers as the plain ones."""

import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ols_platform.tuning import identity as I  # noqa: E402
from ols_platform.tuning import transfer as T  # noqa: E402


class TokenTests(unittest.TestCase):
    def test_whole_numbers_and_part_numbers_in_a_large_file(self):
        rnd = random.Random(2)
        image = bytearray(rnd.randrange(256) for _ in range(0x20000))
        image[0x100:0x100 + 12] = b" 031471 SW  "
        image[0x900:0x900 + 11] = b"8V0906259R "
        image[0x2000:0x2000 + 9] = b"x1037541\x00"
        image = bytes(image)
        self.assertTrue(I.token_in("031471", image))
        self.assertFalse(I.token_in("03147", image))          # part of a longer number
        self.assertFalse(I.token_in("8V0906259", image))      # another revision index
        self.assertTrue(I.token_in("8V0906259R", image))
        self.assertTrue(I.token_in("1037541", image))
        self.assertEqual(I.token_in("031471", bytes(image)), True)  # same bytes, other object

    def test_a_refusal_is_remembered_as_well(self):
        calls = []

        def make():
            calls.append(1)
            raise ValueError("nee")

        data = bytes(range(256)) * 300
        for _ in range(2):
            with self.assertRaises(ValueError):
                I.remembered(data, ("test", "refusal"), make)
        self.assertEqual(len(calls), 1)


class CellTests(unittest.TestCase):
    def test_changed_cells_skip_equal_blocks_without_missing_any(self):
        rnd = random.Random(4)
        for size in (0, 1, 2, 4095, 4096, 4097, 9001):
            original = bytes(rnd.randrange(256) for _ in range(size))
            tuned = bytearray(original)
            for _ in range(20):
                if size:
                    tuned[rnd.randrange(size)] ^= 0x11
            plain = {i for i in range(0, len(original) - 1, 2) if tuned[i:i + 2] != original[i:i + 2]}
            self.assertEqual(T._changed_cells(original, bytes(tuned)), plain, size)


if __name__ == "__main__":
    unittest.main()
