"""A tuning added to a file that is already tuned: made on the factory file, put in only where the tune
in the file left those maps alone."""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ols_platform.tuning import generate as G  # noqa: E402
from ols_platform.tuning import on_top as T  # noqa: E402

SIZE = 4096
STOCK = bytes((i * 7) % 251 for i in range(SIZE))


def with_cells(image: bytes, cells: dict[int, bytes]) -> bytes:
    out = bytearray(image)
    for at, value in cells.items():
        out[at:at + len(value)] = value
    return bytes(out)


STAGE = {100: b"\xAA\xAA", 102: b"\xAB\xAB", 200: b"\xAC\xAC"}
POPS = {i: b"\xEE\xEE" for i in range(1000, 1100, 2)}


def made(output: bytes, level: str = "KNOWN_PAIR", profile: str = "pop_bang"):
    return G.GenerationResult(
        output=output, family_key="F|4096", variant_key="V", profile=profile, package_id="p", input_sha256="i",
        output_sha256="o", changes=[{"start": 1000, "end": 1100, "kind": "known_pair"}],
        allowed_ranges=[(1000, 1100)], identity={}, evidence_level=level, integrity={"ready_for_use": True},
        notes=["Exact hetzelfde origineel als in project P; de versie 'Pops' daarvan wordt gebruikt."])


