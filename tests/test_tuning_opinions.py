"""Other donors as a second opinion on a transferred tune."""

import struct
import unittest
from unittest import mock

from ols_platform.tuning import transfer as tr

ORIGINAL = struct.pack("<8H", *[1000 + 40 * i for i in range(8)])
UP = struct.pack("<8H", *[1200 + 40 * i for i in range(8)])
DOWN = struct.pack("<8H", *[800 + 40 * i for i in range(8)])
UP_B = struct.pack("<8H", *[1150 + 40 * i for i in range(8)])     # another tuner, the same way
UP_C = struct.pack("<8H", *[1260 + 40 * i for i in range(8)])
DOWN_B = struct.pack("<8H", *[850 + 40 * i for i in range(8)])
DOWN_C = struct.pack("<8H", *[760 + 40 * i for i in range(8)])


def run(outputs, similarities=None):
    similarities = similarities or [0.99] * len(outputs)
    answers = [{"status": "ok", "output": o, "donor": {"original_sha256": f"d{i}", "similarity": s}}
               for i, (o, s) in enumerate(zip(outputs, similarities))] + [{"status": "failed"}] * 9
    mine = {"output": UP, "donor": {"original_sha256": "me", "similarity": 1.0}}
    with mock.patch.object(tr, "transfer", side_effect=answers) as called:
        chosen, result = tr.with_second_opinions(ORIGINAL, "stage1", None, mine)
    return dict(result, chosen=chosen), called


class MissingMapTests(unittest.TestCase):
    """Cells every other tune changes and the chosen one leaves alone."""

    def test_reported_only_when_every_other_tune_agrees(self):
        original = bytes(512)
        full = bytes([1]) * 256 + bytes(256)
        light = bytes([1]) * 64 + bytes(448)
        found = tr.untouched_by_chosen(original, [light, full, full, full], 0)
        self.assertEqual(found, [(64, 256)])
        self.assertEqual(tr.untouched_by_chosen(original, [light, full, full, light], 0), [])  # one agrees with me
        self.assertEqual(tr.untouched_by_chosen(original, [light, full, full], 0), [])  # too few opinions
        self.assertEqual(tr.untouched_by_chosen(original, [full, full, full, full], 0), [])


class OutlierTests(unittest.TestCase):
    """A tune that goes much further than every other tuner of the same software."""

    BASE = struct.pack("<128H", *[1000 + i for i in range(128)])

    def tune(self, up):
        return struct.pack("<128H", *[1000 + i + up for i in range(128)])

    def test_cells_beyond_the_strongest_other_tune(self):
        found = tr.against_others(self.BASE, [self.tune(u) for u in (100, 110, 120, 400)])
        self.assertEqual([f["over"] for f in found], [0, 0, 0, 128])
        self.assertEqual(found[3]["at"][:2], [0, 2])
        self.assertLess(found[1]["distance"], found[3]["distance"])
        self.assertIsNone(tr.against_others(self.BASE, [self.tune(100), self.tune(400)]))  # too few to compare

    def choose(self, profile, ups, others=1.0, **donor):
        answers = [{"status": "ok", "output": self.tune(u),
                    "donor": {"original_sha256": f"d{i}", "similarity": others}}
                   for i, u in enumerate(ups[1:])] + [{"status": "failed"}] * 9
        mine = {"output": self.tune(ups[0]), "donor": dict({"original_sha256": "me", "similarity": 1.0}, **donor)}
        with mock.patch.object(tr, "transfer", side_effect=answers):
            return tr.with_second_opinions(self.BASE, profile, None, mine)

    def test_the_outlier_is_not_chosen_for_a_stage(self):
        chosen, opinion = self.choose("stage1", (400, 100, 110, 120))
        self.assertEqual((chosen["output"], opinion["over_cells"]), (self.tune(110), 0))
        chosen, _opinion = self.choose("pop_bang", (400, 100, 110, 120))
        self.assertEqual(chosen["output"], self.tune(400))  # measured on stages only

    def test_other_software_never_replaces_exactly_this_software(self):
        chosen, opinion = self.choose("stage1", (400, 100, 110, 120), others=0.99)
        self.assertEqual((chosen["output"], opinion["over_cells"]), (self.tune(400), 128))  # kept, and reported

    def test_what_drove_on_this_car_stays_and_is_still_reported(self):
        chosen, opinion = self.choose("stage1", (400, 100, 110, 120), car_proven="reed goed")
        self.assertEqual((chosen["output"], opinion["over_cells"]), (self.tune(400), 128))


