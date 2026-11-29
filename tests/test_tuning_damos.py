"""Map names from an A2L damos for the changes of a tune."""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ols_platform.tuning import damos as d  # noqa: E402

A2L = """/begin PROJECT P ""
 /begin MODULE M ""
  /begin MOD_PAR ""
   ADDR_EPK 0x80001000
   EPK "37/1/TEST_ECU/5/P1//X1///"
  /end MOD_PAR
  /begin CHARACTERISTIC KFMIRL "Sollfuellung"
   MAP 0x80002000 RL 0 CM 0 100
  /end CHARACTERISTIC
  /begin CHARACTERISTIC LDRXN
    "Maximale Fuellung"
    CURVE 0x80002400 RL 0 CM 0 100
  /end CHARACTERISTIC
 /end MODULE
/end PROJECT
"""


class DamosTests(unittest.TestCase):
    def test_stamp_places_the_damos_and_names_the_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "damos"
            folder.mkdir()
            (folder / "test.a2l").write_text(A2L, encoding="latin-1")
            items = d.build_index([folder], Path(tmp) / "store")
            self.assertEqual(len(items), 1)
            self.assertEqual([m[1] for m in items[0]["maps"]], ["KFMIRL", "LDRXN"])  # also a split header
            image = bytearray(0x4000)
            stamp = b"37/1/TEST_ECU/5/P1//X1///"
            image[0x200:0x200 + len(stamp)] = stamp        # a copy in the program
            image[0x1000:0x1000 + len(stamp)] = stamp      # the real stamp at its address (base 0x80000000)
            item, shift = d.match(bytes(image), items)
            self.assertEqual(shift, -0x80000000)
            text = d.note(bytes(image), [(0x2010, 0x2012), (0x2410, 0x2414), (0x3F00, 0x3F02)], items)
            self.assertIn("0x2000 KFMIRL (Sollfuellung)", text)
            self.assertIn("0x2400 LDRXN (Maximale Fuellung)", text)
            self.assertEqual(d.note(bytes(0x4000), [(0x2010, 0x2012)], items), "")  # other software: no names


if __name__ == "__main__":
    unittest.main()
