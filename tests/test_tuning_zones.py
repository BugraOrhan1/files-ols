"""'Already another modification' only for real modifications of the same software."""

import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ols_platform.tuning import generate as g  # noqa: E402


def zone(start, original, tuned, label="Stage 3 X"):
    return {"start": start, "end": start + len(tuned), "original": original.hex(), "tuned": tuned.hex(),
            "label": label, "profile": "stage3"}


class ZoneTests(unittest.TestCase):
    def setUp(self):
        self.data = bytearray(0x2000)
        self.signature = os.urandom(32)
        self.data[0x1FE0:0x2000] = self.signature          # end-of-file signature of this file
        self.data[0x400:0x410] = bytes(range(10, 26))       # a map that another tune also has

    def test_signature_equal_to_another_files_is_no_modification(self):
        blob = {"modification_zones": [zone(0x1FE0, os.urandom(32), self.signature)]}
        g._check_zones(blob, bytes(self.data), "stage1", "hw_number=1")  # no refusal

    def test_real_map_modification_of_same_software_is_refused(self):
        blob = {"modification_zones": [zone(0x400, bytes(16), bytes(range(10, 26)))]}
        with self.assertRaises(g.GenerationRejected) as ctx:
            g._check_zones(blob, bytes(self.data), "stage1", "hw_number=1|sw_number=2")
        self.assertEqual(ctx.exception.code, "other_modification_present")

    def test_ecu_type_only_groups_are_not_judged(self):
        blob = {"modification_zones": [zone(0x400, bytes(16), bytes(range(10, 26)))]}
        g._check_zones(blob, bytes(self.data), "stage1", "ecu_only")  # different software side by side


class StockFileTests(unittest.TestCase):
    """A stock file with one map that equals another software's tuned value is still stock (Ibiza VR, 3 Dec 2026)."""

    def region(self, at, original, tuned):
        return {"start": at, "end": at + len(original), "exact": [(original.hex(), tuned.hex())], "kind": "calibration",
                "cells": [], "context_before": "", "context_before_mask": "", "context_after": "",
                "context_after_mask": "", "endian": "<"}

    def test_one_exact_tuned_map_among_stock_maps_is_kept(self):
        data = bytearray(0x1000)
        regions = []
        for k in range(10):
            original, tuned = bytes(range(k, k + 16)), bytes(range(k + 100, k + 116))
            data[0x100 * k:0x100 * k + 16] = tuned if k == 3 else original
            regions.append(self.region(0x100 * k, original, tuned))
        g._check_mixed_input({"modification_zones": []}, {"regions": regions}, bytes(data), "stage1")  # no refusal
        kept, how, _ = g._apply_region(regions[3], bytes(data), {})
        self.assertEqual((kept, how), (bytes(range(103, 119)), "exact"))  # not raised a second time
        for k in (0, 1, 2):  # three of ten maps: that is a tune
            data[0x100 * k:0x100 * k + 16] = bytes(range(k + 100, k + 116))
        with self.assertRaises(g.GenerationRejected) as ctx:
            g._check_mixed_input({"modification_zones": []}, {"regions": regions}, bytes(data), "stage1")
        self.assertEqual(ctx.exception.code, "partially_tuned")

    def test_tune_evidence(self):
        self.assertFalse(g.tune_evidence(4, 71, 165))   # Ibiza: 4 pieces at a tuned value, 71 stock
        self.assertFalse(g.tune_evidence(1, 39, 40))
        self.assertTrue(g.tune_evidence(3, 7, 10))
        self.assertTrue(g.tune_evidence(2, 0, 4))


if __name__ == "__main__":
    unittest.main()
