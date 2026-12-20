"""The tuning list shows only what was made for this file (3 Dec 2026)."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ols_platform.tuning import choices as C  # noqa: E402
from ols_platform.tuning.generate import GenerationRejected  # noqa: E402


class Made:
    def __init__(self, evidence="KNOWN_PAIR"):
        self.evidence_level = evidence


class ChoicesTests(unittest.TestCase):
    def test_tune_aware_passes_a_proven_tune_on_and_refuses_a_test(self):
        from types import SimpleNamespace

        from ols_platform.tuning.choices import tune_aware
        from ols_platform.tuning.generate import GenerationRejected

        asked, seen = [], {}

        def generate(profile, tuned):
            asked.append((profile, tuned))
            if profile == "stage1":
                raise GenerationRejected("partially_tuned", "Half. Stage 1 zit al in dit bestand (9 van 9 waarden).")
            return SimpleNamespace(evidence_level="TEST" if profile == "vmax" else "COMBINED", identity={})

        make = tune_aware(generate, seen)
        self.assertEqual(make("vmax").evidence_level, "TEST")  # nothing proven yet
        with self.assertRaises(GenerationRejected):
            make("stage1")
        self.assertEqual(make("pop_bang").evidence_level, "COMBINED")
        with self.assertRaises(GenerationRejected) as ctx:
            make("vmax")
        self.assertEqual(ctx.exception.code, "test_on_tuned")
        self.assertEqual(asked, [("vmax", False), ("stage1", False), ("pop_bang", True), ("vmax", True)])

    def test_no_pops_or_burble_on_a_diesel_ecu(self):
        from ols_platform.tuning.choices import candidates

        found = [p for p, _l in candidates(["stage1", "pop_bang", "stage1+pop_bang"], [], ["vmax"], "EDC17C46|2097152")]
        self.assertEqual(found, ["stage1", "stage1+vmax"])  # Vmax only with a stage, never on its own
        petrol = [p for p, _l in candidates(["stage1", "pop_bang"], [], ["vmax"], "MED17.5.5|2097152 MED17.5.5")]
        self.assertIn("pop_bang", petrol)
        self.assertIn("burble", petrol)

    def test_short_reason_of_a_tuned_file_says_why_the_addition_failed(self):
        from ols_platform.tuning.choices import short_reason
        from ols_platform.tuning.on_top import ON_TOP_TRIED

        text = (f"Profiel Pop & Bang is niet getraind. Overzetten: niets. {ON_TOP_TRIED}: de tune die al in het "
                "bestand zit heeft 51 waarden veranderd die Pop & Bang ook zet (bijv. bij 0x6AE190). Dan zouden twee.")
        self.assertEqual(short_reason(text), "Er zit al een tune in, erbij zetten kan niet: de tune die al in het "
                         "bestand zit heeft 51 waarden veranderd die Pop & Bang ook zet")
        self.assertEqual(short_reason("Niet getraind. Meer."), "Niet getraind")

    def test_order_and_pops_with_vmax_are_not_hidden(self):
        found = C.candidates(["pop_bang+vmax", "stage2", "stage1+vmax", "stage1", "stage1+pop_bang+vmax"], [],
                             ["pop_bang", "vmax"])
        self.assertEqual([p for p, _label in found], ["stage1", "stage2", "pop_bang+vmax", "stage1+vmax", "stage1+pop_bang+vmax", "stage2+vmax", "pop_bang", "burble",
                                                     "stage1+pop_bang", "stage2+pop_bang"])  # combinations last
        self.assertTrue(C.offered("stage2+vmax"))
        self.assertTrue(C.offered("pop_bang+vmax@12"))
        self.assertFalse(C.offered("vmax"))  # the user, 13 Dec 2026: no Vmax on its own
        self.assertFalse(C.offered("vmax@250"))
        self.assertTrue(C.offered("stage1+vmax"))

    def test_refusal_summary_shows_reason_without_claiming_a_match(self):
        reasons = [("Stage 1", "Geen passend origineel gevonden. Nog meer details."),
                   ("KAT OFF", "Wijziging niet geplaatst. Andere details.")]
        text = C.refusal_summary(reasons)
        self.assertIn("Stage 1: Geen passend origineel gevonden", text)
        self.assertIn("KAT OFF: Wijziging niet geplaatst", text)
        self.assertNotIn("Meer redenen", text)
        self.assertIn("Meer redenen", C.refusal_summary(reasons, limit=1))
        self.assertIn("geen tuning", C.refusal_summary([]))

    def test_only_made_tunings_and_test_label(self):
        def make(profile):
            if profile == "stage2":
                raise GenerationRejected("layout_mismatch", "Rond gebied 0x10 wijkt af. Meer tekst.")
            return Made("TEST" if profile == "pop_bang" else "KNOWN_PAIR")

        checked = C.check_all(make, [("stage1", "Stage 1"), ("stage2", "Stage 2"), ("pop_bang", "Pop & Bang")])
        self.assertEqual([(p, label) for p, label, _r in checked["ok"]],
                         [("stage1", "Stage 1"), ("pop_bang", "Pop & Bang (TEST)")])
        self.assertEqual(C.short_reason(checked["no"][0][1]), "Rond gebied 0x10 wijkt af")
        self.assertIsNone(C.edited_note(checked["no"]))
        self.assertEqual(C.label_of("Pop & Bang (TEST)", Made("DONOR_TRANSFER")), "Pop & Bang")

    def test_tuned_file_says_what_was_done_and_offers_what_can_be_added(self):
        def make(profile):
            if profile == "pop_bang":  # added to the tune in the file (on_top)
                return Made()
            raise GenerationRejected("already_tuned", "Dit bestand is al getuned: Stage 1 van project X.")

        checked = C.check_all(make, [("stage1", "Stage 1"), ("pop_bang", "Pop & Bang")])
        self.assertEqual([p for p, _l, _r in checked["ok"]], ["pop_bang"])
        self.assertIn("Stage 1 van project X", C.edited_note(checked["no"]))

    def test_a_bug_in_one_tuning_hides_only_that_one(self):
        def make(profile):
            if profile == "vmax":
                raise RuntimeError("kapot")
            return Made()

        checked = C.check_all(make, [("vmax", "Vmax"), ("stage1", "Stage 1")])
        self.assertEqual([p for p, _l, _r in checked["ok"]], ["stage1"])


class ShownLabelTests(unittest.TestCase):
    def test_the_desktop_list_shows_the_match_behind_a_choice(self):
        class R:
            evidence_level, identity, notes, changes = "KNOWN_PAIR", {}, [], []

        self.assertEqual(C.shown_label("Stage 1", R()), "Stage 1 – match 100%")
        R.evidence_level, R.identity = "COMBINED", {"on_top_of": "x", "added_cells": 5, "verification": "VERIFIED 100%"}
        self.assertEqual(C.shown_label("Pop & Bang", R()), "Pop & Bang (erbij) – match 100%")
        R.evidence_level, R.identity = "TEST", {}
        self.assertEqual(C.shown_label("Vmax (TEST)", R()), "Vmax (TEST) – NIET GEVERIFIEERD (TEST)")

    def test_the_file_that_drove_on_the_car_is_shown_as_proven(self):
        """The user, 5 Dec 2026: the BMW G20 tune that drove perfectly showed 'GEDEELTELIJK 81%'. Only the very
        bytes that drove count: the same example giving other bytes stays partial."""

        class R:
            evidence_level, changes = "DONOR_TRANSFER", []
            notes = ["109 van 109 wijzigingen geplaatst (109 verschoven)."]
            identity = {"similarity": 0.818, "verification": "PARTIAL", "car_proven": True, "car_proven_exact": True}

        self.assertEqual(C.shown_label("Stage 1", R()), "Stage 1 – 100% OP DE AUTO BEWEZEN (voorbeeld 81% gelijk)")
        R.identity = dict(R.identity, car_proven_exact=False)
        self.assertEqual(C.shown_label("Stage 1", R()), "Stage 1 – GEDEELTELIJK 81% – andere software")

    def test_another_software_is_never_shown_as_100(self):
        """The user, 5 Dec 2026: a 97% match is never 100%; a BMW tune from other software showed 100% and
        the car did not drive."""

        class R:
            evidence_level, changes = "DONOR_TRANSFER", []
            notes = ["109 van 109 wijzigingen geplaatst (109 verschoven)."]
            identity = {"similarity": 1.0, "verification": "PARTIAL"}

        self.assertEqual(C.shown_label("Stage 1", R()), "Stage 1 – GEDEELTELIJK 99% – andere software")
        R.identity = {"similarity": 0.97, "verification": "PARTIAL"}
        self.assertEqual(C.match_info(R())[0], 97)
        R.identity = {"similarity": 0.9995, "verification": "VERIFIED 100%"}
        self.assertEqual(C.shown_label("Stage 1", R()), "Stage 1 – match 100%")
        R.identity = {"similarity": 0.99}  # nothing said about the software: not verified
        self.assertEqual(C.match_info(R())[0], 99)


class CombinationTests(unittest.TestCase):
    def test_a_combination_tried_for_its_stage_is_settled_by_a_part_that_failed(self):
        calls = []

        def make(profile):
            calls.append(profile)
            if profile == "pop_bang":
                raise GenerationRejected("profile_not_available", "geen voorbeeld")

            class R:
                evidence_level, identity, notes, changes, output_sha256 = "KNOWN_PAIR", {}, [], [], profile
            return R()

        found = [("stage1", "Stage 1"), ("pop_bang", "Pop & Bang (TEST)"), ("stage1+pop_bang", "Stage 1 + Pop & Bang (TEST)")]
        checked = C.check_all(make, found)
        self.assertEqual(calls, ["stage1", "pop_bang"])  # the combination is not tried
        self.assertEqual([p for p, _l, _r in checked["ok"]], ["stage1"])
        self.assertIn("combinatie", checked["no"][-1][1])
        # a combination the library has itself is tried whatever its parts did
        self.assertIsNone(C.part_failed("stage1+pop_bang", "Stage 1 + Pop & Bang", {"pop_bang"}))


class TunedNoteTests(unittest.TestCase):
    def test_a_file_that_already_holds_a_tune_is_always_said(self):
        why = ("Er zit al een tune in, erbij zetten kan niet: Stage 1 zit al in dit bestand (453 van 453 waarden "
               "staan er al zo).")
        note = C.tuned_note(["Profiel Vmax is niet getraind", why])
        self.assertTrue(note.startswith("Stage 1 zit al in dit bestand (453 van 453 waarden staan er al zo)."))
        self.assertIn("niet het fabrieksbestand", note)
        self.assertIsNone(C.tuned_note(["Profiel Vmax is voor deze softwarevariant niet getraind", None]))
        self.assertIn("al een tune", C.tuned_note([], added=True))  # a choice was made as an addition


class GearboxTests(unittest.TestCase):
    def test_a_gearbox_file_gets_gearbox_choices_and_no_engine_tunings(self):
        from ols_platform.tuning.ols_versions import classify_profile

        for key in ("DQ250|1048576", "ZF8HP|2097152", "DL501 GEN2|a", "EGS52|y"):
            self.assertTrue(C.is_gearbox(key), key)
        for key in ("MED17.5|2097152", "EDC17C46|2097152", "SIMOS18|x", "MEVD17.2.G|x", "SID807|x", "ME7.5|z"):
            self.assertFalse(C.is_gearbox(key), key)
        self.assertEqual([classify_profile(n) for n in ("TCU Tuning", "DSG-Remap", "gearbox_mod", "dsg stage 1")],
                         ["gearbox", "gearbox", "gearbox", "stage1"])
        self.assertEqual(classify_profile("Stage 1 met TCU tuning"), "stage1")  # an engine tune stays its stage
        self.assertEqual(classify_profile("Gearbox_mod is ok 10% shift 350nm launch"), "launch_control")
        found = C.candidates(["stage1", "launch_control", "gearbox", "e85", "pop_bang"], [], ["vmax"], "DQ250|1048576")
        self.assertEqual(found, [("stage1", "Versnellingsbak: Stage 1"),
                                 ("launch_control", "Versnellingsbak: Launch control"),
                                 ("gearbox", "Versnellingsbak-tune"),
                                 # always tried, shown only when it can be made (17 Dec 2026)
                                 ("stage3", "Versnellingsbak: Stage 3 (TEST)")])


class PracticeMemoryTests(unittest.TestCase):
    def test_practice_leaves_room_for_the_server(self):
        from ols_platform.tuning.practice import practice_workers

        self.assertEqual(practice_workers(4, 32), 1)  # was 4 x 10 GB on this 32 GB pc: server unusable
        self.assertEqual(practice_workers(4, 48), 3)
        self.assertEqual(practice_workers(4, 128), 4)
        self.assertEqual(practice_workers(4, 8), 1)
        self.assertEqual(practice_workers(4, None), 1)
        self.assertEqual(practice_workers(7, 96, 60), 5)  # what is free now counts too: the app's workers hold memory
        self.assertEqual(practice_workers(7, 96, 90), 7)
        self.assertEqual(practice_workers(7, 96, 10), 1)


class OtherTuneTests(unittest.TestCase):
    def test_one_piece_of_another_tune_is_no_proof(self):
        from ols_platform.tuning.generate import _check_zones

        def zone(at, label="Stage 1"):
            return {"label": label, "profile": "stage1", "start": at, "end": at + 8,
                    "original": bytes(range(at % 7, at % 7 + 8)).hex(), "tuned": bytes([1, 2, 3, 4, 5, 6, 7, at % 250]).hex()}

        zones = [zone(16 * i) for i in range(4)]
        data = bytearray([0xEE] * 128)
        data[0:8] = bytes.fromhex(zones[0]["tuned"])  # 1 of 4 pieces: other software's stock value
        _check_zones({"modification_zones": zones}, bytes(data), "pop_bang")
        data[16:24] = bytes.fromhex(zones[1]["tuned"])  # 2 of 4: the tune is in the file
        with self.assertRaises(GenerationRejected) as ctx:
            _check_zones({"modification_zones": zones}, bytes(data), "pop_bang")
        self.assertEqual(ctx.exception.code, "other_modification_present")


class MatchProofTests(unittest.TestCase):
    """Every choice shows its match % and the proof that the maps are in this file."""

    def made(self, level, notes=(), identity=None, changes=()):
        r = Made(level)
        r.notes, r.identity, r.changes = list(notes), identity or {}, list(changes)
        return r

    def test_match_percent_and_proof(self):
        self.assertEqual(C.match_info(self.made("KNOWN_PAIR"))[0], 100)
        self.assertEqual(C.match_info(self.made("MULTI_PROJECT"))[0], 100)
        percent, proof = C.match_info(self.made("DONOR_TRANSFER", ["Overgezet van X", "206 van 206 wijzigingen geplaatst (198 verschoven)."]))
        self.assertEqual(percent, 99)  # all placed, but nothing says it is this software
        self.assertIn("206 van 206", proof)
        verified = self.made("DONOR_TRANSFER", ["206 van 206 wijzigingen geplaatst (206 zelfde plek)."],
                             {"verification": "VERIFIED 100%"})
        self.assertEqual(C.match_info(verified)[0], 100)
        combined = self.made("COMBINED", ["Stage 1: 40 van 40 wijzigingen geplaatst (exact).",
                                          "Vmax: 9 van 10 wijzigingen geplaatst (verschoven)."])
        self.assertEqual(C.match_info(combined)[0], 90)  # the weakest part counts
        damos = self.made("TEST", identity={"variant": "damos:EPK"}, changes=[{}, {}, {}])
        self.assertEqual(C.match_info(damos), (None, "op kaartnaam via de damos van deze software: 3 kaarten gevonden en aangepast"))


class SameFileTests(unittest.TestCase):
    def test_burble_equal_to_pops_is_not_offered(self):
        from types import SimpleNamespace

        from ols_platform.tuning.choices import check_all

        files = {"pop_bang": b"pops-15", "burble": b"pops-15", "stage1": b"s1"}
        made = check_all(lambda p: SimpleNamespace(output=files[p], evidence_level="KNOWN_PAIR", identity={},
                                                   notes=[]),
                         [("stage1", "Stage 1"), ("pop_bang", "Pop & Bang"), ("burble", "Burble")])
        self.assertEqual([p for p, _l, _r in made["ok"]], ["stage1", "pop_bang"])
        self.assertIn("hetzelfde bestand", made["no"][0][1])
        files["burble"] = b"pops-15-other"
        made = check_all(lambda p: SimpleNamespace(output=files[p], evidence_level="KNOWN_PAIR", identity={},
                                                   notes=[]),
                         [("pop_bang", "Pop & Bang"), ("burble", "Burble")])
        self.assertEqual([p for p, _l, _r in made["ok"]], ["pop_bang", "burble"])


if __name__ == "__main__":
    unittest.main()
