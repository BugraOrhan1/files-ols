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


try:
    import tkinter as tk

    _root = tk.Tk()
    _root.destroy()
    HAVE_DISPLAY = True
except Exception:  # no tkinter or no display
    HAVE_DISPLAY = False


@unittest.skipUnless(HAVE_DISPLAY, "tkinter met scherm niet beschikbaar")
class SourceListTests(unittest.TestCase):
    def test_library_window_shows_all_examples_of_a_folder(self):
        import gc
        import tempfile
        import time
        from pathlib import Path

        from ols_platform.tuning.app import TunerApp
        from ols_platform.tuning.package import PackageStore

        with tempfile.TemporaryDirectory() as tmp:
            store = PackageStore(Path(tmp) / "store")
            store.root.mkdir(parents=True)
            db = sqlite3.connect(store.root / "library.sqlite3")
            db.execute("CREATE TABLE files (path TEXT, source TEXT, pair_ids TEXT)")
            db.execute("CREATE TABLE pairs (pair_id TEXT, source TEXT)")
            db.executemany("INSERT INTO pairs VALUES (?,?)", [("a", "DB2"), ("b", "DB2"), ("c", "DB3")])
            db.executemany("INSERT INTO files VALUES (?,?,?)", [
                ("x.ols", "DB2", '["a","b"]'), ("x kopie.ols", "DB3", '["a","b"]'), ("z.ols", "DB3", '["c"]')])
            db.commit()
            db.close()
            root = tk.Tk()
            root.withdraw()
            app = TunerApp(root, store, synchronous=True)
            app.settings.data["sources"] = ["DB2=C:\\db2", "DB3=C:\\db3"]
            app.settings.data["source_stats"] = {"DB2": "2 projecten, 2 voorbeelden", "DB3": "2 projecten, 1 voorbeelden"}
            window = app.open_library()
            deadline = time.time() + 20
            while "ook in een andere map" not in window.scan_var.get() and time.time() < deadline:
                root.update()
                time.sleep(0.02)
            self.assertIn("DB3: 2 gescand, 3 voorbeelden (2 ook in een andere map)", window.scan_var.get())
            self.assertEqual(app.settings.data["source_stats"]["DB3"],
                             "2 projecten, 3 voorbeelden (2 ook in een andere map)")
            app.close()
            root.destroy()
            app = window = None
            gc.collect()


if __name__ == "__main__":
    unittest.main()
