"""Combinations joined from separate tunes."""

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ols_platform.tuning import generate as g  # noqa: E402
from ols_platform.tuning.compose import PREVAIL_CELLS, groupings, join, offered, parts_of, settle  # noqa: E402

DATA = bytes(range(64))


def result(output, ready=True, ranges=((0, 64),)):
    return g.GenerationResult(output=output, family_key="X|64", variant_key="v", profile="p", package_id="k",
                              input_sha256="i", output_sha256="o", changes=[], allowed_ranges=list(ranges),
                              identity={"family": "X"}, evidence_level="KNOWN_PAIR",
                              integrity={"ready_for_use": ready, "contract": "x"}, notes=["n"])


def with_bytes(changes):
    out = bytearray(DATA)
    for at, value in changes.items():
        out[at] = value
    return bytes(out)


class ComposeTests(unittest.TestCase):
    def test_only_independent_performance_parts(self):
        self.assertEqual(parts_of("stage1+vmax"), ["stage1", "vmax"])
        for profile in ("stage1", "stage1+dpf_off", "stage1+egr_off+vmax", "stage1+stage2", "stage1+cat_off",
                        "stage1+dtc_off", "vmax+vmax"):
            self.assertEqual(parts_of(profile), [], profile)

    def test_join_keeps_both_and_reports_contradictions(self):
        a, b = with_bytes({4: 99}), with_bytes({20: 77})
        joined, conflicts = join(DATA, [a, b])
        self.assertEqual((joined, conflicts), (with_bytes({4: 99, 20: 77}), []))
        self.assertEqual(join(DATA, [a, a]), (a, []))
        self.assertEqual(join(DATA, [a, with_bytes({4: 98})])[1], [4])
        self.assertEqual(join(DATA, [a, with_bytes({5: 98})])[1], [4])  # other half of the same cell

    def test_combination_is_offered_only_without_an_example(self):
        self.assertEqual(offered(["stage1", "vmax", "stage1+vmax"]), [])
        self.assertIn("stage1+pop_bang+vmax", offered(["stage1", "vmax", "pop_bang"]))
        self.assertEqual(offered(["stage1", "dpf_off"]), [])

    def run_generate(self, answers, profile="stage1+vmax"):
        def single(data, name, package, contracts=None, **_):
            answer = answers[name]
            if isinstance(answer, Exception):
                raise answer
            return answer

        with mock.patch.object(g, "_generate_single", side_effect=single):
            return g.generate(DATA, profile, None)

    def test_joined_when_no_example_exists(self):
        missing = g.GenerationRejected("no_similar_original", "geen")
        out = self.run_generate({"stage1+vmax": missing, "stage1": result(with_bytes({4: 9})),
                                 "vmax": result(with_bytes({20: 8}))})
        self.assertEqual(out.output, with_bytes({4: 9, 20: 8}))
        self.assertEqual(out.evidence_level, "COMBINED")

    def test_example_wins_and_conflicts_or_tuned_input_are_refused(self):
        direct = result(with_bytes({1: 1}))
        self.assertIs(self.run_generate({"stage1+vmax": direct}), direct)
        missing = g.GenerationRejected("no_similar_original", "geen")
        with self.assertRaises(g.GenerationRejected) as ctx:
            self.run_generate({"stage1+vmax": missing, "stage1": result(with_bytes({4: 9})),
                               "vmax": result(with_bytes({4: 8}))})
        self.assertEqual(ctx.exception.code, "combination_conflict")
        with self.assertRaises(g.GenerationRejected) as ctx:
            self.run_generate({"stage1+vmax": g.GenerationRejected("already_tuned", "al")})
        self.assertEqual(ctx.exception.code, "already_tuned")

    def test_a_library_original_is_not_refused_on_another_projects_half_tuned_finding(self):
        half = g.GenerationRejected("partially_tuned", "2 kaart(en) in dit bestand zijn al aangepast. Open het origineel.")
        answers = {"stage1+vmax": half, "stage1": result(with_bytes({4: 9})), "vmax": result(with_bytes({20: 8}))}
        with mock.patch.object(g, "known_versions", return_value=[{"profile": "stage1", "pair_id": "p"}]):
            out = self.run_generate(answers)
        self.assertEqual(out.output, with_bytes({4: 9, 20: 8}))
        self.assertTrue(any("byte voor byte een origineel" in n for n in out.notes))
        # not a library original: the finding stays the answer
        with mock.patch.object(g, "known_versions", return_value=[]):
            with self.assertRaises(g.GenerationRejected) as ctx:
                self.run_generate(answers)
        self.assertEqual(ctx.exception.code, "partially_tuned")
        # fully tuned stays final, also for a library original
        with mock.patch.object(g, "known_versions", return_value=[{"profile": "stage1", "pair_id": "p"}]):
            with self.assertRaises(g.GenerationRejected) as ctx:
                self.run_generate(dict(answers, **{"stage1+vmax": g.GenerationRejected("already_tuned", "al")}))
        self.assertEqual(ctx.exception.code, "already_tuned")

    def test_export_stays_blocked_when_one_part_has_no_checksum_rule(self):
        missing = g.GenerationRejected("no_similar_original", "geen")
        out = self.run_generate({"stage1+vmax": missing, "stage1": result(with_bytes({4: 9})),
                                 "vmax": result(with_bytes({20: 8}), ready=False)})
        self.assertFalse(out.integrity["ready_for_use"])

    def test_groupings_try_examples_of_part_of_the_combination_first(self):
        self.assertEqual(groupings(["stage1", "vmax"]), [["stage1", "vmax"]])
        ways = groupings(["stage1", "pop_bang", "vmax"])
        self.assertIn(["stage1+vmax", "pop_bang"], ways[:3])
        self.assertEqual(ways[-1], ["stage1", "pop_bang", "vmax"])
        self.assertNotIn(["stage1+pop_bang+vmax"], ways)

    def test_example_of_stage_and_vmax_avoids_conflict_of_separate_parts(self):
        # Seen on an Audi MG1CS011: Stage 1 and Vmax alone set the same cell differently,
        # an example of Stage 1 + Vmax exists and Pop & Bang is elsewhere.
        missing = g.GenerationRejected("no_reliable_donor", "geen")
        answers = {"stage1+pop_bang+vmax": missing, "stage1+pop_bang": missing, "pop_bang+vmax": missing,
                   "stage1+vmax": result(with_bytes({4: 9, 10: 3})), "stage1": result(with_bytes({4: 9})),
                   "vmax": result(with_bytes({4: 8})), "pop_bang": result(with_bytes({30: 5}))}
        out = self.run_generate(answers, "stage1+pop_bang+vmax")
        self.assertEqual(out.output, with_bytes({4: 9, 10: 3, 30: 5}))
        self.assertEqual(out.evidence_level, "COMBINED")
        self.assertEqual(out.identity["parts"], ["stage1+vmax", "pop_bang"])

    def test_a_few_cells_set_differently_take_the_pop_and_bang_value(self):
        stage, pops = with_bytes({4: 9, 10: 3, 21: 6}), with_bytes({4: 0xE3, 20: 0xE3, 30: 5})
        joined, left, settled = settle(DATA, [stage, pops], ["stage1", "pop_bang"])
        # cell 4 both, cell 20 (21 by the stage, 20 by the pops): the whole cell as in the pops tune
        self.assertEqual((left, settled), ([], [4, 20]))
        self.assertEqual(joined, with_bytes({4: 0xE3, 10: 3, 20: 0xE3, 30: 5}))
        # Vmax gets no such right; nor do the pops cells when too many contradict
        self.assertEqual(settle(DATA, [stage, pops], ["stage1", "vmax"])[1:], ([4, 20], []))
        big = bytes(range(256))
        cells = range(0, 2 * (PREVAIL_CELLS + 1), 2)
        stage_big, pops_big = bytearray(big), bytearray(big)
        for at in cells:
            stage_big[at], pops_big[at] = 1, 0xE3
        self.assertEqual(settle(big, [bytes(stage_big), bytes(pops_big)], ["stage1", "pop_bang"])[1:],
                         (list(cells), []))
        stage_big[cells[-1]] = big[cells[-1]]  # one fewer: settled
        self.assertEqual(len(settle(big, [bytes(stage_big), bytes(pops_big)], ["stage1", "pop_bang"])[2]),
                         PREVAIL_CELLS)
        # a contradiction between two other pieces is never settled
        vmax = with_bytes({10: 4})
        self.assertEqual(settle(DATA, [stage, vmax, pops], ["stage1", "vmax", "pop_bang"])[2], [])

    def test_stage_and_pops_are_joined_with_the_pops_value_in_a_few_cells(self):
        missing = g.GenerationRejected("no_similar_original", "geen")
        out = self.run_generate({"stage1+pop_bang": missing, "stage1": result(with_bytes({4: 9, 10: 3})),
                                 "pop_bang": result(with_bytes({4: 0xE3}))}, "stage1+pop_bang")
        self.assertEqual(out.output, with_bytes({4: 0xE3, 10: 3}))
        self.assertEqual(out.evidence_level, "COMBINED")
        self.assertTrue(any("Pop & Bang-waarde" in n and "0x4" in n for n in out.notes), out.notes)
        self.assertFalse(any("spreken elkaar niet tegen" in n for n in out.notes))

    def test_conflict_of_separate_parts_is_still_refused_without_a_partial_example(self):
        missing = g.GenerationRejected("no_reliable_donor", "geen")
        answers = {"stage1+pop_bang+vmax": missing, "stage1+pop_bang": missing, "pop_bang+vmax": missing,
                   "stage1+vmax": missing, "stage1": result(with_bytes({4: 9})),
                   "vmax": result(with_bytes({4: 8})), "pop_bang": result(with_bytes({30: 5}))}
        with self.assertRaises(g.GenerationRejected) as ctx:
            self.run_generate(answers, "stage1+pop_bang+vmax")
        self.assertEqual(ctx.exception.code, "combination_conflict")
        answers["pop_bang"] = g.GenerationRejected("no_similar_original", "geen pop")
        with self.assertRaises(g.GenerationRejected) as ctx:
            self.run_generate(answers, "stage1+pop_bang+vmax")
        self.assertEqual(ctx.exception.code, "no_reliable_donor")
        self.assertIn("geen pop", ctx.exception.message)


if __name__ == "__main__":
    unittest.main()
