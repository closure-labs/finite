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


class StableFixture(unittest.TestCase):
    refresh = False

    def setUp(self):
        self.enterContext(patch.object(subprocess, 'run', side_effect=AssertionError('Unexpected process')))
        self.camera = self.enterContext(patch.object(update.os.path, 'lexists', return_value=False))
        self.output = self.enterContext(patch('sys.stdout', new_callable=io.StringIO))
        self.receipt = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'finite-publication.json'
        self.client = Mock(repository=update.REPOSITORY)
        self.api = {'': dict(full_name=update.REPOSITORY, id=update.candidate.REPOSITORY_ID)}
        self.client.api.side_effect = lambda path, *, missing=False: self.api[path]
        self.records, self.pins, self.proofs, self.rows, self.assets, self.integrity = {}, {}, {}, [], {}, {}
        self.new_kit = digest(b'new installer provisioning payload')
        for index, prior in enumerate((True, self.refresh), 1):
            tag = 'v2026.12.24.' + str(index)
            item = ATTEST['finite'](tag)
            pins, pilot, package = FIXTURE['fixture'](image=IMAGE, prior=prior)
            pin = pins['dakota.json']
            raw = package['dakota-iso-qualification.json']
            integrity = pilot['iso/iso-integrity.json']
            if index == 1:
                foundation = pins['foundation.json']
                for_revision = foundation['rev'].encode()
                foundation.update(upstreamBranch='release-0.6', rev='6' * 40)
                raw = raw.replace(for_revision, foundation['rev'].encode())
                integrity = integrity.replace(for_revision, foundation['rev'].encode())
            else:
                # Installer refreshes may change their provisioning kit. Existing
                # machines must keep checking the kit from their original media.
                old_kit = digest(FIXTURE['KIT']).encode()
                raw = raw.replace(old_kit, self.new_kit.encode())
                integrity = integrity.replace(old_kit, self.new_kit.encode())
            field = pin if prior else pin['update']
            expected = 'sha256:' + digest(b'prior')
            raw = raw.replace(field['nativeDigest'].encode(), expected.encode())
            self.integrity[tag] = integrity.replace(field['nativeDigest'].encode(), expected.encode())
            field['nativeDigest'] = expected
            item.update(releaseId=index, producerRun=987, sourceRevision='a' * 40,
                        qualificationMerge=str(index) * 40, publisherRevision=str(index + 2) * 40,
                        qualificationSha256=digest(raw), isoSize=len(FIXTURE['ISO_BYTES']),
                        baseRelease=pin['release'], baseManifest=pin['nativeDigest'],
                        updateManifest=pin['update']['nativeDigest'], isoSha256=digest(FIXTURE['ISO_BYTES']))
            item['assets'][1].update(sha256=digest(raw), size=len(raw))
            item['assets'][2].update(sha256=item['isoSha256'], size=item['isoSize'])
            item['assets'][3].update(sha256=digest(self.integrity[tag]), size=len(self.integrity[tag]))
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
        self.client.tag_target.side_effect = lambda tag: self.records[tag]['publisherRevision']
        self.read = self.enterContext(patch.object(update.attestation, 'read_attested_publication',
                                                  side_effect=lambda _, tag: self.records[tag]))
        def qualified_bytes(_, item, path):
            if path.startswith('sources/'):
                return encode(self.pins[item['tag']][path.removeprefix('sources/')])
            self.assertIn(path, ['files/dakota/iso/' + name for name in update.ASSETS])
            return (item['qualificationMerge'] + '/' + path).encode()

        evidence = {'dakota-iso-qualification.json': self.proofs, 'iso-integrity.json': self.integrity}
        self.enterContext(patch.object(update.audit, 'qualified_bytes', side_effect=qualified_bytes))
        self.enterContext(patch.object(update.candidate, 'published_evidence',
                                       side_effect=lambda item, name: evidence[name][item['tag']]))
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
        self.switches, self.actions = [], []
        self.state = dict(current=True, standalone=False)
        self.iso = self.receipt.with_name('finite.iso')
        self.iso.write_bytes(FIXTURE['ISO_BYTES'])
        self.switch_error = None

        def extract(iso, publication, media, work):
            self.assertEqual((iso, publication, media), (self.iso, self.new, json.loads(self.integrity[self.new['tag']])))
            self.actions.append('extract')
            archive = work / 'foundation.export.gz'
            archive.write_bytes(b'authenticated export')
            kit = work / 'nix-provisioning.tar.gz'
            kit.write_bytes(b'new installer provisioning payload')
            return archive, kit

        def worker(operation, plan, archive=None):
            self.actions.append(operation)
            if operation == 'apply':
                if self.state.get('dispatcherOnly'):
                    self.assertIsNone(archive)
                else:
                    self.assertEqual(archive[0].read_bytes(), b'authenticated export')
                    self.assertEqual(digest(archive[1].read_bytes()), plan['nextKit'])
                self.state.update(current=True, standalone=False)
                return {'transaction': 'fixture'}
            self.assertIsNone(archive)
            if operation == 'rollback':
                self.assertEqual(plan, {'transaction': 'fixture'})
                self.state['current'] = False
                return {}
            self.assertEqual(operation, 'check')
            return self.state.copy()

        self.extract = self.enterContext(patch.object(update.media, 'extract', side_effect=extract))
        self.worker = self.enterContext(patch.object(update, 'host', side_effect=worker))

        def system(*args, staging=False):
            if staging:
                self.actions.append('switch')
                self.switches.append(args)
                if self.switch_error:
                    raise self.switch_error
                self.host['staged'] = deployment(self.new, 'a')
            elif args == (update.BOOTC, 'status', '--json'):
                return encode({'status': self.host})
            else:
                return self.commands[args]

        self.enterContext(patch.object(update, 'system', side_effect=system))

    def run_check(self, **kwargs):
        update.update(self.client, self.receipt, **kwargs)