class OnTopTests(unittest.TestCase):
    def run_on_top(self, tuned: bytes, pops: dict[int, bytes], profile: str = "pop_bang", level: str = "KNOWN_PAIR",
                   base=True):
        refused = G.GenerationRejected("already_tuned", "Dit bestand is al bewerkt.")
        asked = []

        def plain(data, profile_name, package, contracts, **options):
            asked.append((data, options.get("test")))
            if data == STOCK:
                return made(with_cells(STOCK, pops), level, profile_name)
            raise refused

        found = {"data": STOCK, "sha": "s" * 64, "differs": 6, "project": "P.ols", "vehicle": "Golf"} if base else None
        with mock.patch.object(G, "_generate_checked", plain), mock.patch.object(T, "find_base", lambda d, p: found), \
                mock.patch("ols_platform.tuning.checksums.CORRECTION_ENABLED", False):
            result = G.generate(tuned, profile, object(), {}, on_top=True, test=True)
        self.assertEqual(asked[-1], (STOCK, False))  # the addition itself is never a TEST
        return result

    def test_pops_are_added_and_the_tune_in_the_file_stays(self):
        tuned = with_cells(STOCK, STAGE)
        result = self.run_on_top(tuned, POPS)
        self.assertEqual(result.output, with_cells(tuned, POPS))
        self.assertEqual(result.evidence_level, "COMBINED")
        self.assertEqual(result.identity["on_top_of"], "s" * 64)
        self.assertTrue(result.notes[0].startswith("TOEGEVOEGD AAN UW GETUNEDE BESTAND"))
        self.assertIn("50 van 50 waarden", result.notes[2])
        self.assertEqual(result.allowed_ranges, [(1000, 1100)])

    def test_a_few_cells_both_set_take_the_pops_value_many_refuse(self):
        few = with_cells(with_cells(STOCK, STAGE), {1000: b"\x11\x11", 1002: b"\x12\x12"})
        result = self.run_on_top(few, POPS)
        self.assertEqual(result.output, with_cells(with_cells(STOCK, STAGE), POPS))
        self.assertTrue(any("2 cel(len)" in n for n in result.notes))
        many = with_cells(with_cells(STOCK, STAGE), {i: b"\x11\x11" for i in range(1000, 1080, 2)})
        with self.assertRaises(G.GenerationRejected) as ctx:
            self.run_on_top(many, POPS)
        self.assertEqual(ctx.exception.code, "already_tuned")
        self.assertIn("over elkaar", ctx.exception.message)
        # another tuning than pops never wins a cell
        with self.assertRaises(G.GenerationRejected):
            self.run_on_top(few, POPS, profile="vmax")

    def test_refused_when_already_in_not_proven_no_base_or_a_combination(self):
        tuned = with_cells(STOCK, STAGE)
        with self.assertRaises(G.GenerationRejected) as ctx:
            self.run_on_top(with_cells(tuned, POPS), POPS)
        self.assertIn("zit al in dit bestand", ctx.exception.message)
        with self.assertRaises(G.GenerationRejected) as ctx:
            self.run_on_top(tuned, POPS, level="TEST")
        self.assertIn("niet bewezen", ctx.exception.message)
        with self.assertRaises(G.GenerationRejected) as ctx:
            self.run_on_top(tuned, POPS, base=False)
        self.assertIn("fabrieksbestand", ctx.exception.message)
        refused = G.GenerationRejected("already_tuned", "Al bewerkt.")
        for profile in ("stage1+pop_bang", "dpf_off", "hardcut"):
            with self.assertRaises(G.GenerationRejected) as ctx:
                T.add_on_top(tuned, profile, object(), {}, refused, {})
            self.assertEqual(ctx.exception.code, "already_tuned")
        # without on_top (Kant-en-klaar, practice) a tuned file is refused as before
        with mock.patch.object(G, "_generate_checked", mock.Mock(side_effect=refused)):
            with self.assertRaises(G.GenerationRejected) as ctx:
                G.generate(tuned, "pop_bang", object(), {})
        self.assertEqual(ctx.exception.message, "Al bewerkt.")

    def test_a_transfer_that_recalculated_cells_becomes_an_addition_when_the_factory_file_is_known(self):
        tuned = with_cells(with_cells(STOCK, STAGE), {1000: b""})  # the tune set one pops cell
        recalculated = made(with_cells(tuned, {**POPS, 1000: b"ww"}), "DONOR_TRANSFER")
        recalculated.changes = [{"start": 1000, "end": 1100, "method": "omgerekend"}]

        def plain(data, profile_name, package, contracts, **options):
            return made(with_cells(STOCK, POPS)) if data == STOCK else recalculated

        found = {"data": STOCK, "sha": "s" * 64, "differs": 8, "project": "P.ols", "vehicle": ""}
        with mock.patch.object(G, "_generate_checked", plain), mock.patch.object(T, "find_base", lambda d, p: found),                 mock.patch("ols_platform.tuning.checksums.CORRECTION_ENABLED", False):
            result = G.generate(tuned, "pop_bang", object(), {}, on_top=True)
            self.assertEqual(result.output, with_cells(with_cells(STOCK, STAGE), POPS))  # the pops value, not 0x7777
            self.assertEqual(G.generate(tuned, "pop_bang", object(), {}).output, recalculated.output)
            # a file whose pops maps nobody touched is not a tuned file: the plain transfer stays
            self.assertIs(G.generate(with_cells(STOCK, STAGE), "pop_bang", object(), {}, on_top=True),
                          recalculated)
        with mock.patch.object(G, "_generate_checked", plain), mock.patch.object(T, "find_base", lambda d, p: None):
            self.assertIs(G.generate(tuned, "pop_bang", object(), {}, on_top=True), recalculated)  # no factory file

    def test_a_file_proven_tuned_gets_the_addition_where_its_software_lacks_the_tuning(self):
        """A bench read of a tuned car: its software is recognised as one without pops ('niet getraind'), the
        factory file has them. Once another tuning proved the tune, the addition is tried for that refusal too,
        and it replaces a TEST."""

        tuned = with_cells(STOCK, STAGE)
        found = {"data": STOCK, "sha": "s" * 64, "differs": 6, "project": "P.ols", "vehicle": ""}
        missing = G.GenerationRejected("profile_not_available", "Profiel Pop & Bang is niet getraind.")

        def plain(data, profile_name, package, contracts, **options):
            if data == STOCK:
                return made(with_cells(STOCK, POPS))
            raise missing

        def test_made(data, profile_name, package, contracts, **options):
            return made(with_cells(STOCK, POPS)) if data == STOCK else made(with_cells(tuned, {1000: b"ww"}), "TEST")

        with mock.patch.object(T, "find_base", lambda d, p: found),                 mock.patch("ols_platform.tuning.checksums.CORRECTION_ENABLED", False):
            with mock.patch.object(G, "_generate_checked", plain):
                with self.assertRaises(G.GenerationRejected) as ctx:  # not proven tuned: refused as before
                    G.generate(tuned, "pop_bang", object(), {}, on_top=True)
                self.assertIs(ctx.exception, missing)
                result = G.generate(tuned, "pop_bang", object(), {}, on_top=True, tuned=True)
                self.assertEqual(result.output, with_cells(tuned, POPS))
                self.assertEqual(result.evidence_level, "COMBINED")
                with self.assertRaises(G.GenerationRejected) as ctx:  # a refusal about the input stays
                    with mock.patch.object(G, "_generate_checked",
                                           mock.Mock(side_effect=G.GenerationRejected("input_encrypted", "x"))):
                        G.generate(tuned, "pop_bang", object(), {}, on_top=True, tuned=True)
                self.assertEqual(ctx.exception.code, "input_encrypted")
            with mock.patch.object(G, "_generate_checked", test_made):
                self.assertEqual(G.generate(tuned, "pop_bang", object(), {}, on_top=True).evidence_level, "TEST")
                result = G.generate(tuned, "pop_bang", object(), {}, on_top=True, tuned=True)
                self.assertEqual((result.evidence_level, result.output), ("COMBINED", with_cells(tuned, POPS)))

    def test_differing_bytes(self):
        self.assertEqual(T.differing_bytes(STOCK, with_cells(STOCK, STAGE), 100), 6)
        self.assertGreater(T.differing_bytes(STOCK, bytes(SIZE), 10), 10)


if __name__ == "__main__":
    unittest.main()
