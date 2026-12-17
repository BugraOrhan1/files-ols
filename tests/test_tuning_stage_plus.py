"""Stage 1+ of a gearbox: a real tune with torque and shift times, at proven places only."""
import random
import unittest
from unittest import mock

from ols_platform.tuning import stage_plus as sp
from ols_platform.tuning.ols_versions import profile_label

RNG = random.Random(9)
ORIGINAL = RNG.randbytes(0x6000)
EDITS = [[at, ORIGINAL[at:at + 24].hex(), bytes(b ^ 0x11 for b in ORIGINAL[at:at + 24]).hex(), "", ""]
         for at in (0x2000, 0x2800, 0x3000)]
EXAMPLE = {"entry": {"original_sha256": "a", "variant_id": "v", "size": len(ORIGINAL)},
           "pair": {"pair_id": "p", "edits": EDITS, "tuned_version_name": "stage 1 IntTQ Shiftspeed"}}


class StagePlus(unittest.TestCase):
    def make(self, data, skip=None):
        with mock.patch.object(sp, "examples", lambda package: [EXAMPLE]), \
                mock.patch("ols_platform.tuning.transfer.store_root_of", lambda package: "r"), \
                mock.patch("ols_platform.tuning.transfer.library_original", lambda root, sha: ORIGINAL):
            return sp.make(data, None, skip)

    def test_names(self):
        self.assertEqual(profile_label(sp.PROFILE), "Stage 1+")
        for name in ("stage 1 IntTQ Shiftspeed", "stage 1 tq & timing", "Stage 1 + IntTorq + LC RPM + Shifting Speed",
                     "Stage1 - Drehmoment - Schaltzeiten"):
            self.assertTrue(sp.is_plus(name), name)
        for name in ("Stage 1", "stage 2 IntTQ Shiftspeed", "stage 1 tq timing +2Bar", "stage 1 tq timing RPM limit",
                     "tq timing vmax", "stage1+ int tq shift speeds manual tip rev", "torque shiftspeed clutch pressure", "", None):
            self.assertFalse(sp.is_plus(name), name)
        self.assertTrue(sp.is_dq381("DQ381|2097152") and sp.is_dq381("DQ38X|1"))
        self.assertFalse(sp.is_dq381("DQ250|1540096"))

    def test_moved_maps_are_followed(self):
        data = ORIGINAL[:0x1000] + RNG.randbytes(64) + ORIGINAL[0x1000:]
        made = self.make(data)
        self.assertEqual([p["start"] for p in made["placed"]], [0x2040, 0x2840, 0x3040])
        self.assertEqual(made["output"][0x2040:0x2058], bytes.fromhex(EDITS[0][2]))
        self.assertLess(made["donor"]["similarity"], 1.0)
        self.assertGreater(made["donor"]["similarity"], 0.95)  # in and around the changes

    def test_all_or_nothing(self):
        other_value = bytearray(ORIGINAL)
        other_value[0x2804] ^= 1
        self.assertIsNone(self.make(bytes(other_value)))
        swapped = bytearray(ORIGINAL)  # two blocks the other way round: the order of the example is broken
        swapped[0x1C00:0x2400], swapped[0x2400:0x2C00] = ORIGINAL[0x2400:0x2C00], ORIGINAL[0x1C00:0x2400]
        self.assertIsNone(self.make(bytes(swapped)))
        one_side = bytearray(ORIGINAL)
        one_side[0x3018:0x3400] = RNG.randbytes(0x3E8)
        self.assertIsNone(self.make(bytes(one_side)))
        self.assertIsNone(self.make(ORIGINAL[:], {"a"}))


if __name__ == "__main__":
    unittest.main()