class Update(StableFixture):
    def test_updated_kit_is_bound_to_original_receipt_and_active_hash(self):
        marker = update.CONTROL + '/foundation-update.json'
        self.camera.side_effect = lambda path: path == marker
        self.commands[('/usr/bin/cat', marker)] = encode(dict(originalKit=digest(FIXTURE['KIT']), activeKit=self.new_kit))
        with self.assertRaisesRegex(ValueError, 'Installed Finite payload'):
            self.run_check()
        self.commands[('/usr/bin/cat', update.CONTROL + '/payload.sha256')] = (self.new_kit + '\n').encode()
        self.run_check()
        self.commands[('/usr/bin/cat', marker)] = encode(dict(originalKit='f' * 64, activeKit=self.new_kit))
        with self.assertRaisesRegex(ValueError, 'history'):
            self.run_check()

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
        self.assertEqual(self.actions, ['check'])

    def test_plan_uses_authenticated_target_and_original_installation(self):
        self.state.update(current=False, standalone=True)
        self.run_check()
        self.assertIn('--iso', self.output.getvalue())
        self.assertIn('--replace-system-manager', self.output.getvalue())
        self.assertEqual(self.actions, ['check'])
        operation, plan = self.worker.call_args.args
        self.assertEqual(operation, 'check')
        files = {name: self.new['qualificationMerge'] + '/files/dakota/iso/' + name for name in update.ASSETS}
        originals = {name: digest((self.old['qualificationMerge'] + '/files/dakota/iso/' + name).encode())
                     for name in update.ASSETS if name != update.UNIT}
        self.assertEqual(plan, dict(tag=self.new['tag'], source=self.pins[self.new['tag']]['foundation.json'],
                                    ujust=(ROOT / 'files/dakota/iso/ujust').read_bytes().decode(),
                                    archive='4' * 64, assets=files, original='6' * 40, originals=originals,
                                    kit=digest(FIXTURE['KIT']), nextKit=self.new_kit, provider='community', replace=False))

    def test_qualified_media_must_match_source_publication_and_both_provider_trials(self):
        tag = self.new['tag']
        integrity = json.loads(self.integrity[tag])
        for field, value in [('foundationRevision', '6' * 40), ('foundationArchiveSha256', 'bad'),
                             ('isoBytes', 1), ('isoSha256', '0' * 64), ('nixPayloadSha256', '0' * 64),
                             ('manifestDigest', self.old['baseManifest'])]:
            with (self.subTest(field=field), patch.dict(self.integrity, {tag: encode({**integrity, field: value})}),
                  self.assertRaises(ValueError)):
                self.run_check(stage=self.selected)
        # Even the provider the workstation does not use needs a complete trial.
        proof = json.loads(self.proofs[tag])
        proof['providers']['determinate']['uki']['signedNar'] = False
        self.proofs[tag] = encode(proof)
        self.new['qualificationSha256'] = digest(self.proofs[tag])
        self.new['assets'][1].update(sha256=self.new['qualificationSha256'], size=len(self.proofs[tag]))
        with self.assertRaisesRegex(ValueError, 'UKI qualification'):
            self.run_check(stage=self.selected)
        self.worker.assert_not_called()
        self.assertFalse(self.switches)

    def test_consent_and_verified_iso_before_host_changes(self):
        self.state.update(current=False, standalone=True)
        with self.assertRaisesRegex(ValueError, '--replace-system-manager'):
            self.run_check(stage=self.selected, iso=self.iso)
        with self.assertRaisesRegex(ValueError, '--iso'):
            self.run_check(stage=self.selected, replace=True)
        self.extract.assert_not_called()
        self.extract.side_effect = ValueError('unverified ISO')
        with self.assertRaisesRegex(ValueError, 'unverified ISO'):
            self.run_check(stage=self.selected, replace=True, iso=self.iso)
        self.assertEqual(self.actions, ['check'] * 3)

    def test_recheck_after_extraction_then_apply_before_bootc(self):
        self.state.update(current=False, standalone=True)
        self.run_check(stage=self.selected, replace=True, iso=self.iso)
        self.assertEqual(self.actions, ['check', 'extract', 'apply', 'check', 'switch'])
        self.assertEqual(self.alias.call_count, 3)
        before, apply, after = self.worker.call_args_list
        self.assertTrue(apply.args[1]['replace'])
        self.assertEqual(before.args[1], apply.args[1])
        self.assertEqual(after.args[1], apply.args[1])
        self.assertFalse(any(path.exists() for path in apply.args[2]))
        self.state['current'] = False
        with self.assertRaisesRegex(ValueError, 'matching Foundation'):
            self.run_check(check_staged=True)
        self.assertEqual(self.actions[-1], 'check')
        self.assertEqual(len(self.switches), 1)

    def test_withdrawal_while_extracting_stops_before_apply(self):
        self.state['current'] = False
        self.alias.side_effect = [None, ValueError('withdrawn')]
        with self.assertRaisesRegex(ValueError, 'withdrawn'):
            self.run_check(stage=self.selected, iso=self.iso)
        self.assertEqual(self.actions, ['check', 'extract'])

    def test_bootc_failure_rolls_back_only_this_transaction(self):
        self.state['current'] = False
        self.switch_error = ValueError('bootc failed')
        with self.assertRaisesRegex(ValueError, 'bootc failed'):
            self.run_check(stage=self.selected, iso=self.iso)
        self.assertEqual(self.actions, ['check', 'extract', 'apply', 'check', 'switch', 'rollback'])
        self.assertFalse(self.state['current'])
        self.state['current'] = True
        self.actions.clear()
        with self.assertRaisesRegex(ValueError, 'bootc failed'):
            self.run_check(stage=self.selected)
        self.assertEqual(self.actions, ['check', 'check', 'switch'])

    def test_failed_host_health_check_rolls_back_before_bootc(self):
        self.worker.side_effect = [dict(current=False, standalone=False),
                                   {'transaction': 'fixture'}, {'current': False}, {}]
        with self.assertRaisesRegex(ValueError, 'Foundation activation'):
            self.run_check(stage=self.selected, iso=self.iso)
        self.worker.assert_called_with('rollback', {'transaction': 'fixture'})
        self.assertFalse(self.switches)

    def test_failed_final_recheck_restores_foundation_and_withholds_success(self):
        self.state['current'] = False
        self.alias.side_effect = [None, None, ValueError('withdrawn')]
        with self.assertRaisesRegex(ValueError, 'withdrawn'):
            self.run_check(stage=self.selected, iso=self.iso)
        self.assertEqual(self.actions[-2:], ['switch', 'rollback'])
        self.assertNotIn('Verified staged', self.output.getvalue())

    def test_already_booted_target_can_repair_host_payload_from_original_receipt(self):
        self.host['booted'] = deployment(self.new, 'a')
        pin = self.pins[self.new['tag']]['dakota.json']
        self.hashes['initramfs.img'] = pin['nativeInitrdSha256']
        self.cmdline.return_value = 'composefs.digest=v1-sha512-12:' + 'a' * 128
        self.state['current'] = False
        with patch.object(update.os, 'uname', return_value=Mock(release=pin['kernelRelease'])):
            self.run_check(stage=self.selected, iso=self.iso)
        self.assertEqual(self.actions, ['check', 'extract', 'apply', 'check'])
        self.assertEqual(self.worker.call_args.args[1]['original'], '6' * 40)
        self.assertFalse(self.switches)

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
        older = deployment({'baseManifest': 'sha256:' + '0' * 64}, 'b')
        for key, value in [('rollbackQueued', True), ('staged', {}), ('booted', older)]:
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

    def test_stable_adoption_never_stages_a_different_os(self):
        with self.assertRaisesRegex(ValueError, 'cannot stage an OS switch'):
            self.run_check(stage=self.selected, adopt=True)
        self.assertFalse(self.actions)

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


