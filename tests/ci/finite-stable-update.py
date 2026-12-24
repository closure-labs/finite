"""Offline tests for operator-driven Finite updates. Never run privileged commands."""
from copy import deepcopy
import hashlib
import io
import json
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/ci'))
import finite_stable_update as update
import impact

FIXTURE = runpy.run_path(str(Path(__file__).with_name('dakota-release-candidate.py')))
ATTEST = runpy.run_path(str(Path(__file__).with_name('dakota-release-attestation.py')))
IMAGE = update.FINITE_IMAGE
encode = FIXTURE['encoded']


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def deployment(receipt, root):
    manifest = receipt['baseManifest']
    return dict(image=dict(imageDigest=manifest, image=dict(transport='registry', image=IMAGE + '@' + manifest)),
                composefs=dict(bootloader='systemd', bootType='Bls', missingVerityAllowed=False, verity=root * 128))


class Update(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(subprocess, 'run', side_effect=AssertionError('Unexpected process')))
        self.camera = self.enterContext(patch.object(update.os.path, 'lexists', return_value=False))
        self.output = self.enterContext(patch('sys.stdout', new_callable=io.StringIO))
        self.receipt = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'finite-publication.json'
        self.client = Mock(repository=update.REPOSITORY)
        self.api = {'': dict(full_name=update.REPOSITORY, id=update.candidate.REPOSITORY_ID)}
        self.client.api.side_effect = lambda path, *, missing=False: self.api[path]
        self.records, self.pins, self.proofs, self.rows, self.assets = {}, {}, {}, [], {}
        for index, prior in enumerate((True, False), 1):
            tag = 'v2026.12.24.' + str(index)
            item = ATTEST['finite'](tag)
            pins, _, package = FIXTURE['fixture'](image=IMAGE, prior=prior)
            pin = pins['dakota.json']
            raw = package['dakota-iso-qualification.json']
            field = pin if prior else pin['update']
            expected = 'sha256:' + digest(b'prior')
            raw = raw.replace(field['nativeDigest'].encode(), expected.encode())
            field['nativeDigest'] = expected
            item.update(releaseId=index, producerRun=987, sourceRevision='a' * 40,
                        qualificationMerge=str(index) * 40, qualificationSha256=digest(raw),
                        baseRelease=pin['release'], baseManifest=pin['nativeDigest'],
                        updateManifest=pin['update']['nativeDigest'], isoSha256=digest(FIXTURE['ISO_BYTES']))
            item['assets'][1].update(sha256=digest(raw), size=len(raw))
            update.transport.validate_publication(item)
            self.records[tag], self.pins[tag], self.proofs[tag] = item, pins, raw
            lock = json.loads((ROOT / 'sources/dakota-uki-verifier.json').read_bytes())
            pins['dakota-uki-verifier.json'] = {**lock, 'kernelRelease': pin['kernelRelease']}
            row = dict(immutable=True, draft=False, prerelease=False, tag_name=tag, id=index,
                       published_at=f'2026-12-24T10:00:0{index}Z', author=dict(login='github-actions[bot]', id=41898282))
            self.rows.append(row)
            self.api[f'releases/{index}'] = row
            self.assets[index] = {a['name']: dict(size=a['size'], digest=a['sha256'], state='uploaded', id=i)
                                  for i, a in enumerate([*item['assets'], update.transport.manifest_record(item)], 1)}
        self.old, self.new = self.records.values()
        self.selected = [self.new['tag'], self.new['baseManifest']]
        self.receipt.write_bytes(update.transport.publication_bytes(self.old))
        self.api['releases?per_page=100&page=1'] = self.rows
        self.api['releases/latest'] = self.rows[-1]
        self.api['compare/' + '1' * 40 + '...' + '2' * 40] = dict(status='ahead', merge_base_commit={'sha': '1' * 40})
        self.client.assets.side_effect = self.assets.__getitem__
        self.client.tag_target.side_effect = lambda tag: self.records[tag]['qualificationMerge']
        self.read = self.enterContext(patch.object(update.attestation, 'read_attested_publication',
                                                  side_effect=lambda _, tag: self.records[tag]))
        self.enterContext(patch.object(update.audit, 'qualified_source', side_effect=lambda _, item, path:
                                       self.pins[item['tag']][path.removeprefix('sources/')]))
        self.enterContext(patch.object(update.candidate, 'previous_proof', side_effect=lambda item: self.proofs[item['tag']]))
        self.manifest = self.enterContext(patch.object(update.origin, 'command', return_value=Mock(stdout=b'prior')))
        self.signed = self.enterContext(patch.object(update.origin, 'signature_matches', return_value=True))
        self.alias = self.enterContext(patch.object(update.origin, 'verify_origin'))
        self.host = {'booted': deployment(self.old, 'b'), 'rollbackQueued': False, 'staged': None}
        self.lock = self.pins[self.old['tag']]['dakota-uki-verifier.json']
        self.enterContext(patch.object(update.os, 'uname', return_value=Mock(release=self.lock['kernelRelease'])))
        self.hashes = {'bootc': self.lock['bootcSha256'], 'dakota-secure-boot.der':
                       self.pins[self.old['tag']]['dakota.json']['bootCertificateDerSha256'],
                       'shimx64.efi': '4' * 64, 'systemd-bootx64.efi.signed': '3' * 64, 'vmlinuz': '1' * 64,
                       'initramfs.img': self.pins[self.old['tag']]['dakota.json']['nativeInitrdSha256']}
        self.enterContext(patch.object(update, 'sha256', side_effect=lambda name: self.hashes[Path(name).name]))
        self.cmdline = self.enterContext(patch.object(Path, 'read_text', return_value='composefs.digest=v1-sha512-12:' + 'b' * 128))
        self.commands = {
            ('/usr/bin/cat', update.CONTROL + '/payload.sha256'): (digest(FIXTURE['KIT']) + '\n').encode(),
            ('/usr/bin/cat', update.CONTROL + '/runtime.json'): b'{"provider":"community"}',
            ('/usr/bin/cat', '/var/home/nix/.finite-provider'): b'community\n',
            ('/usr/bin/mokutil', '--sb-state'): b'SecureBoot enabled\n',
            ('/usr/bin/mokutil', '--ignore-keyring', '--test-key', update.CERT): b'is already enrolled\n',
            ('/usr/bin/cat', '/sys/kernel/security/lockdown'): b'none [integrity] confidentiality\n'}
        self.switches = []

        def system(*args, staging=False):
            if staging:
                self.switches.append(args)
                self.host['staged'] = deployment(self.new, 'a')
            elif args == (update.BOOTC, 'status', '--json'):
                return encode({'status': self.host})
            else:
                return self.commands[args]

        self.enterContext(patch.object(update, 'system', side_effect=system))

    def run_check(self, **kwargs):
        update.update(self.client, self.receipt, **kwargs)

    def test_check_uses_immutable_signed_digests_and_never_requests_a_write(self):
        self.run_check()
        self.assertFalse(self.switches)
        self.assertIn('--stage ' + ' '.join(self.selected), self.output.getvalue())
        self.assertEqual(self.manifest.call_args.args[0][-1], 'docker://' + IMAGE + '@' + self.old['baseManifest'])
        self.assertNotIn('GH_TOKEN', self.manifest.call_args.args[1])
        self.assertEqual(self.signed.call_args.args[1], (987, 1, self.old['qualificationPr']))
        self.assertEqual(self.alias.call_args.args[0]['nativeDigest'], self.new['baseManifest'])
        self.assertEqual(self.client.assets.call_count, 2)
        self.assertEqual(self.read.call_count, 2)

    def test_stage_once_then_verify_pending_update_without_reboot(self):
        self.run_check(stage=self.selected)
        self.assertEqual(self.switches, [(update.BOOTC, 'switch', '--transport', 'registry',
                                          IMAGE + '@' + self.new['baseManifest'])])
        self.assertEqual(self.client.assets.call_count, 4)
        self.assertEqual(self.alias.call_count, 2)
        self.run_check(check_staged=True)
        self.host['staged']['composefs']['verity'] = 'd' * 128
        with self.assertRaisesRegex(ValueError, 'staged'):
            self.run_check(check_staged=True)
        self.assertEqual(len(self.switches), 1)

    def test_rejects_legacy_mutable_and_wrong_pending_or_unqualified_boot(self):
        for key, value in [('rollbackQueued', True), ('staged', {}), ('booted', deployment(self.new, 'a'))]:
            with patch.dict(self.host, {key: value}), self.assertRaises(ValueError):
                self.run_check(stage=self.selected)
        boot = self.host['booted']
        for block, field, values in [
            (boot['image']['image'], 'transport', ('oci-archive', 'containers-storage')),
            (boot['image']['image'], 'image', (IMAGE + ':stable', IMAGE + '-gnome@' + self.old['baseManifest'],
                                                IMAGE + ':finite-native', IMAGE + ':finite-vintage')),
            (boot['composefs'], 'missingVerityAllowed', (True, 0)), (boot['composefs'], 'verity', ('e' * 128,)),
            (boot['composefs'], 'bootType', ('Uki',))]:
            for value in values:
                with patch.dict(block, {field: value}), self.assertRaises(ValueError):
                    self.run_check(stage=self.selected)
        self.assertFalse(self.switches)

    def test_missing_host_trust_or_original_payload_stops_before_switch(self):
        for args in self.commands:
            with patch.dict(self.commands, {args: b'{}' if args[-1].endswith('.json') else b'wrong'}), \
                    self.assertRaises((ValueError, KeyError)):
                self.run_check(stage=self.selected)
        for file in self.hashes:
            with patch.dict(self.hashes, {file: '0' * 64}), self.assertRaises(ValueError):
                self.run_check(stage=self.selected)
        self.cmdline.return_value += ' dakota.live'
        with self.assertRaises(ValueError):
            self.run_check(stage=self.selected)
        self.assertFalse(self.switches)

    def test_active_hardware_override_cannot_migrate_to_another_kernel(self):
        self.camera.side_effect = lambda path: path == '/etc/systemd/system/finite-xps9350-webcam.service'
        # Successive vendor releases can ship the exact same kernel.
        target = self.pins[self.new['tag']]['dakota-uki-verifier.json']
        for change in ({'kernelRelease': self.lock['kernelRelease'] + '-other'},
                       {'kernelRelease': self.lock['kernelRelease'], 'xps9350': {}}):
            with self.subTest(change=change), patch.dict(target, change), self.assertRaisesRegex(
                    ValueError, 'camera override'):
                self.run_check(stage=self.selected)
            self.assertFalse(self.switches)

    def test_no_skipping_or_cross_channel_upgrades(self):
        for target in ([self.old['tag'], self.new['baseManifest']], [self.new['tag'], self.old['baseManifest']]):
            with self.assertRaises(ValueError):
                self.run_check(stage=target)
        for receipt in (ATTEST['PUBLICATION'], ATTEST['finite'](), self.new, {**self.old, 'releaseId': 100}):
            self.receipt.write_bytes(update.transport.publication_bytes(receipt))
            with self.assertRaises(ValueError):
                self.run_check(stage=self.selected)
        self.receipt.write_bytes(update.transport.publication_bytes(self.old))
        with patch.dict(self.api, {'releases/latest': self.rows[0]}), self.assertRaises(ValueError):
            self.run_check(stage=self.selected)
        with patch.dict(self.api, {'releases?per_page=100&page=1': self.rows[1:]}), self.assertRaises(ValueError):
            self.run_check(stage=self.selected)
        self.assertFalse(self.switches)

    def test_missing_signature_withdrawn_or_modified_asset_fails_closed(self):
        self.signed.return_value = False
        with self.assertRaises(ValueError):
            self.run_check(stage=self.selected)
        self.signed.return_value = True
        self.alias.side_effect = ValueError('stale alias')
        with self.assertRaises(ValueError):
            self.run_check(stage=self.selected)
        self.alias.side_effect = None
        for index in self.assets:
            with patch.dict(self.assets[index], {}, clear=True), self.assertRaises(ValueError):
                self.run_check(stage=self.selected)
            with patch.dict(self.rows[index - 1], draft=True), self.assertRaises(ValueError):
                self.run_check(stage=self.selected)
        self.assertFalse(self.switches)

    def test_stale_or_changed_proof_does_not_stage(self):
        for tag in self.proofs:
            with patch.dict(self.proofs, {tag: b'{}'}), self.assertRaises(ValueError):
                self.run_check(stage=self.selected)
        self.assertFalse(self.switches)
        self.alias.side_effect = [None, ValueError('withdrawn')]
        with self.assertRaisesRegex(ValueError, 'withdrawn'):
            self.run_check(stage=self.selected)
        self.assertEqual(len(self.switches), 1)
        self.assertNotIn('Verified staged', self.output.getvalue())

    def test_installation_receipt_can_survive_an_earlier_verified_hop(self):
        first = deepcopy(self.old)
        first.update(tag='v2026.12.23.1', releaseId=3, qualificationMerge='3' * 40)
        self.records[first['tag']] = first
        self.pins[first['tag']] = self.pins[self.old['tag']]
        self.proofs[first['tag']] = self.proofs[self.old['tag']]
        self.receipt.write_bytes(update.transport.publication_bytes(first))
        self.api['compare/' + '3' * 40 + '...' + '1' * 40] = dict(status='ahead', merge_base_commit={'sha': '3' * 40})
        self.api['releases/3'] = dict(self.rows[0], id=3, tag_name=first['tag'])
        self.assets[3] = {**self.assets[1], update.transport.FINITE_ASSET: {
            **self.assets[1][update.transport.FINITE_ASSET], 'digest': update.transport.manifest_record(first)['sha256']}}
        self.run_check()
        self.assertEqual(self.read.call_count, 3)
        self.assertFalse(self.switches)


