import struct
import unittest
from unittest import mock

from ols_platform.tuning import me7_checksums as m

BASE = m.BASE
SIZE = 512 * 1024
DATA_START, DATA_END = 0x20000, 0x2FFFF  # main data block: byte sum + multipoint
CSM_AT = 0x1FF00
MP_AT = 0x1E000


def _sum16(img, s, e):
    return sum(struct.unpack_from(f"<{(e - s + 1) // 2}H", img, s)) & 0xFFFFFFFF


def _put(img, at, fmt, *values):
    struct.pack_into(fmt, img, at, *values)


def synthetic_me7(seed=0, texts=None) -> bytes:
    """A 512 KB image with the ME7 layout the module looks for: ROMSYS,
    one main data block with a byte sum, a main program checksum and a
    multipoint table. All checksums right."""

    img = bytearray(SIZE)
    for i in range(0, SIZE, 2):
        _put(img, i, "<H", ((i >> 6) * 5 + 3 + seed * (i >> 14)) & 0x0FFF)
    for at, text in (texts or {}).items():
        img[at:at + len(text)] = text
    img[0x8000:0x8040] = bytes(0x40)
    _put(img, 0x8000, "<16I", 0, 0, 0x20, 0x38, 0, 0x87FFFF, *([0] * 10))
    # code patterns (C167): block start, block end, byte-sum address
    _put(img, 0x30000, "<HHHHH", 0xF8E6, DATA_START & 0xFFFF, 0xF9E6, 0x0082, 0xF4F2)
    end = DATA_END
    img[0x30020:0x3002E] = bytes([0x10, 0x9B, 0xE6, 0xF4]) + struct.pack("<H", end & 0xFFFF) + \
        bytes([0xE6, 0xF5, 0x82, 0x00, 0x26, 0xF4, 0xF0, 0x00])
    img[0x30040:0x3004C] = bytes([0xE1, 0x0C, 0xE6, 0xF4]) + struct.pack("<H", CSM_AT & 0xFFFF) + \
        bytes([0xE6, 0xF5, 0x81, 0x00, 0xDA, 0x00])
    # main program descriptor; checksum at the end of the file
    _put(img, 0x1D000, "<4I", BASE, BASE + 0xFBFF, BASE + 0x20000, BASE + 0x7FFFF)
    # multipoint: an internal-flash record, the data block, end marker
    _put(img, MP_AT, "<4I", 0, 0x3FFF, 0x1234, 0x1234 ^ 0xFFFFFFFF)
    _put(img, MP_AT + 16, "<4I", BASE + DATA_START, BASE + DATA_END, 0, 0xFFFFFFFF)
    _put(img, MP_AT + 32, "<4I", 0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF)
    return _settle(img)


def _settle(img: bytearray) -> bytes:
    for _ in range(4):
        total = _sum16(img, DATA_START, DATA_END)
        _put(img, MP_AT + 24, "<II", total, total ^ 0xFFFFFFFF)
        total = sum(img[DATA_START:DATA_END + 1]) & 0xFFFFFFFF
        _put(img, CSM_AT, "<II", total, total ^ 0xFFFFFFFF)
        _put(img, 0x8038, "<I", (struct.unpack_from("<H", img, 0x8000)[0] + struct.unpack_from("<H", img, 0xFFFE)[0]))
        pages = 0
        for a, b in ((0, 0xFFFF), (0x20000, 0x7FFFF)):
            for addr in range(a, b, 0x2000):
                pages += struct.unpack_from("<H", img, addr)[0] + struct.unpack_from("<H", img, addr + 0x1FFE)[0]
        _put(img, 0x803C, "<I", pages & 0xFFFFFFFF)
        at = SIZE - 0x20
        v = struct.unpack_from("<I", img, at)[0]
        _put(img, at + 4, "<I", v ^ 0xFFFFFFFF)
        total = (_sum16(img, 0, 0xFBFF) + _sum16(img, 0x20000, 0x7FFFF)) & 0xFFFFFFFF
        _put(img, at, "<II", total, total ^ 0xFFFFFFFF)
    return bytes(img)


