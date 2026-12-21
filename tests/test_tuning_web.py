"""The app in the browser of another PC: only this PC and Tailscale, all work on this PC."""

import json
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from tuning_fixtures import make_pair  # noqa: E402

from ols_platform.tuning.package import PackageStore, build_package  # noqa: E402
from ols_platform.tuning.web import TuneService, WebServer, allowed_client  # noqa: E402


class PageJavascriptTests(unittest.TestCase):
    def test_rendered_page_javascript_has_valid_syntax(self):
        import shutil
        import subprocess
        from ols_platform.tuning.web import PAGE

        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js is niet geïnstalleerd")
        script = PAGE.split("<script>", 1)[1].split("</script>", 1)[0]
        checked = subprocess.run([node, "--check"], input=script, text=True, capture_output=True)
        self.assertEqual(checked.returncode, 0, checked.stderr)


class AddressTests(unittest.TestCase):
    def test_only_this_pc_and_tailscale(self):
        for address in ("127.0.0.1", "100.64.0.1", "100.117.16.25", "100.127.255.254"):
            self.assertTrue(allowed_client(address), address)
        for address in ("192.168.1.5", "10.0.0.2", "100.128.0.1", "8.8.8.8", "0.0.0.0", "x"):
            self.assertFalse(allowed_client(address), address)


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.pair = make_pair(1)
        self.store = PackageStore(root / "store")
        self.store.install(build_package([self.pair, make_pair(2, scale=0.95)]))
        package = self.store.load_active()
        self.out = root / "uit"
        options = {"min_similarity": 0.7, "min_coverage": 1.0, "family_floor": {}}
        service = TuneService(self.store, lambda: package, lambda hint: dict(options, hint=hint), lambda: self.out)
        self.web = WebServer(service, port=0)
        self.addresses = self.web.start(hosts=["127.0.0.1", "192.168.1.5", "0.0.0.0"])
        self.base = self.addresses[0]

    def tearDown(self):
        self.web.stop()
        self.tmp.cleanup()

    def post(self, path, body, headers=None):
        request = urllib.request.Request(self.base + path, data=body, headers=headers or {}, method="POST")
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read())

    def test_dtc_analysis_accepts_a_file_without_any_tuning_example(self):
        data = b"\0" * 300 + b"P0123\0" + b"\0" * 300
        answer = self.post("/api/dtc-analyze", data)
        self.assertEqual(answer["analysis"]["strings"][0]["code"], "P0123")
        self.assertIn("onbevestigd", answer["text"])
        with urllib.request.urlopen(self.base + "/", timeout=10) as response:
            page = response.read().decode()
            self.assertIn("DTC-analyse · apart van tuning", page)
            self.assertIn('id="dtc_result"', page)
            self.assertIn('id="dtc_table"', page)
            self.assertIn("Bibliotheek → Instellingen", page)

    def test_web_logs_candidates_and_refusal_for_diagnostics(self):
        from unittest.mock import Mock

        log = self.web.service.log = Mock()
        opened = self.post("/api/open", self.pair.original, {"X-File-Name": "auto.bin"})
        candidate = next(c for c in opened["candidates"] if c["profile"] == "stage2")
        result = self.post("/api/check", json.dumps({"token": opened["token"], "profile": candidate["profile"]}).encode())
        self.assertFalse(result["ok"])
        messages = [str(c) for c in log.info.call_args_list]
        self.assertTrue(any("kandidaten" in x for x in messages))
        self.assertTrue(any("OPF/GPF OFF" in x for x in messages))
        self.assertTrue(any("tuning niet beschikbaar" in x and "stage2" in x for x in messages))

    def test_never_listens_on_the_network(self):
        self.assertEqual(len(self.addresses), 1)
        self.assertTrue(self.base.startswith("http://127.0.0.1:"))

    def test_open_tune_and_download(self):
        with urllib.request.urlopen(self.base + "/", timeout=10) as response:
            self.assertIn("OLS Tuner", response.read().decode())
        opened = self.post("/api/open", self.pair.original, {"X-File-Name": "klant%20auto.bin"})
        self.assertIn("stage1", [c["profile"] for c in opened["candidates"]])
        self.assertIn("Stage 2 (TEST)", [c["label"] for c in opened["candidates"]])
        token = opened["token"]
        # every candidate is made first; the page lists only what worked
        checked = {c["profile"]: self.post("/api/check", json.dumps({"token": token, "profile": c["profile"]}).encode())
                   for c in opened["candidates"]}
        self.assertTrue(checked["stage1"]["ok"])
        self.assertFalse(checked["stage2"]["ok"])  # no Stage 2 example of any kind: not offered
        self.assertTrue(checked["stage2"]["reason"])
        self.assertNotIn("pop_bang+vmax", checked)
        page = urllib.request.urlopen(self.base + "/", timeout=10).read().decode()
        self.assertIn("/api/check", page)
        self.assertNotIn("kan niet getuned worden", page)
        tuned = self.post("/api/tune", json.dumps({"token": token, "profile": "stage1", "level": 0}).encode())
        self.assertTrue(tuned["ok"])
        self.assertFalse(tuned["ready"])  # checksum rule only in the app on this PC
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(f"{self.base}/api/bin?token={token}", timeout=30)
        self.assertEqual(ctx.exception.code, 400)
        self.store.set_contract(tuned_family(self.store, self.pair), "FLASH_TOOL_CORRECTS_ON_WRITE", "test: flashprogramma corrigeert")
        tuned = self.post("/api/tune", json.dumps({"token": token, "profile": "stage1", "level": 0}).encode())
        self.assertTrue(tuned["ready"])
        with urllib.request.urlopen(f"{self.base}/api/bin?token={token}", timeout=30) as response:
            self.assertEqual(response.read(), self.pair.tuned)
            self.assertIn("klant auto_Stage-1_", response.headers["Content-Disposition"])
        self.assertEqual(len(list(self.out.glob("*.bin"))), 1)  # also kept on this PC, with its report

    def test_a_tuned_file_offers_what_can_be_added_and_never_a_test(self):
        from types import SimpleNamespace
        from unittest import mock

        from ols_platform.tuning.generate import GenerationRejected
        from ols_platform.tuning.on_top import ON_TOP_TRIED

        opened = self.post("/api/open", self.pair.original, {"X-File-Name": "getuned.bin"})
        service = self.web.service
        service.sessions[opened["token"]]["candidates"].update(pop_bang="Pop & Bang", vmax="Vmax (TEST)")

        def prepare(session, profile, level, avoid=None):
            if profile == "stage1":
                raise GenerationRejected("already_tuned", f"Al bewerkt. {ON_TOP_TRIED}: Stage 1 zit al in dit bestand.")
            added = profile == "pop_bang"
            return SimpleNamespace(evidence_level="COMBINED" if added else "TEST", notes=[], changes=[],
                                   identity={"on_top_of": "s", "added_cells": 50, "verification": "VERIFIED 100%"} if added
                                   else {}), False, 1.0, b""

        def check(profile):
            return self.post("/api/check", json.dumps({"token": opened["token"], "profile": profile}).encode())

        with mock.patch.object(service, "_prepare", prepare):
            first, pops, test = check("stage1"), check("pop_bang"), check("vmax")
        self.assertTrue(first["edited"] and not first["ok"])
        self.assertEqual((pops["ok"], pops["label"], pops["match"], pops["on_top"]), (True, "Pop & Bang (erbij)", 100, True))
        self.assertFalse(test["ok"])
        self.assertIn("TEST", test["text"])

    def test_a_proven_tune_makes_the_next_choices_additions(self):
        from unittest import mock

        from ols_platform.tuning import generate as G
        from ols_platform.tuning.on_top import ON_TOP_TRIED

        opened = self.post("/api/open", self.pair.original, {"X-File-Name": "bench.bin"})
        service = self.web.service
        service.sessions[opened["token"]]["candidates"].update(pop_bang="Pop & Bang (TEST)")
        asked = []

        def generate(data, profile, package, contracts, **options):
            asked.append((profile, options.get("tuned")))
            if profile == "stage1":
                raise G.GenerationRejected("partially_tuned", f"Half bewerkt. {ON_TOP_TRIED}: de tune die al in het "
                                           "bestand zit heeft 28 waarden veranderd die Stage 1 ook zet.")
            raise G.GenerationRejected("profile_not_available", "Niet getraind.")

        with mock.patch.object(G, "generate", generate),                 mock.patch("ols_platform.tuning.result_cache.load", lambda *a, **k: None),                 mock.patch("ols_platform.tuning.result_cache.save", lambda *a, **k: None):
            for profile in ("pop_bang", "stage1", "pop_bang"):
                self.post("/api/check", json.dumps({"token": opened["token"], "profile": profile}).encode())
        self.assertEqual(asked, [("pop_bang", False), ("stage1", False), ("pop_bang", True)])

    def test_checksum_button_report_verify_explain_proposal(self):
        """Everything of the app's main screen also works on the page."""

        opened = self.post("/api/open", self.pair.original, {"X-File-Name": "auto.bin"})
        token = opened["token"]
        tuned = self.post("/api/tune", json.dumps({"token": token, "profile": "stage1", "level": 0}).encode())
        self.assertFalse(tuned["ready"])
        self.assertIn("Wordt de checksum voor ECU", tuned["checksum_question"])
        self.assertIn("Checksum vastleggen", tuned["text"])
        with self.assertRaises(urllib.error.HTTPError):  # no report before a BIN is made
            urllib.request.urlopen(f"{self.base}/api/report?token={token}", timeout=30)
        fixed = self.post("/api/checksum", json.dumps({"token": token}).encode())
        self.assertTrue(fixed["ready"])
        self.assertIsNone(fixed["checksum_question"])
        family = tuned_family(self.store, self.pair)
        self.assertEqual(self.store.contracts()[family]["contract"], "FLASH_TOOL_CORRECTS_ON_WRITE")
        with urllib.request.urlopen(f"{self.base}/api/bin?token={token}", timeout=30) as response:
            self.assertEqual(response.read(), self.pair.tuned)
        with urllib.request.urlopen(f"{self.base}/api/report?token={token}", timeout=30) as response:
            self.assertEqual(response.read(), next(self.out.glob("*.rapport.json")).read_bytes())
        checked = self.post("/api/verify", self.pair.tuned, {"X-File-Name": "na%20winols.bin"})
        self.assertIn(checked["kind"], ("ok", "warn", "error"))
        self.assertIn("na winols.bin", checked["title"])
        try:  # with this tiny library there may be no proposal: then a clear refusal, never a crash
            with urllib.request.urlopen(f"{self.base}/api/proposal?token={token}&profile=stage1", timeout=60) as r:
                self.assertIn("kaartvoorstel", r.headers["Content-Disposition"])
        except urllib.error.HTTPError as exc:
            self.assertEqual(exc.code, 400)
            self.assertTrue(json.loads(exc.read())["error"])
        explained = self.post("/api/explain", json.dumps({"token": token}).encode())
        self.assertIn("Invoer:", explained["text"])
        page = urllib.request.urlopen(self.base + "/", timeout=10).read().decode()
        for label in ("Checksum vastleggen", "Checksum controleren", "Uitleg: welke referentie past?",
                      "Kaartvoorstel", "Rapport", "Nieuwe versie", "Zachter", "Harder"):
            self.assertIn(label, page)

    def test_page_waits_while_the_library_loads(self):
        service = self.web.service
        loaded, service.package = service.package, lambda: None
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.post("/api/open", self.pair.original, {"X-File-Name": "a.bin"})
        self.assertEqual(ctx.exception.code, 503)
        self.assertTrue(json.loads(ctx.exception.read())["loading"])
        service.package = loaded  # loaded: the same request now simply works
        self.assertIn("token", self.post("/api/open", self.pair.original, {"X-File-Name": "a.bin"}))
        page = urllib.request.urlopen(self.base + "/", timeout=10).read().decode()
        self.assertIn("De bibliotheek wordt nog geladen", page)
        self.assertIn("j.loading", page)

    def test_unknown_session_is_refused(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.post("/api/tune", json.dumps({"token": "x", "profile": "stage1", "level": 0}).encode())
        self.assertEqual(ctx.exception.code, 400)


class SameAsAppTests(unittest.TestCase):
    """Versions, 'Nieuwe versie' and the bench/boot warning, as in the app."""

    def setUp(self):
        from test_tuning_new_version import other_tune, pair_of

        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.pair = make_pair(1)
        self.second = pair_of(self.pair, self.pair.original, other_tune(self.pair.original), 50)
        store = PackageStore(root / "store")
        store.install(build_package([self.pair, self.second]))
        package = store.load_active()
        store.set_contract(tuned_family(store, self.pair), "FLASH_TOOL_CORRECTS_ON_WRITE", "test: flashprogramma corrigeert")
        options = {"min_similarity": 0.7, "min_coverage": 1.0, "family_floor": {}}
        self.service = TuneService(store, lambda: package, lambda hint: dict(options, hint=hint), lambda: root / "uit")

    def tearDown(self):
        self.tmp.cleanup()

    def test_versions_new_version_and_bench_warning(self):
        opened = self.service.recognise("klant_Bench_NR.bin", self.pair.original)
        labels = [c["label"] for c in opened["candidates"]]
        self.assertEqual(sum("– versie:" in label for label in labels), 2)  # both versions of this original
        first = self.service.tune(opened["token"], "stage1", 0)
        self.assertTrue(first["text"].startswith("LET OP – Bench-uitlezing"))
        version_one = self.service._session(opened["token"])["result"].output
        second = self.service.new_version(opened["token"], "stage1", 0)
        self.assertEqual((second["version"], second["title"]), (2, "Versie 2 – Klaar om te maken"))
        self.assertIn("VERSIE 2", second["text"])
        name, data = self.service.make_bin(opened["token"])
        self.assertIn("_v2_", name)
        self.assertEqual({version_one, data}, {self.pair.tuned, self.second.tuned})  # two different real tunes
        third = self.service.new_version(opened["token"], "stage1", 0)
        self.assertTrue(third["keep"])
        self.assertEqual(third["title"], "Geen versie 3")

    def test_engine_file_under_the_tcu_button_is_refused_with_the_button_to_press(self):
        from ols_platform.tuning.web import WrongUnit

        with self.assertRaises(WrongUnit) as refused:
            self.service.recognise("klant.bin", self.pair.original, "tcu")
        self.assertEqual(refused.exception.unit, "ecu")
        self.assertIn("Druk op de knop ECU", str(refused.exception))
        self.assertEqual(self.service.sessions, {})  # nothing was started for the wrong kind
        for kind in ("ecu", ""):  # the right button, and no choice at all (older pages, scripts)
            self.assertEqual(self.service.recognise("klant.bin", self.pair.original, kind)["unit"], "ecu")


class UnknownCarTests(unittest.TestCase):
    """Nothing of this car in the library: TEST choices, and an honest refusal when even that has no example."""

    def test_unknown_file(self):
        import random

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = PackageStore(root / "store")
            store.install(build_package([make_pair(1), make_pair(2, scale=0.95)]))
            package = store.load_active()
            options = {"min_similarity": 0.7, "min_coverage": 1.0, "family_floor": {}}
            service = TuneService(store, lambda: package, lambda hint: dict(options, hint=hint), lambda: root / "uit")
            unknown = bytes(random.Random(5).choice(b"\x00\x01\x02\x03\x80\x81\xff\xfe\x10\x11") for _ in range(70000))
            opened = service.recognise("onbekende auto.bin", unknown)
            self.assertEqual(opened["ecu"], "onbekend")
            self.assertTrue(opened["notice"])
            labels = [c["label"] for c in opened["candidates"]]
            self.assertEqual(labels[:3], ["Stage 1 (TEST)", "Stage 2 (TEST)", "Pop & Bang (TEST)"])
            answer = service.check(opened["token"], "stage1")
            self.assertFalse(answer["ok"])  # no example at all: nothing is invented, and it is not offered
            self.assertIn("Ook een TEST kan niet", answer["text"])
            with self.assertRaises(LookupError):
                service.recognise("versleuteld.bin", bytes(range(256)) * 256)


def tuned_family(store, pair) -> str:
    package = store.load_active()
    return next(f["family_key"] for f in package["families"])


if __name__ == "__main__":
    unittest.main()
