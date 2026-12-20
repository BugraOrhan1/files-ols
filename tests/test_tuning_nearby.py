"""TEST tunes for a file that looks like no example as a whole: places proven on both sides of every change."""
import random
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

try:
    import numpy as np
except ImportError:  # the route does not exist without numpy
    np = None

from ols_platform.tuning import nearby
from ols_platform.tuning.transfer import is_foreign_field

RNG = random.Random(21)
ORIGINAL = RNG.randbytes(0x8000)
EDITS = [(at, ORIGINAL[at:at + 24], bytes(b ^ 0x11 for b in ORIGINAL[at:at + 24])) for at in (0x2000, 0x2800, 0x3000)]
TUNED = bytearray(ORIGINAL)
for _at, _before, _after in EDITS:
    TUNED[_at:_at + 24] = _after
TUNED = bytes(TUNED)


@unittest.skipIf(np is None, "numpy")
class Nearby(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name)
        rows = [["ecu:pop_bang", "p1", "a" * 64, "b" * 64, "X|1", "Pops and Bangs"]]
        pair = SimpleNamespace(original=ORIGINAL, tuned=TUNED)
        edits = [[s, b.hex(), a.hex(), "", ""] for s, b, a in EDITS]
        with mock.patch.object(nearby, "_rows", lambda root: rows), \
                mock.patch("ols_platform.tuning.library.load_pair", lambda root, pid: pair), \
                mock.patch("ols_platform.tuning.package.known_pair_edits", lambda p: edits):
            self.made = nearby.build(self.root, workers=1)
            self.again = nearby.build(self.root, workers=1)

    def tearDown(self):
        nearby._LOADED.clear()  # memory maps keep the files open on Windows
        import gc

        gc.collect()
        self.folder.cleanup()

    def make(self, data, skip=frozenset(), profile="pop_bang"):
        package = SimpleNamespace(fingerprints=lambda: [{"original_sha256": "a" * 64, "size": len(ORIGINAL),
                                                         "variant_id": "v"}])
        with mock.patch("ols_platform.tuning.transfer.store_root_of", lambda package: self.root), \
                mock.patch("ols_platform.tuning.transfer.library_original", lambda root, sha: ORIGINAL):
            return nearby.make(data, profile, package, False, skip)

    def test_index_is_made_once(self):
        self.assertEqual((self.made["status"], self.made["examples"]), ("made", 1))
        self.assertEqual(self.again["status"], "up_to_date")
        self.assertIsNone(nearby.load(self.root / "nergens"))

    def test_found_in_a_file_that_differs_everywhere_else(self):
        data = RNG.randbytes(0x9000) + ORIGINAL[0x1E00:0x3400] + RNG.randbytes(0x7000)
        made = self.make(data)
        self.assertEqual([p["start"] for p in made["placed"]], [0x9200, 0x9A00, 0xA200])
        self.assertEqual(made["output"][0x9200:0x9218], EDITS[0][2])
        self.assertEqual(sum(a != b for a, b in zip(data, made["output"])), 72)
        self.assertLess(made["donor"]["similarity"], 1.0)  # never shown as 100 %

    def test_not_without_proof(self):
        self.assertIsNone(self.make(RNG.randbytes(0x8000)))
        self.assertIsNone(self.make(TUNED))  # the changes are in it already
        value = bytearray(ORIGINAL)
        value[0x2804] ^= 1  # another factory value: a third of the tune has no place
        self.assertIsNone(self.make(bytes(value)))
        self.assertIsNone(self.make(ORIGINAL + ORIGINAL))  # every place there twice
        self.assertIsNone(self.make(ORIGINAL, {"a" * 64}))
        self.assertIsNone(self.make(ORIGINAL, profile="stage1"))

    def test_a_change_named_from_one_side_only_goes_with_its_neighbours(self):
        # measured on hidden real tunes, 18 Dec 2026: 269 tunes with such places, none in the wrong direction
        one_side = bytearray(ORIGINAL)
        one_side[0x3018:0x3400] = RNG.randbytes(0x3E8)
        made = self.make(bytes(one_side))
        self.assertEqual([p["start"] for p in made["placed"]], [0x2000, 0x2800, 0x3000])
        self.assertAlmostEqual(made["unnamed"], 1 / 3)

    def test_names_that_never_come_along(self):
        for name in ("Pops and Bangs", "Crackles on Sport", "afgeleid:pop_bang: 'x' zonder 'y'", None):
            self.assertTrue(nearby.allowed(name, "pop_bang"), name)
        for name in ("Popcorn", "pops + DPF off", "pops cat off", "hardcut", "Pops 7200rpm", "P0420 pops",
                     "nls multi map patch", "Pop & Bang Switchable", "Pop & Bang flat shift"):
            self.assertFalse(nearby.allowed(name, "pop_bang"), name)
        self.assertFalse(nearby.allowed("LC + shift", "launch_control"))
        self.assertTrue(nearby._is_code(b"\xff" * 200, RNG.randbytes(200)))
        self.assertFalse(nearby._is_code(b"\x00" * 200, b"\x4b" * 200))  # a map that is switched on


