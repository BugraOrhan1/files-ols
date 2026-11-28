"""Stronger stock values of other software are not called a tune."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ols_platform.tuning.transfer import _other_software, _other_stock_values  # noqa: E402


class OtherStockTests(unittest.TestCase):
    def test_other_read_form_or_software_is_not_proof_of_a_tune(self):
        # 2 MB OBD read of a C 300 against a 4 MB full read of a GLA 200: alike on shared code only
        gla = {"similarity": 1.0, "same_offset_similarity": 0.0, "cross_size": True, "size": 4194304,
               "vehicle": "MB GLA 200 CGI"}
        self.assertTrue(_other_software(gla))
        self.assertTrue(_other_software({"similarity": 0.99, "same_offset_similarity": 0.6}))
        self.assertFalse(_other_software({"similarity": 0.99, "same_offset_similarity": 0.99}))
        found = _other_stock_values(gla, {"project_name": "x.ols", "tuned_version_name": "Stage 1"}, "stage1",
                                    33, 33, 2097152)
        self.assertEqual(found["code"], "no_reliable_donor")
        self.assertIn("4 MB tegenover 2 MB", found["reason"])
        self.assertIn("geen tuning", found["reason"])


if __name__ == "__main__":
    unittest.main()
