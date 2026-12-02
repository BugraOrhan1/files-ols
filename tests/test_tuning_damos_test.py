"""TEST by map name: what most real tunes of the same ECU type change, carried over through the damos."""

import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ols_platform.tuning import damos_maps as M  # noqa: E402
from ols_platform.tuning import damos_test as T  # noqa: E402

A2L = """/begin PROJECT P ""
 /begin MODULE M ""
  /begin MOD_COMMON "" BYTE_ORDER MSB_LAST /end MOD_COMMON
  /begin MOD_PAR "" ADDR_EPK 0x1000 EPK "TESTECU_SW1" /end MOD_PAR
  /begin RECORD_LAYOUT RL_W FNC_VALUES 1 UWORD COLUMN_DIR DIRECT /end RECORD_LAYOUT
  /begin RECORD_LAYOUT RL_C NO_AXIS_PTS_X 1 UWORD AXIS_PTS_X 2 UWORD INDEX_INCR DIRECT
    FNC_VALUES 3 UWORD COLUMN_DIR DIRECT /end RECORD_LAYOUT
  /begin COMPU_METHOD CM "" LINEAR "%6.2" "-" COEFFS_LINEAR 0.1 0 /end COMPU_METHOD
  /begin CHARACTERISTIC LDRXN "Maximale Fuellung" CURVE 0x2000 RL_C 0 CM 0 50
    /begin AXIS_DESCR STD_AXIS NMOT CM 4 0 8000 /end AXIS_DESCR
  /end CHARACTERISTIC
  /begin CHARACTERISTIC AGRKL "Abgasrueckfuehrung Kennlinie" VALUE 0x2100 RL_W 0 CM 0 6000 /end CHARACTERISTIC
  /begin CHARACTERISTIC KFZW "Zuendwinkel" VALUE 0x2200 RL_W 0 CM 0 6000 /end CHARACTERISTIC
 /end MODULE
/end PROJECT
"""


def image(axis, values, agr=500, zw=300):
    data = bytearray(0x3000)
    struct.pack_into("<H", data, 0x2000, len(axis))
    struct.pack_into(f"<{len(axis)}H", data, 0x2002, *axis)
    struct.pack_into(f"<{len(values)}H", data, 0x2002 + 2 * len(axis), *values)
    struct.pack_into("<H", data, 0x2100, agr)
    struct.pack_into("<H", data, 0x2200, zw)
    return bytes(data)


class DamosTestTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        path = Path(self.tmp.name) / "t.a2l"
        path.write_text(A2L, encoding="latin-1")
        self.d = M.parse_details(path)

    def tearDown(self):
        self.tmp.cleanup()

    def donor(self, before, after):
        names = {"LDRXN", "AGRKL", "KFZW"}
        out = {"__located__": set(names)}
        for where in M.changed_characteristics(before, after, self.d, 0):
            out[where["name"]] = T._change(before, after, where)
        return out

    def test_blocked_names_and_texts(self):
        for name, text in (("AGRKL", ""), ("DFC_DisblMsk2", ""), ("NMAXD", ""), ("PFltRgn_x", ""),
                           ("X1", "Diagnose Lambdasonde"), ("VMAX_C", ""), ("UDosVlv", "")):
            self.assertTrue(T.blocked(name, text), name)
        for name, text in (("LDRXN", "Maximale Fuellung"), ("KFZW", "Zuendwinkel"), ("KFLDHBN", "Ladedruck")):
            self.assertFalse(T.blocked(name, text), name)

    def test_agreed_change_carried_over_by_name(self):
        target = image([1000, 2000, 3000, 4000], [100, 200, 300, 400])
        same_axis = self.donor(image([1000, 2000, 3000, 4000], [90, 190, 290, 390], agr=500, zw=300),
                               image([1000, 2000, 3000, 4000], [99, 209, 319, 429], agr=0, zw=330))
        other_axis = self.donor(image([2000, 3000, 4000, 5000], [50, 60, 70, 80]),
                                image([2000, 3000, 4000, 5000], [60, 72, 84, 96], agr=0))
        tuned, report = T.carry_over(target, self.d, 0, [same_axis, other_axis])
        where = M.locate(target, "LDRXN", self.d, 0)
        # +10% (same axis) and +20% (read off at this file's axis points): the median, +15%
        self.assertEqual(M.cells(tuned, where), [115, 230, 345, 460])
        self.assertEqual(tuned[0x2100:0x2102], target[0x2100:0x2102])  # EGR: never, even when every donor does it
        self.assertEqual(tuned[0x2200:0x2202], target[0x2200:0x2202])  # one donor only: no agreement
        self.assertEqual([m["name"] for m in report], ["LDRXN"])
        self.assertEqual(report[0]["donors"], 2)

    def test_limit_from_damos(self):
        target = image([1000, 2000, 3000, 4000], [400, 450, 480, 490])
        donors = [self.donor(image([1000, 2000, 3000, 4000], [100, 200, 300, 400]),
                             image([1000, 2000, 3000, 4000], [150, 300, 450, 600])) for _ in range(2)]
        tuned, _report = T.carry_over(target, self.d, 0, donors)
        self.assertEqual(M.cells(tuned, M.locate(target, "LDRXN", self.d, 0)), [500, 500, 500, 500])
        # stock already above the damos limit (seen: a smoke limiter up to 56 mg, damos limit 40): never lowered
        above = image([1000, 2000, 3000, 4000], [400, 450, 520, 560])
        tuned, _report = T.carry_over(above, self.d, 0, donors)
        self.assertEqual(M.cells(tuned, M.locate(above, "LDRXN", self.d, 0)), [500, 500, 520, 560])

    def test_differences_for_values_that_are_not_all_positive(self):
        target = image([1000, 2000, 3000, 4000], [0, 10, 20, 30])
        donors = [self.donor(image([1000, 2000, 3000, 4000], [0, 5, 6, 7]),
                             image([1000, 2000, 3000, 4000], [3, 8, 9, 10])) for _ in range(2)]
        tuned, _report = T.carry_over(target, self.d, 0, donors)
        self.assertEqual(M.cells(tuned, M.locate(target, "LDRXN", self.d, 0)), [3, 13, 23, 33])

    def test_last_try_after_the_wide_search(self):
        from unittest import mock

        from ols_platform.tuning import generate, strength

        refused = generate.GenerationRejected("no_example", "Geen voorbeeld.")
        nothing = generate.GenerationRejected("no_example", "Overzetten: geen voorbeeld.")
        with mock.patch.object(generate, "_generate", side_effect=nothing), \
                mock.patch.object(T, "as_result", return_value="damos-TEST") as by_name:
            self.assertEqual(strength.make_test(b"x", "stage1", None, {}, refused, {}), "damos-TEST")
            by_name.assert_called_once()
        for answer in ({"return_value": None}, {"side_effect": RuntimeError("kapot")}):
            with mock.patch.object(generate, "_generate", side_effect=nothing), \
                    mock.patch.object(T, "as_result", **answer):
                with self.assertRaises(generate.GenerationRejected) as ctx:
                    strength.make_test(b"x", "stage1", None, {}, refused, {})
                self.assertIn("Ook een TEST kan niet", ctx.exception.message)

    def test_only_plain_stage_1_and_2(self):
        self.assertIsNone(T.as_result(b"x", "pop_bang", None, {}, None))
        self.assertIsNone(T.as_result(b"x", "stage1+egr_off", None, {}, None))


if __name__ == "__main__":
    unittest.main()
