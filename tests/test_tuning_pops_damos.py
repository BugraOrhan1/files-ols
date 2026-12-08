"""Pops checked with the damos, and Burble (ignition no later than -15°)."""

import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ols_platform.tuning import damos_maps as M  # noqa: E402
from ols_platform.tuning import pops_damos as P  # noqa: E402
from ols_platform.tuning.generate import GenerationRejected  # noqa: E402

A2L = """/begin PROJECT P ""
 /begin MODULE M ""
  /begin MOD_COMMON "" BYTE_ORDER MSB_LAST /end MOD_COMMON
  /begin MOD_PAR "" ADDR_EPK 0x1000 EPK "TESTECU_SW1" /end MOD_PAR
  /begin RECORD_LAYOUT RL_W FNC_VALUES 1 SWORD COLUMN_DIR DIRECT /end RECORD_LAYOUT
  /begin RECORD_LAYOUT RL_U FNC_VALUES 1 UWORD COLUMN_DIR DIRECT /end RECORD_LAYOUT
  /begin COMPU_METHOD CM_ZW "" LINEAR "%6.2" "Grad KW" COEFFS_LINEAR 0.75 0 /end COMPU_METHOD
  /begin COMPU_METHOD CM_N "" LINEAR "%6.0" "1/min" COEFFS_LINEAR 1 0 /end COMPU_METHOD
  /begin CHARACTERISTIC KFZW "Zuendwinkelkennfeld" CURVE 0x2000 RL_W 0 CM_ZW -50 60
    /begin AXIS_DESCR FIX_AXIS NO_INPUT_QUANTITY CM_N 4 0 8000 FIX_AXIS_PAR 0 1 4 /end AXIS_DESCR
  /end CHARACTERISTIC
  /begin CHARACTERISTIC NMAX "Maximaldrehzahl" VALUE 0x2100 RL_U 0 CM_N 0 9000 /end CHARACTERISTIC
  /begin CHARACTERISTIC TVSA "Verzoegerung Schubabschalten" VALUE 0x2200 RL_U 0 CM_N 0 9000 /end CHARACTERISTIC
 /end MODULE
/end PROJECT
"""


def image(zw, nmax=6500, tvsa=0):
    data = bytearray(0x3000)
    struct.pack_into(f"<{len(zw)}h", data, 0x2000, *[round(v / 0.75) for v in zw])
    struct.pack_into("<H", data, 0x2100, nmax)
    struct.pack_into("<H", data, 0x2200, tvsa)
    return bytes(data)


class Result:
    def __init__(self, output):
        self.output, self.notes, self.identity, self.profile = output, [], {}, "pop_bang"


class PopsDamosTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        path = Path(self.tmp.name) / "t.a2l"
        path.write_text(A2L, encoding="latin-1")
        self.found = (M.parse_details(path), 0, "TESTECU_SW1")

    def tearDown(self):
        self.tmp.cleanup()

    def test_pops_without_rev_limiter(self):
        stock = image([10, 5, -7.5, 20])
        pops = image([10, -30, -40, 20], nmax=7200, tvsa=2)
        cleaned = P.clean_pops(stock, Result(pops), None, self.found)
        self.assertEqual(cleaned.output, image([10, -30, -40, 20], nmax=6500, tvsa=2))
        self.assertIn("NMAX", cleaned.notes[-1])
        with self.assertRaises(GenerationRejected):  # a 'pops' tune that only raises the limiter
            P.clean_pops(stock, Result(image([10, 5, -7.5, 20], nmax=7200)), None, self.found)

    def test_burble_stops_at_minus_15(self):
        stock = image([10, 5, -20, 20])
        pops = image([10, -30, -40, 20], tvsa=2)
        made = P.burble(stock, Result(pops), None, found=self.found)
        # later than -15 only where the pops made it so; a stock value already later (-20) stays
        self.assertEqual(made.output, image([10, -15, -20, 20], tvsa=2))
        self.assertEqual(made.profile, "burble")
        self.assertIn("-15", made.notes[-1])

    def test_no_burble_without_damos_or_when_the_same(self):
        stock = image([10, 5, -7.5, 20])
        with self.assertRaises(GenerationRejected) as ctx:
            P.burble(stock, Result(image([10, -10, -12, 20])), None, found=self.found)
        self.assertEqual(ctx.exception.code, "burble_same_as_pops")
        with self.assertRaises(GenerationRejected) as ctx:
            P.burble(stock, Result(image([10, -30, -40, 20])), object(), found=None)
        self.assertEqual(ctx.exception.code, "burble_no_damos")

    def test_own_ignition_limit_keeps_the_pops_name(self):
        stock = image([10, 5, -20, 20])
        pops = image([10, -30, -40, 20], tvsa=2)
        made = P.burble(stock, Result(pops), None, degrees=-24, found=self.found, as_burble=False)
        # only ever less retard than the real tune; a stock value already later than the limit stays
        self.assertEqual(made.output, image([10, -24, -24, 20], tvsa=2))
        self.assertEqual(made.profile, "pop_bang")
        self.assertEqual(made.identity["retard"], -24)
        self.assertIn("-24", made.notes[-1])

    def test_ignition_limit_refused_outside_pops_and_out_of_range(self):
        from ols_platform.tuning.generate import _generate_checked

        with self.assertRaises(GenerationRejected) as ctx:
            _generate_checked(b"\0" * 64, "stage1", None, retard=-12)
        self.assertEqual(ctx.exception.code, "retard_not_available")
        with self.assertRaises(ValueError):
            _generate_checked(b"\0" * 64, "pop_bang", None, retard=-45)

    def test_page_sends_the_ignition_limit(self):
        from ols_platform.tuning.web import PAGE

        for part in ('id="soft"', 'id="normal"', 'id="hard"', 'id="retard"', "retard:"):
            self.assertIn(part, PAGE)

    def test_burble_offered_right_after_pops(self):
        from ols_platform.tuning.choices import candidates

        found = candidates(["stage1", "pop_bang"], [], ["stage2"])
        self.assertEqual([p for p, _l in found], ["stage1", "pop_bang", "burble", "stage1+vmax", "stage2", "stage1+pop_bang"])


if __name__ == "__main__":
    unittest.main()
