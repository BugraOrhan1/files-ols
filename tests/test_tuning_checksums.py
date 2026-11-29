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
        self.assertEqual([(a["start"], a["end"]) for a in out["broken"]], [(0x2000, 0x2FFF)])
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

    def test_medc17_block_crc_and_add_areas(self):
        # A block maps its first checksum area to its own header (as in EDC17C46 originals).
        img = bytearray(0x3000)
        for i in range(0x1100, 0x3000):
            img[i] = (i * 13 + 7) & 0xFF
        head = 0x1000
        struct.pack_into("<I", img, head, 0x60)
        struct.pack_into("<I", img, head + 4, 0x1000)                       # block size
        img[head + 0x0F] = 0xA0                                               # data class
        struct.pack_into("<I", img, head + 0x2C, 2)                           # two structures
        struct.pack_into("<II", img, head + 0x40, 0xFADECAFE, 0xCAFEAFFE)     # magic at head + 64
        struct.pack_into("<I", img, head + 0x1000 - 4, 0xDEADBEEF)
        regions = ((0x1000, 0x13FF, 0), (0x1400, 0x17FF, 1))
        for k, (start, end, algorithm) in enumerate(regions):
            struct.pack_into("<7I", img, head + 0x34 + 32 * k + 4, 0x80000000 + start, 0x80000000 + end,
                             0xFADECAFE, 0xCAFEAFFE, 0, 0, algorithm)
        # each area hits its expected value through its last word: ADD first, then the CRC over the header
        struct.pack_into("<I", img, 0x17FC, 0)
        struct.pack_into("<I", img, 0x17FC, (0xCAFEAFFE - c.add32(bytes(img[0x1400:0x1800]), 0xFADECAFE)) & 0xFFFFFFFF)
        struct.pack_into("<I", img, 0x13FC, 0)
        register = c.crc32_raw(bytes(img[0x1000:0x13FC]), 0xFADECAFE)
        struct.pack_into("<I", img, 0x13FC, _solve(register, ~0xCAFEAFFE & 0xFFFFFFFF))
        medc = [a for a in c.areas(bytes(img)) if a["kind"] == "MEDC17"]
        self.assertEqual([(a["start"], a["end"], a["algorithm"], a["ok"]) for a in medc],
                         [(0x1000, 0x13FF, "CRC32", True), (0x1400, 0x17FF, "ADD32", True)])
        tuned = bytearray(img)
        tuned[0x1500] ^= 1
        broken = c.compare(bytes(img), bytes(tuned))["broken"]
        self.assertEqual([(a["start"], a["algorithm"]) for a in broken], [(0x1400, "ADD32")])
        self.assertEqual(c.verify_text(bytes(img))[0], "ok")
        self.assertEqual(c.verify_text(bytes(tuned))[0], "error")


def _crc_word(register):
    for _ in range(32):
        register = (register >> 1) ^ (0xEDB88320 if register & 1 else 0)
    return register


def _solve(register, target):
    """The word w with crc-step(register ^ w) == target (the step is linear over GF(2))."""
    columns = [_crc_word(1 << i) for i in range(32)]
    want = target  # step(register ^ w) = step(register) ^ step(w)
    want ^= _crc_word(register)
    # Gaussian elimination: find x with sum(x_i * columns[i]) == want
    basis = {}
    for i, col in enumerate(columns):
        combo = 1 << i
        v = col
        for bit in sorted(basis, reverse=True):
            if v >> bit & 1:
                v ^= basis[bit][0]
                combo ^= basis[bit][1]
        if v:
            basis[v.bit_length() - 1] = (v, combo)
    v, combo = want, 0
    for bit in sorted(basis, reverse=True):
        if v >> bit & 1:
            v ^= basis[bit][0]
            combo ^= basis[bit][1]
    assert v == 0
    return combo


if __name__ == "__main__":
    unittest.main()
