"""Synthetic byte-reproduction tests, not validation of ECU OFF behaviour."""
import copy
import hashlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tuning_fixtures import make_pair
from ols_platform.tuning.generate import generate, GenerationRejected
from ols_platform.tuning.package import build_package
from ols_platform.tuning.support import OFF_PROFILES, REFERENCE_PROFILES, reference_candidates
from ols_platform.tuning.export import export_result, ExportBlocked
from ols_platform.tuning.ols_versions import profile_label


def pair_for(profile):
    pair = make_pair(1, profile=profile)
    pair.record['tuned_version_name'] = profile_label(profile)
    pair.record['fuel_type'] = 'Benzin' if profile in ('cat_off', 'gpf_off') else 'Diesel'
    return pair


class OffReferenceTests(unittest.TestCase):
    def test_file_specific_availability_separates_reference_export_and_equipment(self):
        from ols_platform.tuning.support import availability
        pair = pair_for('gpf_off')
        result = generate(pair.original, 'gpf_off', build_package([pair]))
        from ols_platform.tuning.choices import match_info, match_text
        self.assertEqual(match_info(result)[0], 100)
        self.assertIn('werking niet gevalideerd', match_text(result))
        status = availability('gpf_off', result)
        self.assertEqual(status['status'], 'EXPORT_BLOCKED')
        self.assertTrue(status['reference_available'])
        self.assertFalse(status['export_ready'])
        self.assertEqual(status['equipment'], 'NOT_VERIFIED')
        result.integrity['ready_for_use'] = True
        self.assertEqual(availability('gpf_off@pair', result)['status'], 'REFERENCE_AVAILABLE')
        self.assertEqual(availability('dpf_off', reason='Geen passend voorbeeld')['status'], 'UNSUPPORTED')
        self.assertEqual(availability('dpf_off', reason='Geen passend voorbeeld')['reason'], 'Geen passend voorbeeld')
        self.assertIsNone(availability('stage1', result))

    def test_worker_cache_cannot_reuse_an_off_scope_check(self):
        from ols_platform.tuning.workers import ChoicePool
        pool = ChoicePool(Path('unused'), 1)
        with patch.object(pool, 'ready', return_value=True):
            self.assertIsNone(pool.ahead(b'input', 'dpf_off', 'pkg', {}, {}))
            self.assertEqual(pool.make(b'input', 'dpf_off', 'pkg', {}, {}, lambda: 'fresh check'), 'fresh check')

    def test_six_functions_reproduce_complete_reference_only(self):
        for profile in REFERENCE_PROFILES:
            with self.subTest(profile=profile):
                pair = pair_for(profile)
                package = build_package([pair])
                with patch('ols_platform.tuning.generate._generate_checked', side_effect=AssertionError('no fallback')):
                    result = generate(pair.original, profile, package, test=True, on_top=True)
                    self.assertEqual(result.output, pair.tuned)
                    self.assertEqual(result.output_sha256, pair.record['tuned_sha256'])
                    self.assertEqual(result.evidence_level, 'EXACT_OFF_REFERENCE')
                    self.assertFalse(result.integrity['ready_for_use'])
                    changed = pair.original[:-1] + bytes([pair.original[-1] ^ 1])
                    with self.assertRaises(GenerationRejected):
                        generate(changed, profile, package, test=True, on_top=True, min_similarity=0)
                    with self.assertRaises(GenerationRejected):
                        generate(pair.original, profile, package, strength=1.2)

    def test_single_functions_cannot_be_extracted_from_combined_tune(self):
        package = build_package([pair_for('egr_off+dpf_off')])
        original = pair_for('egr_off+dpf_off').original
        for profile in ('egr_off', 'dpf_off', 'stage1+egr_off', 'lambda_off'):
            with self.assertRaises(GenerationRejected):
                generate(original, profile, package)

    def test_legacy_misclassification_and_invalid_checksum_fail_closed(self):
        for profile, label in (('cat_off', 'Lambda OFF'), ('dpf_off', 'OPF OFF'),
                               ('egr_off', 'EGR ON'), ('dpf_off', 'DPF stock'),
                               ('gpf_off', 'no GPF OFF')):
            pair = pair_for(profile)
            pair.record['tuned_version_name'] = label
            with self.assertRaises(GenerationRejected):
                generate(pair.original, profile, build_package([pair]))
        pair = pair_for('egr_off')
        pair.record['checksum_state'] = 'CHECKSUM_INVALID_IN_REFERENCE'
        with self.assertRaises(GenerationRejected):
            generate(pair.original, 'egr_off', build_package([pair]))

    def test_corrupt_pair_ranges_and_output_hash_are_rejected(self):
        for alteration in ('hash', 'bounds', 'overlap', 'metadata', 'fuel'):
            pair = pair_for('dpf_off')
            package = build_package([pair])
            candidate = reference_candidates(pair.original, 'dpf_off', package)[0]
            record = candidate['pair']
            if alteration == 'hash':
                record['tuned_sha256'] = '0' * 64
            elif alteration == 'bounds':
                record['edits'][0][0] = len(pair.original)
            elif alteration == 'overlap':
                record['edits'].append(copy.deepcopy(record['edits'][0]))
            elif alteration == 'metadata':
                del record['reference']
            else:
                record['reference']['fuel_type'] = 'Benzin'
            with self.assertRaises(GenerationRejected):
                generate(pair.original, 'dpf_off', package)

    def test_export_rechecks_active_reference_and_keeps_integrity_gate(self):
        pair = pair_for('gpf_off')
        package = build_package([pair])
        contracts = {pair.family_key: {'contract': 'FLASH_TOOL_CORRECTS_ON_WRITE', 'evidence': 'synthetic test'}}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root/'original.bin'
            source.write_bytes(pair.original)
            result = generate(pair.original, 'gpf_off', package)
            with self.assertRaises(ExportBlocked) as exc:
                export_result(result, source, root, 'out.bin', package)
            self.assertEqual(exc.exception.code, 'integrity_unknown')
            result = generate(pair.original, 'gpf_off', package, contracts)
            output, report = export_result(result, source, root, 'out.bin', package)
            self.assertEqual(output.read_bytes(), pair.tuned)
            self.assertTrue(report.is_file())
            result.output = result.output[:-1] + bytes([result.output[-1] ^ 1])
            result.output_sha256 = hashlib.sha256(result.output).hexdigest()
            with self.assertRaises(ExportBlocked):
                export_result(result, source, root, 'tampered.bin', package)
            self.assertFalse((root/'tampered.bin').exists())

    def test_selected_reference_and_new_version_do_not_reuse_tune(self):
        pair = pair_for('egr_off')
        package = build_package([pair])
        result = generate(pair.original, 'egr_off@' + pair.pair_id, package)
        self.assertEqual(result.output, pair.tuned)
        from ols_platform.tuning.app import versions_avoid
        with self.assertRaises(GenerationRejected):
            generate(pair.original, 'egr_off', package, avoid=versions_avoid(result))

    def test_web_service_off_workflow_archives_and_exports(self):
        from ols_platform.tuning.web import TuneService
        from ols_platform.tuning.package import PackageStore
        pair = pair_for('adblue_off')
        package = build_package([pair])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = PackageStore(root/'store')
            store.set_contract(pair.family_key, 'FLASH_TOOL_CORRECTS_ON_WRITE', 'synthetic test only')
            options = {'min_similarity': .7, 'min_coverage': 1., 'family_floor': {}}
            service = TuneService(store, lambda: package, lambda hint: dict(options, hint=hint), lambda: root/'out')
            opened = service.recognise('test.bin', pair.original)
            checked = service.check(opened['token'], 'adblue_off')
            self.assertTrue(checked['ok'], checked)
            self.assertEqual(checked['off_support']['status'], 'REFERENCE_AVAILABLE')
            missing = service.check(opened['token'], 'gpf_off')
            self.assertFalse(missing['ok'])
            self.assertEqual(missing['off_support']['status'], 'UNSUPPORTED')
            made = service.tune(opened['token'], 'adblue_off', 0)
            self.assertTrue(made['ok'], made)
            name, data = service.make_bin(opened['token'])
            self.assertEqual(data, pair.tuned)
            self.assertTrue(list((store.root/'originals').glob('*.json')))
            _, restored = service.restore_original(opened['token'])
            self.assertEqual(restored, pair.original)

    def test_cli_support_lists_every_function_without_writing_a_tune(self):
        import io
        import json
        from contextlib import redirect_stdout
        from ols_platform.tuning.__main__ import main
        from ols_platform.tuning.package import PackageStore
        pair = pair_for('egr_off+dpf_off')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = PackageStore(root/'store')
            store.install(build_package([pair]))
            source = root/'input.bin'
            source.write_bytes(pair.original)
            captured = io.StringIO()
            with redirect_stdout(captured):
                self.assertEqual(main(['--store', str(store.root), 'off-support', str(source)]), 0)
            report = json.loads(captured.getvalue())
            rows = {r['profile']: r for r in report['functions']}
            self.assertEqual(set(rows), set(OFF_PROFILES))
            self.assertEqual(rows['egr_off+dpf_off']['status'], 'EXPORT_BLOCKED')
            self.assertEqual(rows['dpf_off']['status'], 'UNSUPPORTED')
            self.assertEqual(report['input_sha256'], pair.record['original_sha256'])
            self.assertEqual(list(root.rglob('*.bin')), [source])

    def test_cli_train_still_dispatches_after_derive_command_added(self):
        import io
        from contextlib import redirect_stdout
        from ols_platform.tuning.__main__ import main
        with tempfile.TemporaryDirectory() as tmp:
            with patch('ols_platform.tuning.__main__.Library') as library, redirect_stdout(io.StringIO()):
                library.return_value.scan.return_value = {}
                library.return_value.train.return_value = {}
                library.return_value.pair_counts_by_source.return_value = {}
                self.assertEqual(main(['--store', tmp, 'train', '--workers', '1']), 0)
                library.return_value.scan.assert_called_once()
                library.return_value.train.assert_called_once()
                library.return_value.close.assert_called_once()

    def test_cli_default_filename_names_the_off_function(self):
        from ols_platform.tuning.__main__ import main
        from ols_platform.tuning.package import PackageStore
        pair = pair_for('cat_off')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = PackageStore(root/'store')
            store.install(build_package([pair]))
            store.set_contract(pair.family_key, 'FLASH_TOOL_CORRECTS_ON_WRITE', 'synthetic test only')
            source = root/'input.bin'
            source.write_bytes(pair.original)
            code = main(['--store', str(store.root), 'generate', str(source), '--profile', 'cat_off',
                         '--output-dir', str(root/'out')])
            self.assertEqual(code, 0)
            files = list((root/'out').glob('*.bin'))
            self.assertEqual(len(files), 1)
            self.assertIn('_cat_off_', files[0].name)
            self.assertEqual(files[0].read_bytes(), pair.tuned)
