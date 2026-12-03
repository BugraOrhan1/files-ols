"""Pop & Bang (hard): only versions tuners named hard."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ols_platform.tuning.ols_versions import pop_strength, profile_label, split_strength  # noqa: E402
from ols_platform.tuning.transfer import choose_known_pair  # noqa: E402


class PopStrengthTests(unittest.TestCase):
    def test_names(self):
        for name in ("pop & bang (hard)", "p&b hard", "Pop_and_Bang AGGRESSIVE", "pops loud"):
            self.assertEqual(pop_strength(name), "hard", name)
        for name in ("pops", "hardcut pops", "stage1 hard cut + pops", "stage 2 hard if gearbox is weak + pops"):
            self.assertIsNone(pop_strength(name), name)
        self.assertEqual(pop_strength("crackles mild"), "zacht")
        for name in ("Burbles swiftec", "VW Golf (burble (-15Deg))522350", "FCF (MB A (Pop & bang  (-15Deg))"):
            self.assertEqual(pop_strength(name), "burble", name)
        for name in ("Pop & Bang (-30DEG)", "pops 150 deg", "stage 1 + pops 2015"):
            self.assertNotEqual(pop_strength(name), "burble", name)

    def test_profile_and_label(self):
        self.assertEqual(split_strength("stage1+pop_bang#hard"), ("stage1+pop_bang", "hard"))
        self.assertEqual(split_strength("pop_bang"), ("pop_bang", None))
        self.assertEqual(profile_label("pop_bang#hard"), "Pop & Bang (hard)")

    def test_known_pair_of_that_strength(self):
        pairs = [{"original_sha256": "o", "tuned_sha256": "t1", "pair_id": "a", "tuned_version_name": "pops", "edits": [1]},
                 {"original_sha256": "o", "tuned_sha256": "t2", "pair_id": "b", "tuned_version_name": "pops hard", "edits": [1]}]
        blob = {"known_pairs": {"pop_bang": pairs}}
        self.assertEqual(choose_known_pair(blob, "pop_bang", "o", "hard")["pair_id"], "b")
        self.assertIsNone(choose_known_pair({"known_pairs": {"pop_bang": pairs[:1]}}, "pop_bang", "o", "hard"))
        self.assertEqual(choose_known_pair(blob, "pop_bang", "o")["pair_id"], "a")


class BurbleWithoutDamosTests(unittest.TestCase):
    def test_burble_without_damos_comes_from_real_burble_versions(self):
        from unittest import mock

        from ols_platform.tuning import generate as G

        asked = []

        def refuse(data, profile, package, contracts, **options):
            asked.append(profile)
            raise G.GenerationRejected("no_similar_original", "Geen voorbeeld.")

        with mock.patch("ols_platform.tuning.pops_damos.damos_of", lambda data, package: None),                 mock.patch.object(G, "_generate", refuse):
            with self.assertRaises(G.GenerationRejected) as ctx:
                G.generate(b"x" * 64, "burble", object(), {})
        self.assertEqual(asked, ["pop_bang#burble"])
        self.assertEqual(ctx.exception.code, "burble_no_damos")
        self.assertIn("burble-versie", ctx.exception.message)
        self.assertEqual(profile_label("pop_bang#burble"), "Pop & Bang (burble)")

    def test_burble_without_damos_only_from_a_pure_burble_version_of_this_software(self):
        # the user, 3 Dec 2026: only files that work well; leave Burble where it cannot be made
        from types import SimpleNamespace
        from unittest import mock

        from ols_platform.tuning import generate as G
        from ols_platform.tuning.ols_versions import pops_only_name

        def made(level, **identity):
            return SimpleNamespace(evidence_level=level, identity=identity)

        self.assertIsNone(G.burble_unproven(made("KNOWN_PAIR", version_name="Burble ON")))
        self.assertIsNone(G.burble_unproven(made("DONOR_TRANSFER", identity_confirmed="software",
                                                 version_name="VW Golf (burble (-15Deg))522350 csnone")))
        self.assertIn("andere software", G.burble_unproven(made("DONOR_TRANSFER", identity_confirmed=None,
                                                                version_name="Burbles")))
        self.assertIn("meer dan alleen pops", G.burble_unproven(made(
            "DONOR_TRANSFER", identity_confirmed="full",
            version_name="728ZHA_ECU_READ_____mod2_27psi___dyno_v2_less burble_25psi v3")))
        self.assertFalse(pops_only_name("stage 1 burble"))
        self.assertTrue(pops_only_name("Pops and Bangs SOFT // 2 Pops and burble"))
        # never a TEST Burble: the wider search is not even tried
        tests = []
        with mock.patch("ols_platform.tuning.pops_damos.damos_of", lambda data, package: None),                 mock.patch.object(G, "_generate", mock.Mock(side_effect=G.GenerationRejected("no_similar_original",
                                                                                              "Geen voorbeeld."))),                 mock.patch("ols_platform.tuning.strength.make_test", lambda *a, **k: tests.append(a)):
            with self.assertRaises(G.GenerationRejected) as ctx:
                G.generate(b"x" * 64, "burble", object(), {}, test=True)
        self.assertEqual((ctx.exception.code, tests), ("burble_no_damos", []))


if __name__ == "__main__":
    unittest.main()
