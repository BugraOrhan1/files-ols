"""Large package files are parsed and hashed in pieces with the same result."""

import hashlib
import json
import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ols_platform.tuning.package import _canonical, _canonical_digest, _loads_in_pieces  # noqa: E402


def sample(rnd, depth=0):
    r = rnd.random()
    if depth > 3 or r < .3:
        return rnd.choice([1, -2.5, 'a"éx', None, True, False, 10 ** 20, "", 0.1])
    if r < .65:
        return [sample(rnd, depth + 1) for _ in range(rnd.randint(0, 4))]
    return {rnd.choice(["b", "a", "é", "zz"]) + str(rnd.randint(0, 3)): sample(rnd, depth + 1)
            for _ in range(rnd.randint(0, 4))}


class PiecesTests(unittest.TestCase):
    def test_same_object_and_same_hash_as_one_call(self):
        rnd = random.Random(3)
        for n in range(400):
            obj = sample(rnd)
            text = json.dumps(obj, indent=2 if n % 2 else None, ensure_ascii=bool(n % 3))
            for depth in (0, 1, 2, 3):
                self.assertEqual(_loads_in_pieces(text.encode(), depth), json.loads(text))
                self.assertEqual(_canonical_digest(obj, depth), hashlib.sha256(_canonical(obj)).hexdigest())

    def test_broken_documents_are_refused(self):
        for text in ('[1,2', '{"a" 1}', '[1] 2', '{"a":1,}'):
            with self.assertRaises(ValueError):
                _loads_in_pieces(text, 2)


if __name__ == "__main__":
    unittest.main()
