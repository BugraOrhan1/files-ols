import hashlib
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from ols_platform.tuning.choices import try_choice
from ols_platform.tuning.export import ExportBlocked, export_result
from ols_platform.tuning.generate import GenerationRejected, generate
from ols_platform.tuning.ols_versions import classify_profile
from ols_platform.tuning.originals import archive, intake, read_archive, restore
from ols_platform.tuning.support import OFF_PROFILES


class SupportTests(unittest.TestCase):
    def test_components_are_distinct(self):
        for label, profile in (("DPF OFF", "dpf_off"), ("OPF OFF", "gpf_off"),
                               ("GPF OFF", "gpf_off"), ("KAT OFF", "cat_off"),
                               ("Lambda OFF", "lambda_off"), ("SCR OFF", "adblue_off"),
                               ("DPF + EGR OFF", "egr_off+dpf_off")):
            self.assertEqual(classify_profile(label), profile)

    def test_no_fallback_or_contract_bypasses_missing_support(self):
        for profile in OFF_PROFILES:
            for requested in (profile, "stage1+" + profile, profile + "@123"):
                with self.assertRaises(GenerationRejected) as rejected:
                    generate(b"input", requested, None, {"anything": "confirmed"}, on_top=True, test=True)
                self.assertEqual(rejected.exception.code, "unsupported_function")
                made, why = try_choice(lambda p: generate(b"input", p, None, on_top=True, test=True), requested)
                self.assertIsNone(made)
                self.assertIn("Niet ondersteund", why)

    def test_old_result_cannot_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            for profile in OFF_PROFILES:
                result = SimpleNamespace(profile=profile, integrity={"ready_for_use": True})
                with self.assertRaises(ExportBlocked) as rejected:
                    export_result(result, Path(tmp)/"absent.bin", Path(tmp), "out.bin", {})
                self.assertEqual(rejected.exception.code, "unsupported_function")
            for name in ("../escaped.bin", str(Path(tmp)/"absolute.bin"), ""):
                result = SimpleNamespace(profile="stage1", integrity={"ready_for_use": True})
                with self.assertRaises(ExportBlocked) as rejected:
                    export_result(result, Path(tmp)/"absent.bin", Path(tmp), name, {})
                self.assertEqual(rejected.exception.code, "invalid_name")
            self.assertEqual(list(Path(tmp).iterdir()), [])


class IntakeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.data = b"EDC17CP44 1037123456 0281123456" + bytes(range(256))
        self.sha = hashlib.sha256(self.data).hexdigest()

    def test_roundtrip_metadata_and_no_factory_claim(self):
        path, receipt = intake(self.root, self.data, "client.bin")
        record = json.loads(Path(receipt["path"]).read_bytes())
        self.assertEqual(record["read_form"], "unknown")
        self.assertEqual(record["factory_software"], "not_established")
        self.assertEqual(record["identity_status"], "pattern_unvalidated")
        self.assertTrue(record["software_version"])
        path.write_bytes(b"changed working copy")
        target = restore(receipt, self.sha, self.root/"restored.bin")
        self.assertEqual(target.read_bytes(), self.data)
        with self.assertRaises(ValueError):
            intake(self.root, self.data, "client.bin")

    def test_tampering_and_wrong_intake_block_restore(self):
        receipt = archive(self.root, self.data)
        with self.assertRaises(ValueError):
            restore(receipt, "0" * 64, self.root/"wrong.bin")
        path = Path(receipt["path"])
        path.write_bytes(path.read_bytes() + b" ")
        with self.assertRaises(ValueError):
            restore(receipt, self.sha, self.root/"corrupt.bin")
        with self.assertRaises(ValueError):
            archive(self.root, self.data)
        self.assertFalse((self.root/"corrupt.bin").exists())

    def test_parallel_archive_and_exclusive_restore(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            receipts = list(pool.map(lambda _: archive(self.root, self.data), range(2)))
        self.assertEqual(receipts[0], receipts[1])
        self.assertEqual(read_archive(receipts[0], self.sha), self.data)
        target = self.root/"original.bin"
        target.write_bytes(b"preserve")
        with self.assertRaises(FileExistsError):
            restore(receipts[0], self.sha, target)
        self.assertEqual(target.read_bytes(), b"preserve")

    def test_cli_restore_checks_expected_hash(self):
        from ols_platform.tuning.__main__ import main
        receipt = archive(self.root, self.data)
        target = self.root/"cli.bin"
        args = ["--store", str(self.root), "restore-original", receipt["path"],
                "--input-sha256", self.sha, "--output", str(target)]
        self.assertEqual(main(args), 0)
        self.assertEqual(target.read_bytes(), self.data)
        self.assertEqual(main(args), 3)

    def test_desktop_intake_and_restore_actions(self):
        from ols_platform.tuning.app import TunerApp
        source = self.root / "customer.bin"
        source.write_bytes(self.data)
        app = SimpleNamespace(store=SimpleNamespace(root=self.root / "store"),
                              message=Mock(), file_var=Mock(), file_detail_var=Mock(),
                              log=Mock(), update_profiles=Mock())
        TunerApp.set_original(app, source)
        app.update_profiles.assert_called_once()
        self.assertNotEqual(app.original, source)
        source.write_bytes(b"external change")
        target = self.root / "desktop.bin"
        with patch("tkinter.filedialog.asksaveasfilename", return_value=str(target)):
            TunerApp.restore_original(app)
            self.assertEqual(target.read_bytes(), self.data)
            TunerApp.restore_original(app)
        self.assertEqual(app.message.show.call_args.args[1], "Herstel geblokkeerd")