class Refresh(StableFixture):
    refresh = True

    def original_rc(self):
        rc = dict(self.old, tag='v2026.12.23.1-rc.1', channel='rc', releaseId=3, qualificationMerge='3' * 40)
        self.records[rc['tag']] = rc
        for records in (self.pins, self.proofs, self.integrity):
            records[rc['tag']] = deepcopy(records[self.old['tag']])
        self.api['compare/' + '3' * 40 + '...' + '2' * 40] = dict(status='ahead', merge_base_commit={'sha': '3' * 40})
        self.api['releases/3'] = dict(self.rows[0], prerelease=True, id=3, tag_name=rc['tag'])
        self.assets[3] = {**self.assets[1], update.transport.FINITE_ASSET: {
            **self.assets[1][update.transport.FINITE_ASSET], 'digest': update.transport.manifest_record(rc)['sha256'],
            'size': update.transport.manifest_record(rc)['size']}}
        self.receipt.write_bytes(update.transport.publication_bytes(rc))
        return rc

    def test_identical_rc_can_adopt_stable_without_an_os_switch_or_forged_install_receipt(self):
        self.original_rc()
        self.state.update(current=False, standalone=True)
        with self.assertRaisesRegex(ValueError, 'adopt-stable'):
            self.run_check()
        self.run_check(adopt=True)
        self.assertIn('--adopt-stable', self.output.getvalue())
        plan = self.worker.call_args.args[1]
        self.assertEqual(plan['adoptedFrom'], digest(self.receipt.read_bytes()))
        self.assertEqual(plan['originalArchive'], '4' * 64)
        self.run_check(stage=self.selected, iso=self.iso, adopt=True, replace=True)
        self.assertFalse(self.switches)
        self.assertEqual(self.actions.count('apply'), 1)
        record = update.CONTROL + '/foundation-update.json'
        self.camera.side_effect = lambda path: path == record
        self.commands[('/usr/bin/cat', record)] = encode(dict(adoptedFrom=plan['adoptedFrom'], originalKit=plan['kit'],
                                                                activeKit=plan['nextKit']))
        self.commands[('/usr/bin/cat', update.CONTROL + '/payload.sha256')] = (self.new_kit + '\n').encode()
        self.run_check()
        self.commands[('/usr/bin/cat', record)] = encode({'adoptedFrom': 'e' * 64})
        with self.assertRaisesRegex(ValueError, 'adopt-stable'):
            self.run_check()

    def test_rc_cannot_change_os_or_adopt_another_boot_identity(self):
        rc = self.original_rc()
        with patch.dict(rc, baseManifest='sha256:' + '1' * 64):
            self.receipt.write_bytes(update.transport.publication_bytes(rc))
            with self.assertRaisesRegex(ValueError, 'exactly'):
                self.run_check(adopt=True)
        proof = json.loads(self.proofs[rc['tag']])
        proof['providers']['determinate']['stock']['result']['bootTests']['begin']['rootVerity'] = 'd' * 128
        raw = encode(proof)
        self.proofs[rc['tag']] = raw
        rc['qualificationSha256'] = rc['assets'][1]['sha256'] = digest(raw)
        rc['assets'][1]['size'] = len(raw)
        self.receipt.write_bytes(update.transport.publication_bytes(rc))
        with self.assertRaises(ValueError):
            self.run_check(stage=self.selected, iso=self.iso, adopt=True)
        self.assertFalse(self.actions)
        self.assertFalse(self.switches)

    def test_bootstrap_dispatcher_on_an_existing_07_install_without_media(self):
        self.state.update(current=False, dispatcherOnly=True)
        self.run_check()
        self.assertNotIn('--iso', self.output.getvalue())
        self.run_check(stage=self.selected)
        self.assertEqual(self.actions, ['check', 'check', 'apply', 'check'])
        self.assertFalse(self.switches)

    def test_same_digest_installer_refresh_is_idempotent_and_never_stages_bootc(self):
        self.assertEqual(self.old['baseManifest'], self.new['baseManifest'])
        self.state['current'] = False
        self.run_check(stage=self.selected, iso=self.iso)
        self.assertEqual(self.actions, ['check', 'extract', 'apply', 'check'])
        self.assertIsNone(self.host['staged'])
        self.run_check(stage=self.selected)
        self.run_check()
        self.assertIn('OS and Foundation are current', self.output.getvalue())
        self.assertEqual(self.actions.count('apply'), 1)
        self.extract.assert_called_once()
        self.assertFalse(self.switches)

    def test_new_installation_preserves_its_own_unit_as_original(self):
        self.receipt.write_bytes(update.transport.publication_bytes(self.new))
        self.commands[('/usr/bin/cat', update.CONTROL + '/payload.sha256')] = (self.new_kit + '\n').encode()
        self.commands[('/usr/bin/cat', update.CONTROL + '/runtime.json')] = b'{"provider":"determinate"}'
        self.commands[('/usr/bin/cat', '/var/home/nix/.finite-provider')] = b'determinate\n'
        self.run_check()
        plan = self.worker.call_args.args[1]
        self.assertEqual((plan['provider'], plan['kit']), ('determinate', self.new_kit))
        self.assertEqual(plan['original'], plan['source']['rev'])
        self.assertEqual(plan['originals'][update.UNIT], digest(plan['assets'][update.UNIT].encode()))
        self.assertEqual(self.actions, ['check'])

    def test_staging_an_older_image_across_an_installer_refresh_is_forbidden(self):
        self.host['booted'] = deployment({'baseManifest': self.new['updateManifest']}, 'e')
        with self.assertRaisesRegex(ValueError, 'direct stable predecessor'):
            self.run_check(stage=self.selected, iso=self.iso)
        self.assertFalse(self.actions)


