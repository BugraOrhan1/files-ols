"""An original without an ECU type gets the one of nearly equal originals that agree, and nothing else."""
import base64
import random
import tempfile
import unittest
from pathlib import Path

from ols_platform.tuning import naming
from ols_platform.tuning.package import fingerprint

SIZE = 0x20000


def changed(data, seed, blocks):
    out, rng = bytearray(data), random.Random(seed)
    for _ in range(blocks):
        at = rng.randrange(0, SIZE - 256)
        out[at:at + 256] = rng.randbytes(256)
    return bytes(out)


def entry(name, data, label):
    return {"original_sha256": name, "variant_id": name, "size": len(data), "family_key": f"{label}|{len(data)}",
            "fp": base64.b64encode(fingerprint(data)).decode()}


class Package:
    package_id = "names"

    def __init__(self, entries):
        self._entries = entries

    def fingerprints(self):
        return self._entries


class Agreed(unittest.TestCase):
    def test_votes(self):
        self.assertEqual(naming.agreed(["EDC17C46"] * 4 + ["EDC17C64"]), "EDC17C46")
        self.assertIsNone(naming.agreed(["EDC17C46"] * 3 + ["CRD3"] * 2))
        self.assertEqual(naming.agreed(["EDC15C2", "EDC15C2", "EDC15"]), "EDC15C2")
        self.assertEqual(naming.agreed(["EDC15", "EDC15", "EDC15", "EDC15C2"]), "EDC15")
        self.assertIsNone(naming.agreed([]))

    def test_type_names(self):
        for good in ("EDC17C46", "edc 17 c46", "MG1CS011", "MEVD17.2.G", "DQ250", "8HP45", "CRD3"):
            self.assertTrue(naming.is_type_name(good), good)
        for bad in ("onbekend", "BOSCH 351761", "SH7058", "DENSO", "3000", "NO DATA", "Siemens/Continental PO30091000000"):
            self.assertFalse(naming.is_type_name(bad), bad)


class LearnNames(unittest.TestCase):
    def test_only_from_nearly_equal_originals_that_agree(self):
        a, b, c = (random.Random(i).randbytes(SIZE) for i in (1, 2, 3))
        entries = [entry(f"a{i}", changed(a, i, 4), "EDC17C46") for i in range(4)]
        entries += [entry("b0", changed(b, 1, 4), "CRD3"), entry("b1", changed(b, 2, 4), "MED17.5")]
        entries += [entry("c0", changed(c, 1, 4), "BOSCH 351761")]
        entries += [entry("ua", changed(a, 9, 4), "onbekend"), entry("ub", changed(b, 9, 4), "onbekend"),
                    entry("uc", changed(c, 9, 4), "onbekend"), entry("far", changed(a, 8, 300), "onbekend"),
                    entry("fill", bytes(SIZE), "onbekend")]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            names = naming.learn_names(root, Package(entries))
            self.assertEqual(names, {"ua": "EDC17C46"})
            self.assertEqual(naming.known_names(root), names)
            # looked at once; and a found name is not used as proof afterwards
            entries[7]["family_key"] = f"EDC17C46|{SIZE}"
            self.assertEqual(naming.learn_names(root, Package(entries[4:])), names)
        self.assertEqual(naming.named_family("onbekend|10", "ua", names), "EDC17C46|10")
        self.assertEqual(naming.named_family("CRD3|10", "ua", names), "CRD3|10")
        self.assertEqual(naming.named_family("onbekend|10", "ub", names), "onbekend|10")


class GearboxMarkTests(unittest.TestCase):
    def test_the_type_a_gearbox_file_names_itself(self):
        from ols_platform.tuning.choices import is_gearbox
        from ols_platform.tuning.generate import _named_family
        from ols_platform.tuning.naming import marked_gearbox

        for text, kind in ((b"EV_TCMALX52011", "AL552"), (b"EV_TCMAL55121", "AL551"), (b"EV_TCMDQ38106", "DQ381"),
                           (b"EV_TCMDL50102", "DL501"), (b"EV_ECM20TFS", None), (b"TCMALX52", None)):
            self.assertEqual(marked_gearbox(b"\x00" * 9 + text + b"\x00" * 9), kind, text)
        engine = {"family_key": "SIMOS18.10|6291456", "ecu_type": "SIMOS18.10"}  # engine and gearbox read in one file
        self.assertIs(_named_family(b"\x00EV_TCMDQ38106", None, engine), engine)
        family = _named_family(b"\x00002013EV_TCMALX52011", None, {"family_key": "onbekend|3145728", "ecu_type": "onbekend"})
        self.assertEqual((family["family_key"], family["ecu_type"]), ("AL552|21", "AL552"))
        self.assertTrue(is_gearbox(family["family_key"]))

    def test_the_type_a_zf_gearbox_file_names_itself(self):
        from ols_platform.tuning.choices import is_gearbox
        from ols_platform.tuning.generate import _named_family
        from ols_platform.tuning.naming import marked_zf

        bmw = b"\x00ZFADINFO*ZCVA48RB_8HP3G_BMW_CV48A*BMW*8HP3G*E26_42*TDG1_TC500*20190415\x00"
        self.assertEqual(marked_zf(bmw), "TCU ZF 8HP3G")
        self.assertEqual(marked_zf(b"ZFADINFO*AUAM16F0*AUDI*8HPTU*E26_39*TCU_2_3_52*"), "TCU ZF 8HPTU")
        self.assertIsNone(marked_zf(b"\x00ZFADINFO\x00 BMW 8HP3G"))
        engine = {"family_key": "EDC17C50|4194304", "ecu_type": "EDC17C50"}
        self.assertIs(_named_family(bmw, None, engine), engine)  # a named engine never becomes a gearbox here
        family = _named_family(bmw, None, {"family_key": "onbekend|4194304", "ecu_type": "onbekend"})
        self.assertEqual(family["ecu_type"], "TCU ZF 8HP3G")
        self.assertTrue(is_gearbox(family["family_key"]))


if __name__ == "__main__":
    unittest.main()
