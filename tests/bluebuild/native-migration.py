#!/usr/bin/env python3
"""Exercise production Btrfs receipt admission without mounting any disks."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[2] / 'scripts/native-installer'
sys.path.insert(0, str(SCRIPTS))
from migration_result import RECOVERY, STRESS_VARIANTS, verify_production_result


PREFLIGHT = runpy.run_path(str(SCRIPTS.parent / 'workstation/systemd-boot-preflight.py'))
KERNEL = '7.3.6-300.fc45.x86_64'
REVISION = '3' * 40
PROOF = {
    'schema': 1, 'profile': 'finite-native', 'sourceRevision': REVISION,
    'image': 'ghcr.io/closure-labs/finite@sha256:' + '4' * 64,
    'producerRun': '100', 'producerAttempt': '2', 'artifact': 'image-finite-native-100-1',
    'bootableRootDigest': '5' * 128, 'bootCertificateDerSha256': '7' * 64,
    'ukis': [{'path': 'boot/EFI/Linux/candidate.efi', 'sha256': '6' * 64}],
}


def rescue(checkpoints):
    record = {event: {} for event in checkpoints}
    if 'staged-readback' in record:
        record['staged-readback']['objects'] = 42
    if 'native-armed' in record:
        record['native-armed']['bootNext'] = '0007'
    return {**record, 'rescue-boot': {'kernelRelease': KERNEL}, 'shutdown': {'kernelCorruptionReports': 0}}


def receipt():
    boot = {'native': False, 'rootSubvolume': '/root', 'bootCurrent': '0003', 'bootOrder': '0003,0001',
            'secureBoot': True, 'selinuxEnforcing': True, 'encryptedRoot': True, 'sharedHome': True,
            'sharedNix': True}
    phases = (*RECOVERY, 'legacyBefore', 'legacyAfter', 'nativeBootNext')
    boots = {phase: {**boot, 'bootId': phase} for phase in phases}
    boots['nativeBootNext'].update(native=True, rootSubvolume='/root-native', bootCurrent='0007',
                                   unlockKeyslot='alternate', kernelRelease=KERNEL,
                                   installedUkiSha256=PROOF['ukis'][0]['sha256'],
                                   preflight={'cmdline': 'composefs.digest=v1-sha512-12:' +
                                              PROOF['bootableRootDigest']})
    return {**PROOF, 'validationOnly': False, 'nativeRootDigest': PROOF['bootableRootDigest'],
            'guestMemoryMiB': 3072, 'hostReserveMiB': 3072, 'vcpu': 2, 'nativeKernelRelease': KERNEL,
            'verityStress': {'sizeMiB': 256, 'failures': [], 'kernelCorruptionReportsBefore': 0,
                             'kernelCorruptionReports': 0,
                             'variants': {mode: {'rounds': 6, 'verityCorrupt': 0, 'controlCorrupt': 0}
                                          for mode in STRESS_VARIANTS}},
            'legacyFixture': rescue({'legacy-created'}),
            'recovery': {phase: rescue(events) for phase, events in RECOVERY.items()},
            'staged': rescue({'before-gpt-change', 'partitioned', 'staged-readback', 'native-armed'}),
            'boots': boots}


class BootPreflight(unittest.TestCase):
    def test_guest_requires_native_backend_and_secure_boot(self):
        inspect = PREFLIGHT['inspect']
        efi = {'LoaderInfo': 'systemd-boot 259.10', 'SecureBoot': '01', 'SetupMode': '00'}

        def variable(name, guid, text=False):
            return efi.get(name)

        native = 'composefs.digest=v1-sha512-12:' + PROOF['bootableRootDigest']
        for cmdline, secure, backend, blocked in (
                (native, '01', 'composefs', False),
                (native, '00', 'composefs', True),
                ('ostree=/ostree/boot.0', '01', 'ostree', True),
                ('quiet', '01', 'unknown', True)):
            efi['SecureBoot'] = secure
            with self.subTest(cmdline=cmdline, secure=secure), patch.dict(inspect.__globals__, variable=variable), \
                    patch.object(Path, 'read_text', side_effect=[cmdline, '[integrity]', 'boot-id']):
                report = inspect()
                self.assertEqual(report['backend'], backend)
                self.assertEqual(bool(report['blockers']), blocked)
                self.assertFalse(report['grub_removal_ready'])

    def evidence(self, **overrides):
        evidence = {
            'loader': 'systemd-boot 259.10', 'secure': '01', 'setup': '00', 'audit': '00',
            'loader_image': r'\EFI\finite-systemd\grubx64.efi',
            'stub': 'systemd-stub 259.10',
            'stub_image': r'\EFI\finite-systemd\finite-trial.efi',
            'entry': 'finite-trial.conf', 'cmdline': ['finite.boot-trial=1'],
            'lockdown': 'none [integrity] confidentiality',
        }
        evidence.update(overrides)
        return PREFLIGHT['trial_blockers'](**evidence)

    def test_verifies_matching_enforced_trial(self):
        self.assertEqual(self.evidence(), [])

    def test_audit_mode_is_not_accepted_as_enforcement(self):
        self.assertTrue(self.evidence(audit='01'))

    def test_grub_recovery_boot_is_not_a_trial_success(self):
        self.assertTrue(self.evidence(loader='GRUB 2.12', cmdline=[]))

    def test_other_signed_uki_is_not_trial_success(self):
        self.assertTrue(self.evidence(stub_image=r'\EFI\Linux\other.efi'))

    def test_no_lockdown_is_not_success(self):
        self.assertTrue(self.evidence(lockdown='[none] integrity confidentiality'))


class ProductionMigration(unittest.TestCase):
    def test_archived_media_still_requires_a_complete_matching_rehearsal(self):
        # Exercise the retained evidence checker through to the Btrfs validator.
        bluebuild = SCRIPTS.parent / 'bluebuild'
        with patch.object(sys, 'path', [str(bluebuild), *sys.path]):
            validate = runpy.run_path(str(bluebuild / 'native-publication.py'))['validate_stable_migration']
        with tempfile.TemporaryDirectory() as temporary:
            evidence = Path(temporary)
            manifest = evidence / 'installation.json'
            manifest.write_bytes(b'{"schema":1}\n')
            seal = {'kernelRelease': KERNEL}
            acceptance = {'isoSha256': '1' * 64, 'kernelRelease': KERNEL}
            report = dict(receipt(), rescueIsoSha256=acceptance['isoSha256'],
                          installationManifestSha256=hashlib.sha256(manifest.read_bytes()).hexdigest())
            saved = evidence / 'migration-acceptance.json'
            with self.assertRaisesRegex(ValueError, 'Missing'):
                validate(evidence, PROOF, seal, acceptance)
            saved.write_text(json.dumps(report))
            validate(evidence, PROOF, seal, acceptance)
            incomplete = deepcopy(report)
            del incomplete['recovery']['selector-fault']
            saved.write_text(json.dumps(incomplete))
            with self.assertRaisesRegex(ValueError, 'Missing Btrfs migration recovery'):
                validate(evidence, PROOF, seal, acceptance)
            saved.write_text(json.dumps(report))
            manifest.write_bytes(b'{"schema":2}\n')
            with self.assertRaisesRegex(ValueError, 'exact Btrfs migration receipt'):
                validate(evidence, PROOF, seal, acceptance)

    def test_incomplete_or_mismatched_production_receipts_are_rejected(self):
        accepted = receipt()
        verify_production_result(accepted, PROOF)
        for name, reason, alter in (
                ('warnings', 'verity probe', lambda row: row['verityStress'].update(kernelCorruptionReports=1)),
                ('incomplete', 'verity probe', lambda row: row['verityStress']['variants'].pop('none/odd')),
                ('control', 'verity probe', lambda row: row['verityStress']['variants']['tight/whole']
                 .update(controlCorrupt=1)),
                ('readback', 'cold staged', lambda row: row['staged']['staged-readback'].update(objects=0)),
                ('kernel', 'rescue kernel', lambda row: row['staged']['rescue-boot'].update(kernelRelease='7.2.11')),
                ('uki', 'sealed root and UKI', lambda row: row['boots']['nativeBootNext']
                 .update(installedUkiSha256='0' * 64)),
                ('fallback', 'original legacy boot', lambda row: row['boots']['legacyAfter']
                 .update(bootCurrent='0007')),
        ):
            with self.subTest(case=name), self.assertRaisesRegex(ValueError, reason):
                altered = deepcopy(accepted)
                alter(altered)
                verify_production_result(altered, PROOF)


if __name__ == '__main__':
    unittest.main()
