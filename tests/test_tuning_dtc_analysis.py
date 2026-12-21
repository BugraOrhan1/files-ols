"""DTC analysis is read-only and clearly distinguishes evidence from guesses."""
import unittest

from ols_platform.tuning.dtc_analysis import analyze, format_report


class DtcAnalysisTests(unittest.TestCase):
    def test_text_codes_are_unconfirmed_not_a_table(self):
        data = b"\0P0123\0u1a2b\0XP0123X\0U4123\0"
        result = analyze(data)
        self.assertEqual([x["code"] for x in result["strings"]], ["P0123", "U1A2B"])
        text = format_report(result)
        self.assertIn("onbevestigd", text)
        self.assertIn("geen bewijs", text)
        self.assertIn("niet vastgesteld", text)
        self.assertEqual(data, b"\0P0123\0u1a2b\0XP0123X\0U4123\0")

    def test_matching_damos_names_with_offsets_are_only_candidates(self):
        data = bytearray(512)
        data[0x40:0x48] = b"SOFTWARE"
        item = {"path": "example.a2l", "epk": "SOFTWARE", "addr_epk": 0x40,
                "maps": [(0x90, "DFC_Fault", "Fehlercode", "CURVE"),
                         (0xA0, "KFMIRL", "air", "MAP")]}
        result = analyze(bytes(data), [item])
        self.assertEqual(result["damos"], "example.a2l")
        self.assertEqual([(x["offset"], x["name"]) for x in result["maps"]], [(0x90, "DFC_Fault")])
        self.assertIn("controleren", format_report(result))
        self.assertFalse(analyze(bytes(data), [dict(item, epk="DIFFERENT")])["maps"])

    def test_empty_no_evidence_and_result_limit(self):
        with self.assertRaises(ValueError):
            analyze(b"")
        self.assertIn("betekent niet", format_report(analyze(bytes(512))))
        result = analyze(b"\0P0123" * 100)
        self.assertEqual(result["strings_total"], 100)
        self.assertEqual(len(result["strings"]), 80)


if __name__ == "__main__":
    unittest.main()

class FolderConfigurationTests(unittest.TestCase):
    def test_extra_folder_indexes_and_is_available_to_server_without_a_tuning(self):
        import tempfile
        import threading
        from pathlib import Path
        from unittest.mock import Mock

        from ols_platform.tuning.app import Settings, TunerApp
        from ols_platform.tuning.package import PackageStore
        from ols_platform.tuning.web import TuneService

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = PackageStore(root / "store")
            folder = root / "a2l"
            folder.mkdir()
            (folder / "diag.a2l").write_text('''EPK "SOFTWARE"
ADDR_EPK 0x40
/begin CHARACTERISTIC DFC_Fault "Fehlercode" CURVE 0x90
/end CHARACTERISTIC
''')
            app = TunerApp.__new__(TunerApp)
            app.store = store
            app.settings = Settings(store)
            app.settings.data["damos_dirs"] = [str(root / "existing")]
            app.settings.data["damos_extra_dir"] = str(folder)
            app.settings.save()
            app._damos = []
            app._damos_index_lock = threading.Lock()
            app.log = Mock()
            app.synchronous = True
            self.assertEqual(app.damos_folders(), [root / "existing", folder])
            self.assertEqual(Settings(store).data["damos_extra_dir"], str(folder))
            app.reindex_damos()
            self.assertEqual(len(app._damos), 1)
            data = bytearray(512)
            data[0x40:0x48] = b"SOFTWARE"
            service = TuneService(store, lambda: None, lambda _hint: {}, lambda: root, damos=lambda: app._damos)
            answer = service.analyze_dtc(bytes(data))
            self.assertEqual(answer["analysis"]["maps"][0]["name"], "DFC_Fault")
            self.assertIn("alleen lezen", answer["title"])