class Me7ChecksumTests(unittest.TestCase):
    def setUp(self):
        self.original = synthetic_me7()

    def test_synthetic_original_is_found_and_verifies(self):
        lay = m.layout(self.original)
        self.assertEqual(lay["crc"][1][:2], (DATA_START, DATA_END))
        self.assertEqual(lay["csm"], CSM_AT)
        self.assertIsNotNone(lay["main"])
        result = m.check(self.original)
        names = {n for n, _f, _ok in result["items"]}
        self.assertTrue({"ROMSYS startup", "hoofdbytesom", "ROMSYS programmapagina's",
                         "hoofdprogrammachecksum", "multipoint 1"} <= names)
        self.assertTrue(result["ok"])

    def test_a_tune_is_corrected_and_only_checksum_fields_change(self):
        tuned = bytearray(self.original)
        tuned[0x24000:0x24010] = bytes(range(16))
        self.assertFalse(m.check(bytes(tuned))["ok"])
        fixed, report = m.correct(self.original, bytes(tuned))
        self.assertTrue(report["ok"], report["reason"])
        self.assertTrue(m.check(fixed)["ok"])
        self.assertEqual(fixed[0x24000:0x24010], bytes(range(16)))
        changed = [i for i in range(SIZE) if fixed[i] != tuned[i]]
        self.assertTrue(changed)
        self.assertTrue(all(any(a <= i < b for a, b in report["fields"]) for i in changed))
        self.assertIn("hoofdbytesom", report["names"])
        self.assertIn("hoofdprogrammachecksum", report["names"])

    def test_untouched_file_needs_nothing(self):
        fixed, report = m.correct(self.original, self.original)
        self.assertTrue(report["ok"])
        self.assertEqual(report["fixed"], 0)
        self.assertEqual(fixed, self.original)

    def test_refused_when_the_original_does_not_verify(self):
        broken = bytearray(self.original)
        broken[CSM_AT] ^= 1
        tuned = bytearray(broken)
        tuned[0x24000] ^= 0xFF
        fixed, report = m.correct(bytes(broken), bytes(tuned))
        self.assertFalse(report["ok"])
        self.assertEqual(fixed, bytes(tuned))

    def test_refused_when_the_tune_moves_a_checksum_range(self):
        tuned = bytearray(self.original)
        _put(tuned, MP_AT + 20, "<I", BASE + DATA_END - 0x100)
        fixed, report = m.correct(self.original, bytes(tuned))
        self.assertFalse(report["ok"])
        self.assertIn("indeling", report["reason"])
        self.assertEqual(fixed, bytes(tuned))

    def test_never_re_signs_a_broken_rsa_area(self):
        tuned = bytearray(self.original)
        tuned[0x24000] ^= 0xFF
        lay = m.layout(self.original)
        lay["rsa"] = {"s": 0, "n": 0, "e": 0, "md5": [(0x24000, 0x24FFF)]}
        with mock.patch.object(m, "layout", return_value=lay), \
                mock.patch.object(m, "_rsa_ok", side_effect=lambda img, rsa: bytes(img[0x24000:0x24001]) ==
                                  self.original[0x24000:0x24001]):
            fixed, report = m.correct(self.original, bytes(tuned))
        self.assertFalse(report["ok"])
        self.assertIn("RSA", report["reason"])
        self.assertEqual(fixed, bytes(tuned))

    def test_doubled_1mb_file_is_corrected_in_both_halves(self):
        original = self.original + self.original
        tuned = bytearray(original)
        tuned[0x24000] ^= 0xFF
        tuned[SIZE + 0x24000] ^= 0xFF
        fixed, report = m.correct(original, bytes(tuned))
        self.assertTrue(report["ok"], report["reason"])
        self.assertEqual(fixed[:SIZE], fixed[SIZE:])
        self.assertTrue(m.check(fixed[:SIZE])["ok"])

    def test_not_an_me7_file_is_left_alone(self):
        data = bytes(range(256)) * 1024
        fixed, report = m.correct(data, data[::-1])
        self.assertFalse(report["ok"])
        self.assertEqual(fixed, data[::-1])


if __name__ == "__main__":
    unittest.main()
