"""Contracts for the disposable encrypted Nix round-trip driver."""
from contextlib import redirect_stderr
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import patch


HERE = Path(__file__).resolve().parent
DRIVER = runpy.run_path(str(HERE / 'qualify-roundtrip.py'))
GUEST = runpy.run_path(str(HERE / 'roundtrip-guest.py'))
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

    def test_guest_signed_nar_uses_the_fixture_account_and_returns_failure_for_rollback(self):
        result = subprocess.CompletedProcess([], 1, stdout='', stderr='signed-complete failed')
        with patch.object(os, 'chown') as chown, patch.object(subprocess, 'run', return_value=result) as run, \
                patch.object(Path, 'read_text', autospec=True, return_value='fixture program') as source, \
                redirect_stderr(io.StringIO()) as stderr:
            self.assertEqual(GUEST['signed_nar'](), {'signedNarExit': 1})
        command = run.call_args.args[0]
        isolated = command[-1]
        self.assertEqual(command[:6], ['runuser', '-u', GUEST['USER'], '--', 'env', '-i'])
        self.assertEqual(command[6:11], [f'HOME={isolated}', f'TMPDIR={isolated}', 'PATH=/usr/bin:/usr/sbin',
                                         f'NIX_CONF_DIR={GUEST["POLICY"]}', 'NIX_USER_CONF_FILES='])
        self.assertEqual(command[-5:], ['-', '--runtime', '/usr', '--isolated-selftest', isolated])
        self.assertEqual(run.call_args.kwargs['input'], 'fixture program')
        source.assert_called_once_with(HERE / 'check-native-nix-nars.py')
        chown.assert_called_once_with(isolated, GUEST['UID'], -1)
        self.assertIn('signed-complete failed', stderr.getvalue())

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