class LocalPolicy(unittest.TestCase):
    def test_sudo_is_noninteractive_and_isolated(self):
        with patch.object(subprocess, 'run', return_value=Mock(stdout=b'{}', returncode=0)) as run:
            update.system(update.BOOTC, 'status', '--json')
            self.assertEqual(run.call_args.args[0], ['/usr/bin/sudo', '-n', '--', update.BOOTC, 'status', '--json'])
            self.assertEqual(run.call_args.kwargs['env'], {'PATH': '/usr/bin:/usr/sbin', 'LC_ALL': 'C'})
            self.assertEqual(run.call_args.kwargs['stdin'], subprocess.DEVNULL)
            self.assertEqual(run.call_args.kwargs['cwd'], '/')

    def test_isolated_host_only_receives_plan_and_archive_stream(self):
        plan = {'tag': 'fixture'}
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / 'export.gz'
            archive.write_bytes(b'archive')
            kit = archive.with_name('kit.tar.gz')
            kit.write_bytes(b'kit')

            def invoke(command, **kwargs):
                worker = ROOT / 'scripts/ci/finite_foundation_host.py'
                self.assertEqual(command[:-1], ['/usr/bin/sudo', '-n', '--', '/usr/bin/python3',
                                               '-IB', str(worker), 'apply'])
                self.assertEqual(json.loads(command[-1]), plan)
                self.assertEqual(kwargs['env'], {'PATH': '/usr/bin:/usr/sbin', 'LC_ALL': 'C'})
                self.assertEqual(kwargs['cwd'], '/')
                self.assertEqual(kwargs['stdin'].read(), (3).to_bytes(8, 'big') + b'kitarchive')
                return Mock(returncode=0, stdout=b'{"transaction":"fixture"}')

            with patch.object(subprocess, 'run', side_effect=invoke):
                self.assertEqual(update.host('apply', plan, (archive, kit)), {'transaction': 'fixture'})
            with (patch.object(subprocess, 'run', return_value=Mock(returncode=1)),
                  self.assertRaisesRegex(ValueError, 'host operation failed')):
                update.host('check', plan)

    def test_explicit_rollback_never_runs_update_or_bootc(self):
        with (patch.object(update.os, 'geteuid', return_value=1000), patch.dict(update.os.environ, GH_HOST='github.com'),
              patch.object(sys, 'argv', ['update', '--rollback-foundation']), patch.object(sys, 'stdout', io.StringIO()),
              patch.object(subprocess, 'run', side_effect=AssertionError('Unexpected process')),
              patch.object(update, 'host') as worker, patch.object(update, 'update') as run):
            update.main()
        worker.assert_called_once_with('rollback')
        run.assert_not_called()

    def test_never_runs_full_verifier_as_root_or_allows_ambiguous_flags(self):
        for uid, host, args in [(0, 'github.com', []), (1000, 'example.invalid', []),
                                (1000, 'github.com', ['--rollback-foundation']),
                                (1000, 'github.com', ['--iso', 'finite.iso']),
                                (1000, 'github.com', ['--check-staged', '--replace-system-manager']),
                                (1000, 'github.com', ['--stage', 'v1', 'sha256:1', '--check-staged']),
                                (1000, 'github.com', ['--sta', 'v1', 'sha256:1'])]:
            with (patch.object(update.os, 'geteuid', return_value=uid),
                  patch.dict(update.os.environ, GH_HOST=host),
                  patch.object(sys, 'argv', ['update', '--installed', 'file', *args]),
                  patch.object(subprocess, 'run', side_effect=AssertionError('Unexpected process')),
                  patch.object(sys, 'stderr', io.StringIO()), patch.object(update, 'update') as run,
                  self.assertRaises(SystemExit)):
                update.main()
            run.assert_not_called()

    def test_source_checks_cover_the_helper_without_starting_image_builds(self):
        self.assertIn('python3 tests/ci/finite-stable-update.py', (ROOT / 'lib/bluebuild-checks.nix').read_text())


if __name__ == '__main__':
    unittest.main()
