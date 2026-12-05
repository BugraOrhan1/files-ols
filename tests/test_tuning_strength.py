"""Pop & Bang softer/harder, and TEST tunes for tunings the library cannot prove."""

import struct
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ols_platform.tuning import generate as g  # noqa: E402
from ols_platform.tuning.app import test_choices  # noqa: E402
from ols_platform.tuning.strength import pop_factor, scale  # noqa: E402

TABLE = 0x40
STOCK = [1000 + 10 * i for i in range(8)]


def image(values=STOCK, switch=0, scalar=500, big=False) -> bytes:
    data = bytearray(256)
    struct.pack_into((">" if big else "<") + "8H", data, TABLE, *values)
    data[0x10] = switch
    struct.pack_into("<H", data, 0xA0, scalar)
    return bytes(data)


def cells(data: bytes, big=False) -> list[int]:
    return list(struct.unpack_from((">" if big else "<") + "8H", data, TABLE))


ORIGINAL = image()
TUNED = image([v + 100 for v in STOCK], switch=1, scalar=900)


def result(output, profile="pop_bang"):
    return g.GenerationResult(output=output, family_key="X|256", variant_key="v", profile=profile, package_id="k",
                              input_sha256="i", output_sha256="o", changes=[],
                              allowed_ranges=[(0x10, 0x11), (TABLE, TABLE + 16), (0xA0, 0xA2)],
                              identity={"family": "X"}, evidence_level="DONOR_TRANSFER",
                              integrity={"ready_for_use": True, "contract": "x"}, notes=["n"])


class ScaleTests(unittest.TestCase):
    def test_tables_scale_switches_and_single_values_stay(self):
        softer, stats = scale(ORIGINAL, TUNED, 0.6)
        self.assertEqual(cells(softer), [v + 60 for v in STOCK])
        harder, _ = scale(ORIGINAL, TUNED, 1.3)
        self.assertEqual(cells(harder), [v + 130 for v in STOCK])
        for out in (softer, harder):
            self.assertEqual(out[0x10], 1)  # the switch stays on
            self.assertEqual(struct.unpack_from("<H", out, 0xA0)[0], 900)  # a single value (limiter) stays
        self.assertEqual((stats["tables"], stats["cells"], stats["ranges"]), (1, 8, [(TABLE, TABLE + 16)]))

    def test_byte_order_of_the_table_is_used(self):
        original = image(big=True)
        tuned = image([v + 100 for v in STOCK], big=True)
        out, _ = scale(original, tuned, 0.5)
        self.assertEqual(cells(out, big=True), [v + 50 for v in STOCK])

    def test_maximum_values_and_sign_flips_are_kept(self):
        tuned = image([0xFFFF] + [v + 100 for v in STOCK[1:]])
        out, stats = scale(ORIGINAL, tuned, 1.3)
        self.assertEqual(cells(out)[0], 0xFFFF)
        self.assertEqual(stats["kept_cells"], 1)
        out, _ = scale(ORIGINAL, image([v + 32000 for v in STOCK]), 1.3)
        self.assertEqual(cells(out), [v + 32000 for v in STOCK])  # too large a step: not a scalable change


