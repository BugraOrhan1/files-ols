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


if __name__ == "__main__":
    unittest.main()
