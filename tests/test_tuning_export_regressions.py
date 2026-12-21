"""Preview, publication and A2L cache regressions using disposable synthetic files."""
import hashlib
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_tuning_new_version import other_tune, pair_of
from test_tuning_pops_damos import A2L, image
from tuning_fixtures import make_original, make_pair

from ols_platform.tuning import app, damos
from ols_platform.tuning.binpairs import build_pair
from ols_platform.tuning.export import ExportBlocked, export_result
from ols_platform.tuning.package import PackageStore, build_package
from ols_platform.tuning.ready_made import ReadyMade
from ols_platform.tuning.web import TuneService
from ols_platform.tuning.workers import ChoicePool


class PreviewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = PackageStore(self.root / "store")
        self.output = self.root / "out"
        self.pair = make_pair(1)
        self.service = TuneService(self.store, lambda: self.package,
                                   lambda hint: dict(hint=hint, min_similarity=0.7, min_coverage=1.0, family_floor={}),
                                   lambda: self.output)

    def open(self, pair, *others):
        self.store.install(build_package([pair, *others]))
        self.package = self.store.load_active()
        self.token = self.service.recognise("qa.bin", pair.original)["token"]
        self.session = self.service.sessions[self.token]

    def prepare(self):
        self.open(self.pair)
        self.assertTrue(self.service.check(self.token, "stage1")["ok"])
        self.assertFalse(self.service.tune(self.token, "stage1", 0)["ready"])
        self.assertTrue(self.service.confirm_checksum(self.token)["ready"])

    def test_validate_existing_bin_and_report_without_overwriting(self):
        self.prepare()
        name, data = self.service.make_bin(self.token)
        self.assertEqual(self.service.make_bin(self.token), (name, data))
        path = self.output / name
        report = self.output / (name + ".rapport.json")
        for changed in (data[:19], data[:-1] + bytes([data[-1] ^ 1])):
            path.write_bytes(changed)
            with self.assertRaises(ExportBlocked):
                self.service.make_bin(self.token)
            with self.assertRaises(ExportBlocked):
                self.service.report(self.token)
            self.assertEqual(path.read_bytes(), changed)
        path.write_bytes(data)
        raw = report.read_bytes()
        for bad in (b"{}", b"broken json", raw.replace(hashlib.sha256(data).hexdigest().encode(), b"other")):
            report.write_bytes(bad)
            with self.assertRaises(ExportBlocked):
                self.service.make_bin(self.token)
        report.unlink()
        with self.assertRaises(ExportBlocked):
            self.service.make_bin(self.token)
        report.write_bytes(raw)
        self.session["path"].write_bytes(b"changed")
        with self.assertRaises(ExportBlocked):
            self.service.make_bin(self.token)

    def test_revocation_blocks_both_new_and_existing_exports(self):
        self.prepare()
        result = self.session["result"]
        self.service.make_bin(self.token)
        self.store.set_contract(result.family_key, "UNKNOWN", "revoked")
        with self.assertRaises(ExportBlocked):
            self.service.report(self.token)
        with self.assertRaises(ExportBlocked):
            self.service.make_bin(self.token)
        with self.assertRaises(ExportBlocked):
            export_result(result, self.session["path"], self.output, "second.bin", self.package, store=self.store)
        self.assertFalse((self.output / "second.bin").exists())
        self.assertFalse(self.service.tune(self.token, "stage1", 0)["ready"])

    def test_suspended_package_blocks_in_memory_results(self):
        self.prepare()
        self.service.make_bin(self.token)
        self.store.suspend(self.package.package_id)
        with self.assertRaises(ExportBlocked):
            self.service.make_bin(self.token)

    def test_background_builder_cannot_grant_a_contract(self):
        self.open(self.pair)
        self.store.set_contract(self.pair.family_key, "UNKNOWN", "withdrawn")
        before = self.store.contracts()
        builder = ReadyMade(self.store, lambda: self.package, lambda hint: {}, threading.Lock(), lambda: 0.0)
        from ols_platform.tuning.generate import generate

        result = builder._make(self.pair.original, "stage1", self.package, generate)
        self.assertFalse(result.integrity["ready_for_use"])
        self.assertEqual(self.store.contracts(), before)

    def test_version_two_survives_confirmation(self):
        second = pair_of(self.pair, self.pair.original, other_tune(self.pair.original), 50)
        self.open(self.pair, second)
        self.service.tune(self.token, "stage1", 0)
        self.assertEqual(self.service.new_version(self.token, "stage1", 0)["version"], 2)
        preview = self.session["result"].output
        self.assertEqual(self.service.confirm_checksum(self.token)["version"], 2)
        name, data = self.service.make_bin(self.token)
        self.assertIn("_v2_", name)
        self.assertEqual(data, preview)

    def open_damos_fixture(self):
        self.definitions = self.root / "definitions"
        self.definitions.mkdir()
        (self.definitions / "qa.a2l").write_text(
            A2L.replace(" ADDR_EPK", "\n ADDR_EPK").replace(' EPK "', '\n EPK "'), encoding="latin-1")
        original = bytearray(make_original(3))
        original[0x1000:0x100b] = b"TESTECU_SW1"
        original[0x2000:0x2008] = image([10, 5, -7.5, 20])[0x2000:0x2008]
        modified = original.copy()
        modified[0x2000:0x2008] = image([10, -30, -40, 20])[0x2000:0x2008]
        self.open(build_pair(bytes(original), bytes(modified), "pop_bang", "QA Pop & Bang.bin"))

    def test_confirmation_keeps_exact_preview_and_settings(self):
        self.open_damos_fixture()
        damos.build_index([self.definitions], self.store.root)
        answer = self.service.tune(self.token, "pop_bang", 0, retard=-12)
        self.assertTrue(answer["ok"])
        preview = self.session["result"]
        self.assertEqual(preview.identity["retard"], -12)
        self.assertTrue(self.service.confirm_checksum(self.token)["ready"])
        self.assertEqual(self.service.make_bin(self.token)[1], preview.output)
        report = json.loads(self.service.report(self.token)[1])
        self.assertEqual(report["ecu_identity"]["retard"], -12)
        self.assertEqual(report["output"]["sha256"], preview.output_sha256)

    def test_new_index_invalidates_refusals_and_worker_keys(self):
        self.open_damos_fixture()
        data = self.session["path"].read_bytes()
        pool = ChoicePool(self.store.root, 0)
        old = pool._key(data, "burble", "p", {}, {})
        self.assertFalse(self.service.check(self.token, "burble")["ok"])
        self.assertEqual(len(damos.build_index([self.definitions], self.store.root)), 1)
        self.assertNotEqual(pool._key(data, "burble", "p", {}, {}), old)
        self.assertTrue(self.service.check(self.token, "burble")["ok"])
        other = self.service.recognise("qa.bin", data)["token"]
        self.assertTrue(self.service.check(other, "burble")["ok"])
        damos.build_index([], self.store.root)
        self.assertFalse(self.service.check(other, "burble")["ok"])

    def test_every_cli_command_reaches_the_parser_in_the_exe(self):
        from ols_platform.tuning import __main__ as cli
        import argparse

        commands = next(a.choices for a in cli.build_parser()._actions if isinstance(a, argparse._SubParsersAction))
        with mock.patch.object(cli, "main", return_value=0) as run, \
                mock.patch.object(app, "_install_crash_logging", side_effect=AssertionError("unexpected GUI")):
            for command in commands:
                with self.subTest(command=command):
                    self.assertEqual(app.main([command, "--help"]), 0)
                    run.assert_called_with([command, "--help"])
