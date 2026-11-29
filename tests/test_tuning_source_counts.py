"""A folder with copies of projects from another folder: its examples are in
the library, stored under the folder where they were found first. The count
per folder must show them all (Database 3 showed '2 voorbeelden' for 55878)."""

import sqlite3
import unittest

from ols_platform.tuning.library import source_line, source_totals


class SourceCountTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.execute("CREATE TABLE files (path TEXT, source TEXT, pair_ids TEXT)")
        self.db.execute("CREATE TABLE pairs (pair_id TEXT, source TEXT)")
        self.db.executemany("INSERT INTO pairs VALUES (?,?)", [("a", "DB2"), ("b", "DB2"), ("c", "DB3")])
        self.db.executemany("INSERT INTO files VALUES (?,?,?)", [
            ("x.ols", "DB2", '["a","b"]'), ("y.ols", "DB2", "[]"),
            ("x kopie.ols", "DB3", '["a","b"]'), ("z.ols", "DB3", '["c","a"]')])

    def test_examples_first_found_elsewhere_still_count(self):
        self.assertEqual(source_totals(self.db), {"DB2": (2, 2), "DB3": (3, 1)})

    def test_line_says_how_many_are_also_in_another_folder(self):
        self.assertEqual(source_line(2, 3, 1), "2 projecten, 3 voorbeelden (2 ook in een andere map)")
        self.assertEqual(source_line(2, 2, 2, retry=1), "2 projecten, 2 voorbeelden, 1 opnieuw proberen")


if __name__ == "__main__":
    unittest.main()
