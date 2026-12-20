"""Names and real-example combinations for explicitly described tuning types."""
import unittest

from ols_platform.tuning.choices import candidates
from ols_platform.tuning.compose import parts_of
from ols_platform.tuning.maps import uses_map_knowledge
from ols_platform.tuning.ols_versions import classify_profile, profile_label
from ols_platform.tuning.strength import test_allowed as allows_test


class ProfileTests(unittest.TestCase):
    def test_named_types_and_combinations_are_canonical(self):
        examples = {
            "Eco tuning": "eco",
            "Eco remap": "eco",
            "anti lag": "anti_lag",
            "Nmax": "nmax",
            "N-max 7000 RPM": "nmax",
            "Stage 1 + Nmax 7500": "stage1+nmax",
            "Stage 2 + Max RPM": "stage2+nmax",
            "Nmax + Hardcut": "hardcut+nmax",
            "No lift shift": "no_lift_shift",
            "flat shift": "no_lift_shift",
            "map switching": "map_switching",
            "switchable maps": "map_switching",
            "Stage 1 + EGR OFF + DPF OFF + AdBlue OFF + DTC OFF":
                "stage1+egr_off+dpf_off+adblue_off+dtc_off",
            "Stage 2 + OPF OFF + KAT OFF + Pops": "stage2+opf_off+cat_off+pop_bang",
            "Stage 2 + OPF OFF + Anti Lag + Flat Shift + Map Switching":
                "stage2+opf_off+anti_lag+no_lift_shift+map_switching",
            "Stage 1 + Eco tuning": "stage1+eco",
        }
        for name, profile in examples.items():
            with self.subTest(name=name):
                self.assertEqual(classify_profile(name), profile)
                self.assertTrue(profile_label(profile))
                self.assertIn(profile, [p for p, _ in candidates([profile], [], [])])

    def test_new_code_and_switch_features_are_not_guessed_from_maps(self):
        for profile in ("anti_lag", "no_lift_shift", "map_switching", "stage1+anti_lag", "nmax", "stage1+nmax"):
            with self.subTest(profile=profile):
                self.assertFalse(uses_map_knowledge(profile))
                self.assertFalse(allows_test(profile))
                self.assertEqual(parts_of(profile), [])

    def test_unrelated_eco_word_does_not_create_a_tune(self):
        self.assertEqual(classify_profile("Stage 1 economy customer"), "stage1")
        self.assertEqual(classify_profile("EcoSport Stage 1"), "stage1")
        self.assertEqual(classify_profile("Stage 1 Nmax stock"), "other")
        self.assertEqual(classify_profile("Stage 1 zonder Nmax"), "other")


if __name__ == "__main__":
    unittest.main()
