"""Contracts for the disposable encrypted Nix round-trip driver."""
from contextlib import redirect_stderr
import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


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
    def test_inputs_read_sealed_oci_metadata_without_restoring_tar_ownership(self):
        oci = DRIVER['oci']
        revision = '1' * 40
        der = b'fixture certificate DER'
        certificate_sha = hashlib.sha256(der).hexdigest()
        labels = {
            'io.finite.profile': DRIVER['PILOT'],
            'io.finite.boot-architecture': 'native-composefs',
            'io.finite.validation-only': 'true',
            'io.finite.production-eligible': 'false',
            'io.finite.qualification-scope': DRIVER['SCOPE'],
            'org.opencontainers.image.revision': revision,
        }
        with tempfile.TemporaryDirectory() as work:
            directory = Path(work)
            args = SimpleNamespace(iso=directory / 'baseline.iso', certificate=directory / 'vm.pem',
                                   baseline_seal=directory / 'baseline-seal.json',
                                   pilot_seal=directory / 'pilot-seal.json',
                                   pilot_archive=directory / 'pilot.oci.tar')
            args.iso.write_bytes(b'exact baseline installer')
            installation = directory / 'installation.json'
            installation.write_text(json.dumps({
                'schema': 1, 'validationOnly': True, 'finiteRevision': revision,
                'payload': DRIVER['REPOSITORY'] + '@' + BASE['imageDigest'],
                'payloadTag': DRIVER['REPOSITORY'] + ':' + DRIVER['BASE'],
            }))
            (directory / 'SHA256SUMS').write_text(''.join(
                f'{oci.sha256(path)}  {path.name}\n' for path in (args.iso, installation)))

            def write_seal(path, root_digest, archive_sha):
                integrity = {'bootableRootDigest': root_digest, 'archiveSha256': archive_sha,
                             'certificateDerSha256': certificate_sha}
                path.write_text(json.dumps({
                    **integrity, 'schema': 1, 'profile': DRIVER['BASE'], 'validationOnly': True,
                    'sourceRevision': revision,
                    'integrity': {**integrity, 'strictVerity': True, 'ukis': [{'sha256': UKI}]},
                }))

            write_seal(args.baseline_seal, BASE['rootDigest'], '2' * 64)
            for production_eligible in ('false', 'true'):
                with self.subTest(production_eligible=production_eligible):
                    config = oci.encoded({'architecture': 'amd64', 'os': 'linux',
                                          'config': {'Labels': {**labels, 'io.finite.production-eligible': production_eligible}},
                                          'rootfs': {'type': 'layers', 'diff_ids': []}})
                    config_descriptor = oci.descriptor(config, oci.CONFIG)
                    manifest = oci.encoded({'schemaVersion': 2, 'mediaType': oci.MANIFEST,
                                            'config': config_descriptor, 'layers': []})
                    descriptor = oci.descriptor(manifest, oci.MANIFEST)
                    with tarfile.open(args.pilot_archive, 'w') as archive:
                        for name, content in {
                            'oci-layout': oci.encoded({'imageLayoutVersion': '1.0.0'}),
                            'index.json': oci.encoded({'manifests': [descriptor]}),
                            oci.blob_name(descriptor): manifest,
                            oci.blob_name(config_descriptor): config,
                        }.items():
                            member = tarfile.TarInfo(name)
                            member.size = len(content)
                            member.uid = member.gid = 65534
                            archive.addfile(member, io.BytesIO(content))
                    write_seal(args.pilot_seal, PILOT['rootDigest'], oci.sha256(args.pilot_archive))
                    with patch.object(subprocess, 'check_output', return_value=der) as command:
                        if production_eligible == 'false':
                            _, _, base_digest, pilot_digest, iso_sha = DRIVER['inputs'](args)
                            self.assertEqual((base_digest, pilot_digest, iso_sha),
                                             (BASE['imageDigest'], descriptor['digest'], oci.sha256(args.iso)))
                        else:
                            with self.assertRaisesRegex(ValueError, 'Unexpected disposable pilot OCI'):
                                DRIVER['inputs'](args)
                        command.assert_called_once_with(
                            ['openssl', 'x509', '-in', args.certificate, '-outform', 'DER'], timeout=30)

    def test_context_stages_only_the_disposable_guest_observer(self):
        with tempfile.TemporaryDirectory() as work:
            context = Path(work) / 'context'
            DRIVER['write_context'](context)
            self.assertEqual({path.name for path in context.iterdir()}, {
                'Roundtrip.Containerfile', 'roundtrip-guest.service', 'roundtrip-guest.py', 'probe.sh',
                'serial_records.py', 'check-native-nix-nars.py',
                'first-login-fixture.sh', 'first-login-profile.json',
            })
            unit = (context / 'roundtrip-guest.service').read_text().splitlines()
            ordering = next(line.split('=', 1)[1].split() for line in unit if line.startswith('After='))
            self.assertTrue({'nix-daemon.socket', 'determinate-nixd.socket'}.issubset(ordering))
            self.assertIn('Requires=nix.mount nix-daemon.socket', unit)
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

    def test_first_login_receipt_binds_the_fedora_client_and_shared_store(self):
        verify = DRIVER['verify_first_login']
        record = boot('pilot', PILOT)
        receipt = {'scope': 'offline-profile', 'client': '/usr/bin/nix', 'store': 'daemon',
                   'registeredNarHash': record['store']['registeredNarHash']}
        record.update(firstLoginExit=0, firstLogin=receipt)
        self.assertTrue(verify(record))
        self.assertFalse(verify({**record, 'firstLoginExit': 1}))
        self.assertFalse(verify({**record, 'firstLoginExit': False}))
        self.assertFalse(verify({**record, 'firstLogin': {**receipt, 'registeredNarHash': 'other'}}))
        self.assertFalse(verify({**record, 'firstLogin': {**receipt, 'client': '/nix/bin/nix'}}))

    def test_guest_starts_the_packaged_user_unit_without_replacing_its_client_policy(self):
        first_login = GUEST['first_login']
        result = {'scope': 'offline-profile'}
        with patch.dict(first_login.__globals__, {'capture': Mock()}) as globals_, \
                patch.object(Path, 'read_bytes', autospec=True, return_value=json.dumps(result).encode()) as read:
            self.assertEqual(first_login(), {'firstLoginExit': 0, 'firstLogin': result})
            commands = globals_['capture'].call_args_list
        runtime = Path('/run/user') / str(GUEST['UID'])
        read.assert_called_once_with(runtime / 'finite-first-login.json')
        self.assertEqual(commands[0].args, ('systemctl', 'start', f'user@{GUEST["UID"]}.service'))
        userctl = ('runuser', '-u', GUEST['USER'], '--', 'env', f'XDG_RUNTIME_DIR={runtime}',
                   f'DBUS_SESSION_BUS_ADDRESS=unix:path={runtime}/bus', 'systemctl', '--user')
        self.assertEqual(commands[1].args, (*userctl, 'set-environment',
                         f'FINITE_HOME_INIT_COMMAND={HERE / "first-login-fixture.sh"}',
                         f'FINITE_PROVISIONED_PROFILE_PATH={HERE / "first-login-profile.json"}',
                         'PATH=/nix/var/nix/profiles/default/bin:/usr/bin:/usr/sbin',
                         'NIX_CONFIG=fixture-environment-must-be-removed'))
        self.assertEqual(commands[2].args, (*userctl, 'start', 'finite-home-first-login.service'))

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
