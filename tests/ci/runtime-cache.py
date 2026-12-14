#!/usr/bin/env python3
"""Exercise the dedicated runtime writer without access to Nix or Cachix."""
import importlib.util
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
SPEC = importlib.util.spec_from_file_location('runtime_cache', ROOT / 'scripts/ci/runtime-cache.py')
runtime = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runtime)
cache = runtime.cache
ENV = {'GITHUB_ACTIONS': 'true', 'GITHUB_REPOSITORY': 'closure-labs/finite',
       'GITHUB_EVENT_NAME': 'push', 'GITHUB_REF': 'refs/heads/main', 'GITHUB_SHA': 'c' * 40}
VERSION = json.loads((ROOT / 'sources/dakota-determinate-successor.json').read_text())['version']
CLI = '/nix/store/' + 'a' * 32 + '-determinate-nix-' + VERSION
LIB = '/nix/store/' + 'b' * 32 + '-determinate-nix-store-' + VERSION
PAIR = [{'drvPath': path + '.drv', 'outputPath': path} for path in [CLI, LIB]]
HASH = 'sha256-' + 'x' * 43 + '='
PATHS = {CLI: {'narHash': HASH, 'narSize': 111, 'references': [LIB]},
         LIB: {'narHash': HASH, 'narSize': 222, 'references': []}}
CLOSURE = {'paths': PATHS, 'pathCount': 2, 'bytes': 333}


