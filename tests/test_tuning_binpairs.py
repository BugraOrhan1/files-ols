"""Loose example pairs: an original and a tune as .bin files in the library's
'voorbeelden' folder are learned like a WinOLS project version."""

import random
import sqlite3
import tempfile
import unittest
from pathlib import Path

from ols_platform.tuning.binpairs import FOLDER, SOURCE_KEY, check_pair, examples_source, find_pairs
from ols_platform.tuning.library import Library, load_pair
from ols_platform.tuning.package import PackageStore

SIZE = 64 * 1024


def image(seed: int) -> bytes:
    rng = random.Random(seed)
    data = bytearray(rng.randrange(256) for _ in range(SIZE))
    data[0xFF:0x109] = b"\0MG1CS201\0"  # separated, as the ECU family name stands in a real file
    data[0x1FF:0x20F] = b"\0R4C9L8S8BQCUW1\0"  # software stamp
    return bytes(data)


def other_software(original: bytes) -> bytes:
    """The next software version: a new stamp and a few changed bytes, nearly the same image."""

    data = bytearray(tune(original, 0x5000, 0x11, 60))
    data[0x200:0x20E] = b"R4C9L8S8BQBYW1"
    return bytes(data)


def tune(original: bytes, start: int, value: int, count: int = 40) -> bytes:
    data = bytearray(original)
    data[start:start + count] = bytes([value]) * count
    return bytes(data)


