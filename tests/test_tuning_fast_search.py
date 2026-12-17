"""The whole-library comparisons give the same numbers as the one-by-one ones."""
import base64
import random
import unittest
from unittest import mock

from ols_platform.tuning import fast_search, transfer as tr
from ols_platform.tuning.identity import token_in
from ols_platform.tuning.package import anchors, fingerprint

SIZE = 0x20000


def image(seed, size=SIZE):
    return bytearray(random.Random(seed).randbytes(size))


def entry(name, data, size=None):
    return {"original_sha256": name, "variant_id": name, "size": size or len(data), "profiles": ["stage1"],
            "family_key": "F", "fp": base64.b64encode(fingerprint(bytes(data))).decode(),
            "anchors": base64.b64encode(anchors(bytes(data))).decode()}


class Package:
    def __init__(self, entries=(), variants=(), name="fast"):
        self._entries, self._variants, self.package_id = list(entries), list(variants), name

    def fingerprints(self):
        return self._entries

    def variants(self):
        return iter(self._variants)


def library():
    base = image(1)
    entries = []
    for i in range(30):
        data = bytearray(base)
        rng = random.Random(100 + i)
        for _ in range(i * 12):  # more and more different blocks, some of them uniform fill
            at = rng.randrange(0, SIZE - 600)
            data[at:at + 600] = bytes([rng.choice((0, 255, 0x5A))]) * 600 if rng.random() < 0.5 else rng.randbytes(600)
        entries.append(entry(f"a{i:02d}", data))
    entries.append(entry("moved", bytearray(image(9, 0x1000)) + base[:-0x1000]))
    entries.append(entry("empty", bytearray(SIZE)))
    entries.append(entry("larger", base + image(5, 0x10000)))
    entries += [entry(f"z{i}", image(50 + i)) for i in range(5)]
    return bytes(base), entries


class SameNumbers(unittest.TestCase):
    def test_same_offset_scores(self):
        data, entries = library()
        got = fast_search.same_offset_scores(Package(entries), len(data), fingerprint(data))
        own = tr._words32(fingerprint(data))
        for value, e in zip(got, entries):
            want = tr.similarity(own, tr._words32(base64.b64decode(e["fp"]))) if e["size"] == len(data) else -1
            self.assertEqual(float(value), want, e["original_sha256"])

    def test_shares_and_ranking(self):
        data, entries = library()
        for profile, floor in (("stage1", 0.5), (None, 0.9), ("stage1", 0.05)):
            answers = []
            for numpy_there in (True, False):
                tr._RANK_CACHE.clear()
                tr._FILE_MEMO.clear()
                tr._SEEN.data = None
                with mock.patch.object(fast_search, "np", fast_search.np if numpy_there else None):
                    pkg = Package(entries)
                    answers.append((tr.prescreen(pkg, data), tr.rank_donors(pkg, data, "", profile, floor)))
            self.assertEqual(answers[0], answers[1])
            self.assertGreater(len(answers[0][1]), 5)


class Tokens(unittest.TestCase):
    def test_only_variants_with_a_number_in_the_file(self):
        text = b"\0EDC17C46\0 03L906018JL \0" + b"1037512345" + b"\0SW-ABC12345.X\0"
        data = bytes(image(3)) + text + bytes(image(4))
        names = ["EDC17C46", "03L906018JL", "03L906018J", "1037512345", "103751234", "ABC12345", "SW-ABC12345.X",
                 "EDC17C64", "1037599999", "XYZ12345", "!!!!!!", "\xe4\xe41234567"]
        variants = [({"family_identity": {"ecu_type": [n] if i % 2 else []}},
                     {"variant_id": str(i), "size": len(data), "identity": {"sw_number": [n]}})
                    for i, n in enumerate(names)]
        for sample in (data, text):  # a small file is searched as it is
            got = [v["identity"]["sw_number"][0] for _f, v in
                   fast_search.touched_variants(Package((), variants, name=str(len(sample))), sample)]
            self.assertEqual(got, [n for n in names if n != "!!!!!!" and token_in(n, sample)])
        self.assertIn("ABC12345", got)
        self.assertNotIn("103751234", got)


if __name__ == "__main__":
    unittest.main()