class RuntimeWriter(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.summary = Path(temp.name) / 'summary'
        self.outputs = Path(temp.name) / 'outputs'
        env = patch.dict(os.environ, dict(ENV, GITHUB_STEP_SUMMARY=str(self.summary),
                                          GITHUB_OUTPUT=str(self.outputs)), clear=True)
        env.start()
        self.addCleanup(env.stop)

    def test_workflow_has_no_pr_or_credentialed_reader(self):
        workflow = yaml.safe_load((ROOT / '.github/workflows/runtime-cache.yml').read_text())
        triggers = workflow[True]
        self.assertEqual(set(triggers), {'push', 'workflow_dispatch'})
        self.assertEqual(triggers['push']['branches'], ['main'])
        self.assertTrue({'lib/native-nix-backport.nix', 'scripts/dakota/provisioning-payload.nix',
                         'sources/dakota-determinate-successor.json', 'patches/nix/completed-resume-416.patch',
                         'flake.lock'} <= set(triggers['push']['paths']))
        self.assertEqual(workflow['permissions'], {'contents': 'read'})
        job = workflow['jobs']['cache']
        self.assertIn("github.repository == 'closure-labs/finite'", job['if'])
        self.assertIn("github.ref == 'refs/heads/main'", job['if'])
        upload = job['steps'][-1]
        self.assertEqual(upload['if'], "steps.prepare.outputs.miss == 'true'")
        self.assertEqual(upload['run'], 'python3 scripts/ci/runtime-cache.py push')
        self.assertEqual(upload['env']['FINITE_CACHIX_TOKEN'], '${{ secrets.CACHIX_AUTH_TOKEN }}')
        self.assertEqual(json.dumps(workflow).count('secrets.'), 1)
        reader = workflow['jobs']['verify']
        self.assertEqual(reader['needs'], 'cache')
        self.assertEqual(reader['steps'][1]['with']['cache-mode'], 'none')
        self.assertEqual(reader['steps'][-1]['run'], 'python3 scripts/ci/runtime-cache.py verify')

    def test_event_checkout_and_credential_boundaries(self):
        with patch.object(cache, 'query', return_value=ENV['GITHUB_SHA']) as query:
            runtime.boundary('prepare')
            for key, value in [('GITHUB_REF', 'refs/heads/fix/dakota-qualification/trial'),
                               ('GITHUB_REPOSITORY', 'fork/finite'), ('GITHUB_EVENT_NAME', 'pull_request'),
                               ('GITHUB_EVENT_NAME', 'workflow_run'), ('GITHUB_SHA', 'd' * 40)]:
                with patch.dict(os.environ, {key: value}), self.assertRaises(ValueError):
                    runtime.boundary('prepare')
            with self.assertRaisesRegex(ValueError, 'CACHIX_AUTH_TOKEN'):
                runtime.boundary('push')
            with patch.dict(os.environ, GITHUB_EVENT_NAME='workflow_dispatch', FINITE_CACHIX_TOKEN='fixture'):
                runtime.boundary('push')
                for mode in ('prepare', 'verify'):
                    with self.assertRaises(ValueError):
                        runtime.boundary(mode)
            self.assertEqual(query.call_args.args[0], ['git', 'rev-parse', '--verify', 'HEAD'])

    def test_only_the_shared_pinned_runtime_and_library_are_selected(self):
        with patch.object(cache, 'query', return_value=json.dumps(PAIR)) as query:
            self.assertEqual(runtime.identities(), PAIR)
            command = query.call_args.args[0]
            self.assertIn('scripts/dakota/provisioning-payload.nix', command)
            self.assertIn('p.runtime p.library', command[-1])
            self.assertIn('--no-update-lock-file', command)
            for invalid in ([], PAIR * 2, PAIR[::-1], [*PAIR[:1], {**PAIR[1], 'drvPath': PAIR[0]['drvPath']}],
                            [{**PAIR[0], 'outputPath': CLI + '-payload'}, PAIR[1]]):
                query.return_value = json.dumps(invalid)
                with self.assertRaises(ValueError):
                    runtime.identities()

    def test_runtime_has_a_separate_bounded_recursive_budget(self):
        with patch.object(cache, 'query', return_value=json.dumps(PATHS)) as query:
            closure, digest = runtime.receipt(PAIR)
            self.assertEqual(closure, CLOSURE)
            self.assertIn('--recursive', query.call_args.args[0])
            with patch.dict(os.environ, GITHUB_SHA='d' * 40):
                self.assertNotEqual(runtime.receipt(PAIR)[1], digest)
            for key, value in [('MAX_PATHS', 1), ('MAX_BYTES', 332)]:
                with patch.object(runtime, key, value), self.assertRaises(ValueError):
                    runtime.receipt(PAIR)
            for records in ({CLI: PATHS[LIB]}, {**PATHS, CLI: PATHS[LIB]}, {CLI: PATHS[CLI]},
                            {**PATHS, LIB: {**PATHS[LIB], 'narHash': 'bad'}}):
                query.return_value = json.dumps(records)
                with self.assertRaises(ValueError):
                    runtime.receipt(PAIR)

    def test_inventory_uses_public_metadata_and_rejects_conflicts(self):
        records = {CLI: {**PATHS[CLI], 'downloadSize': 52}, LIB: None}
        with patch.dict(os.environ, FINITE_CACHIX_TOKEN='fixture'), \
                patch.object(cache.subprocess, 'check_output', return_value=json.dumps(records)) as query:
            self.assertEqual(runtime.inventory(CLOSURE), {CLI: 52})
            self.assertNotIn('FINITE_CACHIX_TOKEN', query.call_args.kwargs['env'])
            self.assertIn(cache.CACHE, query.call_args.args[0])
            for field, wrong in [('narSize', 101), ('narHash', 'wrong'), ('downloadSize', -1),
                                 ('references', [])]:
                query.return_value = json.dumps({**records, CLI: {**records[CLI], field: wrong}})
                with self.assertRaises(ValueError):
                    runtime.inventory(CLOSURE)

    def test_prepare_reports_hit_and_push_rejects_changed_digest(self):
        with patch.object(cache, 'query', return_value=ENV['GITHUB_SHA']), \
                patch.object(runtime, 'identities', return_value=PAIR), \
                patch.object(runtime, 'realize', return_value=13), \
                patch.object(runtime, 'receipt', return_value=(CLOSURE, 'expected')), \
                patch.object(runtime, 'inventory', return_value={CLI: 42, LIB: 84}), \
                patch.object(cache, '_upload') as send:
            runtime.run('prepare')
            self.assertIn('miss=false', self.outputs.read_text())
            self.assertIn('Cache hits 2/2', self.summary.read_text())
            with patch.dict(os.environ, FINITE_CACHIX_TOKEN='fixture', RUNTIME_DIGEST='changed'), \
                    self.assertRaisesRegex(ValueError, 'changed'):
                runtime.run('push')
            runtime.push(PAIR, CLOSURE)
            send.assert_not_called()

    def test_push_rechecks_every_hash_even_after_successful_devenv_exit(self):
        with patch.object(cache, '_upload') as send, patch.object(runtime.time, 'sleep'), \
                patch.object(runtime, 'inventory', side_effect=[{LIB: 84}, {LIB: 84, CLI: 42}]) as read:
            runtime.push(PAIR, CLOSURE)
            send.assert_called_once_with([CLI], 'env')
            self.assertIn('42 compressed bytes', self.summary.read_text())
            read.side_effect = None
            read.return_value = {LIB: 84}
            with self.assertRaisesRegex(ValueError, 'complete matching'):
                runtime.push(PAIR, CLOSURE)

    def test_clean_reader_measures_only_a_matching_substitution(self):
        with patch.object(cache, 'query', return_value=ENV['GITHUB_SHA']), \
                patch.object(runtime, 'identities', return_value=PAIR), \
                patch.object(runtime, 'receipt', return_value=(CLOSURE, 'expected')), \
                patch.object(runtime, 'realize', return_value=0) as realize, \
                patch.dict(os.environ, RUNTIME_DIGEST='expected', RUNTIME_BUILD_SECONDS='13'), \
                patch.object(Path, 'exists', return_value=True) as exists:
            with self.assertRaisesRegex(ValueError, 'fresh runner'):
                runtime.run('verify')
            realize.assert_not_called()
            exists.return_value = False
            runtime.run('verify')
            realize.assert_called_once_with(PAIR, substitute=True)
            self.assertIn('13 s for measured components', self.summary.read_text())
            with patch.dict(os.environ, RUNTIME_DIGEST='different'), self.assertRaisesRegex(ValueError, 'changed'):
                runtime.run('verify')
            realize.return_value = 1
            with self.assertRaisesRegex(ValueError, 'compiled'):
                runtime.run('verify')

    def test_reader_forbids_builds_and_confirms_output_identity(self):
        results = [{'drvPath': item['drvPath'], 'outputs': {'out': item['outputPath']}}
                   for item in reversed(PAIR)]
        with patch.object(runtime.subprocess, 'check_output', return_value=json.dumps(results)) as build:
            self.assertEqual(runtime.realize(PAIR, substitute=True), 0)
            command = build.call_args.args[0]
            for flag, value in [('--max-jobs', '0'), ('builders', ''), ('require-sigs', 'true'),
                                ('substituters', cache.CACHE)]:
                self.assertEqual(command[command.index(flag) + 1], value)
            results[0].update(cpuUser=3.2, startTime=12, stopTime=23)
            build.return_value = json.dumps(results)
            self.assertEqual(runtime.realize(PAIR), 11)
            results[0]['outputs']['out'] = CLI
            build.return_value = json.dumps(results)
            with self.assertRaisesRegex(ValueError, 'differs'):
                runtime.realize(PAIR, substitute=True)


if __name__ == '__main__':
    unittest.main()
