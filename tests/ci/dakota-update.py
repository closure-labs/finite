"""Offline proposal fixtures. Real archives are verified again during qualification."""
from contextlib import ExitStack
import hashlib
import json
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

    def test_only_changed_digests_can_prepare_a_draft(self):
        workflow = yaml.safe_load((ROOT / '.github/workflows/update-bluefin.yml').read_text())
        job = workflow['jobs']['dakota-proposal']
        self.assertEqual(job['needs'], 'dakota')
        self.assertIn("needs.dakota.outputs.changed == 'true'", job['if'])
        self.assertEqual(job['permissions'], {'contents': 'read', 'pull-requests': 'read'})
        self.assertNotIn('MERGE_QUEUE', str(job))
        self.assertNotIn('auto-merge', str(job))
        steps = job['steps']
        token = next(i for i, step in enumerate(steps) if step.get('id') == 'dakota-token')
        prepare = next(i for i, step in enumerate(steps) if 'dakota_update.py' in step.get('run', ''))
        self.assertLess(prepare, token)
        self.assertTrue(steps[-1]['run'].endswith('dakota_proposal.py publish'))
        for step in steps[2:]:
            self.assertEqual(step['if'], "steps.plan.outputs.create == 'true'")


if __name__ == '__main__':
    unittest.main()
