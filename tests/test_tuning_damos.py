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
            self.assertEqual([m[1] for m in d.maps_of(items[0])], ["KFMIRL", "LDRXN"])  # also a split header
            self.assertNotIn("maps", items[0])  # names stay on disk: thousands of damos fit in memory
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
            again = d.build_index([folder], Path(tmp) / "store")  # second time from the index, nothing re-read
            self.assertEqual(again, items)
            self.assertEqual(d.cached_index(Path(tmp) / "store"), items)  # without looking at the folders
            self.assertEqual(d.cached_index(Path(tmp) / "nergens"), [])

    def test_a2l_inside_a_zip_and_a_zip_in_a_zip(self):
        import io
        import zipfile

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "damos"
            folder.mkdir()
            inner = io.BytesIO()
            with zipfile.ZipFile(inner, "w") as z:
                z.writestr("diep/test.a2l", A2L.replace("TEST_ECU", "DIEP_ECU"))
                z.writestr("tool.exe", b"MZ never read")
            with zipfile.ZipFile(folder / "pakket.zip", "w") as z:
                z.writestr("map/test.a2l", A2L)
                z.writestr("binnen.zip", inner.getvalue())
                z.writestr("leesmij.txt", "x")
            items = d.build_index([folder], Path(tmp) / "store")
            self.assertEqual(sorted(i["epk"] for i in items), ["37/1/DIEP_ECU/5/P1//X1///", "37/1/TEST_ECU/5/P1//X1///"])
            image = bytearray(0x4000)
            stamp = b"37/1/DIEP_ECU/5/P1//X1///"
            image[0x1000:0x1000 + len(stamp)] = stamp
            text = d.note(bytes(image), [(0x2010, 0x2012)], items)
            self.assertIn("pakket.zip > binnen.zip > test.a2l", text)
            self.assertIn("KFMIRL", text)
            self.assertEqual(sorted(p.name for p in folder.iterdir()), ["pakket.zip"])  # nothing unpacked
            import unittest.mock as mock

            with mock.patch.object(d.zipfile, "ZipFile", side_effect=AssertionError("zip opened again")):
                self.assertEqual(d.build_index([folder], Path(tmp) / "store"), items)  # unchanged zip: from the index

    def test_library_scan_only_searches_what_is_new(self):
        import gzip
        import sqlite3

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "damos"
            folder.mkdir()
            (folder / "a.a2l").write_text(A2L, encoding="latin-1")
            (root / "originals").mkdir()
            db = sqlite3.connect(root / "library.sqlite3")
            db.execute("CREATE TABLE pairs (original_sha256 TEXT)")
            for sha, stamp in (("a" * 64, b"37/1/TEST_ECU/5/P1//X1///"), ("b" * 64, b"37/1/NEW_ECU/5/P1//X1///")):
                image = bytearray(0x4000)
                image[0x1000:0x1000 + len(stamp)] = stamp
                (root / "originals" / f"{sha}.bin.gz").write_bytes(gzip.compress(bytes(image)))
                db.execute("INSERT INTO pairs VALUES (?)", (sha,))
            db.commit()
            db.close()
            items = d.build_index([folder], root)
            hits = d.scan_library(root, items, workers=1, log=lambda m: None)
            self.assertEqual(list(hits), ["a" * 64])
            self.assertEqual(hits["a" * 64]["shift"], -0x80000000)
            (folder / "b.a2l").write_text(A2L.replace("TEST_ECU", "NEW_ECU"), encoding="latin-1")
            items = d.build_index([folder], root)
            hits = d.scan_library(root, items, workers=1, log=lambda m: None)
            self.assertEqual(sorted(hits), ["a" * 64, "b" * 64])
            self.assertEqual(d.library_damos(root), hits)
            state = __import__("json").loads(gzip.decompress((root / d.LIBRARY_FILE).read_bytes()))
            self.assertEqual((len(state["done"]), state["adding"]), (2, []))


if __name__ == "__main__":
    unittest.main()
