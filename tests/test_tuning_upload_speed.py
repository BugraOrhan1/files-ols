"""Opening a file takes 1 to 3 seconds (the user, 17 Dec 2026): the quick ways give the same answer as the slow ones."""

import gc
import random
import unittest
from unittest import mock

from ols_platform.tuning import damos, fast_search
from ols_platform.tuning.package import ANCHOR_SIZE, build_package
from ols_platform.tuning.transfer import _FILE_MEMO, prepare, rank_donors, shifted_similarity

from tuning_fixtures import make_pair


class SnippetTests(unittest.TestCase):
    def setUp(self):
        rng = random.Random(7)
        block = rng.randbytes(4096)
        self.data = (rng.randbytes(50000) + bytes(9001) + b"\xff" * 7003 + b"\x01\x02\x03\x04" * 900 + block * 3
                     + rng.randbytes(40001))
        self.data += bytes(-len(self.data) % 8)
        self.rng = rng

    def snippets(self):
        out = [bytes(16), b"\xff" * 16, b"\x01\x02\x03\x04" * 4, b"\x02\x03\x04\x01" * 4, self.data[:16], self.data[-16:],
               b"\x00" * 15 + b"\x09"]
        for _ in range(300):
            at = self.rng.randrange(len(self.data) - 16)
            out.append(self.data[at:at + 16])
            near = bytearray(self.data[at:at + 16])
            near[self.rng.randrange(16)] ^= 1  # nearly there
            out.append(bytes(near))
            out.append(self.rng.randbytes(16))
        return out

    def test_found_is_what_searching_the_file_says(self):
        snippets = self.snippets()
        rows = fast_search.np.frombuffer(b"".join(snippets), dtype="u1").reshape(-1, ANCHOR_SIZE)
        found = fast_search._Places(self.data).found(rows).tolist()
        self.assertEqual(found, [s in self.data for s in snippets])

    def test_the_share_is_the_same_number(self):
        snippets = self.snippets()
        for floor in (0.0, 0.3, 0.9):
            for count in (1, 3, 5, 64, len(snippets)):
                blob = b"".join(self.rng.sample(snippets, count))
                _FILE_MEMO.clear()
                quick = shifted_similarity(self.data, blob, floor)
                with mock.patch.object(fast_search, "shifted_share", return_value=None):
                    self.assertEqual(quick, shifted_similarity(self.data, blob, floor))


class MemoryTests(unittest.TestCase):
    def test_the_loaded_library_is_left_out_of_memory_cleanups(self):
        pair = make_pair(1)
        package = build_package([pair])
        try:
            prepare(package)
            self.assertGreater(gc.get_freeze_count(), 0)
            self.assertTrue(rank_donors(package, pair.original))
        finally:
            gc.unfreeze()


class StampTests(unittest.TestCase):
    def test_only_whole_stamps_are_searched_and_the_answer_is_the_same(self):
        def item(path, epk, at):
            return {"path": path, "epk": epk, "addr_epk": at, "n": 4, "sample": [0, 100, 2000]}

        data = bytes(0x100) + b"ABCDEFGH_0001_X" + bytes(0x20000)
        items = [item("a", "ABCDEFGH_0002_X", 0x100), item("b", "ABCDEFGH_0001_X", 0x100),
                 item("c", "ABCDEFGH_0001_X", 0x100), item("d", "ABCDEFGH_0001", 0x100)]
        with mock.patch.object(damos, "match", wraps=damos.match) as match:
            found = damos.find(data, items)
        self.assertEqual([i["path"] for i in match.call_args.args[1]], ["b", "c", "d"])
        self.assertEqual((found[0]["path"], found[1]), ("b", 0))
        self.assertEqual(found[0]["path"], damos.match(data, items)[0]["path"])
        self.assertIsNone(damos.find(data, items[:1]))


if __name__ == "__main__":
    unittest.main()
