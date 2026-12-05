"""A file opened again gets its made tunes and refusals from disk."""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ols_platform.tuning import result_cache as C  # noqa: E402
from ols_platform.tuning.generate import GenerationRejected, GenerationResult  # noqa: E402


class ResultCacheTests(unittest.TestCase):
    def test_round_trip_of_a_tune_and_a_refusal(self):
        import hashlib

        data = bytes(range(256)) * 16
        output = bytearray(data)
        output[10:14] = b"\xff\xff\xff\xff"
        output[-2:] = b"\x00\x01"
        result = GenerationResult(
            output=bytes(output), family_key="F|4096", variant_key="V", profile="stage1", package_id="p",
            input_sha256=hashlib.sha256(data).hexdigest(), output_sha256=hashlib.sha256(output).hexdigest(),
            changes=[{"start": 10, "end": 14}], allowed_ranges=[(10, 14)], identity={"a": 1},
            evidence_level="DONOR_TRANSFER", integrity={"ready_for_use": True}, notes=["n"])
        with tempfile.TemporaryDirectory() as tmp:
            key = C.key(data, "stage1", "p", {"F|4096": "X"}, {"hint": ""})
            self.assertNotEqual(key, C.key(data, "stage1", "q", {"F|4096": "X"}, {"hint": ""}))  # other library
            self.assertNotEqual(key, C.key(data, "stage1", "p", {}, {"hint": ""}))  # other checksum rules
            self.assertIsNone(C.load(Path(tmp), key, data))
            C.save(Path(tmp), key, data, result)
            again = C.load(Path(tmp), key, data)
            self.assertEqual(again, result)
            C.save(Path(tmp), "r", data, GenerationRejected("no_similar_original", "Geen voorbeeld."))
            refused = C.load(Path(tmp), "r", data)
            self.assertIsInstance(refused, GenerationRejected)
            self.assertEqual((refused.code, refused.message), ("no_similar_original", "Geen voorbeeld."))
            result.profile = "stage1+egr_off"
            C.save(Path(tmp), "legacy-off", data, result)
            refused = C.load(Path(tmp), "legacy-off", data)
            self.assertIsNone(refused)  # forces fresh validation against the active package


if __name__ == "__main__":
    unittest.main()