class LooseFolder:
    def __init__(self, folder: Path) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        self.original = image(1)
        self.other = image(2)  # another software of the same size
        (folder / "BMW_330e_Bench_NR.bin").write_bytes(self.original)
        (folder / "andere auto.bin").write_bytes(self.other)
        self.pops = tune(self.original, 0x2000, 0xC4)
        (folder / "24-7 BMW 3 serie ( Only Options (Car)   Pop & bang-crackle map ).bin").write_bytes(self.pops)
        self.stage1 = tune(self.other, 0x3000, 0x7F)
        sub = folder / "klant"
        sub.mkdir()
        (sub / "24-7 BMW 3 serie ( Car Tuning Stage 1 ).bin").write_bytes(self.stage1)
        (folder / "BMW (Stage 1 + DPF off).bin").write_bytes(tune(self.original, 0x4000, 0x00))
        (folder / "BMW (DTC OFF).bin").write_bytes(tune(self.original, 0x4100, 0x00))
        (folder / "losse tune (Stage 2).bin").write_bytes(b"\x01" * (SIZE // 2))
        # pops made on the next software version, whose own original is not in the folder
        (folder / "BMW (Pop & Bang (-30Deg)) BYW1.bin").write_bytes(tune(other_software(self.original), 0x2000, 0xE2))


class FindPairsTests(unittest.TestCase):
    def test_each_tune_gets_the_original_it_differs_least_from(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / FOLDER
            LooseFolder(folder)
            planned, skipped = find_pairs(folder)
            got = {(Path(p["tuned"]).name, Path(p["original"]).name, p["profile"]) for p in planned}
            self.assertEqual(got, {
                ("24-7 BMW 3 serie ( Only Options (Car)   Pop & bang-crackle map ).bin", "BMW_330e_Bench_NR.bin",
                 "pop_bang"),
                ("24-7 BMW 3 serie ( Car Tuning Stage 1 ).bin", "andere auto.bin", "stage1"),
                ("BMW (Stage 1 + DPF off).bin", "BMW_330e_Bench_NR.bin", "stage1+dpf_off"),
            })
            reasons = {s["file"]: s["reason"] for s in skipped}
            self.assertIn("niet geleerd", reasons["BMW (DTC OFF).bin"])
            self.assertIn("geen origineel", reasons["losse tune (Stage 2).bin"])
            self.assertIn("dezelfde software", reasons["BMW (Pop & Bang (-30Deg)) BYW1.bin"])

    def test_check_pair_refuses_another_software_version(self):
        original = image(1)
        self.assertIsNone(check_pair(original, tune(original, 0x2000, 0xC4)))
        table = bytearray(original)  # a map whose bytes happen to read as text, changed by the tune
        table[0x3000:0x300E] = b"\x003S3S3S3S3S3S\x00"
        self.assertIsNone(check_pair(bytes(table), tune(bytes(table), 0x3001, 0x05, 12)))
        table[0x4000:0x400C] = b"\x00KGFIKJA941\x00"  # varied text-like map bytes (BMW 1 serie pops)
        self.assertIsNone(check_pair(bytes(table), tune(bytes(table), 0x3FF0, 0xEE, 64)))
        self.assertIn("Software-identificatie", check_pair(original, tune(other_software(original), 0x2000, 0xC4)))
        moved = bytearray(other_software(original))  # the new stamp somewhere else in the next version
        moved[0x200:0x20E] = bytes(14)
        moved[0x6000:0x6010] = b"\0R4C9L8S8BQBYW1\0"
        self.assertIn("Software-identificatie", check_pair(original, bytes(moved)))

    def test_ambiguous_originals_are_not_guessed_but_identical_copies_are_ok(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            original = image(1)
            other = bytearray(original)
            other[0x3000] ^= 1
            tuned = bytearray(original)
            tuned[0x3001] ^= 1
            (folder / "ori a.bin").write_bytes(original)
            (folder / "ori b.bin").write_bytes(bytes(other))
            (folder / "KAT OFF.bin").write_bytes(bytes(tuned))
            # Give the second original the same distance from the tune.
            modified = bytearray(original)
            modified[0x3001] ^= 2
            (folder / "ori b.bin").write_bytes(bytes(modified))
            planned, skipped = find_pairs(folder)
            self.assertEqual(planned, [])
            self.assertIn("meerdere verschillende originelen", skipped[0]["reason"])
            (folder / "ori b.bin").write_bytes(original)
            planned, skipped = find_pairs(folder)
            self.assertEqual(len(planned), 1)
            self.assertEqual(skipped, [])

    def test_own_example_folder_wins_over_a_closer_original_elsewhere(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bought, elsewhere = root / "gekocht", root / "andere-klant"
            bought.mkdir()
            elsewhere.mkdir()
            original = image(1)
            modified = tune(original, 0x3000, 0x50, 30)
            nearer = bytearray(original)
            nearer[0x3000:0x300A] = modified[0x3000:0x300A]
            (bought / "BMW origineel.bin").write_bytes(original)
            (bought / "BMW OPF OFF.bin").write_bytes(modified)
            (elsewhere / "andere klant origineel.bin").write_bytes(bytes(nearer))
            planned, skipped = find_pairs(root)
            self.assertEqual(skipped, [])
            self.assertEqual(Path(planned[0]["original"]), bought / "BMW origineel.bin")

    def test_original_without_extension_is_paired(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            original = image(3)
            (folder / "bmw876").write_bytes(original)
            (folder / "notities.txt").write_bytes(original)  # not an ECU image
            (folder / "24-7 BMW 1 serie ( Pop & bang-crackle map ).bin").write_bytes(tune(original, 0x2000, 0xC4))
            planned, _ = find_pairs(folder)
            self.assertEqual([(Path(p["original"]).name, p["profile"]) for p in planned], [("bmw876", "pop_bang")])

    def test_examples_source_only_when_the_folder_exists(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(examples_source(Path(tmp)), {})
            (Path(tmp) / FOLDER).mkdir()
            self.assertEqual(examples_source(Path(tmp)), {SOURCE_KEY: Path(tmp) / FOLDER})


class ScanTests(unittest.TestCase):
    def test_off_examples_are_scanned_and_reproduced(self):
        from ols_platform.tuning.generate import available_profiles, generate
        from tuning_fixtures import make_original

        for label, profile in (("EGR OFF", "egr_off"), ("DPF OFF", "dpf_off"),
                               ("OPF OFF", "opf_off"), ("AdBlue OFF", "adblue_off"),
                               ("KAT OFF", "cat_off"), ("EGR OFF + DTC OFF", "egr_off+dtc_off"),
                               ("Nmax 7000 RPM", "nmax"), ("Stage 1 + Nmax", "stage1+nmax")):
            with self.subTest(label=label), tempfile.TemporaryDirectory() as tmp:
                store = PackageStore(Path(tmp) / "store")
                folder = store.root / FOLDER
                folder.mkdir(parents=True)
                original = make_original(1)
                modified = tune(original, 0x4000, 0x00)
                (folder / "Origineel.bin").write_bytes(original)
                (folder / (label + ".bin")).write_bytes(modified)
                library = Library(store)
                try:
                    stats = library.scan(examples_source(store.root), None, workers=1)
                    self.assertEqual(stats["sources"][SOURCE_KEY]["new_pairs"], 1)
                    if profile == "opf_off":
                        # A library made by the older version stored OPF as DPF.
                        library.db.execute("UPDATE pairs SET profile='dpf_off'")
                        library.db.commit()
                    library.train(workers=1)
                    if profile == "opf_off":
                        self.assertEqual(library.db.execute("SELECT profile FROM pairs").fetchone()[0], "opf_off")
                finally:
                    library.close()
                package = store.load_active()
                self.assertIn(profile, available_profiles(original, package)[2])
                self.assertEqual(generate(original, profile, package).output, modified)

    def test_learned_opf_donor_can_be_checked_on_a_stage1_target(self):
        from ols_platform.tuning.generate import generate
        from tuning_fixtures import make_original

        with tempfile.TemporaryDirectory() as tmp:
            store = PackageStore(Path(tmp) / "store")
            folder = store.root / FOLDER / "BMW OPF"
            folder.mkdir(parents=True)
            original = make_original(1)
            donor_opf = tune(original, 0x4000, 0x00)
            target = tune(original, 0x5500, 0xA4)  # independent customer Stage 1
            (folder / "BMW_20i_OBD_VR.bin").write_bytes(original)
            (folder / "BMW Only Options OPF OFF.bin").write_bytes(donor_opf)
            library = Library(store)
            try:
                scan = library.scan(examples_source(store.root), None, workers=1)
                self.assertEqual(scan["sources"][SOURCE_KEY]["new_pairs"], 1)
                library.train(workers=1)
            finally:
                library.close()
            result = generate(target, "opf_off", store.load_active(), on_top=True, tuned=True)
            self.assertEqual(result.evidence_level, "DONOR_TRANSFER")
            self.assertEqual(result.identity["coverage"], 1.0)
            self.assertEqual(result.output, tune(target, 0x4000, 0x00))
            self.assertFalse(result.integrity["ready_for_use"])

    def test_scan_learns_loose_pairs_and_skips_them_when_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = PackageStore(Path(tmp) / "store")
            store.root.mkdir(parents=True)
            folder = store.root / FOLDER
            files = LooseFolder(folder)
            library = Library(store)
            try:
                first = library.scan(examples_source(store.root), None, workers=1)
                stats = first["sources"][SOURCE_KEY]
                self.assertEqual((stats["found"], stats["new_pairs"]), (3, 3))
                rows = library.db.execute(
                    "SELECT pair_id, source, profile, family_key, project_sha256, original_sha256 FROM pairs "
                    "ORDER BY profile").fetchall()
                self.assertEqual([r[2] for r in rows], ["pop_bang", "stage1", "stage1+dpf_off"])
                self.assertTrue(all(r[1] == SOURCE_KEY and r[3].startswith("MG1CS201|") for r in rows), rows)
                self.assertTrue(all(r[4] == r[5] for r in rows))  # tunes of one original: one project
                pair = load_pair(store.root, rows[0][0])
                self.assertEqual((pair.original, pair.tuned), (files.original, files.pops))
                second = library.scan(examples_source(store.root), None, workers=1)
                self.assertEqual(second["sources"][SOURCE_KEY]["skipped_unchanged"], 3)
                self.assertEqual(second["sources"][SOURCE_KEY]["new_pairs"], 0)
            finally:
                library.close()
            db = sqlite3.connect(store.root / "library.sqlite3")
            self.assertEqual(db.execute("SELECT COUNT(*) FROM pairs WHERE profile LIKE '%dpf%'").fetchone()[0], 1)
            db.close()


if __name__ == "__main__":
    unittest.main()