class GenerateTests(unittest.TestCase):
    def run_generate(self, answers, profile="pop_bang", **kw):
        calls = []

        def single(data, name, package, contracts=None, **options):
            calls.append(options)
            answer = answers[len(calls) - 1]
            if isinstance(answer, Exception):
                raise answer
            return answer

        with mock.patch.object(g, "_generate_single", side_effect=single):
            return g.generate(ORIGINAL, profile, None, **kw), calls

    def test_softer_and_harder_pops(self):
        out, _ = self.run_generate([result(TUNED)], strength=pop_factor(-2))
        self.assertEqual(cells(out.output), [v + 70 for v in STOCK])
        self.assertEqual(out.identity["strength"], 0.7)
        self.assertTrue(any("sterkte 70%" in n and "30% minder" in n for n in out.notes))
        out, _ = self.run_generate([result(TUNED)], strength=pop_factor(2))
        self.assertEqual(cells(out.output), [v + 130 for v in STOCK])
        self.assertTrue(any("niet bewezen" in n for n in out.notes))
        out, _ = self.run_generate([result(TUNED)], strength=1.0)
        self.assertEqual(out.output, TUNED)  # 100 %: the real tune itself

    def test_every_press_is_one_step_within_limits(self):
        self.assertEqual([pop_factor(n) for n in (-9, -5, -1, 0, 1, 2, 6, 7, 20)],
                         [0.25, 0.25, 0.85, 1.0, 1.15, 1.3, 1.9, 2.0, 2.0])
        with self.assertRaises(ValueError):
            self.run_generate([result(TUNED)], strength=3.0)

    def test_strength_only_for_pop_bang_alone(self):
        for profile in ("stage1", "stage1+pop_bang"):
            with self.assertRaises(g.GenerationRejected) as ctx:
                self.run_generate([result(TUNED, profile)], profile=profile, strength=1.3)
            self.assertEqual(ctx.exception.code, "strength_not_available")

    def test_test_tune_is_a_wider_search_and_labelled(self):
        refused = g.GenerationRejected("no_similar_original", "geen voorbeeld")
        out, calls = self.run_generate([refused, result(TUNED)], test=True,
                                       min_similarity=0.7, min_coverage=1.0, family_floor={"X|256": 0.9})
        self.assertEqual(out.evidence_level, "TEST")
        self.assertTrue(out.notes[0].startswith("TEST, NIET BEWEZEN"))
        self.assertEqual((calls[1]["min_similarity"], calls[1]["min_coverage"], calls[1]["family_floor"]),
                         (0.3, 0.9, None))

    def test_no_test_without_asking_for_emission_tunes_or_for_tuned_files(self):
        refused = g.GenerationRejected("no_similar_original", "geen voorbeeld")
        with self.assertRaises(g.GenerationRejected):
            self.run_generate([refused, result(TUNED)])  # not asked
        for profile, error in (("dpf_off", refused), ("pop_bang", g.GenerationRejected("already_tuned", "al"))):
            with self.assertRaises(g.GenerationRejected) as ctx:
                _out, calls = self.run_generate([error, result(TUNED)], profile=profile, test=True)
            self.assertEqual(ctx.exception.code, "unsupported_function" if profile == "dpf_off" else error.code)

    def test_contradicted_test_is_refused(self):
        refused = g.GenerationRejected("no_similar_original", "geen voorbeeld")
        doubtful = result(TUNED)
        doubtful.notes = ["WAARSCHUWING: 3 andere voorbeelden spreken deze tune deels tegen."]
        with self.assertRaises(g.GenerationRejected) as ctx:
            self.run_generate([refused, doubtful], test=True)
        self.assertIn("spreken deze tune deels tegen", ctx.exception.message)

    def test_refused_test_says_why(self):
        refused = g.GenerationRejected("layout_mismatch", "Andere kaartindeling.")
        wide = g.GenerationRejected("no_similar_original", "Andere kaartindeling. Overzetten: Geen voorbeeld.")
        with self.assertRaises(g.GenerationRejected) as ctx:
            self.run_generate([refused, wide], profile="stage2", test=True)
        self.assertEqual(ctx.exception.code, "layout_mismatch")
        self.assertIn("Ook een TEST kan niet", ctx.exception.message)
        self.assertTrue(ctx.exception.message.endswith("Geen voorbeeld."))


class ChoiceTests(unittest.TestCase):
    def test_test_choices(self):
        choices = test_choices(["stage1", "pop_bang", "dpf_off"])
        self.assertEqual(choices[0], "stage2")
        self.assertNotIn("pop_bang", choices)
        self.assertIn("launch_control", choices)
        self.assertFalse({"dpf_off", "egr_off", "cat_off"} & set(choices))
        self.assertEqual(test_choices(["pop_bang"])[:2], ["stage1", "stage2"])
        self.assertEqual(test_choices([])[:3], ["stage1", "stage2", "pop_bang"])  # nothing of this car

    def test_unknown_file_gets_test_choices_but_unreadable_input_does_not(self):
        from ols_platform.tuning.app import unknown_file_choices

        self.assertIn("stage1", unknown_file_choices(g.GenerationRejected("ecu_not_recognized", "onbekend")))
        self.assertEqual(unknown_file_choices(g.GenerationRejected("input_encrypted", "versleuteld")), [])


if __name__ == "__main__":
    unittest.main()
