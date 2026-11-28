"""Multipoint checksum check (ME7-style), check only."""

import struct
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ols_platform.tuning import checksums as c  # noqa: E402


def image_with_table(size=0x10000, blocks=((0x1000, 0x1FFF), (0x2000, 0x2FFF), (0x3000, 0x37FF))):
    img = bytearray((i * 7 + (i >> 8)) & 0xFF for i in range(size))
    table = 0x8000
    for n, (start, end) in enumerate(blocks):
        total = c.word_sum(bytes(img), start, end)
        struct.pack_into("<IIII", img, table + 16 * n, 0x800000 + start, 0x800000 + end, total, total ^ 0xFFFFFFFF)
    return img


class ChecksumTests(unittest.TestCase):
    def test_table_is_found_and_verifies(self):
        img = bytes(image_with_table())
        result = c.check(img)
        self.assertEqual((result["records"], result["valid"]), (3, 3))
        self.assertEqual(c.multipoint_records(img)[0][1:3], (0x1000, 0x1FFF))

    def test_tune_in_a_block_is_reported_and_nothing_is_corrected(self):
        original = bytes(image_with_table())
        tuned = bytearray(original)
        tuned[0x2100] ^= 0x10
        out = c.compare(original, bytes(tuned))
        self.assertEqual([(s, e) for _a, s, e in out["broken"]], [(0x2000, 0x2FFF)])
        self.assertIn("1 van 3", c.note(original, bytes(tuned)))
        self.assertIn("corrigeert dit niet", c.note(original, bytes(tuned)))
        self.assertIn("kloppen ze nog", c.note(original, original))

    def test_no_table_or_an_unreliable_one_says_nothing(self):
        plain = bytes(range(256)) * 256
        self.assertIsNone(c.check(plain))
        self.assertEqual(c.note(plain, plain), "")
        # a table that does not verify on the original (other algorithm, e.g. EDC17) is not judged
        wrong = image_with_table()
        for n in range(3):
            struct.pack_into("<II", wrong, 0x8000 + 16 * n + 8, 5 + n, (5 + n) ^ 0xFFFFFFFF)
        self.assertIsNone(c.compare(bytes(wrong), bytes(wrong)))


if __name__ == "__main__":
    unittest.main()
