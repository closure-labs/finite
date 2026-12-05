"""Contracts for the disposable encrypted Nix round-trip driver."""
import json
from pathlib import Path
import runpy
import tempfile
import unittest


HERE = Path(__file__).resolve().parent
DRIVER = runpy.run_path(str(HERE / 'qualify-roundtrip.py'))
BASE = {'imageDigest': 'sha256:' + 'a' * 64, 'rootDigest': 'b' * 128}
PILOT = {'imageDigest': 'sha256:' + 'c' * 64, 'rootDigest': 'd' * 128}
UKI = 'e' * 64
BOOT_ID = '12345678-1234-1234-1234-1234567890ab'


def boot(phase, identity, marker=BOOT_ID):
    pilot = phase == 'pilot'
    return {**identity, 'phase': phase, 'profile': DRIVER['PILOT' if pilot else 'BASE'],
            'provider': 'fedora' if pilot else 'determinate', 'bootId': marker, 'installedUkiSha256': UKI,
            'store': {field: 'fixture-' + field for field in DRIVER['STORE_CHECKS']},
            **dict.fromkeys(DRIVER['BOOT_CHECKS'], True)}


class Roundtrip(unittest.TestCase):
    def test_context_stages_only_the_disposable_guest_observer(self):
        with tempfile.TemporaryDirectory() as work:
            context = Path(work) / 'context'
            DRIVER['write_context'](context)
            self.assertEqual({path.name for path in context.iterdir()}, {
                'Roundtrip.Containerfile', 'roundtrip-guest.service', 'roundtrip-guest.py', 'probe.sh',
                'serial_records.py', 'check-native-nix-nars.py',
            })
            with self.assertRaises(FileExistsError):
                DRIVER['write_context'](context)

    def test_requires_the_exact_sealed_uki_and_an_encrypted_guest(self):
        verify = DRIVER['verify_boot']
        seal = {'bootableRootDigest': PILOT['rootDigest'], 'integrity': {'ukis': [{'sha256': UKI}]}}
        verify(boot('pilot', PILOT), 'pilot', seal, PILOT['imageDigest'])
        for mismatch in ({'encryptedRoot': False}, {'provider': 'determinate'}, {'installedUkiSha256': 'another'}):
            with self.subTest(mismatch=mismatch), self.assertRaisesRegex(ValueError, 'differs'):
                verify({**boot('pilot', PILOT), **mismatch}, 'pilot', seal, PILOT['imageDigest'])

    def test_requires_exact_switch_rollback_and_shared_nix_state(self):
        verify = DRIVER['verify_roundtrip']
        base = {**boot('baseline', BASE), 'transition': PILOT}
        pilot = {**boot('pilot', PILOT, BOOT_ID[:-1] + 'c'), 'transition': BASE, 'signedNarExit': 0,
                 'signedNar': {'status': 'pass', 'persistentTrustChanged': False, 'requireSignatures': True,
                               'cases': [{'case': case, 'accepted': accepted}
                                         for case, accepted in DRIVER['NAR_EXPECTED'].items()]}}
        restored = boot('restored', BASE, BOOT_ID[:-1] + 'd')
        records = {'baseline': base, 'pilot': pilot, 'restored': restored}
        self.assertTrue(verify(records, BASE, PILOT))
        self.assertFalse(verify({**records, 'pilot': {**pilot, 'signedNarExit': 1}}, BASE, PILOT))
        with self.assertRaisesRegex(ValueError, 'did not preserve'):
            verify({**records, 'restored': {**restored, 'store': {**restored['store'], 'gcRoot': 'different'}}},
                   BASE, PILOT)
        with self.assertRaisesRegex(ValueError, 'both exact deployments'):
            verify({**records, 'pilot': {**pilot, 'transition': PILOT}}, BASE, PILOT)

    def test_disposable_seal_accepts_the_canonical_and_validation_importers(self):
        seal = {'schema': 1, 'profile': DRIVER['BASE'], 'validationOnly': True, 'sourceRevision': '1' * 40,
                'bootableRootDigest': BASE['rootDigest'], 'archiveSha256': '2' * 64,
                'certificateDerSha256': '3' * 64}
        integrity = {key: seal[key] for key in ('schema', 'bootableRootDigest', 'archiveSha256',
                                                'certificateDerSha256')}
        integrity.update(strictVerity=True, ukis=[{'sha256': UKI}])
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / 'seal.json'
            for validation_importer in (False, True):
                with self.subTest(validation_importer=validation_importer):
                    observed = {**seal, 'integrity': {**integrity, 'validationOnly': validation_importer}}
                    path.write_text(json.dumps(observed))
                    self.assertEqual(DRIVER['inspect_seal'](path, '3' * 64), observed)
            receipt = {**seal, 'integrity': {**integrity, 'validationOnly': True}}
            invalid_receipts = (
                {**receipt, 'validationOnly': False},
                {**receipt, 'integrity': {**receipt['integrity'], 'strictVerity': False}},
                {**receipt, 'integrity': {**receipt['integrity'], 'certificateDerSha256': '4' * 64}},
                {**receipt, 'integrity': {**receipt['integrity'], 'bootableRootDigest': PILOT['rootDigest']}},
                {**receipt, 'integrity': {**receipt['integrity'], 'archiveSha256': '5' * 64}},
            )
            for invalid in invalid_receipts:
                path.write_text(json.dumps(invalid))
                with self.assertRaisesRegex(ValueError, 'disposable certificate'):
                    DRIVER['inspect_seal'](path, '3' * 64)


if __name__ == '__main__':
    unittest.main()
