"""'Nieuwe versie': when a tune does not work on the car, another real tune
from the library (another example, other bytes), never an invented one."""

import dataclasses
import hashlib
import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_tuning_transfer import with_other_sw  # noqa: E402
from tuning_fixtures import make_pair, make_stage1  # noqa: E402

from ols_platform.tuning.generate import GenerationRejected, generate  # noqa: E402
from ols_platform.tuning.package import PackageStore, build_package  # noqa: E402


def other_tune(original: bytes) -> bytes:
    """Stage 1 from another tuner: the first map a little higher."""

    tuned = bytearray(make_stage1(original))
    for i in range(0x4000, 0x4000 + 2 * 16, 2):
        struct.pack_into("<H", tuned, i, struct.unpack_from("<H", tuned, i)[0] + 40)
    return bytes(tuned)


def pair_of(base, original: bytes, tuned: bytes, seed: int):
    o_sha, t_sha = hashlib.sha256(original).hexdigest(), hashlib.sha256(tuned).hexdigest()
    record = dict(base.record, project_sha256=f"proj{seed:04d}", project_name=f"synthetic-{seed}.ols",
                  original_sha256=o_sha, tuned_sha256=t_sha)
    return dataclasses.replace(base, pair_id=hashlib.sha256(f"{o_sha}:{t_sha}".encode()).hexdigest()[:16],
                               original=original, tuned=tuned, record=record)


def avoid_of(*results) -> set[str]:
    from ols_platform.tuning.app import versions_avoid

    return {x for r in results for x in versions_avoid(r)}


class NewVersionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pair = make_pair(1)

    def test_known_original_gives_its_other_version_then_stops(self):
        second = pair_of(self.pair, self.pair.original, other_tune(self.pair.original), 50)
        package = build_package([self.pair, second])
        first = generate(self.pair.original, "stage1", package, {})
        again = generate(self.pair.original, "stage1", package, {}, avoid=avoid_of(first))
        self.assertEqual({first.output, again.output}, {self.pair.tuned, second.tuned})
        self.assertEqual(again.evidence_level, "KNOWN_PAIR")
        with self.assertRaises(GenerationRejected) as ctx:
            generate(self.pair.original, "stage1", package, {}, avoid=avoid_of(first, again))
        self.assertEqual(ctx.exception.code, "no_other_version")

    def test_transfer_takes_the_next_example(self):
        near = with_other_sw(self.pair.original, noise=0.02, seed=9)
        package = build_package([self.pair, pair_of(self.pair, near, other_tune(near), 51)])
        data = with_other_sw(self.pair.original, noise=0.03)
        first = generate(data, "stage1", package, {})
        self.assertEqual(first.evidence_level, "DONOR_TRANSFER")
        again = generate(data, "stage1", package, {}, avoid=avoid_of(first))
        self.assertEqual(again.evidence_level, "DONOR_TRANSFER")
        self.assertNotEqual(again.identity["donor_original"], first.identity["donor_original"])
        self.assertNotEqual(again.output, first.output)
        self.assertEqual({first.output, again.output}, {make_stage1(data), other_tune(data)})
        with self.assertRaises(GenerationRejected) as ctx:
            generate(data, "stage1", package, {}, avoid=avoid_of(first, again))
        self.assertEqual(ctx.exception.code, "no_other_version")

    def test_the_same_tune_from_another_example_is_no_new_version(self):
        near = with_other_sw(self.pair.original, noise=0.02, seed=9)
        package = build_package([self.pair, pair_of(self.pair, near, make_stage1(near), 52)])
        data = with_other_sw(self.pair.original, noise=0.03)
        first = generate(data, "stage1", package, {})
        with self.assertRaises(GenerationRejected) as ctx:
            generate(data, "stage1", package, {}, avoid=avoid_of(first))
        self.assertEqual(ctx.exception.code, "no_other_version")

    def test_a_version_that_changes_far_more_is_passed_over(self):
        # 'StageX+Crackles' as a second pop & bang: a whole stage tune inside it
        small = bytearray(self.pair.original)
        for i in range(0x4000, 0x4008, 2):
            struct.pack_into("<H", small, i, struct.unpack_from("<H", small, i)[0] + 40)
        first = pair_of(self.pair, self.pair.original, bytes(small), 53)
        package = build_package([first, self.pair])  # self.pair: full stage 1, far more bytes
        used = {f"pair:{first.pair_id}", f"tune:{hashlib.sha256(first.tuned).hexdigest()}"}
        changed = sum(1 for a, b in zip(first.original, first.tuned) if a != b)
        self.assertEqual(generate(self.pair.original, "stage1", package, {}, avoid=used).output, self.pair.tuned)
        with self.assertRaises(GenerationRejected) as ctx:
            generate(self.pair.original, "stage1", package, {}, avoid=used | {f"bytes:{changed}"})
        self.assertEqual(ctx.exception.code, "no_other_version")

    def test_a_new_version_never_tunes_an_already_tuned_file(self):
        package = build_package([self.pair])
        with self.assertRaises(GenerationRejected) as ctx:
            generate(self.pair.tuned, "stage1", package, {}, avoid={"orig:x"})
        self.assertIn(ctx.exception.code, ("already_tuned", "partially_tuned", "possibly_tuned"))


try:
    import tkinter as tk

    _root = tk.Tk()
    _root.destroy()
    HAVE_DISPLAY = True
except Exception:  # no tkinter or no display
    HAVE_DISPLAY = False


@unittest.skipUnless(HAVE_DISPLAY, "tkinter met scherm niet beschikbaar")
class NewVersionButtonTests(unittest.TestCase):
    def setUp(self):
        from ols_platform.tuning.app import TunerApp

        self.tmp = tempfile.TemporaryDirectory()
        self.root_dir = Path(self.tmp.name)
        self.store = PackageStore(self.root_dir / "store")
        self.tk = tk.Tk()
        self.tk.withdraw()
        self.app = TunerApp(self.tk, self.store, synchronous=True)
        self.app.settings.data["output_dir"] = str(self.root_dir / "uit")

    def tearDown(self):
        import gc

        self.app.close()
        self.tk.destroy()
        self.app = None
        gc.collect()
        self.tmp.cleanup()

    def test_button_makes_version_two_then_says_there_is_no_third(self):
        from unittest import mock

        pair = make_pair(1)
        second = pair_of(pair, pair.original, other_tune(pair.original), 50)
        self.store.install(build_package([pair, second]))
        self.app.reload_package()
        original = self.root_dir / "auto_OBD.bin"
        original.write_bytes(pair.original)
        self.app.set_original(original)
        with mock.patch("tkinter.messagebox.askyesno", return_value=True):
            self.app.confirm_checksum()
        self.assertEqual(str(self.app.new_version_button["state"]), "normal")
        first = self.app.make_bin(ask_path=False)
        self.app.new_version()
        self.assertIn("Versie 2", self.app.status_text)
        second_file = self.app.make_bin(ask_path=False)
        self.assertIn("_v2_", second_file.name)
        self.assertNotEqual(first.read_bytes(), second_file.read_bytes())
        self.assertEqual({first.read_bytes(), second_file.read_bytes()}, {pair.tuned, second.tuned})
        self.app.new_version()
        self.assertIn("Geen versie 3", self.app.status_text)
        self.assertEqual(str(self.app.make_button["state"]), "normal")  # version 2 stays usable
        self.assertEqual(self.app.result.output, second_file.read_bytes())


if __name__ == "__main__":
    unittest.main()
