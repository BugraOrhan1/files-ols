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
    def setUp(self):
        # These tests exercise the builder, not the host machine's available disk space.
        patcher = mock.patch.object(R, "MIN_FREE_GB", 0)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_stops_when_disk_space_is_low(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            library(root, [("SW_A", "MED17|16", "a" * 64, b"petrol-original!")])
            builder = R.ReadyMade(Store(root), lambda: object(), lambda name: {}, threading.Lock(), lambda: 0.0,
                                  profiles=("stage1+vmax",))
            with mock.patch.object(R, "MIN_FREE_GB", 1), \
                    mock.patch.object(R.shutil, "disk_usage", return_value=mock.Mock(free=0)), \
                    mock.patch("ols_platform.tuning.generate.generate") as generate:
                builder._loop()
                generate.assert_not_called()

    def test_builds_proven_tunes_skips_diesel_pops_and_tuned_files_and_resumes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            library(root, [("SW_PETROL", "MED17.5|16", "a" * 64, b"petrol-original!"),
                           ("SW_DIESEL", "EDC17C46|16", "b" * 64, b"diesel-original!"),
                           ("SW_TUNED", "MED17.1|16", "c" * 64, b"tuned-original!!"),
                           ("SW_TWO", "EDC17C64|16", "d" * 64, b"tuned-two-first!"),
                           ("SW_TWO", "EDC17C64|16", "e" * 64, b"good-two-second!")])
            store = Store(root)
            store.set_contract("MED17|16", "FLASH_TOOL_CORRECTS_ON_WRITE", "explicit test approval")
            calls = []

            def generate(data, profile, package, contracts, test=False, **options):
                calls.append((data, profile))
                self.assertTrue(test)  # a TEST is measured, never put in the folder
                if data.startswith(b"tuned"):
                    raise GenerationRejected("already_tuned", "Dit bestand is al getuned.")
                if profile == "burble":
                    raise GenerationRejected("burble_no_damos", "Burble kan alleen met een damos.")
                made = Made(data, profile, bool(contracts))
                if data.startswith(b"diesel") and profile == "stage1+vmax":
                    made.evidence_level = "TEST"
                    made.notes = ["95 van 100 wijzigingen geplaatst (verschoven)."]
                return made

            def export(result, original, where, name, package, *, store):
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
                                        ("SW_TWO", "stage1+vmax")})
                test = [r for r in rows if r["uitkomst"] == "TEST"]
                self.assertEqual([(r["software"], r["match"]) for r in test], [("SW_DIESEL", "95%")])
                self.assertFalse((root / R.FOLDER / "EDC17C46" / "SW_DIESEL").exists() and any(
                    p.name.startswith("Stage") for p in (root / R.FOLDER / "EDC17C46" / "SW_DIESEL").iterdir()))
                cover = R.coverage(root / R.FOLDER / R.OVERVIEW)
                self.assertEqual((cover["stage1+vmax"]["gemaakt"], cover["stage1+vmax"]["TEST"]), (2, 1))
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

    def test_a_combination_whose_part_finds_the_original_tuned_tries_the_next_original(self):
        # 3 Dec 2026: 22 Stage 1 + Vmax refusals said 'Samenstellen ... kan ook niet: Vmax: al getuned' after one
        # original only; 89 software versions had all of their first 3 originals tuned.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            library(root, [("SW_MIX", "MED17.5|16", "a" * 64, b"part-tuned-first"),
                           ("SW_MIX", "MED17.5|16", "b" * 64, b"good-mix-second!"),
                           ("SW_GAP", "MED17.1|16", "c" * 64, b"no-vmax-example!"),
                           ("SW_GAP", "MED17.1|16", "d" * 64, b"never-reached!!!")])
            calls = []

            def generate(data, profile, package, contracts, test=False, **options):
                calls.append(data)
                if data.startswith(b"part-tuned"):
                    raise GenerationRejected("profile_not_available", "Samenstellen uit losse delen kan ook niet: "
                                             "Vmax: Dit bestand is al getuned.", {"part_code": "already_tuned"})
                if data.startswith(b"no-vmax"):
                    raise GenerationRejected("profile_not_available", "Samenstellen uit losse delen kan ook niet: "
                                             "Vmax: geen voorbeeld.", {"part_code": "no_similar_original"})
                return Made(data, profile, True)

            def export(result, original, where, name, package, *, store):
                (where / name).write_bytes(result.output)

            builder = R.ReadyMade(Store(root), lambda: object(), lambda name: {}, threading.Lock(), lambda: 0.0,
                                  profiles=("stage1+vmax",))
            with mock.patch("ols_platform.tuning.generate.generate", generate), \
                    mock.patch("ols_platform.tuning.export.export_result", export):
                builder._loop()
            with (root / R.FOLDER / R.OVERVIEW).open(encoding="utf-8") as handle:
                rows = {r["software"]: r for r in csv.DictReader(handle, delimiter=";")}
            self.assertEqual((rows["SW_MIX"]["uitkomst"], rows["SW_MIX"]["origineel"][:1]), ("gemaakt", "b"))
            self.assertEqual((rows["SW_GAP"]["uitkomst"], rows["SW_GAP"]["origineel"][:1]), ("kan niet", "c"))
            self.assertNotIn(b"never-reached!!!", calls)  # a missing example: another original does not help
        self.assertEqual(R.ORIGINALS, 6)
        # refusals of an original that was itself tuned are tried once more by a newer program (more originals)
        for reason in ("Het bestand bevat al een andere bewerking (v2). Open het ongewijzigde origineel.",
                       "Vmax: Dit bestand is al getuned: de wijzigingen van Vmax zitten er al in. Open het originele "
                       "bestand.",
                       "Dit bestand lijkt al door een tuner bewerkt: 20 van de 20 afwijkende waarden liggen al aan de "
                       "kant waar 'stage 1' ze heen brengt.",
                       "2 kaart(en) in dit bestand zijn al aangepast zoals bij stage 1 vmax; de rest niet. Een half "
                       "bewerkt bestand wordt niet nog eens getuned (dat zou dubbel verhogen)."):
            row = {"uitkomst": "kan niet", "code": "v1", "reden": reason}
            self.assertTrue(R.retry(row, "v2"), reason)
            self.assertFalse(R.retry(row, "v1"), reason)
        # a TEST is measured again by a newer program (a real example may have come); a Burble never
        self.assertTrue(R.retry({"uitkomst": "TEST", "code": "v1", "tuning": "vmax"}, "v2"))
        self.assertFalse(R.retry({"uitkomst": "TEST", "code": "v2", "tuning": "vmax"}, "v2"))
        self.assertFalse(R.retry({"uitkomst": "TEST", "code": "v1", "tuning": "burble"}, "v2"))
        self.assertFalse(R.retry({"uitkomst": "gemaakt", "code": "v1", "tuning": "vmax"}, "v2"))

    def test_old_overview_gets_the_new_column_and_old_test_refusals_are_tried_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            overview = Path(tmp) / R.OVERVIEW
            old = ("tijd", "ecu", "software", "tuning", "uitkomst", "bewijs", "bestand", "reden", "origineel")
            with overview.open("w", encoding="utf-8", newline="") as handle:
                writer = csv.writer(handle, delimiter=";")
                writer.writerow(old)
                writer.writerow(["t", "E", "S1", "stage1+vmax", "gemaakt", "KNOWN_PAIR", "f.bin", "", "a"])
                writer.writerow(["t", "E", "S2", "stage1+vmax", "kan niet", "", "", R.OLD_TEST_REASON, "b"])
            R.upgrade(overview, R.ReadyMade.FIELDS)
            with overview.open(encoding="utf-8") as handle:
                rows = list(csv.DictReader(handle, delimiter=";"))
            self.assertEqual((rows[0]["bestand"], rows[0]["match"]), ("f.bin", ""))
            self.assertEqual(R.done_keys(overview, "v2"), {("E", "S1", "stage1+vmax")})
            # a refusal a newer program may solve is tried once more per program version; the newest row counts
            with overview.open("a", encoding="utf-8", newline="") as handle:
                writer = csv.writer(handle, delimiter=";")
                writer.writerow(["t", "E", "S3", "burble", "kan niet", "", "", "", "Burble kan alleen met een damos.",
                                 "c", "v1"])
                writer.writerow(["t", "E", "S4", "burble", "kan niet", "", "", "", "Diesel.", "d", "v1"])
                # cut off at 200 characters by an older program: the transfer's own reason was lost
                writer.writerow(["t", "E", "S5", "pop_bang", "kan niet", "", "", "",
                                 "Profiel Pop & Bang is voor deze softwarevariant niet getraind (beschikbaar: Stage 1). "
                                 "Overzetten: Beste voorbeeld: X (80% gelijk). 4 van", "e", "v1"])
                writer.writerow(["t", "E", "S2", "stage1+vmax", "TEST", "", "95%", "", "", "b", "v2"])
            # a Burble that cannot be made is left alone (S3): only S5 is tried again
            self.assertEqual(R.done_keys(overview, "v2"), {("E", "S1", "stage1+vmax"), ("E", "S4", "burble"),
                                                            ("E", "S3", "burble"), ("E", "S2", "stage1+vmax")})
            self.assertIn(("E", "S3", "burble"), R.done_keys(overview, "v1"))  # same program: not again
            self.assertEqual(R.coverage(overview)["stage1+vmax"]["TEST"], 1)

    def test_a_tuning_whose_example_no_longer_counts_is_made_again_from_a_newer_library(self):
        import json

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            library(root, [("SW_A", "MED17.5|16", "a" * 64, b"petrol-original!")])
            folder = root / R.FOLDER
            old = str(Path("MED17.5") / "SW_A" / "Stage_1___Vmax_0ld00000.bin")
            (folder / old).parent.mkdir(parents=True)
            (folder / old).write_bytes(b"old")

            def report(example, package="p1"):
                note = f"Overgezet van X (Y.ols): 98.0% gelijk aan uw bestand; versie '{example}'."
                (folder / f"{old}.rapport.json").write_text(json.dumps(
                    {"notes": ["OVERGEZET", note], "package": {"package_id": package}}), encoding="utf-8")

            row = {"ecu": "MED17.5|16", "software": "SW_A", "tuning": "stage1+vmax", "uitkomst": "gemaakt",
                   "bestand": old}
            report("stage 1 + RPM Limiter MTM version")  # learned as Stage 1 + Vmax before 3 Dec 2026
            self.assertFalse(R.stale(folder, row, "p1"))  # the same library would choose it again
            self.assertTrue(R.stale(folder, row, "p2"))
            self.assertFalse(R.stale(folder, dict(row, uitkomst="kan niet"), "p2"))
            report("Stage 1 + Vmax OFF")
            self.assertFalse(R.stale(folder, row, "p2"))
            report("pops burble 15 graden")
            self.assertFalse(R.stale(folder, dict(row, tuning="burble"), "p2"))  # Burble is made from the pops
            report("Stage1 = Vmax Serie")
            self.assertTrue(R.stale(folder, row, "p2"))
            with (folder / R.OVERVIEW).open("w", encoding="utf-8", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=R.ReadyMade.FIELDS, delimiter=";")
                writer.writeheader()
                writer.writerow({k: row.get(k, "") for k in R.ReadyMade.FIELDS} | {"code": "v1"})

            def generate(data, profile, package, contracts, test=False, **options):
                return Made(data, profile, True)

            def export(result, original, where, name, package, *, store):
                (where / name).write_bytes(result.output)
                return where / name, where / (name + ".rapport.json")

            builder = R.ReadyMade(Store(root), lambda: {"package_id": "p2"}, lambda name: {}, threading.Lock(),
                                  lambda: 0.0, profiles=("stage1+vmax",))
            with mock.patch("ols_platform.tuning.generate.generate", generate), \
                    mock.patch("ols_platform.tuning.export.export_result", export):
                builder._loop()
            with (folder / R.OVERVIEW).open(encoding="utf-8") as handle:
                rows = list(csv.DictReader(handle, delimiter=";"))
            self.assertEqual([(r["uitkomst"], r["bestand"] == old) for r in rows],
                             [("gemaakt", True), ("gemaakt", False)])
            self.assertTrue((folder / rows[-1]["bestand"]).exists())
            # the old file and its report are kept aside, not deleted
            self.assertFalse((folder / old).exists())
            self.assertEqual((folder / R.REPLACED / old).read_bytes(), b"old")
            self.assertTrue((folder / R.REPLACED / f"{old}.rapport.json").exists())

    def test_an_upload_never_waits_for_a_ready_made_tune(self):
        lock, asked = threading.Lock(), []

        class Pool:
            def coming(self, package_id):
                return False

            def make(self, data, profile, package_id, contracts, options, fallback, keep=True):
                asked.append((profile, package_id, options, keep))
                return mock.Mock(integrity={"ready_for_use": True})

        builder = R.ReadyMade(Store(Path(".")), lambda: None, lambda n: {"hint": "x"}, lock, lambda: 0.0, pool=Pool())
        with lock:  # an upload holds it: the work goes on elsewhere and never takes it
            builder._make(b"data", "stage1", {"package_id": "p1"}, lambda *a, **k: self.fail("in de app zelf"))
        self.assertEqual(asked, [("stage1", "p1", {"hint": "x", "test": True}, False)])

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
