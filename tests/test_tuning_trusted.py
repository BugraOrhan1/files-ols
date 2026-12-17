"""Gearbox tunes of a trusted tuner: only exactly as he made them, and never over stronger proof."""
import random
import unittest
from unittest import mock

from ols_platform.tuning import trusted

SIZE = 0x4000
RNG = random.Random(5)
ORIGINAL = RNG.randbytes(0x1000) + b"0GC300020D" + RNG.randbytes(SIZE - 0x100A)
EDITS = [[at, ORIGINAL[at:at + 8].hex(), bytes(b ^ 0x55 for b in ORIGINAL[at:at + 8]).hex(), "", ""]
         for at in (0x2000, 0x2400, 0x3000)]
EXAMPLE = {"tuner": "FCF", "entry": {"original_sha256": "fcf", "variant_id": "v", "size": SIZE}, "original": ORIGINAL,
           "pair": {"pair_id": "p", "edits": EDITS, "tuned_version_name": "FCF (TCU Stage1)"}}


def other_read(data=ORIGINAL, seed=1):
    """The same settings with other (encrypted) program code in front."""
    return random.Random(seed).randbytes(0x1000) + data[0x1000:]


class Trusted(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(trusted, "examples", lambda package, profile: [EXAMPLE] if profile == "stage1" else [])
        patch.start()
        self.addCleanup(patch.stop)

    def test_version_names(self):
        self.assertEqual(trusted.tuner_of("FCF (VW Golf GTI (TCU Stage1 + Int Torque + Shifting speed) csnone"), "FCF")
        for name in ("Stage 1 TCU", "FCF (VW Golf GTI Stage 1", "FCF (TCU Stage 1 + Max RPM)", "FCF TCU OPF OFF", "", None):
            self.assertIsNone(trusted.tuner_of(name), name)

    def test_another_read_of_the_software_gets_exactly_his_changes(self):
        data = other_read()
        made = trusted.transfer_trusted(data, "stage1", None)
        expected = bytearray(data)
        for at, _before, after, *_ in EDITS:
            expected[at:at + 8] = bytes.fromhex(after)
        self.assertEqual(made["output"], bytes(expected))
        self.assertTrue(made["donor"]["same_number"])
        self.assertLess(made["donor"]["similarity"], 1.0)  # another read is never shown as 100 %
        from ols_platform.tuning.transfer import same_software
        self.assertFalse(same_software(made["donor"]))
        self.assertTrue(same_software(trusted.transfer_trusted(ORIGINAL, "stage1", None)["donor"]))

    def test_nothing_is_moved_recalculated_or_made_by_halves(self):
        one_off = bytearray(other_read())
        one_off[0x2400] ^= 1
        self.assertIsNone(trusted.transfer_trusted(bytes(one_off), "stage1", None))
        self.assertIsNone(trusted.transfer_trusted(b"\x00\x00" + ORIGINAL[:-2], "stage1", None))
        others = bytearray(other_read())
        others[0x2800:0x2900] = bytes(0x100)  # his places fit, but the maps around them are of other software
        self.assertIsNone(trusted.transfer_trusted(bytes(others), "stage1", None))
        self.assertIsNone(trusted.transfer_trusted(other_read(), "stage2", None))
        self.assertIsNone(trusted.transfer_trusted(other_read(), "stage1", None, {"fcf"}))

    def test_when_his_tune_comes_first(self):
        data = other_read()
        exact = {"status": "ok", "donor": {"similarity": 1.0, "original_sha256": "x"}}
        near = {"status": "ok", "donor": {"similarity": 0.9, "original_sha256": "y"}}
        none = {"status": "failed", "code": "no_similar_original"}
        for outcome in (exact, near, none):  # the same software number
            self.assertEqual(trusted.preferred(data, "stage1", None, outcome)["donor"]["trusted"], "FCF")
        number = data.replace(b"0GC300020D", b"0GC300027 ")
        self.assertIs(trusted.preferred(number, "stage1", None, exact), exact)
        self.assertIn("trusted", trusted.preferred(number, "stage1", None, near)["donor"])
        drove = {"status": "ok", "donor": {"similarity": 1.0, "car_proven": "reed goed"}}
        self.assertIs(trusted.preferred(data, "stage1", None, drove), drove)
        tuned = {"status": "failed", "code": "already_tuned"}
        self.assertIs(trusted.preferred(data, "stage1", None, tuned), tuned)

    def test_instead_of_another_tuner_for_the_same_number_only(self):
        with mock.patch("ols_platform.tuning.transfer.store_root_of", lambda package: None), \
                mock.patch("ols_platform.tuning.audit.proven_for", return_value=None) as drove:
            self.assertEqual(trusted.instead(other_read(), "stage1", None, "Stage 1")["donor"]["trusted"], "FCF")
            self.assertIsNone(trusted.instead(other_read(), "stage1", None, "FCF (TCU Stage 1)"))
            number = other_read().replace(b"0GC300020D", b"0GC300027 ")
            self.assertIsNone(trusted.instead(number, "stage1", None, "Stage 1"))
            drove.return_value = {"note": "reed goed"}
            self.assertIsNone(trusted.instead(other_read(), "stage1", None, "Stage 1"))

    def test_the_choice_says_whose_tune_it_is_and_never_100(self):
        from types import SimpleNamespace

        from ols_platform.tuning.choices import match_info

        identity = {"similarity": 0.999, "coverage": 1.0, "verification": "PARTIAL", "trusted": "FCF",
                    "same_number": True}
        percent, proof = match_info(SimpleNamespace(evidence_level="DONOR_TRANSFER", identity=identity, notes=[]))
        self.assertEqual(percent, 99)
        self.assertIn("vertrouwde tuner FCF", proof)
        self.assertNotIn("andere software", proof)
        from ols_platform.tuning.generate import match_line

        self.assertIn("99% gelijk", match_line(SimpleNamespace(evidence_level="DONOR_TRANSFER", identity=identity)))


if __name__ == "__main__":
    unittest.main()
