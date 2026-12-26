"""Exercise the importer cache with no network access, credentials or real uploads."""
import hashlib
from importlib import import_module
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/ci'))
writer = import_module('bootc-cache')
cache = writer.cache
shared = writer.shared
REV = 'a' * 40
VERSION = json.loads((ROOT / 'sources/native-bootc.json').read_text())['version']
OUT = '/nix/store/' + 'b' * 32 + '-finite-native-bootc-importer-' + VERSION
DRV = OUT.replace('b' * 32, 'c' * 32) + '.drv'
ITEM = dict(outputPath=OUT, drvPath=DRV)
RESULT = dict(drvPath=DRV, outputs={'out': OUT})
PATHS = {OUT: dict(narHash='sha256-' + 'x' * 43 + '=', narSize=200, references=[])}


class ImporterCache(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.outputs = self.tmp / 'outputs'
        self.enterContext(patch.dict(os.environ, dict(
            GITHUB_SHA=REV, GITHUB_REPOSITORY='closure-labs/finite', GITHUB_ACTIONS='true',
            GITHUB_EVENT_NAME='push', GITHUB_REF='refs/heads/main', GITHUB_REF_PROTECTED='true',
            GITHUB_WORKFLOW_REF=writer.WORKFLOW, GITHUB_OUTPUT=str(self.outputs),
            GITHUB_STEP_SUMMARY=str(self.tmp / 'summary'), RUNTIME_PROVIDER='bootc'), clear=True))

    def test_one_credentialed_step_only_on_miss_and_independent_reader(self):
        flow = yaml.safe_load((ROOT / '.github/workflows/bootc-cache.yml').read_text())
        self.assertEqual(set(flow[True]), {'push', 'workflow_dispatch'})
        self.assertIsNone(flow[True]['workflow_dispatch'])
        self.assertEqual(flow[True]['push']['branches'], ['main'])
        self.assertTrue({'lib/native-bootc.nix', 'sources/native-bootc.json', 'sources/native-composefs-verifier.json'}
                        <= set(flow[True]['push']['paths']))
        self.assertEqual(flow['permissions'], {'contents': 'read'})
        build, verify = flow['jobs']['cache'], flow['jobs']['verify']
        self.assertIn('github.ref_protected', build['if'])
        self.assertEqual(verify['needs'], 'cache')
        for job in (build, verify):
            self.assertFalse(job['steps'][0]['with']['persist-credentials'])
            self.assertEqual(job['steps'][1].get('with', {}).get('cache-mode', 'none'), 'none')
        upload = build['steps'][-1]
        self.assertEqual(upload['if'], "steps.prepare.outputs.miss == 'true'")
        self.assertEqual(upload['env']['FINITE_CACHIX_TOKEN'], '${{ secrets.CACHIX_AUTH_TOKEN }}')
        self.assertEqual(json.dumps(flow).count('secrets.'), 1)
        self.assertEqual(upload['run'], 'python3 scripts/ci/bootc-cache.py push')
        self.assertEqual(verify['steps'][-1]['env']['BOOTC_DIGEST'], '${{ needs.cache.outputs.digest }}')

    def test_writer_requires_exact_checkout_and_protected_main(self):
        with patch.object(cache, 'query', return_value=REV):
            for key, bad in [('GITHUB_REPOSITORY', 'other/finite'), ('GITHUB_EVENT_NAME', 'pull_request'),
                             ('GITHUB_REF', 'refs/heads/work'), ('GITHUB_REF_PROTECTED', 'false'),
                             ('GITHUB_SHA', 'e' * 40), ('GITHUB_WORKFLOW_REF', 'other')]:
                with patch.dict(os.environ, {key: bad}), self.assertRaisesRegex(ValueError, 'protected'):
                    writer.boundary('prepare')
            with self.assertRaisesRegex(ValueError, 'credential'):
                writer.boundary('push')
            with patch.dict(os.environ, FINITE_CACHIX_TOKEN='fixture', GITHUB_EVENT_NAME='workflow_dispatch'):
                writer.boundary('push')
                for mode in ('prepare', 'verify'):
                    with self.assertRaisesRegex(ValueError, 'credential'):
                        writer.boundary(mode)

    def test_only_locked_host_output_and_derivation(self):
        with patch.object(cache, 'query', return_value=json.dumps(ITEM)) as query:
            self.assertEqual(writer.identity()[0], ITEM)
            command = query.call_args.args[0]
            self.assertEqual(command[command.index('--file')+1:][:2], ['lib/ci-tools.nix', 'native-bootc'])
            for wrong in (dict(ITEM, drvPath=OUT), dict(ITEM, outputPath=OUT + '-dev'),
                          dict(ITEM, outputPath=OUT.replace(VERSION, '0.0.0')), dict(ITEM, other=OUT)):
                query.return_value = json.dumps(wrong)
                with self.assertRaisesRegex(ValueError, 'pinned'):
                    writer.identity()

    def test_substitution_requires_fresh_runner_no_builders_and_matching_output(self):
        with patch.object(writer.subprocess, 'check_output', return_value=json.dumps([RESULT])) as build, \
                patch.object(Path, 'exists', return_value=True) as exists:
            with self.assertRaisesRegex(ValueError, 'fresh'):
                writer.realize(ITEM, True)
            build.assert_not_called()
            exists.return_value = False
            writer.realize(ITEM, True)
            args = build.call_args.args[0]
            for flag, value in [('--max-jobs', '0'), ('builders', ''), ('require-sigs', 'true'),
                                ('substituters', cache.CACHE + ' ' + shared.UPSTREAM)]:
                self.assertEqual(args[args.index(flag)+1], value)
            for bad in ([], [RESULT, RESULT], [dict(RESULT, outputs={'out': DRV})], [dict(RESULT, cpuUser=1)]):
                build.return_value = json.dumps(bad)
                with self.assertRaises(ValueError):
                    writer.realize(ITEM, True)

    def test_upload_hashes_without_execution_and_forbids_symlinks(self):
        tool = self.tmp / 'bin/bootc'
        tool.parent.mkdir()
        tool.write_bytes(b'fixture')
        tool.chmod(0o755)
        lock = dict(bootcSha256=hashlib.sha256(tool.read_bytes()).hexdigest())
        with patch.object(writer.subprocess, 'run') as run:
            writer.check_binary(self.tmp, lock, 'push')
            tool.write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError, 'changed'):
                writer.check_binary(self.tmp, lock, 'push')
            run.assert_not_called()
            writer.check_binary(self.tmp, lock, 'prepare')
            self.assertEqual(run.call_args.kwargs['env']['PATH'], str(tool.parent))
            self.assertIn('scripts/dakota/host_importer.py', run.call_args.args[0])
            tool.rename(self.tmp / 'outside')
            tool.symlink_to(self.tmp / 'outside')
            with self.assertRaisesRegex(ValueError, 'inside'):
                writer.check_binary(self.tmp, lock, 'verify')

    def test_receipt_bounds_miss_upload_and_signature_before_probe(self):
        self.enterContext(patch.object(writer, 'boundary'))
        self.enterContext(patch.object(writer, 'identity', return_value=(ITEM, {'bootcVersion': VERSION})))
        self.enterContext(patch.object(cache, 'query', return_value=json.dumps(PATHS)))
        realize = self.enterContext(patch.object(writer, 'realize'))
        binary = self.enterContext(patch.object(writer, 'check_binary'))
        inventory = self.enterContext(patch.object(shared, 'inventory', return_value=({}, {})))
        push = self.enterContext(patch.object(shared, 'push'))
        verify = self.enterContext(patch.object(shared, 'verify_signatures'))
        writer.run('prepare')
        self.assertIn('miss=true', self.outputs.read_text())
        os.environ['BOOTC_DIGEST'] = self.outputs.read_text().splitlines()[0].split('=')[1]
        realize.reset_mock()
        with patch.dict(os.environ, GITHUB_SHA='d' * 40), self.assertRaisesRegex(ValueError, 'changed'):
            writer.run('push')
        push.assert_not_called()
        writer.run('push')
        realize.assert_not_called()
        self.assertEqual(push.call_args.args[0], [ITEM])
        binary.reset_mock()
        verify.side_effect = ValueError('signature')
        with self.assertRaisesRegex(ValueError, 'signature'):
            writer.run('verify')
        binary.assert_not_called()
        verify.assert_called_once_with([ITEM])
        verify.side_effect = None
        writer.run('verify')
        self.assertEqual(binary.call_args.args[-1], 'verify')
        inventory.return_value = ({OUT: 100}, {})
        writer.run('prepare')
        self.assertIn('miss=false', self.outputs.read_text())
        with patch.object(writer, 'MAX_BYTES', 199), self.assertRaises(ValueError):
            writer.run('prepare')


if __name__ == '__main__':
    unittest.main()
