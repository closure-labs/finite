#!/usr/bin/env python3
"""Test the trusted Xinux cache boundary without building or uploading."""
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
writer = import_module('xinux-cache')
cache = writer.cache
shared = writer.shared
SHA = 'd' * 40
GUI = '/nix/store/' + 'x' * 32 + '-xinux-software-center-0.5.0'
DRV = GUI.replace('x' * 32, 'a' * 32) + '.drv'
IDENTITY = {'drvPath': DRV, 'outputPath': GUI}
RESULT = {'drvPath': DRV, 'outputs': {'out': GUI}}
PATHS = {GUI: {'narHash': 'sha256-' + 'x' * 43 + '=', 'narSize': 200, 'references': []}}


class XinuxCache(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.outputs = Path(tmp.name) / 'out'
        env = patch.dict(os.environ, dict(GITHUB_ACTIONS='true', GITHUB_REPOSITORY='closure-labs/finite',
                         GITHUB_REF='refs/heads/main', GITHUB_SHA=SHA, GITHUB_EVENT_NAME='push',
                         GITHUB_WORKFLOW_REF=writer.WORKFLOW, GITHUB_OUTPUT=str(self.outputs),
                         RUNTIME_PROVIDER='xinux', GITHUB_STEP_SUMMARY=tmp.name + '/summary'), clear=True)
        env.start()
        self.addCleanup(env.stop)

    def test_workflow_has_only_a_main_writer_and_a_clean_reader(self):
        flow = yaml.safe_load((ROOT / '.github/workflows/xinux-cache.yml').read_text())
        self.assertEqual(set(flow[True]), {'push'})
        trigger = flow[True]['push']
        self.assertEqual(trigger['branches'], ['main'])
        self.assertTrue({'sources/foundation.json', '.tack/pins.lock.json', '.github/workflows/xinux-cache.yml',
                         'scripts/ci/xinux-cache.py'} <= set(trigger['paths']))
        self.assertEqual(flow['permissions'], {'contents': 'read'})
        build, verify = flow['jobs']['cache'], flow['jobs']['verify']
        for condition in ("github.repository == 'closure-labs/finite'", "github.ref == 'refs/heads/main'",
                          "github.event_name == 'push'", "github.sha == github.event.after"):
            self.assertIn(condition, build['if'])
        upload = build['steps'][-1]
        self.assertEqual(upload['if'], "steps.prepare.outputs.miss == 'true'")
        self.assertEqual(upload['run'], 'python3 scripts/ci/xinux-cache.py push')
        self.assertEqual(upload['env']['FINITE_CACHIX_TOKEN'], '${{ secrets.CACHIX_AUTH_TOKEN }}')
        self.assertEqual(json.dumps(flow).count('secrets.'), 1)
        self.assertEqual(verify['needs'], 'cache')
        for job in (build, verify):
            self.assertFalse(job['steps'][0]['with']['persist-credentials'])
            self.assertEqual(job['steps'][1].get('with', {}).get('cache-mode', 'none'), 'none')
        self.assertEqual(verify['steps'][-1]['run'], 'python3 scripts/ci/xinux-cache.py verify')
        self.assertEqual(verify['steps'][-1]['env']['XINUX_DIGEST'], '${{ needs.cache.outputs.digest }}')

    def test_writer_requires_the_exact_main_push_and_separate_credentials(self):
        with patch.object(cache, 'query', return_value=SHA) as query:
            for key, bad in [('GITHUB_ACTIONS', 'false'), ('GITHUB_REPOSITORY', 'fork/finite'),
                             ('GITHUB_REF', 'refs/heads/release-0.6'), ('GITHUB_EVENT_NAME', 'pull_request'),
                             ('GITHUB_EVENT_NAME', 'workflow_dispatch'), ('GITHUB_SHA', 'a' * 40),
                             ('GITHUB_WORKFLOW_REF', 'other')]:
                with patch.dict(os.environ, {key: bad}), self.assertRaisesRegex(ValueError, 'trusted main'):
                    writer.boundary('prepare')
            with self.assertRaisesRegex(ValueError, 'credential'):
                writer.boundary('push')
            with patch.dict(os.environ, FINITE_CACHIX_TOKEN='fixture'):
                writer.boundary('push')
                for mode in ('prepare', 'verify'):
                    with self.assertRaisesRegex(ValueError, 'Credentials'):
                        writer.boundary(mode)
            self.assertEqual(query.call_args.args[0], ['git', 'rev-parse', '--verify', 'HEAD'])

    def test_only_locked_rust_output_is_selected(self):
        with patch.object(cache, 'query', return_value=json.dumps(IDENTITY)) as call:
            self.assertEqual(writer.identity(), IDENTITY)
            command = call.call_args.args[0]
            self.assertIn('--no-update-lock-file', command)
            self.assertIn('lib/foundation-release-info.nix', command[-1])
            self.assertIn('release ? upstreamCI', command[-1])
            self.assertIn('builtins.length wrapper.paths == 1 && gui != wrapper.outPath', command[-1])
            self.assertIn('builtins.getContext gui', command[-1])
            for other in ([], {}, {**IDENTITY, 'extra': GUI}, {**IDENTITY, 'outputPath': GUI + '-wrapper'},
                          {**IDENTITY, 'drvPath': DRV.replace('0.5.0', '0.4.0')}, {**IDENTITY, 'drvPath': GUI}):
                call.return_value = json.dumps(other)
                with self.assertRaises(ValueError):
                    writer.identity()

    def test_clean_reader_forbids_compilation_and_mismatched_output(self):
        with patch.object(writer.subprocess, 'check_output', return_value=json.dumps([RESULT])) as build, \
                patch.object(Path, 'exists', return_value=True) as exists:
            with self.assertRaisesRegex(ValueError, 'fresh'):
                writer.realize(IDENTITY, substitute=True)
            build.assert_not_called()
            exists.return_value = False
            writer.realize(IDENTITY, substitute=True)
            command = build.call_args.args[0]
            self.assertEqual(command[-1], DRV + '^out')
            for flag, expected in (('--max-jobs', '0'), ('builders', ''), ('require-sigs', 'true'),
                                   ('substituters', cache.CACHE + ' https://cache.nixos.org')):
                self.assertEqual(command[command.index(flag) + 1], expected)
            for bad in ([], [RESULT, RESULT], [{**RESULT, 'cpuUser': 1}], [{**RESULT, 'outputs': {'out': DRV}}]):
                build.return_value = json.dumps(bad)
                with self.assertRaises(ValueError):
                    writer.realize(IDENTITY, substitute=True)

    def test_one_root_with_bounded_receipt_and_signed_substitution(self):
        with patch.object(writer, 'boundary'), patch.object(writer, 'identity', return_value=IDENTITY), \
                patch.object(writer, 'realize') as realize, patch.object(shared, 'push') as push, \
                patch.object(shared, 'verify_signatures') as verify, \
                patch.object(cache, 'query', return_value=json.dumps(PATHS)), \
                patch.object(shared, 'inventory', return_value=({}, {})) as inventory:
            writer.run('prepare')
            self.assertIn('miss=true', self.outputs.read_text())
            digest = self.outputs.read_text().splitlines()[0].split('=')[1]
            with patch.dict(os.environ, XINUX_DIGEST=digest):
                with patch.dict(os.environ, GITHUB_SHA='a' * 40), self.assertRaisesRegex(ValueError, 'changed'):
                    writer.run('push')
                push.assert_not_called()
                realize.reset_mock()
                writer.run('push')
                realize.assert_not_called()
                self.assertEqual(push.call_args.args[0], [IDENTITY])
                writer.run('verify')
                realize.assert_called_once_with(IDENTITY, substitute=True)
                verify.assert_called_once_with([IDENTITY])
            inventory.return_value = ({GUI: 100}, {})
            writer.run('prepare')
            self.assertIn('miss=false', self.outputs.read_text())
            with patch.object(writer, 'MAX_BYTES', 199), self.assertRaises(ValueError):
                writer.run('prepare')
            with patch.object(writer, 'MAX_PATHS', 0), self.assertRaises(ValueError):
                writer.run('prepare')


if __name__ == '__main__':
    unittest.main()
