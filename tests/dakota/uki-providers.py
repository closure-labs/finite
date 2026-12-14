"""Exercise UKI test admission and guest evidence checks without a signing key or KVM."""
import contextlib
import json
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import Mock, patch

import yaml

ROOT = Path(__file__).resolve().parents[2]
VM = runpy.run_path(str(ROOT / 'scripts/dakota/qualify-uki-vm.py'))
WORKFLOW = yaml.safe_load((ROOT / '.github/workflows/dakota-community-nix.yml').read_text())
IMAGE = dict(manifest='manifest', root='root', ukiSha256='sha', signerDerSha256='signer')
BOOT = ('FINITE_UKI_VM_EVIDENCE {"manifest":"manifest","composefs":{"verity":"root"}}\n'
        'FINITE_UKI_VM_BOOTED_SHA sha\n')
USER = 'FINITE_UKI_VM_NIX_UNPRIVILEGED\n'


class ProviderChecks(unittest.TestCase):
    def test_validation_only_workflow_is_paired_and_has_no_secrets(self):
        self.assertEqual(WORKFLOW['permissions'], {'contents': 'read'})
        self.assertEqual(set(WORKFLOW[True]), {'workflow_call', 'workflow_dispatch'})
        self.assertNotIn('secrets.', json.dumps(WORKFLOW))
        job = WORKFLOW['jobs']['qualify']
        self.assertNotIn('environment', job)
        self.assertNotIn('permissions', job)
        self.assertEqual(job['strategy'], {'fail-fast': False, 'matrix': {'provider': ['determinate', 'community']}})
        download, = [s for s in job['steps'] if 'actions/download-artifact@' in s.get('uses', '')]
        self.assertEqual(download['with']['artifact-ids'], '${{ inputs.artifact-id }}')
        self.assertEqual(download['with']['digest-mismatch'], 'error')
        self.assertNotIn('github-token', download['with'])
        source = (ROOT / 'scripts/dakota/qualify-uki-providers.sh').read_text()
        self.assertIn('--validation-only --validation-key', source)
        self.assertLess(source.index('prepared-inputs.py verify'), source.index('tar --extract'))
        self.assertIn('--provider-roundtrip', source)

    def test_only_overlay_receives_switch_authority(self):
        installed = VM['installed']
        for action in ('verify', 'stage', 'rollback', 'roundtrip'):
            with self.subTest(action=action):
                guest, credentials = Mock(), Mock(return_value=[])
                iso = dict(tpm=lambda path: contextlib.nullcontext([]), credentials=credentials)
                with patch.dict(installed.__globals__, guest=guest, ISO=iso):
                    installed(ROOT, action, action, provider='community')
                args = guest.call_args.args[2]
                target, = [arg for arg in args if 'file=target.raw' in arg]
                fields = credentials.call_args.args[2]
                self.assertEqual(fields['finite-nix-provider'], 'community')
                self.assertEqual('snapshot=on' in target, action == 'roundtrip')
                self.assertEqual('finite-provider-roundtrip' in fields, action == 'roundtrip')

    def test_boot_needs_selected_provider_and_unprivileged_access(self):
        marker = 'FINITE_UKI_VM_PROVIDER community\n'
        self.assertEqual(VM['compare'](BOOT + USER + marker, IMAGE, 'community')['provider'], 'community')
        for missing in (marker, USER, USER + 'FINITE_UKI_VM_PROVIDER determinate\n'):
            with self.assertRaises(ValueError):
                VM['compare'](BOOT + missing, IMAGE, 'community')

    def test_round_trip_requires_both_directions_and_all_controls(self):
        round_trip = VM['round_trip']
        for provider, other in (('community', 'determinate'), ('determinate', 'community')):
            evidence = {'from': provider, 'via': other, 'restored': provider, 'databaseSchema': 10,
                        'profiles': True, 'sandbox': True, 'completedResume': True, 'signedNars': True}
            console = BOOT + USER + f'FINITE_UKI_VM_PROVIDER {provider}\nFINITE_UKI_VM_ROUNDTRIP '
            installed = Mock(return_value=console + json.dumps(evidence))
            with patch.dict(round_trip.__globals__, installed=installed):
                self.assertEqual(round_trip(ROOT, IMAGE, [], provider), evidence)
                for key, value in evidence.items():
                    with self.subTest(provider=provider, key=key), self.assertRaises(ValueError):
                        installed.return_value = console + json.dumps({**evidence, key: False if value is True else ''})
                        round_trip(ROOT, IMAGE, [], provider)

    def test_permissive_audit_rejects_unexpected_permissions_or_missing_boot_records(self):
        denial = ('FINITE_UKI_VM_AVC avc:  denied  { add_name } for pid=1 '
                  'scontext=system_u:system_r:finite_nix_build_t:s0 '
                  'tcontext=system_u:object_r:finite_nix_store_t:s0 tclass=dir permissive=1\n')
        collected = 'FINITE_UKI_VM_AUDIT_COLLECTED\n'
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            for phase in ('fresh', 'stage', 'updated', 'rolled-back'):
                (work / (phase + '.records')).write_text(collected)
            path = work / 'roundtrip.records'
            path.write_text(denial + collected)
            self.assertEqual(VM['audit'](work)['roundtrip'], 1)
            for bad in (denial, denial.replace('add_name', 'unlink') + collected,
                        denial.replace('store_t', 'state_t') + collected,
                        denial.replace('permissive=1', 'permissive=0') + collected):
                with self.assertRaises(ValueError):
                    path.write_text(bad)
                    VM['audit'](work)

    def test_installer_requires_post_reboot_evidence(self):
        trial = VM['installer_trial']
        first = BOOT + 'FINITE_COMMUNITY_INSTALLER_INSTALL_OK\n'
        verified = BOOT + 'FINITE_COMMUNITY_INSTALLER_VERIFY_OK\n'
        for second in (verified, BOOT, first):
            with patch.dict(trial.__globals__, installed=Mock(side_effect=[first, second])):
                if second == verified:
                    self.assertEqual(set(trial(ROOT, IMAGE, [])), {'install', 'verify'})
                else:
                    with self.assertRaises(ValueError):
                        trial(ROOT, IMAGE, [])


if __name__ == '__main__':
    unittest.main()
