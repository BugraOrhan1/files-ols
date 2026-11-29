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

    def test_broken_multipoint_sums_are_recomputed_and_only_those_bytes_change(self):
        original = bytes(image_with_table())
        tuned = bytearray(original)
        tuned[0x2100] ^= 0x10
        tuned[0x3200] ^= 0x01
        fixed, report = c.correct(original, bytes(tuned))
        self.assertEqual(report["fixed"], 2)
        self.assertEqual(report["remaining"], [])
        self.assertEqual(report["fields"], [(0x8018, 0x8020), (0x8028, 0x8030)])
        self.assertTrue(all(a["ok"] for a in c.areas(fixed)))
        changed = [i for i in range(len(fixed)) if fixed[i] != original[i]]
        allowed = {0x2100, 0x3200} | set(range(0x8018, 0x8020)) | set(range(0x8028, 0x8030))
        self.assertTrue(set(changed) <= allowed)
        self.assertIn("2 ME7-multipointchecksums", c.correction_note(report))
        # an untouched file is left exactly as it is
        same, report = c.correct(original, original)
        self.assertEqual((same, report["fixed"]), (original, 0))
        self.assertEqual(c.correction_note(report), "")

    def test_record_inside_another_range_is_settled_in_passes(self):
        # the table at 0x8000 lies inside the third range: its own sums change that range's sum
        original = image_with_table(blocks=((0x1000, 0x1FFF), (0x2000, 0x2FFF), (0x7000, 0x8FFF)))
        for _ in range(4):  # settle the original the same way
            for n, (start, end) in enumerate(((0x1000, 0x1FFF), (0x2000, 0x2FFF), (0x7000, 0x8FFF))):
                total = c.word_sum(bytes(original), start, end)
                struct.pack_into("<II", original, 0x8000 + 16 * n + 8, total, total ^ 0xFFFFFFFF)
        original = bytes(original)
        self.assertTrue(all(a["ok"] for a in c.areas(original)))
        tuned = bytearray(original)
        tuned[0x1100] ^= 0x22
        fixed, report = c.correct(original, bytes(tuned))
        self.assertTrue(all(a["ok"] for a in c.areas(fixed)))
        self.assertEqual(report["remaining"], [])

    def test_a_record_whose_range_the_tune_rewrote_is_left_alone(self):
        original = bytes(image_with_table())
        tuned = bytearray(original)
        struct.pack_into("<I", tuned, 0x8004, 0x800000 + 0x2FF0)  # end address of record 0 changed
        tuned[0x1100] ^= 1
        fixed, report = c.correct(original, bytes(tuned))
        self.assertEqual(fixed[0x8008:0x8010], original[0x8008:0x8010])
        self.assertEqual(len(report["remaining"]), 1)
        self.assertEqual(report["fixed"], 0)  # record 0 was skipped; the other two were not broken
        self.assertEqual(c.correction_note(report), "")

    def test_medc17_areas_are_never_written(self):
        img = bytearray(0x3000)
        head = 0x1000
        struct.pack_into("<I", img, head + 4, 0x1000)
        img[head + 0x0F] = 0xA0
        struct.pack_into("<I", img, head + 0x2C, 1)
        struct.pack_into("<II", img, head + 0x40, 0xFADECAFE, 0xCAFEAFFE)
        struct.pack_into("<I", img, head + 0x1000 - 4, 0xDEADBEEF)
        struct.pack_into("<7I", img, head + 0x38, 0x80000000 + 0x1400, 0x80000000 + 0x17FF, 0xFADECAFE,
                         0xCAFEAFFE, 0, 0, 1)
        tuned = bytearray(img)
        tuned[0x1500] ^= 1
        fixed, report = c.correct(bytes(img), bytes(tuned))
        self.assertEqual(fixed, bytes(tuned))
        self.assertEqual(report["fixed"], 0)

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


class CorrectionFlowTests(unittest.TestCase):
    """A tune whose donor was not checksum-corrected: the app recomputes the
    multipoint sums, and the export accepts exactly those extra bytes."""

    def test_generated_tune_is_corrected_and_export_passes(self):
        import dataclasses
        import hashlib
        import json
        import tempfile

        from tuning_fixtures import make_pair, make_stage1

        from ols_platform.tuning.export import export_result
        from ols_platform.tuning.generate import generate
        from ols_platform.tuning.package import build_package

        blocks = ((0x4000, 0x4FFF), (0x5000, 0x5FFF), (0x6000, 0x6FFF))

        def with_table(seed, scale=1.0):
            pair = make_pair(seed, scale=scale)
            img = bytearray(pair.original)
            for n, (start, end) in enumerate(blocks):
                total = c.word_sum(bytes(img), start, end)
                struct.pack_into("<IIII", img, 0x8000 + 16 * n, 0x800000 + start, 0x800000 + end, total,
                                 total ^ 0xFFFFFFFF)
            original = bytes(img)
            tuned = make_stage1(original)  # the donor's sums were left wrong
            record = dict(pair.record, original_sha256=hashlib.sha256(original).hexdigest(),
                          tuned_sha256=hashlib.sha256(tuned).hexdigest())
            return dataclasses.replace(pair, original=original, tuned=tuned, record=record,
                                       pair_id=hashlib.sha256(original + tuned).hexdigest()[:16])

        pair = with_table(1)
        package = build_package([pair, with_table(2, scale=0.95)])
        self.assertTrue(c.compare(pair.original, pair.tuned)["broken"])
        ready = {"SYNECU-77|65536": {"contract": "FLASH_TOOL_CORRECTS_ON_WRITE", "evidence": "test"}}
        self.assertFalse(c.CORRECTION_ENABLED)  # off until the whole ME7 set is done
        self.assertEqual(generate(pair.original, "stage1", package, ready).output, pair.tuned)
        from unittest import mock

        with mock.patch.object(c, "CORRECTION_ENABLED", True):
            result = generate(pair.original, "stage1", package, ready)
        self.assertEqual(result.evidence_level, "KNOWN_PAIR")
        self.assertTrue(all(a["ok"] for a in c.areas(result.output)))
        self.assertTrue(any("Checksum gecorrigeerd door de app" in n for n in result.notes))
        self.assertEqual(len(result.integrity["checksum_correction"]["fields"]), 3)
        self.assertEqual(result.output_sha256, hashlib.sha256(result.output).hexdigest())
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "origineel.bin"
            source.write_bytes(pair.original)
            final, report = export_result(result, source, Path(tmp) / "uit", "tune.bin", package)
            written = final.read_bytes()
            self.assertEqual(written, result.output)
            data = json.loads(report.read_text(encoding="utf-8"))
            self.assertTrue(data["verification"]["passed"])
            self.assertEqual(data["integrity"]["checksum_correction"]["kind"], "MULTIPOINT")
            outside_tune = [i for i in range(len(written)) if written[i] != pair.tuned[i]]
            self.assertTrue(outside_tune and all(0x8008 <= i < 0x8030 for i in outside_tune))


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
