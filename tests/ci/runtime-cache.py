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
ENV = {'RUNTIME_PROVIDER': 'determinate', 'GITHUB_ACTIONS': 'true', 'GITHUB_REPOSITORY': 'closure-labs/finite',
       'GITHUB_EVENT_NAME': 'push', 'GITHUB_REF': 'refs/heads/main', 'GITHUB_SHA': 'c' * 40}
VERSION = '9.12.5'
CLI = '/nix/store/' + 'a' * 32 + '-determinate-nix-' + VERSION
LIB = '/nix/store/' + 'b' * 32 + '-determinate-nix-store-' + VERSION
PAIR = [{'drvPath': path + '.drv', 'outputPath': path} for path in [CLI, LIB]]
COMMUNITY_VERSION = json.loads((ROOT / 'sources/dakota-community-nix.json').read_text())['version']
COMMUNITY = [{'drvPath': path + '.drv', 'outputPath': path} for path in (
    '/nix/store/' + 'c' * 32 + '-nix-' + COMMUNITY_VERSION,
    '/nix/store/' + 'd' * 32 + '-nix-store-' + COMMUNITY_VERSION)]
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
        resolution = Path(temp.name) / 'stable.json'
        resolution.write_text(json.dumps({'version': VERSION}))
        env = patch.dict(os.environ, dict(ENV, GITHUB_STEP_SUMMARY=str(self.summary),
                                          FINITE_DETERMINATE_RELEASE=str(resolution),
                                          GITHUB_OUTPUT=str(self.outputs)), clear=True)
        env.start()
        self.addCleanup(env.stop)

    def test_stable_resolver_runs_only_under_the_protected_main_writer(self):
        workflow = yaml.safe_load((ROOT / '.github/workflows/runtime-cache.yml').read_text())
        writer = workflow['jobs']['cache']
        # Check the whole condition. A repository or ref check inside one
        # branch of an OR would leave the other triggers unprotected.
        self.assertEqual(' '.join(writer['if'].split()), (
            "github.repository == 'closure-labs/finite' && github.ref == 'refs/heads/main' && github.ref_protected && "
            "((github.event_name == 'push' && github.sha == github.event.after) || "
            "github.event_name == 'workflow_dispatch' || github.event_name == 'schedule')"))
        self.assertNotIn('permissions', writer)
        resolver, = [step for step in writer['steps'] if step.get('id') == 'resolve']
        self.assertEqual(resolver['if'], "matrix.provider == 'determinate'")
        self.assertIn('scripts/dakota/determinate_stable.py', resolver['run'])
        self.assertEqual(writer['outputs']['stable'], '${{ steps.resolve.outputs.stable }}')

    def test_workflow_has_no_pr_or_credentialed_reader(self):
        workflow = yaml.safe_load((ROOT / '.github/workflows/runtime-cache.yml').read_text())
        triggers = workflow[True]
        self.assertEqual(set(triggers), {'push', 'workflow_dispatch', 'schedule'})
        self.assertEqual(triggers['push']['branches'], ['main'])
        self.assertTrue({'lib/native-nix-backport.nix', 'scripts/dakota/provisioning-payload.nix',
                         'scripts/dakota/determinate_stable.py', 'scripts/dakota/determinate-runtime.nix',
                         'sources/dakota-community-nix.json',
                         'lib/community-nix-backport.nix', 'patches/nix/community-completed-resume-416.patch',
                         'patches/nix/community-required-userns.patch', 'patches/nix/completed-resume-416.patch',
                         'patches/nix/determinate-required-userns.patch', 'scripts/dakota/check-provider-runtime.sh',
                         'patches/nix/rejected-import-lock.patch',
                         'patches/nix/community-rejected-import-lock.patch',
                         'patches/nix/determinate-rejected-import-lock.patch',
                         'flake.lock'} <= set(triggers['push']['paths']))
        self.assertEqual(workflow['permissions'], {'contents': 'read'})
        job = workflow['jobs']['cache']
        tools, upload = job['steps'][-2:]
        self.assertEqual(tools['run'], 'bash scripts/ci/prepare-cache-uploader.sh')
        uploader = (ROOT / 'scripts/ci/prepare-cache-uploader.sh').read_text()
        self.assertIn('.#devenv', uploader)
        self.assertIn('--no-update-lock-file --no-write-lock-file', uploader)
        self.assertIn('nix-store --query --requisites "$devenv"', uploader)
        self.assertIn('bash scripts/dakota/check-provider-runtime.sh "$RUNTIME_PROVIDER"',
                      [step.get('run') for step in job['steps'][:-2] if 'if' not in step])
        self.assertIn('test -x "$cachix/bin/cachix"', uploader)
        self.assertEqual(upload['if'], "steps.prepare.outputs.miss == 'true'")
        self.assertEqual(upload['run'], 'python3 scripts/ci/runtime-cache.py push')
        self.assertEqual(upload['env']['FINITE_CACHIX_TOKEN'], '${{ secrets.CACHIX_AUTH_TOKEN }}')
        self.assertEqual(json.dumps(workflow).count('secrets.'), 1)
        reader = workflow['jobs']['verify']
        self.assertEqual(reader['needs'], 'cache')
        for lane in (job, reader):
            self.assertFalse(lane['strategy']['fail-fast'])
            self.assertIn("github.event_name == 'schedule' && '[\"determinate\"]'", lane['strategy']['matrix']['provider'])
            self.assertIn('["determinate","community"]', lane['strategy']['matrix']['provider'])
            self.assertEqual(lane['env']['RUNTIME_PROVIDER'], '${{ matrix.provider }}')
        self.assertEqual(set(job['outputs']), {'stable', 'determinate-digest', 'community-digest',
                                               'determinate-seconds', 'community-seconds'})
        self.assertIn("format('{0}-digest', matrix.provider)", upload['env']['RUNTIME_DIGEST'])
        self.assertIn("format('{0}-digest', matrix.provider)", reader['env']['RUNTIME_DIGEST'])
        self.assertIn('!cancelled()', reader['if'])
        self.assertTrue(all(step['if'].startswith("env.RUNTIME_DIGEST != ''") for step in reader['steps']))
        self.assertEqual(reader['steps'][-2]['env']['STABLE'], '${{ needs.cache.outputs.stable }}')
        self.assertIn("format('{0}-seconds', matrix.provider)", reader['steps'][-1]['env']['RUNTIME_BUILD_SECONDS'])
        self.assertEqual(reader['steps'][1].get('with', {}).get('cache-mode', 'none'), 'none')
        self.assertEqual(reader['steps'][-1]['run'], 'python3 scripts/ci/runtime-cache.py verify')

    def test_event_checkout_and_credential_boundaries(self):
        with patch.object(cache, 'query', return_value=ENV['GITHUB_SHA']) as query:
            runtime.boundary('prepare')
            with patch.dict(os.environ, GITHUB_EVENT_NAME='schedule'):
                runtime.boundary('prepare')
                with patch.dict(os.environ, RUNTIME_PROVIDER='community'), self.assertRaises(ValueError):
                    runtime.boundary('prepare')
            for key, value in [('RUNTIME_PROVIDER', 'payload'), ('RUNTIME_PROVIDER', ''),
                               ('GITHUB_REF', 'refs/heads/fix/dakota-qualification/trial'),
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

    def test_community_selects_only_its_own_runtime_and_library(self):
        with patch.dict(os.environ, RUNTIME_PROVIDER='community'), \
                patch.object(cache, 'query', return_value=json.dumps(COMMUNITY)) as query:
            self.assertEqual(runtime.identities(), COMMUNITY)
            self.assertIn('p.communityRuntime p.communityLibrary', query.call_args.args[0][-1])
            query.return_value = json.dumps(PAIR)
            with self.assertRaises(ValueError):
                runtime.identities()
            results = [{'drvPath': item['drvPath'], 'outputs': {'out': item['outputPath']}}
                       for item in COMMUNITY]
            with patch.object(cache.subprocess, 'check_output', return_value=json.dumps(results)) as build:
                runtime.realize(COMMUNITY)
                self.assertEqual(build.call_args.args[0][-2:], ['communityRuntime^out', 'communityLibrary^out'])
        with patch.object(cache, 'query', return_value=json.dumps(COMMUNITY)), self.assertRaises(ValueError):
            runtime.identities()

    def test_matrix_writers_emit_distinct_receipts_even_if_paths_coincide(self):
        with patch.object(cache, 'query', return_value=ENV['GITHUB_SHA']), \
                patch.object(runtime, 'identities', return_value=PAIR), \
                patch.object(runtime, 'realize', return_value=14), \
                patch.object(cache, 'bounded_closure', return_value=CLOSURE), \
                patch.object(runtime, 'inventory', return_value=({CLI: 42, LIB: 84}, {})):
            runtime.run('prepare')
            with patch.dict(os.environ, RUNTIME_PROVIDER='community'):
                runtime.run('prepare')
        outputs = dict(line.split('=', 1) for line in self.outputs.read_text().splitlines())
        self.assertNotEqual(outputs['determinate-digest'], outputs['community-digest'])
        self.assertEqual(outputs['community-seconds'], '14')
        self.assertEqual(outputs['determinate-seconds'], '14')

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
        records = {CLI: {**PATHS[CLI], 'downloadSize': 52}}
        with patch.dict(os.environ, FINITE_CACHIX_TOKEN='fixture'), \
                patch.object(cache.subprocess, 'check_output', side_effect=[LIB, json.dumps(records)]) as query:
            self.assertEqual(runtime.inventory(PAIR, CLOSURE), ({CLI: 52}, {}))
            probe, metadata = query.call_args_list
            self.assertEqual(probe.args[0][:3], ['nix-store', '--check-validity', '--print-invalid'])
            self.assertEqual(probe.args[0][-2:], [CLI, LIB])
            self.assertIn(CLI, metadata.args[0])
            self.assertNotIn(LIB, metadata.args[0])
            for call in (probe, metadata):
                self.assertNotIn('FINITE_CACHIX_TOKEN', call.kwargs['env'])
                self.assertIn(cache.CACHE, call.args[0])
                self.assertIn('/dev/null', call.args[0])
            for field, wrong in [('narSize', 101), ('narHash', 'wrong'), ('downloadSize', -1),
                                 ('references', [])]:
                query.side_effect = [LIB, json.dumps({CLI: {**records[CLI], field: wrong}})]
                with self.assertRaises(ValueError):
                    runtime.inventory(PAIR, CLOSURE)

    def test_cold_cache_skips_path_info_and_errors_are_not_misses(self):
        with patch.object(cache, 'query', return_value=CLI + '\n' + LIB) as read:
            self.assertEqual(runtime.inventory(PAIR, CLOSURE), ({}, {}))
            read.assert_called_once()
            for invalid in (CLI + '\n' + CLI, CLI + '-other'):
                read.return_value = invalid
                with self.assertRaisesRegex(ValueError, 'miss list'):
                    runtime.inventory(PAIR, CLOSURE)
            for invalid in ({}, {CLI: None}, {LIB: None}):
                read.side_effect = [LIB, json.dumps(invalid)]
                with self.assertRaises(ValueError):
                    runtime.inventory(PAIR, CLOSURE)
            error = runtime.subprocess.CalledProcessError(1, ['nix-store'])
            for calls in ([error], [LIB, error]):
                read.side_effect = calls
                with self.assertRaises(runtime.subprocess.CalledProcessError):
                    runtime.inventory(PAIR, CLOSURE)

    def test_upstream_cache_is_only_consulted_for_dependencies(self):
        dependency = CLI + '-dep'
        metadata = {'narHash': HASH, 'narSize': 64, 'references': []}
        closure = {'paths': {**PATHS, dependency: metadata}}
        with patch.object(cache, 'query', side_effect=['\n'.join(closure['paths']), '',
                json.dumps({dependency: {**metadata, 'downloadSize': 12}})]) as read:
            self.assertEqual(runtime.inventory(PAIR, closure), ({}, {dependency: 12}))
            self.assertIn(cache.CACHE, read.call_args_list[0].args[0])
            for call in read.call_args_list[1:]:
                command = call.args[0]
                self.assertIn('https://cache.nixos.org', command)
                self.assertIn(dependency, command)
                self.assertNotIn(CLI, command)
                self.assertNotIn(LIB, command)

    def test_both_outputs_must_have_a_finite_signature(self):
        key = 'finite-os.cachix.org-1:' + 'x' * 43 + '='
        policy = json.dumps({'url': cache.CACHE, 'publicKey': key})
        with patch.object(cache, 'query', side_effect=[policy, '']) as query:
            runtime.verify_signatures(PAIR)
            self.assertEqual(query.call_args.args[0], ['nix', 'store', 'verify', '--sigs-needed', '1',
                                                       '--option', 'trusted-public-keys', key, CLI, LIB])
        with patch.object(cache, 'query', return_value=policy.replace('finite-os', 'foreign')), self.assertRaises(ValueError):
            runtime.verify_signatures(PAIR)

    def test_prepare_reports_hit_and_push_rejects_changed_digest(self):
        with patch.object(cache, 'query', return_value=ENV['GITHUB_SHA']), \
                patch.object(runtime, 'identities', return_value=PAIR), \
                patch.object(runtime, 'realize', return_value=13), \
                patch.object(runtime, 'receipt', return_value=(CLOSURE, 'expected')), \
                patch.object(runtime, 'inventory', return_value=({CLI: 42, LIB: 84}, {})), \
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
                patch.object(runtime, 'inventory', side_effect=[({LIB: 84}, {}), ({LIB: 84, CLI: 42}, {})]) as read:
            runtime.push(PAIR, CLOSURE)
            send.assert_called_once_with([CLI], 'env')
            self.assertIn('42 compressed bytes', self.summary.read_text())
            send.reset_mock()
            read.side_effect = None
            read.return_value = ({LIB: 84}, {})
            with self.assertRaisesRegex(ValueError, 'complete matching'):
                runtime.push(PAIR, CLOSURE)
            self.assertEqual(send.call_count, 2)

    def test_retry_only_for_confirmed_incomplete_publication(self):
        partial, complete = ({LIB: 84}, {}), ({LIB: 84, CLI: 42}, {})
        error = runtime.subprocess.CalledProcessError(1, ['nix-store'])
        for observations, attempts in (([partial, complete], 1), ([partial, partial, complete], 2),
                                       ([partial, error, complete], 1), ([error, partial, complete], 1)):
            with self.subTest(observations=observations), patch.object(cache, '_upload') as send, \
                    patch.object(runtime.time, 'sleep'), \
                    patch.object(runtime, 'inventory', side_effect=[partial, *observations]):
                runtime.push(PAIR, CLOSURE)
                self.assertEqual(send.call_count, attempts)
                for call in send.call_args_list:
                    self.assertEqual(call.args, ([CLI], 'env'))
        with patch.object(cache, '_upload') as send, patch.object(runtime.time, 'sleep'), \
                patch.object(runtime, 'inventory', side_effect=[partial, partial, ValueError('conflict')]):
            with self.assertRaisesRegex(ValueError, 'conflict'):
                runtime.push(PAIR, CLOSURE)
            send.assert_called_once_with([CLI], 'env')

    def test_clean_reader_measures_only_a_matching_substitution(self):
        with patch.object(cache, 'query', return_value=ENV['GITHUB_SHA']), \
                patch.object(runtime, 'identities', return_value=PAIR), \
                patch.object(runtime, 'receipt', return_value=(CLOSURE, 'expected')), \
                patch.object(runtime, 'realize', return_value=0) as realize, \
                patch.object(runtime, 'verify_signatures') as verify, \
                patch.dict(os.environ, RUNTIME_DIGEST='expected', RUNTIME_BUILD_SECONDS='13'), \
                patch.object(Path, 'exists', return_value=True) as exists:
            with self.assertRaisesRegex(ValueError, 'fresh runner'):
                runtime.run('verify')
            realize.assert_not_called()
            exists.return_value = False
            runtime.run('verify')
            realize.assert_called_once_with(PAIR, substitute=True)
            verify.assert_called_once_with(PAIR)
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
                                ('substituters', cache.CACHE + ' https://cache.nixos.org')]:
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