class LocalPolicy(unittest.TestCase):
    def test_sudo_is_noninteractive_and_isolated(self):
        with patch.object(subprocess, 'run', return_value=Mock(stdout=b'{}', returncode=0)) as run:
            update.system(update.BOOTC, 'status', '--json')
            self.assertEqual(run.call_args.args[0], ['/usr/bin/sudo', '-n', '--', update.BOOTC, 'status', '--json'])
            self.assertEqual(run.call_args.kwargs['env'], {'PATH': '/usr/bin:/usr/sbin', 'LC_ALL': 'C'})
            self.assertEqual(run.call_args.kwargs['stdin'], subprocess.DEVNULL)
            self.assertEqual(run.call_args.kwargs['cwd'], '/')

    def test_never_runs_full_verifier_as_root_or_allows_ambiguous_flags(self):
        for uid, host, args in [(0, 'github.com', []), (1000, 'example.invalid', []),
                                (1000, 'github.com', ['--stage', 'v1', 'sha256:1', '--check-staged']),
                                (1000, 'github.com', ['--sta', 'v1', 'sha256:1'])]:
            with (patch.object(update.os, 'geteuid', return_value=uid),
                  patch.dict(update.os.environ, GH_HOST=host),
                  patch.object(sys, 'argv', ['update', '--installed', 'file', *args]),
                  patch.object(sys, 'stderr', io.StringIO()), patch.object(update, 'update') as run,
                  self.assertRaises(SystemExit)):
                update.main()
            run.assert_not_called()

    def test_source_checks_cover_the_helper_without_starting_image_builds(self):
        self.assertEqual(impact.product_plan(['scripts/ci/finite_stable_update.py']),
                         {'checks': True, 'nix': False, 'profiles': []})
        self.assertIn('python3 tests/ci/finite-stable-update.py', (ROOT / 'lib/bluebuild-checks.nix').read_text())


if __name__ == '__main__':
    unittest.main()
