"""Values "on the way to a tune" that other library originals hold byte for byte are factory values."""

import gzip
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ols_platform.tuning import transfer as T  # noqa: E402


class StockAttestedTests(unittest.TestCase):
    def _library(self, root: Path, files: dict[str, bytes]):
        (root / "originals").mkdir()
        for sha, data in files.items():
            (root / "originals" / f"{sha}.bin.gz").write_bytes(gzip.compress(data))
        return [{"original_sha256": sha, "project": f"P{i}"} for i, sha in enumerate(files)]

    def test_two_other_originals_with_the_same_bytes_prove_factory_values(self):
        import random

        rnd = random.Random(7)
        data = bytes(rnd.randrange(256) for _ in range(1024))
        region = (300, 304)
        same = bytes(64) + data[280:330] + bytes(64)
        other = bytes(64) + data[280:300] + b"" + data[304:330] + bytes(64)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ranked = self._library(root, {"a" * 64: same, "b" * 64: same + b"x", "c" * 64: other, "d" * 64: data})
            with mock.patch.object(T, "store_root_of", lambda package: root), \
                    mock.patch.object(T, "rank_donors", lambda *a, **k: [dict(d) for d in ranked]):
                proven, by = T.stock_attested(object(), data, [region], set())
                self.assertTrue(proven)
                self.assertEqual(by, ["P0", "P1"])  # the file itself (d) never counts
                # the donor itself is skipped: one other original is not enough
                self.assertFalse(T.stock_attested(object(), data, [region], {"a" * 64})[0])
                # a value only this file has is not proven
                self.assertFalse(T.stock_attested(object(), data[:302] + b"\xee\xee" + data[304:], [region], set())[0])

    def test_same_software_only_when_the_nearest_originals_hold_this_files_bytes(self):
        import random

        rnd = random.Random(11)
        data = bytes(rnd.randrange(256) for _ in range(1024))
        start, end = 300, 316                      # this file already holds the donor's tuned values here
        donor = bytearray(data)
        donor[296:300] = bytes(4)                  # the donor's own surroundings differ a little
        donor[start:end] = bytes(range(1, 17))     # ... and its "original" values differ
        donor = bytes(donor)
        mine = bytes(64) + data[250:350] + bytes(64)
        own = bytes(64) + donor[250:350] + bytes(64)
        overlay = bytes(64) + data[250:start] + donor[start:end] + data[end:350] + bytes(64)
        places = [(start, end, start)]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            files = {"d" * 64: donor, "a" * 64: mine, "b" * 64: mine + b"x", "f" * 64: data}

            def check(extra=None, skip=frozenset(), file=data):
                library = dict(files, **(extra or {}))
                ranked = [{"original_sha256": sha, "project": f"P{i}"} for i, sha in enumerate(library)]
                for sha, blob in library.items():
                    path = root / "originals" / f"{sha}.bin.gz"
                    path.parent.mkdir(exist_ok=True)
                    path.write_bytes(gzip.compress(blob))
                with mock.patch.object(T, "store_root_of", lambda package: root), \
                        mock.patch.object(T, "rank_donors", lambda *a, **k: [dict(d) for d in ranked]):
                    return T.stock_against_donor(object(), file, places, "d" * 64, set(skip))

            self.assertEqual(check(), (True, ["P1", "P2"]))  # the donor (P0) and the file itself never count
            # one other original with the donor's values (its own surroundings, or this file's): 2 against 1
            self.assertTrue(check({"c" * 64: own})[0])
            self.assertTrue(check({"c" * 64: overlay})[0])
            # two of them: this file's bytes are no longer twice as common there
            self.assertFalse(check({"c" * 64: own, "e" * 64: overlay})[0])
            self.assertTrue(check({"c" * 64: own, "e" * 64: overlay, "g" * 64: mine + b"y", "h" * 64: mine + b"z"})[0])
            # one other original with this file's bytes is not enough
            self.assertFalse(check(skip={"b" * 64})[0])
            # a tuned place: this file's bytes in no other original, the donor's in several
            tuned = data[:start] + bytes(range(100, 116)) + data[end:]
            self.assertFalse(check({"c" * 64: own, "e" * 64: overlay}, file=tuned)[0])
            # a place where the donor's original already equals this file proves nothing
            self.assertFalse(check(file=data[:start] + donor[start:end] + data[end:])[0])

    def test_toward_regions_are_the_recalculated_places_on_the_way_to_the_tune(self):
        orig, tuned = (100).to_bytes(2, "little") * 4, (200).to_bytes(2, "little") * 4
        data = bytearray(64)
        data[10:18] = (180).to_bytes(2, "little") * 4   # far on the way: 0.8
        data[30:38] = (90).to_bytes(2, "little") * 4    # the other way
        edits = [[10, orig.hex(), tuned.hex()], [30, orig.hex(), tuned.hex()]]
        placed = [{"start": 10, "end": 18, "donor_start": 10, "how": "omgerekend"},
                  {"start": 30, "end": 38, "donor_start": 30, "how": "omgerekend"}]
        self.assertEqual(T.toward_regions(bytes(data), edits, placed), [(10, 18)])


if __name__ == "__main__":
    unittest.main()
