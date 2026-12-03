"""Placing donor changes: never twice on the same bytes, fixed settings, maps moved within their block."""

import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ols_platform.tuning import transfer as T  # noqa: E402


def rnd_bytes(rnd: random.Random, n: int) -> bytes:
    return bytes(rnd.randrange(256) for _ in range(n))


class FixedValueTests(unittest.TestCase):
    def test_a_fill_is_carried_as_the_same_value_on_the_same_kind_of_table(self):
        orig = bytes([0xF8, 0xF7, 0xF5, 0xED, 0x10, 0x12])
        tuned = bytes([0xEC] * 6)
        ours = bytes([0xFF, 0xF8, 0xF5, 0xED, 0x08, 0x14])  # signed, within 24 of each cell
        self.assertEqual(T._fixed_value(ours, orig, tuned), tuned)
        self.assertIsNone(T._fixed_value(bytes([0x60, 0xF8, 0xF5, 0xED, 0x08, 0x14]), orig, tuned))  # other table
        self.assertIsNone(T._fixed_value(ours, orig, bytes([0xEC, 0xEB, 0xEA, 0xE9, 0xE8, 0xE7])))  # no setting
        part = bytes([0xF8, 0xF7, 0xEC, 0xEC, 0x10, 0x12])  # only the changed cells are set
        self.assertEqual(T._fixed_value(ours, orig, part), bytes([0xFF, 0xF8, 0xEC, 0xEC, 0x08, 0x14]))


class PlacementTests(unittest.TestCase):
    def test_copies_of_one_table_are_each_placed_once(self):
        rnd = random.Random(5)
        table, ctx_a, ctx_b = rnd_bytes(rnd, 32), rnd_bytes(rnd, 48), rnd_bytes(rnd, 48)
        donor = bytearray(rnd_bytes(rnd, 0x4000))
        ours = bytearray(rnd_bytes(rnd, 0x5000))
        for d_at, o_at in ((0x1000, 0x2000), (0x1100, 0x2300), (0x1200, 0x2600)):
            donor[d_at - 48:d_at + 80] = ctx_a + table + ctx_b
            ours[o_at - 48:o_at + 80] = ctx_a + table + ctx_b
        tuned = bytes([0x40] * 32)
        # one unique neighbour gives the shift (+0x1000); the three copies sit at other distances here
        n_orig = rnd_bytes(rnd, 16)
        ours[0x1E00 - 48:0x1E00 + 64] = donor[0xE00 - 48:0xE00] + n_orig + donor[0xE10:0xE40]
        donor[0xE00:0xE10] = n_orig
        edits = [[0xE00, n_orig.hex(), bytes(16).hex(), bytes(donor[0xE00 - 48:0xE00]).hex(), bytes(donor[0xE10:0xE40]).hex()]]
        edits += [[at, table.hex(), tuned.hex(), ctx_a.hex(), ctx_b.hex()] for at in (0x1000, 0x1100, 0x1200)]
        out, placed, missing = T.place_edits(bytes(ours), edits)
        self.assertEqual(sorted(p["start"] for p in placed), [0x1E00, 0x2000, 0x2300, 0x2600])
        self.assertFalse([m for m in missing if not m.get("present")])
        self.assertTrue(all(out[at:at + 32] == tuned for at in (0x2000, 0x2300, 0x2600)))

    def test_a_map_moved_within_its_block_is_found_by_its_surroundings(self):
        rnd = random.Random(9)
        ours = bytearray(rnd_bytes(rnd, 0x8000))
        # a neighbour placed exactly at shift +0x1000
        n_orig, n_before, n_after = rnd_bytes(rnd, 16), rnd_bytes(rnd, 48), rnd_bytes(rnd, 48)
        ours[0x2000 - 48:0x2000 + 64] = n_before + n_orig + n_after
        # the map: its cells are the donor's, but 0x300 further than the neighbour's shift says,
        # and part of the surroundings differ (other calibration around it)
        cells, before, after = bytes([0x10, 0x11]), rnd_bytes(rnd, 48), rnd_bytes(rnd, 48)
        at = 0x1100 + 0x1000 + 0x300
        ours[at - 48:at + 50] = before[:24] + rnd_bytes(rnd, 24) + cells + rnd_bytes(rnd, 8) + after[8:]
        ours[0x1100 + 0x1000:0x1100 + 0x1002] = b"\xff\xff"  # what the neighbour's shift points at: not this map
        edits = [[0x1000, n_orig.hex(), bytes(16).hex(), n_before.hex(), n_after.hex()],
                 [0x1100, cells.hex(), bytes([0x20, 0x22]).hex(), before.hex(), after.hex()]]
        out, placed, missing = T.place_edits(bytes(ours), edits)
        where = {p["donor_start"]: (p["start"], p["how"]) for p in placed}
        self.assertEqual(where[0x1100], (at, "verschoven"))
        self.assertEqual(out[at:at + 2], bytes([0x20, 0x22]))
        self.assertFalse(missing)

        # emission-off tunes are never made better: no map found by voting for them
        out, placed, missing = T.place_edits(bytes(ours), edits, wider=False)
        self.assertNotIn(0x1100, {p["donor_start"] for p in placed})
        self.assertEqual(out[at:at + 2], cells)

    def test_emission_off_profiles_get_no_fixed_value_and_no_attestation(self):
        import inspect
        source = inspect.getsource(T.transfer)
        lines = source.splitlines()
        self.assertIn("wider=uses_map_knowledge(profile)", source)
        calls = [i for i, line in enumerate(lines) if "stock_attested(" in line or "stock_against_donor(" in line]
        self.assertEqual(len(calls), 4)
        for i in calls:  # every attestation sits under a condition that excludes emission-off tunes
            indent = len(lines[i]) - len(lines[i].lstrip())
            guard = next(line for line in reversed(lines[:i]) if line.strip().startswith(("if ", "elif "))
                         and len(line) - len(line.lstrip()) < indent)
            self.assertIn("uses_map_knowledge(profile)", guard)


if __name__ == "__main__":
    unittest.main()