class TowardTests(unittest.TestCase):
    """Values already on the tuned side mean the file is probably tuned."""

    def count(self, data):
        edits = [[0, ORIGINAL.hex(), UP.hex()]]
        placed = [{"how": "omgerekend", "start": 0, "end": 16, "donor_start": 0}]
        return tr.moved_toward_tune(data, edits, placed)

    def test_values_on_the_tuned_side(self):
        other_tuner = struct.pack("<8H", *[1100 + 40 * i for i in range(8)])
        self.assertEqual(self.count(other_tuner), (8, 8))

    def test_stock_values_differ_both_ways_or_the_other_way(self):
        mixed = struct.pack("<8H", *[1000 + 40 * i + (30 if i % 2 else -30) for i in range(8)])
        cells, toward = self.count(mixed)
        self.assertLess(toward, tr.TOWARD_SHARE * cells)
        self.assertEqual(self.count(ORIGINAL), (0, 0))

    def test_a_small_shift_is_a_stock_variant(self):
        slightly = struct.pack("<8H", *[1030 + 40 * i for i in range(8)])
        self.assertEqual(self.count(slightly), (8, 0))

    def test_one_tuned_map_among_stock_ones(self):
        tuned_map = struct.pack("<8H", *[1100 + 40 * i for i in range(8)])
        stock_map = struct.pack("<8H", *[900 + 40 * i for i in range(8)])
        edits = [[16 * k, ORIGINAL.hex(), UP.hex()] for k in range(4)]
        placed = [{"how": "omgerekend", "start": 16 * k, "end": 16 * k + 16, "donor_start": 16 * k} for k in range(4)]
        data = tuned_map + stock_map * 3
        cells, toward = tr.moved_toward_tune(data, edits, placed)
        self.assertLess(toward, tr.TOWARD_SHARE * cells)  # lost in the total ...
        self.assertEqual(tr.one_map_moved(data, edits, placed), (8, 8))  # ... not on its own
        self.assertEqual(tr.one_map_moved(stock_map * 4, edits, placed), (0, 0))

    def test_rows_of_one_map_are_judged_together(self):
        edits = [[40 * k, ORIGINAL[:6].hex(), UP[:6].hex()] for k in range(3)]
        tuned_rows = b"".join(struct.pack("<3H", 1100, 1140, 1180) + bytes(34) for _ in range(3))
        placed = [{"how": "omgerekend", "start": 40 * k, "end": 40 * k + 6, "donor_start": 40 * k} for k in range(3)]
        self.assertEqual(tr.one_map_moved(tuned_rows * 2, edits + [[120 + e[0], *e[1:]] for e in edits], placed + [
            dict(p, start=120 + p["start"], end=120 + p["end"], donor_start=120 + p["donor_start"]) for p in placed])[0], 18)
        far = [[400 * k, *e[1:]] for k, e in enumerate(edits)]
        apart = [dict(p, start=400 * k, end=400 * k + 6, donor_start=400 * k) for k, p in enumerate(placed)]
        data = b"".join(struct.pack("<3H", 1100, 1140, 1180) + bytes(394) for _ in range(3))
        self.assertEqual(tr.one_map_moved(data, far, apart), (0, 0))

    def test_a_whole_map_a_little_higher_is_a_hint(self):
        edits = [[16 * k, ORIGINAL.hex(), UP.hex()] for k in range(4)]
        placed = [{"how": "omgerekend", "start": 16 * k, "end": 16 * k + 16, "donor_start": 16 * k} for k in range(4)]
        higher = struct.pack("<8H", *[1030 + 40 * i for i in range(8)]) * 4
        mixed = struct.pack("<8H", *[1000 + 40 * i + (30 if i % 2 else -30) for i in range(8)]) * 4
        self.assertTrue(tr.hint_of_tune(higher, edits, placed))
        self.assertFalse(tr.hint_of_tune(mixed, edits, placed))
        self.assertFalse(tr.hint_of_tune(ORIGINAL * 4, edits, placed))

    def test_transfer_refuses_on_one_row_below_the_group_size(self):
        """8 to 11 cells in one row are enough; only a group of rows needs ONE_MAP_CELLS."""
        self.assertLess(tr.TOWARD_CELLS, tr.ONE_MAP_CELLS)
        stock = struct.pack("<8H", *[900 + 40 * i for i in range(8)])
        data = struct.pack("<8H", *[1100 + 40 * i for i in range(8)]) + stock * 3
        pair = {"edits": [[16 * k, ORIGINAL.hex(), UP.hex()] for k in range(4)], "tuned_version_name": "Stage 1"}
        placed = [{"how": "omgerekend", "start": 16 * k, "end": 16 * k + 16, "donor_start": 16 * k} for k in range(4)]
        donor = {"original_sha256": "d", "variant_id": "v", "similarity": 0.99}
        with mock.patch.object(tr, "rank_donors", return_value=[donor]),                 mock.patch.object(tr, "choose_known_pair", return_value=pair),                 mock.patch.object(tr, "tuned_presence", return_value=(0.0, 0)),                 mock.patch.object(tr, "place_edits", return_value=(bytearray(data), placed, [])):
            package = mock.Mock(path=None)
            outcome = tr.transfer(data, "stage1", package)
        self.assertEqual(outcome.get("code"), "possibly_tuned")

    def test_a_lower_share_on_the_tuned_side_is_a_tune_only_against_the_same_software(self):
        """25 of 32 cells on the tuned side: below TOWARD_SHARE, above TOWARD_SHARE_SAME."""

        def row(on_the_way):
            return struct.pack("<8H", *[1000 + 40 * i + (100 if i < on_the_way else -30) for i in range(8)])

        data = row(7) + row(6) * 3
        pair = {"edits": [[16 * k, ORIGINAL.hex(), UP.hex()] for k in range(4)], "tuned_version_name": "Stage 1"}
        placed = [{"how": "omgerekend", "start": 16 * k, "end": 16 * k + 16, "donor_start": 16 * k} for k in range(4)]
        cells, toward = tr.moved_toward_tune(data, pair["edits"], placed)
        self.assertTrue(tr.TOWARD_SHARE_SAME * cells <= toward < tr.TOWARD_SHARE * cells)
        self.assertEqual(tr.one_map_moved(data, pair["edits"], placed), (0, 0))

        def outcome(donor):
            with mock.patch.object(tr, "rank_donors", return_value=[donor]), \
                    mock.patch.object(tr, "choose_known_pair", return_value=pair), \
                    mock.patch.object(tr, "tuned_presence", return_value=(0.0, 0)), \
                    mock.patch.object(tr, "store_root_of", return_value=None), \
                    mock.patch.object(tr, "place_edits", return_value=(bytearray(data), placed, [])):
                return tr.transfer(data, "stage1", mock.Mock(path=None), min_coverage=0.0)

        same = {"original_sha256": "d", "variant_id": "v", "similarity": 0.98}
        self.assertEqual(outcome(same).get("code"), "possibly_tuned")
        # another software (same places only 60 % alike): its stock values may lie that way
        other = dict(same, same_offset_similarity=0.6)
        self.assertEqual(outcome(other)["status"], "ok")

    def test_a_later_alarm_after_a_clean_donor_is_a_suspicion(self):
        stock = struct.pack("<8H", *[1000 + 40 * i + (30 if i % 2 else -30) for i in range(8)])
        raised = struct.pack("<8H", *[1100 + 40 * i for i in range(8)])
        clean_pair = {"edits": [[0, ORIGINAL.hex(), UP.hex()]], "tuned_version_name": "Stage 1"}
        other_pair = {"edits": [[16, ORIGINAL.hex(), UP.hex()]], "tuned_version_name": "Stage 1"}
        data = stock + raised
        donors = [{"original_sha256": "a", "variant_id": "a", "similarity": 0.99},
                  {"original_sha256": "b", "variant_id": "b", "similarity": 0.98}]
        placements = {"a": (bytearray(data), [{"how": "omgerekend", "start": 0, "end": 16, "donor_start": 0}],
                            [{"start": 40, "length": 2}]),
                      "b": (bytearray(data), [{"how": "omgerekend", "start": 16, "end": 32, "donor_start": 16}], [])}
        pairs = {"a": clean_pair, "b": other_pair}
        with mock.patch.object(tr, "rank_donors", return_value=donors),                 mock.patch.object(tr, "_prefer_closest_values", side_effect=lambda d, p, k, ds: ds),                 mock.patch.object(tr, "choose_known_pair", side_effect=lambda blob, p, sha: pairs[sha]),                 mock.patch.object(tr, "tuned_presence", return_value=(0.0, 0)),                 mock.patch.object(tr, "place_edits", side_effect=lambda d, e, **k: placements["a" if e[0][0] == 0 else "b"]),                 mock.patch.object(tr, "store_root_of", return_value=None),                 mock.patch.object(tr, "too_small_for_stage", return_value=False),                 mock.patch.object(tr, "uses_map_knowledge", return_value=False):
            package = mock.Mock(path=None)  # the one 8-cell map stands for a whole stage here
            package.load_variant.side_effect = lambda vid: vid
            outcome = tr.transfer(data, "stage1", package)
        # donor a saw no tune but could not place everything; b's alarm is reported as a suspicion
        self.assertEqual(outcome["code"], "possibly_tuned")
        self.assertIn("mogelijk", outcome["reason"])

    def test_identical_bytes_are_not_counted(self):
        placed = [{"how": "zelfde plek", "start": 0, "end": 16, "donor_start": 0}]
        self.assertEqual(tr.moved_toward_tune(UP, [[0, ORIGINAL.hex(), UP.hex()]], placed), (0, 0))


