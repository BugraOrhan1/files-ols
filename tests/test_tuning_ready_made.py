"""Kant-en-klaar: proven tunes made ahead per ECU software, resumable, pausing for the user."""

import csv
import gzip
import sqlite3
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ols_platform.tuning import ready_made as R  # noqa: E402
from ols_platform.tuning.generate import GenerationRejected  # noqa: E402


class Store:
    def __init__(self, root):
        self.root, self.data = root, {}

    def contracts(self):
        return dict(self.data)

    def set_contract(self, family, contract, evidence):
        self.data[family] = contract


class Made:
    def __init__(self, data, profile, ready):
        self.output, self.profile, self.evidence_level = data[::-1], profile, "DONOR_TRANSFER"
        self.output_sha256 = f"{abs(hash((data, profile))):016x}"
        self.family_key = "MED17|16"
        self.integrity = {"ready_for_use": ready}


def library(root: Path, rows):
    (root / "originals").mkdir(parents=True)
    db = sqlite3.connect(root / "library.sqlite3")
    db.execute("CREATE TABLE pairs(pair_id, original_sha256, profile, family_key, variant_key)")
    for i, (variant, family, sha, data) in enumerate(rows):
        db.execute("INSERT INTO pairs VALUES(?,?,?,?,?)", (i, sha, "stage1", family, variant))
        (root / "originals" / f"{sha}.bin.gz").write_bytes(gzip.compress(data))
    db.commit()
    db.close()


class ReadyMadeTests(unittest.TestCase):
    def test_builds_proven_tunes_skips_diesel_pops_and_tuned_files_and_resumes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            library(root, [("SW_PETROL", "MED17.5|16", "a" * 64, b"petrol-original!"),
                           ("SW_DIESEL", "EDC17C46|16", "b" * 64, b"diesel-original!"),
                           ("SW_TUNED", "MED17.1|16", "c" * 64, b"tuned-original!!"),
                           ("SW_TWO", "EDC17C64|16", "d" * 64, b"tuned-two-first!"),
                           ("SW_TWO", "EDC17C64|16", "e" * 64, b"good-two-second!")])
            store = Store(root)
            calls = []

            def generate(data, profile, package, contracts, test=False, **options):
                calls.append((data, profile))
                self.assertFalse(test)  # never a TEST
                if data.startswith(b"tuned"):
                    raise GenerationRejected("already_tuned", "Dit bestand is al getuned.")
                if profile == "burble":
                    raise GenerationRejected("burble_no_damos", "Burble kan alleen met een damos.")
                return Made(data, profile, bool(contracts))

            def export(result, original, where, name, package):
                (where / name).write_bytes(result.output)
                return where / name, where / (name + ".rapport.json")

            builder = R.ReadyMade(store, lambda: object(), lambda name: {}, threading.Lock(), lambda: 0.0,
                                  profiles=("stage1+vmax", "pop_bang", "burble"))
            with mock.patch("ols_platform.tuning.generate.generate", generate), \
                    mock.patch("ols_platform.tuning.export.export_result", export):
                builder._loop()
                with (root / R.FOLDER / R.OVERVIEW).open(encoding="utf-8") as handle:
                    rows = list(csv.DictReader(handle, delimiter=";"))
                made = {(r["software"], r["tuning"]) for r in rows if r["uitkomst"] == "gemaakt"}
                self.assertEqual(made, {("SW_PETROL", "stage1+vmax"), ("SW_PETROL", "pop_bang"),
                                        ("SW_DIESEL", "stage1+vmax"), ("SW_TWO", "stage1+vmax")})
                self.assertNotIn((b"diesel-original!", "pop_bang"), calls)  # no pops on a diesel
                tuned = [r for r in rows if r["software"] == "SW_TUNED"]
                self.assertTrue(tuned and all(r["uitkomst"] == "kan niet" for r in tuned))
                # a second original of the same software is used when the first one is itself tuned
                self.assertEqual({(r["tuning"], r["uitkomst"], r["origineel"][:1]) for r in rows
                                  if r["software"] == "SW_TWO"}, {("stage1+vmax", "gemaakt", "e")})
                self.assertEqual(store.data, {"MED17|16": "FLASH_TOOL_CORRECTS_ON_WRITE"})
                self.assertTrue((root / R.FOLDER / "MED17.5" / "SW_PETROL" / ("origineel_" + "a" * 8 + ".bin")).exists())
                before = len(calls)
                builder._loop()  # a restart continues: nothing is made twice
                self.assertEqual(len(calls), before)

    def test_waits_while_someone_uses_the_server(self):
        builder = R.ReadyMade(Store(Path(".")), lambda: None, lambda n: {}, threading.Lock(),
                              lambda: __import__("time").time())
        builder.stop_event.set()
        self.assertFalse(builder._wait_idle())
        self.assertTrue(R.is_diesel("EDC17C64|2097152"))
        self.assertFalse(R.is_diesel("MED17.5.5|2097152"))
        self.assertFalse(R.is_diesel("SIMOS18.1|4194304"))


if __name__ == "__main__":
    unittest.main()
