import gzip
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from ols_platform.tuning.off_scope import audit_reference, protected_maps, _source_path
from ols_platform.tuning.generate import GenerationRejected


class OffScopeTests(unittest.TestCase):
    def test_protection_names_veto_without_claiming_off_semantics(self):
        names = ['DFES_Cls.DFC_ACCIBrkErr_C', 'DFES_Cls.DFC_CrCtlPESPErr_C',
                 'DFES_Cls.DFC_EngPrtfacTrbnTemp_C', 'EGRVlvHBrgOpnLd_C']
        self.assertEqual(protected_maps([{'name': n} for n in names]), sorted(names[:3]))

    def test_remote_drive_rebase_is_limited_to_matching_share(self):
        self.assertEqual(_source_path(r'D:\Folder\x.zip::map.a2l', Path(r'\\Dell\d\Library')),
                         r'\\Dell\d\Folder\x.zip::map.a2l')
        self.assertEqual(_source_path(r'C:\Folder\x.a2l', Path(r'\\Dell\d\Library')), r'C:\Folder\x.a2l')

    def test_real_parser_blocks_protected_diagnostic_and_stale_a2l(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pkg = SimpleNamespace(path=root/'packages/x.olstune')
            source = root/'map.a2l'
            source.write_text('''/begin PROJECT P ""
/begin MODULE M ""
/begin MOD_PAR ""
ADDR_EPK 0x80000020
EPK "TEST_OFF_SCOPE"
/end MOD_PAR
/begin RECORD_LAYOUT RL
FNC_VALUES 1 UBYTE COLUMN_DIR DIRECT
/end RECORD_LAYOUT
/begin CHARACTERISTIC DFES_Cls.DFC_CrCtlPESPErr_C "test diagnostic"
VALUE 0x80000100 RL 0 NO_COMPU_METHOD 0 255
/end CHARACTERISTIC
/end MODULE
/end PROJECT
''', encoding='latin-1')
            original = bytearray(512)
            original[32:46] = b'TEST_OFF_SCOPE'
            original = bytes(original)
            output = bytearray(original); output[256] = 1
            stat = source.stat()
            item = {'path': str(source), 'epk': 'TEST_OFF_SCOPE', 'addr_epk': 0x80000020,
                    'mtime': stat.st_mtime_ns, 'size': stat.st_size, 'sample': [0x80000100], 'n': 1}
            (root/'damos_index2.json.gz').write_bytes(gzip.compress(json.dumps({'items': [item]}).encode()))
            hits = {hashlib.sha256(original).hexdigest(): {'path': str(source), 'shift': -0x80000000}}
            (root/'damos_originals.json.gz').write_bytes(gzip.compress(json.dumps({'hits': hits}).encode()))
            with self.assertRaises(GenerationRejected) as exc:
                audit_reference(original, bytes(output), pkg)
            self.assertEqual(exc.exception.code, 'off_protected_maps')
            unchanged = audit_reference(original, original, pkg)
            self.assertFalse(unchanged['functional_validation'])
            source.write_text(source.read_text()+'\n')
            with self.assertRaises(GenerationRejected) as exc:
                audit_reference(original, bytes(output), pkg)
            self.assertEqual(exc.exception.code, 'off_scope_unknown')

    def test_no_damos_is_reported_as_unassessed_not_validated(self):
        self.assertEqual(audit_reference(b'a', b'b', None)['status'], 'NOT_ASSESSED')