class OpinionTests(unittest.TestCase):
    def test_agreeing_donors(self):
        result, called = run([UP_B, UP_C])
        self.assertEqual((result["opinions"], result["agreement"], result["contradicted"]), (2, 1.0, False))
        self.assertEqual(called.call_args_list[1].kwargs["skip"], {"me", "d0"})

    def test_contradiction_needs_two_opinions(self):
        self.assertTrue(run([UP_B, DOWN, DOWN_B, DOWN_C])[0]["contradicted"])
        self.assertFalse(run([DOWN])[0]["contradicted"])

    def test_the_tune_the_others_agree_with_is_used(self):
        result, _ = run([DOWN, DOWN_B], [1.0] * 2)  # mine is the odd one out
        self.assertIn(result["chosen"]["output"], (DOWN, DOWN_B))
        self.assertTrue(result["replaced_first"])
        result, _ = run([UP_B, DOWN])
        self.assertIn(result["chosen"]["donor"]["original_sha256"], ("me", "d0"))  # one of the two that agree
        result, _ = run([DOWN])  # two tunes: no majority, the most similar one stays
        self.assertEqual(result["chosen"]["donor"]["original_sha256"], "me")

    def test_the_same_tune_stored_twice_is_no_opinion(self):
        """BMW G20, 5 Dec 2026: a faulty tune and its copy in another database outvoted the sound one."""
        result, called = run([UP, UP])  # both are my own tune again
        self.assertEqual((result["opinions"], result["copies"], result["compared"]), (0, 2, 1))
        result, called = run([DOWN, DOWN, DOWN])  # one other tune, stored three times: no majority against mine
        self.assertEqual(result["chosen"]["donor"]["original_sha256"], "me")
        self.assertEqual((result["opinions"], result["copies"]), (1, 2))
        self.assertEqual(called.call_args_list[2].kwargs["skip"], {"me", "d0", "d1"})  # a copy is not asked again
        self.assertTrue(tr.same_tune(ORIGINAL, UP, UP))
        self.assertFalse(tr.same_tune(ORIGINAL, UP, UP_B))
        self.assertFalse(tr.same_tune(ORIGINAL, UP, ORIGINAL))

    def test_much_less_similar_donors_are_not_asked(self):
        self.assertEqual(run([DOWN, DOWN_B], [0.80, 0.80])[0]["opinions"], 0)

    def test_nothing_in_common_is_no_opinion(self):
        self.assertIsNone(run([ORIGINAL, ORIGINAL])[0]["agreement"])


if __name__ == "__main__":
    unittest.main()
