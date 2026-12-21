"""Practice statistics must not overstate how well unseen tunes are reproduced."""
import sqlite3
import tempfile
import unittest
from pathlib import Path

from ols_platform.tuning.practice import (PRACTICE_VERSION, SCHEMA, _ensure_columns, _floor, family_line,
                                          stats_for_package, summary_line, write_stats)


class PracticeAccuracyTests(unittest.TestCase):
    def test_stale_practice_is_not_used_for_a_different_package(self):
        stats = {"package_id": "old", "floors": {"ECU|1": 0.99}, "total_tests": 10}
        self.assertIs(stats_for_package(stats, "old"), stats)
        for active in ("new", None):
            safe = stats_for_package(stats, active)
            self.assertEqual(safe["floors"], {})
            self.assertEqual(safe["total_tests"], 0)

    def test_tied_similarities_cannot_discard_a_failure(self):
        self.assertIsNone(_floor([(0.7, 0.0)] + [(0.8, 1.0)] * 5 + [(0.8, 0.0)]))
        self.assertEqual(_floor([(0.7, 0.0), (0.8, 0.0)] + [(0.9, 1.0)] * 5), 0.9)

    def test_threshold_never_rounds_down_over_a_failure(self):
        floor = _floor([(0.90001, 0)] + [(0.90002, 1)] * 5)
        self.assertEqual(floor, 0.90002)

    def test_missing_references_are_not_reported_as_zero_accuracy(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = sqlite3.connect(":memory:")
            self.addCleanup(db.close)
            db.executescript(SCHEMA)
            db.execute("INSERT INTO practice(pair_id,package_id,version,family_key,profile,status,code,tested_at) "
                       "VALUES('a','pkg',?,'F','stage1','failed','no_similar_original','x')", (PRACTICE_VERSION,))
            stats = write_stats(Path(tmp), db, "pkg")
            self.assertEqual(stats["total_no_reference"], 1)
            self.assertIn("Geen score", summary_line(stats))
            self.assertIn("Geen score", family_line(stats, "F", "stage1"))
            self.assertEqual(stats["floors"], {})

    def test_profile_specific_threshold_requires_independent_originals(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = sqlite3.connect(":memory:")
            self.addCleanup(db.close)
            db.executescript(SCHEMA)
            _ensure_columns(db)
            db.execute("CREATE TABLE pairs(pair_id TEXT PRIMARY KEY,original_sha256 TEXT)")
            for i in range(30):
                # The family looks good overall, but Stage 2 has failed at the lower similarity.
                profile = "stage2" if i < 6 else "stage1"
                db.execute("INSERT INTO pairs VALUES(?,?)", (str(i), str(i)))
                db.execute("INSERT INTO practice(pair_id,package_id,version,family_key,profile,status,score,"
                           "similarity,tested_at) VALUES(?,'pkg',?,'F',?,'ok',?,?,'x')",
                           (str(i), PRACTICE_VERSION, profile, int(i != 0), 0.75 if i == 0 else 0.91))
            stats = write_stats(Path(tmp), db, "pkg")
            self.assertEqual(stats["floors"], {"F::stage2": 0.91})
            self.assertEqual(stats["profiles"]["F"]["stage2"]["distinct_originals"], 6)
            db.execute("UPDATE pairs SET original_sha256='1' WHERE pair_id='2'")
            stats = write_stats(Path(tmp), db, "pkg")
            self.assertEqual(stats["floors"], {})
            self.assertEqual(stats["profiles"]["F"]["stage2"]["distinct_originals"], 5)

    def test_profile_statistics_filter_old_packages_and_require_placement(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = sqlite3.connect(":memory:")
            db.executescript(SCHEMA)
            _ensure_columns(db)
            rows = [
                ("a", "new", "stage1", "ok", 1.0, 1.0, 1.0, 1.0),
                # Correct direction in the few shared cells, but incorrect placement.
                ("b", "new", "opf_off", "ok", 0.2, 1.0, 0.1, 0.1),
                ("c", "new", "opf_off", "failed", 0.0, None, None, None),
                ("d", "old", "opf_off", "ok", 1.0, 1.0, 1.0, 1.0),
            ]
            for pair, package, profile, status, score, direction, precision, recall in rows:
                db.execute("INSERT INTO practice(pair_id,package_id,version,family_key,profile,status,score,"
                           "direction_agreement,placement_precision,placement_recall,tested_at) "
                           "VALUES(?,?,?,'ECU|1',?,?,?,?,?,?, 'x')",
                           (pair, package, PRACTICE_VERSION, profile, status, score, direction, precision, recall))
            stats = write_stats(Path(tmp), db, "new")
            self.assertEqual(stats["total_tests"], 3)
            self.assertEqual(stats["total_placed"], 1)
            self.assertEqual(stats["profiles"]["ECU|1"]["opf_off"]["tests"], 2)
            self.assertEqual(stats["profiles"]["ECU|1"]["opf_off"]["placed"], 0)
            self.assertIn("0 van 2", family_line(stats, "ECU|1", "opf_off"))
            self.assertIn("Nog geen oefenresultaten", family_line(stats, "ECU|1", "dpf_off"))
            self.assertIn("1 van 1", family_line(stats, "ECU|1", "stage1@pair"))
            db.close()


if __name__ == "__main__":
    unittest.main()
