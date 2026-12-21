"""Learning must follow the actual, current example pairs, including on incremental scans."""
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_tuning_binpairs import image, tune
from test_tuning_explain import VAG
from tuning_fixtures import make_pair, make_original, make_stage1, Variant
from ols_platform.tuning import identdb
from ols_platform.tuning.binpairs import FOLDER, SOURCE_KEY, examples_source, find_pairs
from ols_platform.tuning.explain import evaluate
from ols_platform.tuning.library import Library, save_pair
from ols_platform.tuning.package import PackageStore, build_package


class LearningTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = PackageStore(Path(tmp.name) / "store")
        self.lib = Library(self.store)
        self.addCleanup(self.lib.close)
        self.root = self.store.root / FOLDER
        self.local = self.root / "job"
        self.other = self.root / "archive"
        self.local.mkdir(parents=True)
        self.other.mkdir()
        self.base = image(1)
        self.tuned = self.local / "Stage 1.bin"
        self.original = self.other / "Original.bin"

    def scan(self):
        return self.lib.scan(examples_source(self.store.root), None, workers=1)["sources"][SOURCE_KEY]

    def test_polo_rev_limiter_cannot_be_learned_as_factory_original(self):
        repo = Path(__file__).resolve().parents[1]
        polo = list(repo.glob("*Polo*.bin"))
        if len(polo) != 2:
            self.skipTest("The two Polo samples are not present")
        for path in polo:
            shutil.copyfile(path, self.local / path.name)
        self.assertEqual(self.scan()["new_pairs"], 0)
        self.assertEqual(self.lib.all_pairs(), [])

    def test_excluded_versions_cannot_be_originals(self):
        self.tuned.write_bytes(tune(self.base, 0x3000, 0x47))
        for filename in ("Rev Limiter.bin", "Stage 1 + Nmax original.bin", "edited.mod",
                         "Stage 1 - bad file.bin", "tuned.bin"):
            with self.subTest(filename=filename):
                (self.local / filename).write_bytes(self.base)
                self.assertEqual(find_pairs(self.root)[0], [])

    def test_prefer_stock_and_reject_a_renamed_copy_of_a_tune(self):
        self.tuned.write_bytes(tune(self.base, 0x3000, 0x47))
        (self.local / "BMW 330.bin").write_bytes(tune(self.base, 0x3000, 0x47, 15))
        explicit = self.local / "Stock.bin"
        explicit.write_bytes(self.base)
        self.assertEqual(Path(find_pairs(self.root)[0][0]["original"]), explicit)
        (self.other / "Stage 2.bin").write_bytes(self.base)
        self.assertNotIn(str(explicit), [p["original"] for p in find_pairs(self.root)[0]])

    def test_invalid_local_candidate_does_not_hide_the_valid_remote_original(self):
        self.original.write_bytes(self.base)
        self.tuned.write_bytes(tune(self.base, 0x3000, 0x47))
        (self.local / "Original.bin").write_bytes(image(3))
        pairs, _ = find_pairs(self.root)
        self.assertEqual([p["original"] for p in pairs], [str(self.original)])

    def test_repair_pair_and_recognition_when_better_original_is_added(self):
        original = make_original(1)
        self.original.write_bytes(original)
        self.tuned.write_bytes(make_stage1(original))
        self.assertEqual(self.scan()["new_pairs"], 1)
        old_id, = self.lib.all_pairs()
        self.lib.train(workers=1)
        identdb.build_from_pairs(self.store.root, workers=1)
        self.assertTrue(identdb.recognise(self.store.root, original)["same_file"])
        replacement = tune(original, 0x3200, 0x42, 4)
        (self.local / "origineel.bin").write_bytes(replacement)
        result = self.scan()
        self.assertEqual((result["new_pairs"], result["retired_pairs"]), (1, 1))
        new_id, = self.lib.all_pairs()
        self.assertNotEqual(old_id, new_id)
        self.assertEqual(self.lib.load_pair(new_id).original, replacement)
        self.assertEqual(self.lib.load_pair(old_id).original, original)  # recoverable history
        self.assertEqual(self.lib.train(workers=1)["pairs_removed_since_previous"], [old_id])
        identdb.build_from_pairs(self.store.root, workers=1)
        self.assertFalse(identdb.recognise(self.store.root, original).get("same_file"))
        self.assertTrue(identdb.recognise(self.store.root, replacement)["same_file"])
        self.assertEqual(self.scan()["skipped_unchanged"], 1)

    def test_changed_bytes_with_preserved_mtime_are_rescanned(self):
        self.original.write_bytes(self.base)
        self.tuned.write_bytes(tune(self.base, 0x3000, 0x47))
        self.scan()
        for path, data in ((self.original, tune(self.base, 0x4500, 0x44)),
                           (self.tuned, tune(self.base, 0x3000, 0x33))):
            stamp = path.stat()
            path.write_bytes(data)
            os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            result = self.scan()
            self.assertEqual((result["new_pairs"], result["retired_pairs"]), (1, 1))
            self.assertEqual(len(self.lib.all_pairs()), 1)

    def test_ambiguity_retires_last_pair_without_deleting_old_package(self):
        self.original.write_bytes(self.base)
        self.tuned.write_bytes(tune(self.base, 0x3000, 0x47))
        self.scan()
        old = self.lib.train(workers=1)["package_id"]
        other = bytearray(self.base)
        other[0x3000] = next(i for i in range(256) if i not in (0x47, self.base[0x3000]))
        (self.other / "stock.bin").write_bytes(other)
        self.assertEqual(self.scan()["retired_pairs"], 1)
        with self.assertRaises(ValueError):
            self.lib.train(workers=1)
        self.assertIsNone(self.store.active_id())
        self.assertIn(old, [p["package_id"] for p in self.store.list_packages()])

    def test_keep_pair_referenced_by_another_file(self):
        self.original.write_bytes(self.base)
        self.tuned.write_bytes(tune(self.base, 0x3000, 0x47))
        duplicate = self.other / "Stage 1.bin"
        duplicate.write_bytes(self.tuned.read_bytes())
        self.scan()
        old_id, = self.lib.all_pairs()
        (self.local / "Original.bin").write_bytes(tune(self.base, 0x3100, 0x35))
        self.assertEqual(self.scan()["retired_pairs"], 0)
        self.assertIn(old_id, self.lib.all_pairs())
        self.assertEqual(len(self.lib.all_pairs()), 2)

    def test_validation_distinguishes_singletons_and_independent_revisions(self):
        one = make_pair(1, VAG)
        other = make_pair(2, Variant(ecu=VAG.ecu, hw=VAG.hw, sw="03L906018JM"))
        for pair in (one, other):
            save_pair(self.store.root, pair)
        single = evaluate(build_package([one, one]), self.store.root)
        self.assertEqual((single["with_family_peer"], single["without_family_peer"]), (0, 1))
        self.assertTrue(single["coverage_warning"])
        peers = evaluate(build_package([one, other]), self.store.root)
        self.assertEqual((peers["with_family_peer"], peers["without_family_peer"]), (2, 0))
        self.assertIsNone(peers["coverage_warning"])
