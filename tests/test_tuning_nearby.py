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
        one_side = bytearray(ORIGINAL)
        one_side[0x3018:0x3400] = RNG.randbytes(0x3E8)
        self.assertIsNone(self.make(bytes(one_side)))
        self.assertIsNone(self.make(ORIGINAL + ORIGINAL))  # every place there twice
        self.assertIsNone(self.make(ORIGINAL, {"a" * 64}))
        self.assertIsNone(self.make(ORIGINAL, profile="stage1"))

    def test_names_that_never_come_along(self):
        for name in ("Pops and Bangs", "Crackles on Sport", "afgeleid:pop_bang: 'x' zonder 'y'", None):
            self.assertTrue(nearby.allowed(name, "pop_bang"), name)
        for name in ("Popcorn", "pops + DPF off", "pops cat off", "hardcut", "Pops 7200rpm", "P0420 pops",
                     "nls multi map patch", "Pop & Bang Switchable"):
            self.assertFalse(nearby.allowed(name, "pop_bang"), name)
        self.assertFalse(nearby.allowed("LC + shift", "launch_control"))
        self.assertTrue(nearby._is_code(b"\xff" * 200, RNG.randbytes(200)))
        self.assertFalse(nearby._is_code(b"\x00" * 200, b"\x4b" * 200))  # a map that is switched on


class ForeignFields(unittest.TestCase):
    def test_signature_in_empty_space_and_tool_mark(self):
        self.assertTrue(is_foreign_field(0x10000 - 132, b"\x00" * 132, random.Random(1).randbytes(132)))
        self.assertTrue(is_foreign_field(0x500, b"\xc3" * 16, b"NOREAD" + b"\xc3" * 10))
        self.assertFalse(is_foreign_field(0x500, b"\x00" * 132, b"\x4b" * 132))
        self.assertFalse(is_foreign_field(0x500, ORIGINAL[:24], TUNED[0x2000:0x2018]))


if __name__ == "__main__":
    unittest.main()