# A gearbox holds its maps three times over, byte for byte: nothing around them is unique.
BLOCK = RNG.randbytes(0x600)
THRICE = RNG.randbytes(0x1000) + BLOCK * 3 + RNG.randbytes(0x1000)
THRICE_EDITS = [(0x1000 + copy * 0x600 + 0x300, BLOCK[0x300:0x318], bytes(b ^ 0x22 for b in BLOCK[0x300:0x318]))
                for copy in range(3)]


@unittest.skipIf(np is None, "numpy")
class SamePlace(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name)
        rows = [["tcu:stage1", "p1", "a" * 64, "b" * 64, "DQ200|1", "Stage 1"]]
        tuned = bytearray(THRICE)
        for at, _before, after in THRICE_EDITS:
            tuned[at:at + 24] = after
        pair = SimpleNamespace(original=THRICE, tuned=bytes(tuned))
        edits = [[s, b.hex(), a.hex(), "", ""] for s, b, a in THRICE_EDITS]
        with mock.patch.object(nearby, "_rows", lambda root: rows), \
                mock.patch("ols_platform.tuning.library.load_pair", lambda root, pid: pair), \
                mock.patch("ols_platform.tuning.package.known_pair_edits", lambda p: edits):
            nearby.build(self.root, workers=1)

    def tearDown(self):
        nearby._LOADED.clear()
        import gc

        gc.collect()
        self.folder.cleanup()

    def make(self, data):
        package = SimpleNamespace(fingerprints=lambda: [{"original_sha256": "a" * 64, "size": len(THRICE),
                                                         "variant_id": "v"}])
        with mock.patch("ols_platform.tuning.transfer.store_root_of", lambda package: self.root), \
                mock.patch("ols_platform.tuning.transfer.library_original", lambda root, sha: THRICE):
            return nearby.make(data, "stage1", package, True)

    def test_maps_held_three_times_are_placed_at_the_same_place(self):
        data = RNG.randbytes(0x1000) + BLOCK * 3 + RNG.randbytes(0x1000)  # other program code, the same maps
        made = self.make(data)
        self.assertEqual([p["start"] for p in made["placed"]], [e[0] for e in THRICE_EDITS])
        self.assertEqual(made["unnamed"], 1.0)
        self.assertIn("meermaals", nearby.note(made))
        self.assertNotIn("van twee kanten", nearby.note(made))

    def test_not_in_another_read_form_or_on_other_factory_values(self):
        self.assertIsNone(self.make(RNG.randbytes(0x1040) + BLOCK * 3 + RNG.randbytes(0x1000)))  # another size
        other = bytearray(RNG.randbytes(0x1000) + BLOCK * 3 + RNG.randbytes(0x1000))
        other[0x1304] ^= 1  # a third of the tune stands on another factory value
        self.assertIsNone(self.make(bytes(other)))
        self.assertIsNone(self.make(RNG.randbytes(len(THRICE))))


class RowsOfProjectsWithoutType(unittest.TestCase):
    def test_family_of_the_same_original_in_a_project_that_names_it(self):
        import sqlite3

        with tempfile.TemporaryDirectory() as folder:
            db = sqlite3.connect(Path(folder) / "library.sqlite3")
            db.execute("CREATE TABLE pairs (pair_id, original_sha256, tuned_sha256, family_key, profile, "
                       "tuned_version_name)")
            db.executemany("INSERT INTO pairs VALUES (?,?,?,?,?,?)", [
                ("p1", "o1", "t1", "onbekend|1540096", "stage1", "Stage 1"),   # the same original as p2
                ("p2", "o1", "t2", "DQ200|1540096", "gearbox", "TCU TUNE"),
                ("p3", "o2", "t3", "onbekend|1540096", "stage1", "Stage 1"),   # no project names it: an engine
                ("p4", "o3", "t4", "onbekend|4194304", "pop_bang", "Pops"),
                ("p5", "o3", "t5", "MED17.5|4194304", "stage1", "Stage 1")])
            db.commit()
            db.close()
            rows = nearby._rows(Path(folder))
        self.assertEqual([r[:2] + r[4:5] for r in rows],
                         [["ecu:pop_bang", "p4", "MED17.5|4194304"], ["tcu:stage1", "p1", "DQ200|1540096"]])


class ForeignFields(unittest.TestCase):
    def test_signature_in_empty_space_and_tool_mark(self):
        self.assertTrue(is_foreign_field(0x10000 - 132, b"\x00" * 132, random.Random(1).randbytes(132)))
        self.assertTrue(is_foreign_field(0x500, b"\xc3" * 16, b"NOREAD" + b"\xc3" * 10))
        self.assertFalse(is_foreign_field(0x500, b"\x00" * 132, b"\x4b" * 132))
        self.assertFalse(is_foreign_field(0x500, ORIGINAL[:24], TUNED[0x2000:0x2018]))


if __name__ == "__main__":
    unittest.main()
