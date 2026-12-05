"""Files that are no engine ECU are named as what they are (weekend measurement, 5 Dec 2026)."""

import os
import unittest

from ols_platform.tuning.other_unit import kind_of


class OtherUnitTests(unittest.TestCase):
    def test_other_control_units_and_empty_reads_are_named(self):
        body = os.urandom(4096)
        self.assertIn("airbag", kind_of(body + b"Airbag VW21  J234" + body))
        self.assertIn("parkeerhulp", kind_of(body + b"8P0919475N PARKHILFE 8K" + body))
        self.assertIn("radio", kind_of(body + b"Lautst\x00Volume\x00Geen cd." + body))
        self.assertIsNone(kind_of(body + b"ZFSWINFO" + body))  # a gearbox can be tuned: not named here
        self.assertIn("leeg", kind_of(b"\xff" * 100000 + b"8P0920931F"))
        self.assertIn("leeg", kind_of(b""))

    def test_an_engine_ecu_is_not_named(self):
        body = bytes(range(1, 255)) * 400
        self.assertIsNone(kind_of(body + b"EDC17C46 1037541234 Volume" + body))


if __name__ == "__main__":
    unittest.main()
