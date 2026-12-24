"""Offline proposal fixtures. Real archives are verified again during qualification."""
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/ci'))
import dakota_update as update


class DakotaUpdate(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.pin = json.loads((ROOT / update.SOURCE).read_text())
        self.lock = json.loads((ROOT / update.VERIFIER).read_text())
        self.candidate = dict(release='stable-20990108', digest='sha256:' + '1' * 64, revision='2' * 40,
                              workflowRevision='3' * 40, osVersion='20990107')
        self.image = SimpleNamespace(index={'manifests': [{'digest': self.candidate['digest']}]},
                                     manifest={}, config={})
        self.kernel = 'usr/lib/modules/8.0.2/'
        for name in self.lock['bootFiles']:
            self.write(name.replace(f"usr/lib/modules/{self.lock['kernelRelease']}/", self.kernel), b'fixture')
        self.write(self.kernel + 'config', b'config')
        self.write(self.kernel + 'kernel/drivers/media/pci/intel/ipu-bridge.ko.zst', b'bridge')
        self.write('usr/bin/bootc', b'fixture')
        self.write('usr/lib/os-release', b'VERSION_ID="20990107"\n')
        self.lock['bootcSha256'] = self.pin['bootCertificateDerSha256'] = hashlib.sha256(b'fixture').hexdigest()
        stack = self.enterContext(ExitStack())
        stack.enter_context(patch.object(update.branding, 'read_initrd', return_value=b'fixture'))
        stack.enter_context(patch.object(update.dakota_kernel, 'btf_sha256', return_value='4' * 64))
        stack.enter_context(patch.object(update, 'kernel_source', return_value='5' * 64))
        self.verify = stack.enter_context(patch.object(update.native_layer, 'source_and_delta'))
        self.image.manifest = {'layers': []}
        self.image.config = {'config': {'Labels': {'org.opencontainers.image.source': self.pin['repository'],
                                                   'org.opencontainers.image.revision': self.candidate['revision']}},
                             'rootfs': {'diff_ids': []}}

    def write(self, relative, data):
        target = self.root / relative
        target.parent.mkdir(exist_ok=True, parents=True)
        target.write_bytes(data)

    def refresh(self):
        return update.refresh(self.pin, self.lock, self.candidate, self.image, self.root)

    def test_derives_new_boot_inputs_and_preserves_the_previous_derivative(self):
        pin, lock = self.refresh()
        self.verify.assert_called_once_with(self.image, pin, 'base', derived=False)
        self.assertEqual(pin['update']['nativeDigest'], self.pin['nativeDigest'])
        self.assertEqual(pin['update']['kernelRelease'], self.lock['kernelRelease'])
        self.assertEqual(pin['update']['osVersion'], self.pin['osVersion'])
        self.assertEqual(pin['workflowRevision'], self.candidate['workflowRevision'])
        self.assertEqual(pin['installerRevision'], self.candidate['revision'])
        self.assertEqual(lock['sourceDigest'], self.candidate['digest'])
        self.assertEqual(pin['kernelRelease'], '8.0.2')
        self.assertEqual(lock['bootFiles'][self.kernel + 'initramfs.img'], pin['vendorInitrdSha256'])
        self.assertNotEqual(pin['nativeInitrdSha256'], pin['vendorInitrdSha256'])
        self.assertNotEqual(pin['nativeDigest'], self.pin['nativeDigest'])
        self.assertEqual(lock['xps9350']['configSha256'], hashlib.sha256(b'config').hexdigest())
        self.assertEqual(lock['xps9350']['kernelSourceSha256'], '5' * 64)
        self.assertEqual(self.refresh(), (pin, lock))

    def test_reintroduced_policy_requires_review_before_refresh(self):
        for name in ('etc/apparmor.d/bin.ping', 'etc/apparmor.d/tunables/global',
                     'usr/lib/tmpfiles.d/snapd.conf', 'usr/bin/snap'):
            self.write(name, b'vendor')
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, 'AppArmor inputs'):
                self.refresh()
            (self.root / name).unlink()

    def test_inconsistent_or_replaced_inputs_stop_the_proposal(self):
        for path in (update.CERT, 'usr/bin/bootc', 'usr/lib/os-release', self.kernel + 'initramfs.img'):
            with self.subTest(path=path):
                previous = (self.root / path).read_bytes()
                self.write(path, b'replaced')
                with self.assertRaises(ValueError):
                    self.refresh()
                self.write(path, previous)
        self.image.index['manifests'][0]['digest'] = self.pin['digest']
        with self.assertRaisesRegex(ValueError, 'inconsistent'):
            self.refresh()
        self.verify.assert_not_called()

    def test_symlinked_kernel_material_is_rejected(self):
        config = self.root / self.kernel / 'config'
        config.unlink()
        config.symlink_to(self.root / 'usr/bin/bootc')
        with self.assertRaisesRegex(ValueError, 'regular Dakota input'):
            self.refresh()

    def test_importer_drift_emits_measurement_without_executing_or_repinning(self):
        self.write('usr/bin/bootc', b'different')
        target = self.root / 'dakota-review.json'
        with (patch.object(update.subprocess, 'run') as command,
              patch.dict(os.environ, RUNNER_TEMP=str(self.root), GITHUB_OUTPUT=str(self.root / 'out'),
                         GITHUB_STEP_SUMMARY=str(self.root / 'summary'))):
            with self.assertRaises(update.PinReviewRequired) as error:
                self.refresh()
            error.exception.report(self.candidate)
        command.assert_not_called()
        self.verify.assert_not_called()
        report = json.loads(target.read_text())
        self.assertIs(report['authorizesUpdate'], False)
        self.assertEqual(report['pinnedSha256'], self.lock['bootcSha256'])
        self.assertEqual(report['measuredSha256'], hashlib.sha256(b'different').hexdigest())
        self.assertEqual(report['candidate'], self.candidate)
        self.assertEqual((self.root / 'out').read_text(), 'review_required=true\n')
        self.assertIn(self.candidate['digest'], (self.root / 'summary').read_text())

    def test_review_is_bound_to_one_protected_manual_dispatch_and_signed_candidate(self):
        env = dict(GITHUB_EVENT_NAME='workflow_dispatch', GITHUB_REF='refs/heads/main', GITHUB_REF_PROTECTED='true',
                   GITHUB_WORKFLOW_REF='closure-labs/finite/.github/workflows/update-bluefin.yml@refs/heads/main',
                   DAKOTA_REVIEWED_IMAGE=self.candidate['digest'], DAKOTA_REVIEWED_BOOTC='a' * 64,
                   DAKOTA_REVIEWED_VERSION='bootc 1.17.6')
        with patch.dict(os.environ, clear=True):
            self.assertIsNone(update.reviewed_importer(self.candidate))
        with patch.dict(os.environ, env):
            self.assertEqual(update.reviewed_importer(self.candidate),
                             dict(bootcSha256='a' * 64, bootcVersion='bootc 1.17.6'))
            for key, value in [('GITHUB_REF', 'refs/heads/branch'), ('GITHUB_REF_PROTECTED', 'false'),
                               ('GITHUB_WORKFLOW_REF', 'other'),
                               ('GITHUB_EVENT_NAME', 'schedule'), ('DAKOTA_REVIEWED_IMAGE', self.pin['digest']),
                               ('DAKOTA_REVIEWED_BOOTC', ''), ('DAKOTA_REVIEWED_BOOTC', 'f' * 63),
                               ('DAKOTA_REVIEWED_VERSION', 'bootc 1.17.6\n')]:
                with self.subTest(field=key), patch.dict(os.environ, {key: value}), self.assertRaises(ValueError):
                    update.reviewed_importer(self.candidate)

    def test_changed_importer_needs_exact_bytes_and_isolated_version(self):
        self.write('usr/bin/bootc', b'new bootc')
        review = {'bootcSha256': hashlib.sha256(b'new bootc').hexdigest(), 'bootcVersion': 'bootc 1.17.6'}

        def attempt(values):
            return update.refresh(self.pin, self.lock, self.candidate, self.image, self.root, reviewed=values)

        with patch.object(update.subprocess, 'run') as run:
            with self.assertRaisesRegex(ValueError, 'hash'):
                attempt(dict(review, bootcSha256='f' * 64))
            run.assert_not_called()
            run.return_value = SimpleNamespace(returncode=0, stdout=b'bootc 1.17.7\n')
            with self.assertRaisesRegex(ValueError, 'version'):
                attempt(review)
            run.return_value = SimpleNamespace(returncode=125, stdout=b'bootc 1.17.6\n')
            with self.assertRaisesRegex(ValueError, 'version'):
                attempt(review)
            self.verify.assert_not_called()
            run.return_value = SimpleNamespace(returncode=0, stdout=b'bootc 1.17.6\n')
            pin, lock = attempt(review)
            self.assertEqual({k: lock[k] for k in review}, review)
            self.assertNotEqual(lock['bootcSha256'], self.lock['bootcSha256'])
            self.assertEqual(pin['update']['nativeDigest'], self.pin['nativeDigest'])
            command = run.call_args.args[0]
            self.assertEqual(command[-4:], ['--rootfs', str(self.root), '/usr/bin/bootc', '--version'])
            self.assertTrue({'--network=none', '--cap-drop=all', '--security-opt=no-new-privileges',
                             '--http-proxy=false', '--read-only'} <= set(command))
            self.assertFalse({'--volume', '--privileged', '--env'} & set(command))
            self.assertLessEqual(set(run.call_args.kwargs['env']), {'HOME', 'PATH', 'XDG_RUNTIME_DIR', 'USER'})
            run.reset_mock()
            self.write(update.CERT, b'rotated')
            with self.assertRaisesRegex(update.PinReviewRequired, 'Secure Boot certificate'):
                attempt(review)
            run.assert_not_called()

    def test_dakota_generation_has_no_write_token_and_a_separate_author(self):
        workflow = yaml.safe_load((ROOT / '.github/workflows/update-bluefin.yml').read_text())
        job = workflow['jobs']['dakota-proposal']
        self.assertEqual(job['needs'], 'dakota')
        self.assertEqual(job['permissions'], {'actions': 'read', 'contents': 'read', 'pull-requests': 'read'})
        self.assertNotIn('secrets.', str(job))
        self.assertNotIn('MERGE_QUEUE', str(workflow))
        self.assertNotIn('auto-merge', str(workflow))
        steps = {step.get('id'): step for step in job['steps']}
        self.assertEqual(steps['refresh']['if'], "steps.plan.outputs.dakota == 'true'")
        self.assertEqual(steps['release']['if'], "steps.plan.outputs.foundation == 'true'")
        self.assertEqual(steps['source']['if'], "steps.plan.outputs.locks == 'true'")
        diagnostic = next(step for step in job['steps'] if step.get('name') == 'Retain the Dakota trust review request')
        self.assertEqual(diagnostic['if'], "failure() && steps.refresh.outputs.review_required == 'true'")
        self.assertEqual(diagnostic['with']['retention-days'], 14)
        author = workflow['jobs']['draft']
        self.assertIn("needs.dakota-proposal.outputs.changed == 'true'", author['if'])
        self.assertEqual(author['needs'], ['dakota', 'dakota-proposal'])
        self.assertTrue(author['steps'][-1]['run'].endswith('dakota_proposal.py publish'))
        self.assertEqual(author['steps'][1]['uses'], '$/.github/actions/setup-nix')
        self.assertEqual(author['steps'][2]['id'], 'stage')
        for step in author['steps'][3:]:
            self.assertEqual(step['if'], "steps.stage.outputs.branch != ''")


if __name__ == '__main__':
    unittest.main()
