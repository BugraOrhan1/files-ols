"""A separate tuning derived from a combination that holds its base version unchanged."""

import unittest

from ols_platform.tuning import derive as D
from ols_platform.tuning.ols_versions import classify_profile

STOCK = bytes(4096)


def with_cells(image: bytes, cells: dict[int, bytes]) -> bytes:
    out = bytearray(image)
    for at, value in cells.items():
        out[at:at + len(value)] = value
    return bytes(out)


STAGE = {100 + 2 * i: b"\x11\x22" for i in range(40)}
VMAX = {900: b"\xFF\xFF", 902: b"\x7F\xFF"}


class DeriveTests(unittest.TestCase):
    def test_what_the_combination_sets_on_top_of_its_base_is_the_separate_tuning(self):
        base, combo = with_cells(STOCK, STAGE), with_cells(STOCK, {**STAGE, **VMAX})
        tuned, how = D.separate(STOCK, base, combo, "vmax")
        self.assertEqual(tuned, with_cells(STOCK, VMAX))
        self.assertIn("4 bytes", how)

    def test_each_version_has_its_own_checksum_field(self):
        base = with_cells(STOCK, {**STAGE, 2000: b"\xAA\xAA\xAA\xAA"})
        combo = with_cells(STOCK, {**STAGE, **VMAX, 2000: b"\xBB\xBB\xBB\xBB"})
        tuned, _how = D.separate(STOCK, base, combo, "vmax")
        self.assertEqual(tuned, with_cells(STOCK, VMAX))  # the field both set differently is left original

    def test_not_derived_when_the_base_is_not_in_the_combination_or_the_rest_is_too_large(self):
        base = with_cells(STOCK, STAGE)
        other_stage = with_cells(STOCK, {**{at: b"\x33\x44" for at in STAGE}, **VMAX})
        self.assertIsNone(D.separate(STOCK, base, other_stage, "vmax")[0])
        much = with_cells(STOCK, {**STAGE, **{1000 + 2 * i: b"\x01\x01" for i in range(60)}})
        self.assertIsNone(D.separate(STOCK, base, much, "vmax")[0])       # 120 bytes is no speed limiter
        self.assertIsNotNone(D.separate(STOCK, base, much, "pop_bang")[0])
        self.assertIsNone(D.separate(STOCK, base, base, "vmax")[0])       # nothing on top

    def test_candidates_only_for_parts_missing_on_their_own_never_pops_on_a_diesel(self):
        def row(profile, name, project="p1", family="MED17.5|2097152"):
            return {"pair_id": name, "project": project, "profile": profile, "name": name, "family_key": family}

        rows = [row("stage1", "Stage 1", "p2"), row("stage1", "Stage 1 b"), row("stage1+vmax", "Stage 1 + Vmax"),
                row("stage1+pop_bang", "Stage 1 pops")]

        def diesel(key):
            return key.startswith("EDC")

        found = D.candidates(rows, diesel)
        self.assertEqual([(part, combo["name"], [b["name"] for b in bases]) for part, combo, bases in found],
                         [("vmax", "Stage 1 + Vmax", ["Stage 1 b", "Stage 1"]),      # same project first
                          ("pop_bang", "Stage 1 pops", ["Stage 1 b", "Stage 1"])])
        self.assertEqual(D.candidates(rows + [row("vmax", "Vmax"), row("pop_bang", "Pops")], diesel), [])
        on_diesel = [dict(r, family_key="EDC17C46|2097152") for r in rows]
        self.assertEqual([part for part, _c, _b in D.candidates(on_diesel, diesel)], ["vmax"])
        self.assertEqual(D.candidates([row("stage1+dpf_off", "x"), row("stage1", "y")], diesel), [])  # no emission
        # a combination that also switches something off is never taken apart
        for extra in ("cat_off", "dpf_off", "dtc_off", "hardcut", "other"):
            mixed = [row(f"stage1+{extra}+vmax", "combo"), row(f"stage1+{extra}", "base")]
            self.assertEqual(D.candidates(mixed, diesel), [], extra)

    def test_attempt_is_retried_when_bases_change_even_if_count_is_equal(self):
        combination = {"pair_id": "combo"}
        first = [{"pair_id": "base-a"}, {"pair_id": "base-b"}]
        second = [{"pair_id": "base-a"}, {"pair_id": "base-c"}]
        self.assertEqual(D.attempt_key("vmax", combination, first), D.attempt_key("vmax", combination, first))
        self.assertNotEqual(D.attempt_key("vmax", combination, first), D.attempt_key("vmax", combination, second))
        self.assertNotEqual(D.attempt_key("vmax", combination, first), D.attempt_key("pop_bang", combination, first))

    def test_a_derived_name_keeps_its_tuning(self):
        name = D.derived_name("vmax", "Stage 1 + Vmax 300 km/h", "Stage 1")
        self.assertEqual(classify_profile(name), "vmax")
        self.assertEqual(D.part_of_name(name), "vmax")
        self.assertIsNone(D.part_of_name("Stage 1 + Vmax"))
        self.assertEqual(classify_profile("Stage 1 + Vmax"), "stage1+vmax")


if __name__ == "__main__":
    unittest.main()
