"""The quick pick of multipoint checksum records gives the same records as the loop."""

import os
import random
import struct
import unittest

from ols_platform.tuning import checksums as C


@unittest.skipIf(C._np is None, "numpy is not installed")
class MultipointFastTests(unittest.TestCase):
    def test_same_records_with_and_without_numpy(self):
        rng = random.Random(11)
        for size in (64, 70, 4099, 1 << 17, (1 << 17) + 2):
            image = bytearray(os.urandom(size))
            for _ in range(12):
                at = rng.randrange(0, max(1, size - 16))
                start = 0x800000 + rng.randrange(0, size // 2) * 2
                end = start + 0x100 + rng.randrange(0, max(1, size // 4))
                total = rng.getrandbits(32)
                image[at:at + 16] = struct.pack("<IIII", start, end, total, total ^ 0xFFFFFFFF)
            image = bytes(image)
            quick = C.multipoint_records(image)
            numpy, C._np = C._np, None
            try:
                slow = C.multipoint_records(image)
            finally:
                C._np = numpy
            self.assertEqual(quick, slow)
        self.assertTrue(quick)  # records were really found


if __name__ == "__main__":
    unittest.main()
