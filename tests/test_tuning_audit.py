"""Examples that must not be used: the reject list and the 'fill runs over the map's edge' audit."""

import struct
import tempfile
import unittest
from pathlib import Path

from ols_platform.tuning import audit


def words(values):
    return struct.pack(f"<{len(values)}H", *values)


MAP = [50790 - 600 * i for i in range(40)]                 # a map, falling
FRONT = [65535, 1638, 3277, 13107, 655, 65535, 16384]      # other parameters in front of it


class FillOverrunTests(unittest.TestCase):
    def test_a_fill_that_starts_in_front_of_the_map_is_found(self):
        """BMW G20, 5 Dec 2026: the tuner filled 42107 from seven values before the map; the car did not drive."""
        original = words([1000, 1010] + FRONT + MAP + [1020, 1030])
        tuned = words([1000, 1010] + [42107] * (len(FRONT) + len(MAP)) + [1020, 1030])
        found = audit.fill_overrun(original, tuned, [(4, 4 + 2 * (len(FRONT) + len(MAP)))])
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["value"], 42107)
        self.assertIn((4 + 2 * 4, 655), found[0]["strangers"])

    def test_other_tunes_of_the_same_software_confirm_or_clear_the_overrun(self):
        head, tail = [1000, 1010], [1020, 1030]
        original = words(head + FRONT + MAP + tail)
        tuned = words(head + [42107] * (len(FRONT) + len(MAP)) + tail)
        hit = audit.fill_overrun(original, tuned, [(4, 4 + 2 * (len(FRONT) + len(MAP)))])[0]
        clean_a = (original, words(head + FRONT + [v + 3000 for v in MAP] + tail))    # tunes the map only
        clean_b = (original, words(head + FRONT + [45000] * len(MAP) + tail))
        copy = (original, tuned)                                                      # the same tune: no opinion
        elsewhere = (original, words([2000, 1010] + FRONT + MAP + tail))              # does not tune this map
        other_software = (words(head + FRONT + [v + 1 for v in MAP] + tail), clean_a[1])
        self.assertEqual(audit.overrun_confirmed(original, tuned, hit, [clean_a, clean_b, copy, elsewhere,
                                                                        other_software]),
                         {"keeps": 2, "touches": 0})
        also = (original, words(head + [41000] * (len(FRONT) + len(MAP)) + tail))      # an independent tune does it too
        self.assertEqual(audit.overrun_confirmed(original, tuned, hit, [clean_a, also]), {"keeps": 1, "touches": 1})

    def test_a_fill_of_the_map_alone_is_fine(self):
        original = words([1000, 1010] + FRONT + MAP + [1020, 1030])
        start = 4 + 2 * len(FRONT)
        tuned = bytearray(original)
        tuned[start:start + 2 * len(MAP)] = words([42107] * len(MAP))
        self.assertEqual(audit.fill_overrun(original, bytes(tuned), [(start, start + 2 * len(MAP))]), [])

    def test_a_raised_map_or_a_small_change_is_no_fill(self):
        original = words(MAP)
        self.assertEqual(audit.fill_overrun(original, words([v + 2000 for v in MAP]), [(0, len(original))]), [])
        self.assertEqual(audit.fill_overrun(original, words([40000] * 8 + MAP[8:]), [(0, 16)]), [])


class RejectListTests(unittest.TestCase):
    def test_rejected_and_proven_are_kept_in_the_library(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            self.assertEqual(audit.rejected(root), {})
            self.assertEqual(audit.reject(root, {"abc": "reed niet"}), 1)
            self.assertEqual(audit.reject(root, {"abc": "reed niet", "def": "controle"}), 1)
            audit._CACHE.clear()
            self.assertEqual(set(audit.rejected(root)), {"abc", "def"})
            audit.set_proven(root, "file-sha", "donor-sha", "reed perfect")
            self.assertEqual(audit.proven(root)["file-sha"]["donor_original"], "donor-sha")
            self.assertEqual(set(audit.rejected(root)), {"abc", "def"})  # the list is kept
            audit.set_proven(root, "file-sha", "donor-sha", "reed perfect", "tuned-sha")
            self.assertEqual(audit.proven(root)["file-sha"]["output_sha256"], "tuned-sha")
            # a second tuning of the same car is kept next to the first
            audit.set_proven(root, "file-sha", "donor-2", "Stage 1 reed goed", "stage1-sha", profile="stage1")
            self.assertEqual(audit.proven_for(root, "file-sha", "stage1")["output_sha256"], "stage1-sha")
            self.assertEqual(audit.proven_for(root, "file-sha", "pop_bang")["output_sha256"], "tuned-sha")
            self.assertIsNone(audit.proven_for(root, "other", "stage1"))
        self.assertEqual(audit.rejected(None), {})


if __name__ == "__main__":
    unittest.main()
