"""CLI paths must train and name non-Stage-1 tunes correctly."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from ols_platform.tuning import __main__ as cli


class CliTests(unittest.TestCase):
    def test_train_uses_library_and_closes_it(self):
        library = mock.Mock()
        library.scan.return_value = {"sources": {}}
        library.train.return_value = {"pairs_used": 0}
        library.pair_counts_by_source.return_value = {}
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(cli, "Library", return_value=library), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["--store", tmp, "train", "--workers", "1"]), 0)
        library.scan.assert_called_once()
        library.train.assert_called_once()
        library.close.assert_called_once()

    def test_generate_default_name_describes_requested_profile(self):
        result = SimpleNamespace(package_id="p", notes=[], evidence_level="KNOWN_PAIR", input_sha256="a",
                                 output_sha256="12345678abcdef", changes=[], integrity={})
        with tempfile.TemporaryDirectory() as tmp:
            original = Path(tmp) / "ori.bin"
            original.write_bytes(b"test")
            store = mock.Mock(root=Path(tmp))
            floors = {"family::stage1": 0.94}
            (store.root / "practice_stats.json").write_text(json.dumps({"package_id": "p", "floors": floors}))
            store.load_active.return_value = {"package_id": "p"}
            with mock.patch.object(cli, "_store", return_value=store), \
                    mock.patch.object(cli, "generate", return_value=result) as generate, \
                    mock.patch.object(cli, "export_result", return_value=(Path("a"), Path("b"))) as export, \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main(["generate", str(original), "--profile", "stage1+egr_off",
                                           "--output-dir", tmp]), 0)
            self.assertEqual(export.call_args.args[3], "ori_stage1-egr_off_12345678.bin")
            self.assertEqual(generate.call_args.kwargs["family_floor"], floors)


if __name__ == "__main__":
    unittest.main()
