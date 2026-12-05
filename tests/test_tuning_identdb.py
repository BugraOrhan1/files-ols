"""The recognition database: numbers from real files only, and a strict status for an unknown file."""

import tempfile
import unittest
from pathlib import Path

from ols_platform.tuning import identdb


def row(sha, size, **extra):
    base = {"sha": sha, "size": size, "profile": "stage1", "family_key": f"MED17.5|{size}", "variant_key": "v",
            "vehicle": "Volkswagen Golf", "ecu_manufacturer": "Bosch", "ecu_type": "MED17.5", "hw_number": "03C906016",
            "hw_code": "", "sw_number": "03C906016AB 1234", "project_name": "p.ols",
            "identity": {"ecu_type": ["MED17.5"], "hw_number": ["03C906016"], "sw_number": ["03C906016AB"]}}
    return base | extra


class IdentDbTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name)
        db = identdb.connect(self.root)
        self.known = b"\xff" * 64 + b"03C906016AB" + b"\x00" * 8 + b"03C906016 " + b"\x11" * 900
        import hashlib

        self.sha = hashlib.sha256(self.known).hexdigest()
        self.assertTrue(identdb._store(db, row(self.sha, len(self.known)), "Database 1", "pair:a"))
        self.assertFalse(identdb._store(db, row(self.sha, len(self.known), profile="vmax"), "Database 1", "pair:b"))
        db.commit()
        db.close()

    def tearDown(self):
        identdb._INDEX.clear()
        self.folder.cleanup()

    def test_brand(self):
        self.assertEqual(identdb.brand_of("BMW 3 Serie - Sedan"), "BMW")
        self.assertEqual(identdb.brand_of("vw golf"), "Volkswagen")
        self.assertEqual(identdb.brand_of("Mercedes-Benz GLE"), "Mercedes-Benz")
        self.assertEqual(identdb.brand_of("onbekend ding"), "")

    def test_the_same_original_is_one_row_with_all_its_tunings(self):
        info = identdb.summary(self.root)
        self.assertEqual((info["originals"], info["software_tokens"], info["hardware_tokens"], info["hw_sw_links"]),
                         (1, 1, 1, 1))
        self.assertEqual(info["brands"], {"Volkswagen": 1})

    def test_the_exact_file_is_verified(self):
        found = identdb.recognise(self.root, self.known)
        self.assertEqual((found["status"], found["brand"], found["tunings"]), (identdb.VERIFIED, "Volkswagen", ["stage1", "vmax"]))

    def test_all_numbers_in_a_file_of_the_same_size_is_verified(self):
        other_car = self.known[:-10] + b"\x22" * 10  # another car's file of the same software
        found = identdb.recognise(self.root, other_car)
        self.assertEqual(found["status"], identdb.VERIFIED)
        self.assertEqual(found["sw_number"], "03C906016AB 1234")

    def test_a_damos_is_linked_only_through_the_epk_scan(self):
        import gzip
        import json

        self.assertEqual(identdb.link_damos(self.root), 0)  # no scan result: nothing is linked on a name
        hits = {self.sha: {"path": "H:/lib/damos/MED17_5_03C906016AB.a2l", "shift": 0},
                "0" * 64: {"path": "x.a2l", "shift": 0}}
        (self.root / "damos_originals.json.gz").write_bytes(gzip.compress(json.dumps({"hits": hits}).encode()))
        self.assertEqual(identdb.link_damos(self.root), 1)
        found = identdb.recognise(self.root, self.known)
        self.assertEqual(found["damos_file"], "MED17_5_03C906016AB.a2l")
        text = chr(10).join(identdb.lines(found))
        self.assertIn("HERKENNING: VERIFIED 100%", text)
        self.assertIn("MED17_5_03C906016AB.a2l", text)
        self.assertEqual(identdb.summary(self.root)["damos_linked"], 1)

    def test_one_number_or_another_size_is_partial(self):
        only_hardware = b"\xff" * 64 + b"03C906016 " + b"\x11" * 919
        self.assertEqual(identdb.recognise(self.root, only_hardware)["status"], identdb.PARTIAL)
        longer = self.known + b"\x00" * 16
        found = identdb.recognise(self.root, longer)
        self.assertEqual(found["status"], identdb.PARTIAL)  # never rounded up to verified
        self.assertIn("grootte", found["why"])

    def test_no_known_number_is_unverified(self):
        found = identdb.recognise(self.root, b"\x12" * 1000)
        self.assertEqual((found["status"], found["tunings"]), (identdb.UNVERIFIED, []))

    def test_another_control_unit_without_any_tune_is_incompatible(self):
        """Weekend measurement, 5 Dec 2026: airbags, radios and empty reads were 'not recognised'. With a tune of
        it in the library a file is never called incompatible."""

        airbag = bytes(range(1, 251)) * 4 + b"Airbag VW21  J234" + bytes(range(1, 251)) * 4
        found = identdb.recognise(self.root, airbag)
        self.assertEqual(found["status"], identdb.INCOMPATIBLE)
        self.assertIn("airbag", found["why"])
        self.assertEqual(identdb.recognise(self.root, bytes([255]) * 5000)["status"], identdb.INCOMPATIBLE)
        self.assertEqual(identdb.recognise(self.root, self.known)["status"], identdb.VERIFIED)  # it has tunes


if __name__ == "__main__":
    unittest.main()
