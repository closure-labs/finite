#!/usr/bin/env python3
"""Exercise SecretSpec profiles with fixture env values and a fake pass backend."""
import json
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = tomllib.loads((ROOT / 'secretspec.toml').read_text())
FLAGS = {'FINITE_OPTIMIZED_CACHES', 'FINITE_CACHIX_WRITER', 'FINITE_REUSE_INVENTORY',
         'FINITE_GRYPE_DB_CACHE', 'FINITE_QUALIFICATION_REUSE', 'FINITE_QUALIFIED_ISO_PRESERVATION'}
SELECTOR = 'FINITE_QUALIFIED_ISO_CHANNELS'
SOURCE_MODE = 'FINITE_SOURCE_PROOF_REUSE'
PUBLIC_OPTIONS = FLAGS | {SELECTOR, SOURCE_MODE}
SPEC = importlib.util.spec_from_file_location('scoped_ci_options', ROOT / 'scripts/ci/ci-options.py')
OPTIONS = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(OPTIONS)
DECLARED = {name for profile in MANIFEST['profiles'].values() for name in profile if name != 'defaults'}
CLI = os.environ.get('FINITE_TEST_SECRETSPEC') or shutil.which('secretspec')


class Manifest(unittest.TestCase):
    def test_current_workflow_and_catalog_choices_include_only_active_variants(self):
        channels = {'finite', 'finite-dev'}
        profiles = {'finite', 'finite-dev'}
        vintage_tags = {'finite-vintage', 'finite-vintage-dev'}
        for path in (ROOT / '.github/workflows').glob('*.yml'):
            workflow = yaml.safe_load(path.read_text())
            inputs = (workflow.get(True, {}).get('workflow_dispatch') or {}).get('inputs', {})
            for name, value in inputs.items():
                choices = value.get('options', [])
                with self.subTest(workflow=path.name, input=name):
                    if (path.name, name) == ('build.yml', 'target'):
                        self.assertEqual(value['default'], 'checks-only')
                        steps = {step.get('id'): step for step in workflow['jobs']['impact']['steps']}
                        self.assertIn("inputs.target || 'checks-only'", steps['target']['env']['RELEASE_TARGET'])
                        self.assertIn("inputs.target == 'finite-vintage-pair'", steps['release']['if'])
                        self.assertIn('!inputs.reconcile', steps['release']['if'])
                        self.assertEqual(set(choices), channels | vintage_tags | {
                            'checks-only', 'finite-vintage-pair', 'finite-native', 'finite-native-dev',
                        })
                    elif (path.name, name) == ('iso.yml', 'channel'):
                        self.assertEqual(set(choices), channels | vintage_tags)
                    elif set(choices) & channels:
                        self.assertEqual(set(choices), profiles)
        audit = yaml.safe_load((ROOT / '.github/workflows/image-security.yml').read_text())
        self.assertEqual(set(audit['jobs']['audit']['strategy']['matrix']['channel']),
                         channels | {'finite-native', 'finite-native-dev'})
        self.assertFalse(audit['jobs']['audit']['strategy']['fail-fast'])
        job = audit['jobs']['audit']
        self.assertNotIn('GH_TOKEN', job['env'])
        consumers = [step for step in job['steps'] if 'GH_TOKEN' in step.get('env', {})]
        self.assertEqual(len(consumers), 1)
        self.assertIn('scripts/bluebuild/audit-published.sh', consumers[0]['run'])
        self.assertEqual(consumers[0]['env']['GH_TOKEN'], '${{ github.token }}')
        catalog = (ROOT / 'lib/domain-catalog.nix').read_text()
        for retired in ('bluefin-next', 'bluefin-dx-next', 'next-x86_64'):
            self.assertNotIn(retired, catalog)
        self.assertEqual(set(OPTIONS.CHANNEL_PROFILES), channels)
        self.assertEqual(set(OPTIONS.CHANNEL_PROFILES.values()), profiles)
        self.assertEqual(json.loads((ROOT / 'automation/qualification-recovery.json').read_text())['profiles'], {})

    def test_workflows_bootstrap_options_without_unsupported_composite_context(self):
        action = (ROOT / '.github/actions/setup-nix/action.yml').read_text()
        self.assertNotRegex(action, r'\bvars\.')
        for path in (ROOT / '.github/workflows').glob('*.yml'):
            source = path.read_text()
            if '$/.github/actions/setup-nix' not in source:
                continue
            with self.subTest(workflow=path.name):
                values = yaml.safe_load(source).get('env', {})
                self.assertEqual(values.get('FINITE_CI_VARS'), '${{ toJSON(vars) }}')
                self.assertFalse((PUBLIC_OPTIONS - {SOURCE_MODE}) & values.keys())
        build = yaml.safe_load((ROOT / '.github/workflows/build.yml').read_text())
        self.assertEqual(build['jobs']['checks']['env'][SOURCE_MODE], '${{ vars.FINITE_SOURCE_PROOF_REUSE }}')

    def test_public_bootstrap_matches_legacy_flags_for_all_combinations(self):
        import itertools
        for flags in itertools.product(('true', 'false', ''), repeat=len(FLAGS)):
            values = dict(zip(sorted(FLAGS), flags))
            for channel in ('', 'finite', 'finite-dev', 'all'):
                legacy = {**values, SELECTOR: channel}
                self.assertEqual(OPTIONS.options(legacy),
                                 OPTIONS.options({'FINITE_CI_VARS': json.dumps(legacy)}))

    def test_native_public_variables_preserve_flags_defaults_and_override_precedence(self):
        values = {key: 'true' for key in FLAGS}
        values.update({SELECTOR: 'all', SOURCE_MODE: 'shadow', 'UNRELATED': 'not-exported'})
        resolved = OPTIONS.options({'FINITE_CI_VARS': json.dumps(values)})
        self.assertEqual(set(resolved), PUBLIC_OPTIONS)
        self.assertTrue(all(resolved[key] == 'true' for key in FLAGS))
        self.assertEqual(resolved[SELECTOR], 'finite,finite-dev')
        self.assertEqual(resolved[SOURCE_MODE], 'off')
        override = OPTIONS.options({'FINITE_CI_VARS': json.dumps(values), SOURCE_MODE: 'off',
                                    'FINITE_OPTIMIZED_CACHES': 'false'})
        self.assertEqual(override[SOURCE_MODE], 'off')
        self.assertEqual(override['FINITE_OPTIMIZED_CACHES'], 'false')
        self.assertEqual(OPTIONS.options({}), OPTIONS.options({'FINITE_CI_VARS': '{}'}))
        for raw in ('[]', 'null', '{', '{"FINITE_CACHIX_WRITER":true}',
                    '{"FINITE_CACHIX_WRITER":"false","FINITE_CACHIX_WRITER":"true"}',
                    '{"FINITE_CACHIX_WRITER":"true\\nINJECTED=value"}'):
            with self.subTest(raw=raw), self.assertRaises((ValueError, TypeError)):
                OPTIONS.options({'FINITE_CI_VARS': raw})

    def test_source_proof_mode_defaults_off_and_rejects_ambiguous_values(self):
        self.assertEqual(OPTIONS.options({})[SOURCE_MODE], 'off')
        for mode in ('off', 'shadow', 'enabled'):
            self.assertEqual(OPTIONS.options({SOURCE_MODE: mode})[SOURCE_MODE], mode)
        for mode in ('true', 'on', 'enabled\nGH_TOKEN=bad', 'unknown'):
            with self.subTest(mode=mode), self.assertRaises(ValueError):
                OPTIONS.options({SOURCE_MODE: mode})

    def test_cache_writer_uses_native_devenv_without_exposing_tokens_to_readers(self):
        action = yaml.safe_load((ROOT / '.github/actions/setup-nix/action.yml').read_text())
        self.assertNotIn('cachix-auth-token', action['inputs'])
        workflow = yaml.safe_load((ROOT / '.github/workflows/cache-maintenance.yml').read_text())
        job = workflow['jobs']['publish']
        self.assertIn("vars.FINITE_CACHIX_WRITER == 'true'", job['if'])
        self.assertIn("github.event.workflow_run.conclusion == 'success'", job['if'])
        self.assertIn("github.event.workflow_run.head_branch == 'main'", job['if'])
        steps = job['steps']
        upload = next(step for step in steps if step.get('name') == 'Publish allowlisted roots')
        self.assertEqual(upload['env'], {'FINITE_CACHIX_TOKEN': '${{ secrets.CACHIX_AUTH_TOKEN }}'})
        self.assertEqual(upload['run'], 'python3 scripts/ci/cache-publish.py push cache-roots.json')
        self.assertTrue(any('.#devenv ' in step.get('run', '') for step in steps))
        self.assertFalse(any('cache-tools' in step.get('run', '') for step in steps))
        self.assertFalse(any('secrets.CACHIX_AUTH_TOKEN' in json.dumps(step) for step in steps if step is not upload))

    def test_repository_pat_reaches_only_existing_updater_and_publishing_mappings(self):
        pat = '${{ secrets.MERGE_QUEUE_PAT }}'
        for path in (ROOT / '.github/workflows').glob('*.yml'):
            with self.subTest(workflow=path.name):
                self.assertNotIn('secrets.MERGE_QUEUE_TOKEN', path.read_text())
        for name in ('update-flake-lock', 'update-determinate-nix', 'update-bootc-runtime',
                     'update-bluefin', 'queue-dependabot'):
            data = yaml.safe_load((ROOT / '.github/workflows' / (name + '.yml')).read_text())
            steps = [step for job in data['jobs'].values() for step in job['steps']]
            setups = [step for step in steps if step.get('uses') == '$/.github/actions/setup-nix'
                      and 'merge-queue-token' in step.get('with', {})]
            with self.subTest(updater=name):
                self.assertEqual(setups, [])
                mapping = next(step for step in steps if step.get('id') == 'queue-credentials')
                self.assertEqual(mapping['env']['GITHUB_ACTIONS_MERGE_QUEUE_TOKEN'], pat)
                self.assertEqual([step for step in steps if pat in json.dumps(step)], [mapping])
        foundation = (ROOT / '.github/workflows/update-foundation.yml').read_text()
        self.assertNotIn('MERGE_QUEUE_PAT', foundation)
        self.assertNotIn('MERGE_QUEUE_TOKEN', foundation)
        self.assertFalse((ROOT / '.github/workflows/update-kernel.yml').exists())
        workflows = ROOT / '.github/workflows'
        publisher = yaml.safe_load((workflows / 'build.yml').read_text())
        self.assertNotIn('MERGE_QUEUE_PAT', json.dumps(publisher.get('env', {})))
        scoped = []
        for job_name, job in publisher['jobs'].items():
            for step in job.get('steps', []):
                if pat in json.dumps(step):
                    self.assertEqual(step['env']['RELEASE_PUBLISH_TOKEN'], pat)
                    self.assertNotIn('COSIGN_PRIVATE_KEY', step['env'])
                    scoped.append((job_name, step['run']))
        self.assertEqual(len(scoped), 2)
        for (job_name, command), phase in zip(scoped, ('stage-publication', 'commit-publication'), strict=True):
            self.assertEqual(job_name, 'release-publish')
            self.assertIn('execute-release-set.py ' + phase, command)
        holders = [name for name, job in publisher['jobs'].items() if pat in json.dumps(job)]
        self.assertEqual(holders, ['release-publish'])

    def test_default_devenv_profile_contains_no_signing_or_github_credentials(self):
        self.assertEqual(set(MANIFEST['profiles']['default']), PUBLIC_OPTIONS)
        configuration = yaml.safe_load((ROOT / 'devenv.yaml').read_text())
        self.assertFalse(configuration['require_version'])
        self.assertEqual(configuration['inputs']['devenv']['url'], 'github:cachix/devenv')
        self.assertEqual(configuration['secretspec'], {
            'enable': True, 'profile': 'default', 'provider': 'keyring', 'cachix_auth_token': True})
        self.assertNotIn('CACHIX_AUTH_TOKEN', DECLARED)
        self.assertEqual(MANIFEST['providers']['local'], 'pass://')
        self.assertEqual(MANIFEST['providers']['github-actions'], 'env')
        self.assertNotIn('file:', (ROOT / 'secretspec.toml').read_text())
        for name in FLAGS:
            self.assertEqual(MANIFEST['profiles']['default'][name]['default'], 'false')
        self.assertEqual(MANIFEST['profiles']['default'][SELECTOR]['default'], 'finite')

    def test_iso_pilot_requires_enablement_and_the_exact_selected_channel(self):
        enabled = {'FINITE_QUALIFIED_ISO_PRESERVATION': 'true'}
        for channel, profile in OPTIONS.CHANNEL_PROFILES.items():
            with self.subTest(channel=channel):
                self.assertFalse(OPTIONS.iso_preservation_enabled(channel, {}))
                self.assertEqual(OPTIONS.iso_preservation_enabled(profile, enabled), channel == 'finite')
        selected = {**enabled, SELECTOR: 'finite-dev'}
        self.assertEqual(OPTIONS.options(selected)[SELECTOR], 'finite-dev')
        self.assertFalse(OPTIONS.iso_preservation_enabled('finite', selected))
        self.assertTrue(OPTIONS.iso_preservation_enabled('finite-dev', selected))
        for channel in OPTIONS.CHANNEL_PROFILES:
            self.assertTrue(OPTIONS.iso_preservation_enabled(channel, {**enabled, SELECTOR: 'all'}))

    def test_invalid_or_ambiguous_iso_scope_fails_before_export(self):
        for value in ('finite-next', 'finite-dev-next', 'finite,finite', 'finite-preview', 'all,finite', ',',
                      'finite-next\nCOSIGN_PRIVATE_KEY=injected'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                OPTIONS.options({SELECTOR: value})
        for value in ('unknown', 'finite-next', 'finite-dev-next', 'bluefin-next', 'bluefin-dx-next'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                OPTIONS.iso_preservation_enabled(value, {})

    def test_new_profiles_are_standalone_canonical_and_narrow(self):
        for profile in ('ci-options', 'boot-signing', 'image-signing', 'release-signing', 'release-publishing', 'release-set-publishing',
                        'repository-audit', 'repository-read', 'updater'):
            values = MANIFEST['profiles'][profile]
            self.assertFalse(values['defaults']['inherit'])
            self.assertEqual(set(values) - {'defaults'}, set(MANIFEST['scopes'][profile]['secrets']))
            self.assertTrue(all('ref' not in value for key, value in values.items() if key != 'defaults'))
        self.assertTrue(MANIFEST['profiles']['image-signing']['COSIGN_PRIVATE_KEY']['required'])
        self.assertTrue(MANIFEST['profiles']['boot-signing']['FINITE_BOOT_SIGNING_KEY']['required'])
        self.assertTrue(MANIFEST['profiles']['release-signing']['COSIGN_PRIVATE_KEY']['required'])
        self.assertTrue(MANIFEST['profiles']['repository-read']['GH_TOKEN']['required'])
        self.assertTrue(MANIFEST['profiles']['repository-audit']['SECAUDIT_PEM']['required'])
        self.assertEqual(MANIFEST['profiles']['github-actions']['MERGE_QUEUE_TOKEN']['ref']['item'],
                         'GITHUB_ACTIONS_MERGE_QUEUE_TOKEN')

    def test_compatible_cli_is_pinned_without_replacing_committed_locks(self):
        package = (ROOT / 'lib/secretspec.nix').read_text()
        pin = json.loads((ROOT / 'sources/secretspec.json').read_text())
        self.assertGreaterEqual(tuple(map(int, pin['version'].split('.')[:2])), (0, 19))
        self.assertIn('github.com/cachix/secretspec/releases/download/v' + pin['version'] + '/', pin['url'])
        self.assertRegex(pin['sha256'], r'^(?:[0-9a-f]{64}|sha256-[A-Za-z0-9+/]{43}=)$')
        self.assertIn('inherit (pin) url sha256;', package)
        self.assertNotIn('latest', pin['url'])

    def test_tasks_keep_realization_secret_free_and_signing_explicit(self):
        tasks = (ROOT / 'devenv-tasks.nix').read_text()
        self.assertIn('env -u CACHIX_AUTH_TOKEN -u FINITE_CACHIX_TOKEN -u COSIGN_PRIVATE_KEY', tasks)
        self.assertIn('ci:cache:writer:prepare', tasks)
        self.assertIn('#local-cache', tasks)
        # The hosted cache benchmark summarizer is archived with its workflow.
        self.assertNotIn('"ci:cache:benchmark"', tasks)
        self.assertIn('IMAGE_REFERENCE:?set IMAGE_REFERENCE to the immutable image to sign', tasks)
        self.assertIn('"ci-repository-security-audit" "repository-read"', tasks)
        self.assertIn('"scanner-tools" "image-signing"', tasks)
        self.assertIn('"scanner-tools" "release-signing"', tasks)


@unittest.skipUnless(CLI, 'SecretSpec CLI is supplied by the packaged contract check')
class Resolution(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        version = subprocess.check_output([CLI, '--version'], text=True, timeout=10).strip().split()[-1]
        if tuple(map(int, version.split('.')[:2])) < (0, 19):
            raise AssertionError('Manifest scopes and standalone profiles require SecretSpec >= 0.19')

    def run_cli(self, directory, profile, *, values=None, provider='github-actions', command=None):
        env = {key: value for key, value in os.environ.items()
               if key not in DECLARED and not key.startswith(('SECRETSPEC_', 'PASSWORD_STORE_', 'GITHUB_ACTIONS_'))}
        env.update(HOME=str(directory), XDG_CONFIG_HOME=str(directory / 'config'),
                   PASSWORD_STORE_DIR=str(directory / 'empty-password-store'))
        env.update(values or {})
        if command is None:
            command = [sys.executable, '-c',
                       'import json,os; print(json.dumps({k:os.environ[k] for k in ' + repr(sorted(DECLARED)) + ' if k in os.environ}))']
        return subprocess.run([CLI, 'run', '--file', str(ROOT / 'secretspec.toml'), '--profile', profile,
                               '--scope', profile, '--provider', provider, '--reason', 'Finite fixture test',
                               '--', *command], env=env, text=True, capture_output=True, timeout=30)

    def test_scoped_wrapper_discards_undeclared_cachix_backend_variables(self):
        wrapper = shutil.which('finite-ci-secrets-run')
        if not wrapper:
            self.skipTest('The pinned contract check supplies the scoped wrapper')
        with tempfile.TemporaryDirectory() as temporary:
            env = {key: value for key, value in os.environ.items()
                   if key not in DECLARED and not key.startswith('SECRETSPEC_')}
            env.update(FINITE_SOURCE_ROOT=str(ROOT), GITHUB_ACTIONS='true',
                       CACHIX_AUTH_TOKEN='fixture-legacy', FINITE_CACHIX_TOKEN='fixture-backend',
                       HOME=temporary, XDG_CONFIG_HOME=temporary + '/config')
            result = subprocess.run([wrapper, 'ci-options', '--', sys.executable, '-c',
                'import os; assert "CACHIX_AUTH_TOKEN" not in os.environ; assert "FINITE_CACHIX_TOKEN" not in os.environ'],
                env=env, text=True, capture_output=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_options_default_false_without_credentials_and_strip_inherited_keys(self):
        with tempfile.TemporaryDirectory() as temporary:
            result = self.run_cli(Path(temporary), 'ci-options', values={
                'COSIGN_PRIVATE_KEY': 'fixture-only-private-key', 'SECAUDIT_PEM': 'fixture-only-app-key',
                'CACHIX_AUTH_TOKEN': 'fixture-only-cache-token', 'MERGE_QUEUE_TOKEN': 'fixture-only-updater'})
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), {**{name: 'false' for name in FLAGS}, SELECTOR: 'finite', SOURCE_MODE: 'off'})
            self.assertNotIn('fixture-only', result.stdout)

    def test_signing_and_read_scopes_never_inherit_other_task_credentials(self):
        values = {'COSIGN_PRIVATE_KEY': 'fixture-key', 'CACHIX_AUTH_TOKEN': 'fixture-cache',
                  'GH_TOKEN': 'fixture-read', 'MERGE_QUEUE_TOKEN': 'fixture-updater', 'SECAUDIT_PEM': 'fixture-audit'}
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            signed = self.run_cli(directory, 'release-signing', values=values)
            self.assertEqual(signed.returncode, 0, signed.stderr)
            self.assertEqual(set(json.loads(signed.stdout)), {'COSIGN_PRIVATE_KEY', 'COSIGN_PASSWORD'})
            read = self.run_cli(directory, 'repository-read', values=values)
            self.assertEqual(read.returncode, 0, read.stderr)
            self.assertEqual(json.loads(read.stdout), {'GH_TOKEN': 'fixture-read'})
            boot = self.run_cli(directory, 'boot-signing', values={**values, 'FINITE_BOOT_SIGNING_KEY': 'fixture-boot'})
            self.assertEqual(boot.returncode, 0, boot.stderr)
            self.assertEqual(json.loads(boot.stdout), {'FINITE_BOOT_SIGNING_KEY': 'fixture-boot'})

    def test_updater_derives_github_cli_token_only_inside_updater_scope(self):
        with tempfile.TemporaryDirectory() as temporary:
            result = self.run_cli(Path(temporary), 'updater', values={
                'MERGE_QUEUE_TOKEN': 'fixture-updater', 'GH_TOKEN': 'wrong-parent-token',
                'COSIGN_PRIVATE_KEY': 'excluded-key'})
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), {'MERGE_QUEUE_TOKEN': 'fixture-updater', 'GH_TOKEN': 'fixture-updater'})

    def test_release_publishing_derives_cli_token_without_signing_credentials(self):
        with tempfile.TemporaryDirectory() as temporary:
            result = self.run_cli(Path(temporary), 'release-publishing', values={
                'MERGE_QUEUE_TOKEN': 'fixture-publisher', 'GH_TOKEN': 'wrong-parent-token',
                'COSIGN_PRIVATE_KEY': 'excluded-key'})
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), {'MERGE_QUEUE_TOKEN': 'fixture-publisher', 'GH_TOKEN': 'fixture-publisher'})

    def test_release_set_publisher_preserves_distinct_authority_and_workflow_tokens_only(self):
        with tempfile.TemporaryDirectory() as temporary:
            result = self.run_cli(Path(temporary), 'release-set-publishing', values={
                'GH_TOKEN': 'fixture-read-only-app', 'RELEASE_PUBLISH_TOKEN': 'fixture-release-workflows-pat',
                'MERGE_QUEUE_TOKEN': 'excluded-updater', 'COSIGN_PRIVATE_KEY': 'excluded-signing',
                'CACHIX_AUTH_TOKEN': 'excluded-cache', 'FINITE_REVIEW_PRIVATE_KEY': 'excluded-app-key'})
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), {'GH_TOKEN': 'fixture-read-only-app',
                                                       'RELEASE_PUBLISH_TOKEN': 'fixture-release-workflows-pat'})

    def test_missing_required_credentials_prevent_child_execution(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            marker = directory / 'child-ran'
            command = [sys.executable, '-c', 'from pathlib import Path; Path(' + repr(str(marker)) + ').touch()']
            for profile in ('boot-signing', 'image-signing', 'release-signing', 'release-publishing', 'release-set-publishing', 'repository-read', 'repository-audit', 'updater'):
                result = self.run_cli(directory, profile, command=command)
                self.assertNotEqual(result.returncode, 0, profile)
                self.assertFalse(marker.exists())

    def test_local_alias_and_pass_provider_use_the_same_profile_key_without_real_store_reads(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            mock = directory / 'bin'
            mock.mkdir()
            log = directory / 'pass-requests.jsonl'
            script = mock / 'pass'
            script.write_text('#!' + sys.executable + '\n'
                'import json,os,sys\n'
                'with open(os.environ["FIXTURE_PASS_LOG"],"a") as log: log.write(json.dumps(sys.argv[1:])+"\\n")\n'
                'if sys.argv[1:] == ["show", "secretspec/finite/repository-read/GH_TOKEN"]:\n'
                ' print("fixture-pass-read"); raise SystemExit(0)\n'
                'raise SystemExit(1)\n')
            script.chmod(0o755)
            values = {'PATH': str(mock) + os.pathsep + os.environ['PATH'], 'FIXTURE_PASS_LOG': str(log)}
            for provider in ('local', 'pass'):
                result = self.run_cli(directory, 'repository-read', values=values, provider=provider)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout), {'GH_TOKEN': 'fixture-pass-read'})
            requests = [json.loads(line) for line in log.read_text().splitlines()]
            self.assertEqual(requests, [['show', 'secretspec/finite/repository-read/GH_TOKEN']] * 2)

    def test_options_only_github_export_does_not_mask_or_persist_secrets(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            github_env = directory / 'github-env'
            result = self.run_cli(directory, 'ci-options', values={
                'FINITE_REUSE_INVENTORY': 'true', 'COSIGN_PRIVATE_KEY': 'fixture-private',
                'GITHUB_ACTIONS': 'true', 'GITHUB_ENV': str(github_env)},
                command=[sys.executable, str(ROOT / 'scripts/ci/ci-options.py'), '--github-env'])
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)['FINITE_REUSE_INVENTORY'], 'true')
            self.assertEqual({line.split('=')[0] for line in github_env.read_text().splitlines()}, PUBLIC_OPTIONS)
            self.assertNotIn('add-mask', result.stdout)
            self.assertNotIn('fixture-private', github_env.read_text())
            invalid = self.run_cli(directory, 'ci-options', values={'FINITE_REUSE_INVENTORY': 'true\nCOSIGN_PRIVATE_KEY=bad'},
                                   command=[sys.executable, str(ROOT / 'scripts/ci/ci-options.py')])
            self.assertNotEqual(invalid.returncode, 0)
            before = github_env.read_text()
            invalid_scope = self.run_cli(directory, 'ci-options', values={
                SELECTOR: 'finite-next\nCOSIGN_PRIVATE_KEY=injected', 'GITHUB_ACTIONS': 'true',
                'GITHUB_ENV': str(github_env)},
                command=[sys.executable, str(ROOT / 'scripts/ci/ci-options.py'), '--github-env'])
            self.assertNotEqual(invalid_scope.returncode, 0)
            self.assertEqual(github_env.read_text(), before)


class PublishingWrapper(unittest.TestCase):
    def test_actual_resolver_wrapper_removes_provider_variable_before_publisher(self):
        source = (ROOT / 'lib/ci-applications/repository-operations.nix').read_text()
        wrapper = source.split('  ciSecretsRun = ', 1)[1].split("    text = ''\n", 1)[1].split("    '';", 1)[0].replace("''${", '${')
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary); tool = directory / 'secretspec'
            tool.write_text('#!' + sys.executable + '\n'
                'import os,sys\n'
                'if sys.argv[1:] == ["--version"]: print("secretspec 0.19.2"); raise SystemExit\n'
                'args=sys.argv[1:]; assert args[args.index("--profile")+1] == "release-publishing"\n'
                'assert args[args.index("--scope")+1] == "release-publishing"\n'
                'os.environ["GH_TOKEN"]=os.environ["MERGE_QUEUE_TOKEN"]\n'
                'child=args[args.index("--")+1:]; os.execvp(child[0],child)\n')
            tool.chmod(0o755)
            env = {**os.environ, 'PATH': str(directory) + os.pathsep + os.environ['PATH'],
                   'GITHUB_ACTIONS': 'true', 'FINITE_SOURCE_ROOT': str(ROOT),
                   'MERGE_QUEUE_TOKEN': 'fixture-publisher', 'GH_TOKEN': 'wrong-parent'}
            result = subprocess.run([shutil.which('bash'), '-euo', 'pipefail', '-c', wrapper, 'fixture-wrapper',
                'release-publishing', '--', sys.executable, '-c',
                'import os; assert "MERGE_QUEUE_TOKEN" not in os.environ; assert os.environ["GH_TOKEN"] == "fixture-publisher"'],
                env=env, text=True, capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)


class LocalCache(unittest.TestCase):
    def wrapper(self):
        # Evaluate the wrapper's shell behavior with fixture commands, without
        # realizing the Nix package, running checks, resolving pass or pushing.
        source = (ROOT / 'lib/ci-applications/repository-operations.nix').read_text()
        return source.split('  mkLocalCache = ciApplication:', 1)[1].split("      text = ''\n", 1)[1].split("      '';", 1)[0]

    def test_check_proof_handoff_is_written_after_successful_size_checks(self):
        source = (ROOT / 'lib/ci-applications/repository-operations.nix').read_text()
        checks = source.split('  ciCheck =', 1)[1].split('  mkLocalCache', 1)[0]
        self.assertLess(checks.index('closure_size > max_closure_size'), checks.index('printf \'%s\\n\''))
        self.assertIn('! -L "$FINITE_CHECK_PROOFS_FILE"', checks)
        self.assertIn('-O "$FINITE_CHECK_PROOFS_FILE"', checks)
        self.assertIn("$(stat -c '%a' \"$FINITE_CHECK_PROOFS_FILE\") == 600", checks)

    def test_local_cache_resolves_credentials_only_after_success_and_cleans_proof_file(self):
        shell = shutil.which('bash')
        proof = str(Path(sys.executable).parents[1])
        if not proof.startswith('/nix/store/'):
            self.skipTest('The Nix contract check supplies an existing fixture store root')
        for outcome in ('success', 'check-failure', 'bad-path', 'empty', 'upload-failure', 'bootstrap'):
            with self.subTest(outcome=outcome), tempfile.TemporaryDirectory() as temporary:
                directory = Path(temporary)
                tools = directory / 'tools'
                (tools / 'bin').mkdir(parents=True)
                (directory / 'flake.nix').write_text('{}')
                for name in ('mktemp', 'rm'):
                    (tools / 'bin' / name).symlink_to(shutil.which(name))
                log = directory / 'calls.jsonl'
                check = tools / 'bin/finite-ci-check'
                check.write_text('#!' + sys.executable + '\n'
                    'import json,os,pathlib,sys\n'
                    'keys=(' + ','.join(repr(key) for key in ('CACHIX_AUTH_TOKEN','COSIGN_PRIVATE_KEY','GH_TOKEN','SECAUDIT_PEM')) + ')\n'
                    'assert not any(key in os.environ for key in keys)\n'
                    'path=pathlib.Path(os.environ["FINITE_CHECK_PROOFS_FILE"])\n'
                    'assert path.stat().st_mode & 0o777 == 0o600\n'
                    'with open(os.environ["FIXTURE_LOG"],"a") as log: log.write(json.dumps({"stage":"check","proofFile":str(path)})+"\\n")\n'
                    'mode=os.environ["FIXTURE_OUTCOME"]\n'
                    'if mode == "check-failure": raise SystemExit(7)\n'
                    'if mode != "empty": path.write_text(("/tmp/not-a-proof" if mode=="bad-path" else os.environ["FIXTURE_PROOF"])+"\\n")\n')
                check.chmod(0o755)
                if outcome != 'bootstrap':
                    cli = tools / 'bin/devenv'
                    cli.write_text('#!' + sys.executable + '\nraise SystemExit(0)\n')
                    cli.chmod(0o755)
                nix = tools / 'bin/nix'
                nix.write_text('#!' + sys.executable + '\n'
                    'import json,os,sys\n'
                    'assert os.environ["FIXTURE_OUTCOME"] == "bootstrap", "Installed CLI must be preferred"\n'
                    'assert "CACHIX_AUTH_TOKEN" not in os.environ and "FINITE_CACHIX_TOKEN" not in os.environ\n'
                    'assert sys.argv[1:] == ["build","--accept-flake-config","path:"+os.environ["FINITE_SOURCE_ROOT"]+"#devenv","--no-write-lock-file","--no-link","--print-out-paths"]\n'
                    'with open(os.environ["FIXTURE_LOG"],"a") as log: log.write(json.dumps({"stage":"bootstrap"})+"\\n")\n'
                    'print("/nix/store/"+"a"*32+"-devenv-available")\n')
                nix.chmod(0o755)
                spec = tools / 'bin/python3'
                spec.write_text('#!' + sys.executable + '\n'
                    'import json,os,sys\n'
                    'args=sys.argv[1:]\n'
                    'assert args[0] == os.environ["FINITE_SOURCE_ROOT"]+"/scripts/ci/devenv_cache.py"\n'
                    'assert len(args) == 2 and open(args[1]).read().strip() == os.environ["FIXTURE_PROOF"]\n'
                    'assert "CACHIX_AUTH_TOKEN" not in os.environ\n'
                    'with open(os.environ["FIXTURE_LOG"],"a") as log: log.write(json.dumps({"stage":"upload"})+"\\n")\n'
                    'raise SystemExit(8 if os.environ["FIXTURE_OUTCOME"]=="upload-failure" else 0)\n')
                spec.chmod(0o755)
                wrapper = self.wrapper().replace('${ciApplication}', str(tools)).replace("''${", '${')
                env = {**os.environ, 'PATH': str(tools / 'bin'),
                       'FINITE_SOURCE_ROOT': str(directory), 'TMPDIR': str(directory),
                       'FIXTURE_LOG': str(log), 'FIXTURE_OUTCOME': outcome, 'FIXTURE_PROOF': proof,
                       'CACHIX_AUTH_TOKEN': 'inherited-fixture', 'COSIGN_PRIVATE_KEY': 'inherited-fixture',
                       'GH_TOKEN': 'inherited-fixture', 'SECAUDIT_PEM': 'inherited-fixture',
                       'FINITE_SECRETS_PROVIDER': 'local'}
                result = subprocess.run([shell, '-euo', 'pipefail', '-c', wrapper], env=env,
                                        text=True, capture_output=True, timeout=30)
                calls = [json.loads(line) for line in log.read_text().splitlines()]
                self.assertEqual(calls[0]['stage'], 'check')
                self.assertFalse(Path(calls[0]['proofFile']).exists())
                if outcome in ('success', 'upload-failure', 'bootstrap'):
                    self.assertEqual([call['stage'] for call in calls], ['check', 'bootstrap', 'upload'] if outcome == 'bootstrap' else ['check', 'upload'])
                    self.assertEqual(result.returncode, 8 if outcome == 'upload-failure' else 0, result.stderr)
                else:
                    self.assertEqual(len(calls), 1)
                    self.assertNotEqual(result.returncode, 0)


class UpdaterBoundaries(unittest.TestCase):
    WORKFLOWS = ('update-flake-lock', 'update-determinate-nix', 'queue-dependabot', 'update-bootc-runtime')
    GUARD = "github.repository == 'closure-labs/finite' && github.ref == 'refs/heads/main'"
    TOOL_NAMES = {
        'ci-update-locks': 'finite-update-locks', 'ci-lock-validate': 'finite-ci-validate-locks',
        'ci-source-update': 'finite-source-update', 'image-tools': 'finite-ci-image-tools',
        'ci-trusted-update': 'finite-trusted-update', 'ci-queue-dependabot': 'finite-queue-dependabot',
        'ci-github-actions-secrets': 'finite-github-actions-secrets',
    }

    def workflow(self, name):
        document = yaml.safe_load((ROOT / '.github/workflows' / (name + '.yml')).read_text())
        return document, next(iter(document['jobs'].values()))

    def test_scheduled_and_manual_updaters_require_the_original_repository_main(self):
        for name in self.WORKFLOWS:
            document, job = self.workflow(name)
            with self.subTest(workflow=name):
                events = {'workflow_dispatch'}
                if name != 'update-bootc-runtime':
                    events.add('schedule')
                self.assertEqual(set(document[True]), events)
                self.assertEqual(document['permissions'], {'contents': 'read'})
                self.assertNotIn('permissions', job)
                self.assertEqual(job['if'], self.GUARD)
                self.assertFalse(any('secrets.' in json.dumps(value) for value in
                                     (document.get('env', {}), job.get('env', {}))))
                for event in events:
                    for repository, ref, allowed in (
                        ('closure-labs/finite', 'refs/heads/main', True),
                        ('closure-labs/finite', 'refs/heads/feature', False),
                        ('closure-labs/finite', 'refs/tags/main', False),
                        ('fork/finite', 'refs/heads/main', False),
                    ):
                        expression = job['if'].replace('github.repository', repr(repository)).replace(
                            'github.ref', repr(ref)).replace('&&', 'and')
                        self.assertEqual(eval(expression, {'__builtins__': {}}, {}), allowed,
                                         (name, event, repository, ref))

    def test_composite_action_remote_pins_are_discoverable_by_dependabot(self):
        config = yaml.safe_load((ROOT / '.github/dependabot.yml').read_text())
        actions = next(item for item in config['updates'] if item['package-ecosystem'] == 'github-actions')
        directories = set(actions['directories'])
        self.assertIn('/', directories)
        for path in (ROOT / '.github/actions').glob('*/action.yml'):
            steps = yaml.safe_load(path.read_text())['runs']['steps']
            if any('uses' in step and not step['uses'].startswith(('./', '$/', 'docker://')) for step in steps):
                self.assertIn('/' + str(path.parent.relative_to(ROOT)), directories)

    def test_public_work_finishes_before_credentials_and_never_reevaluates_candidate_tools(self):
        for name in self.WORKFLOWS:
            _, job = self.workflow(name)
            steps = job['steps']
            prepare = next(step for step in steps if step.get('id') == 'updater-tools')
            mapping = next(step for step in steps if step.get('id') == 'queue-credentials')
            with self.subTest(workflow=name):
                setup = next(step for step in steps if step.get('uses') == '$/.github/actions/setup-nix')
                self.assertNotIn('merge-queue-token', setup.get('with', {}))
                self.assertNotIn('secrets.', json.dumps(prepare))
                self.assertLess(steps.index(prepare), steps.index(mapping))
                first_credential = min(index for index, step in enumerate(steps) if 'secrets.' in json.dumps(step))
                for step in steps[first_credential:]:
                    self.assertNotRegex(step.get('run', ''), r'\bnix (?:shell|build|develop|eval|run)\b')
                if name == 'update-bootc-runtime':
                    # No auto-merge. The read-only probe runs before Nix and stages
                    # the pin outside the checkout until the mapper is ready.
                    probe = next(step for step in steps if step.get('id') == 'resolve')
                    proposal = next(step for step in steps if 'create-pull-request@' in step.get('uses', ''))
                    self.assertEqual([s for s in steps if s.get('uses') == setup['uses']], [setup])
                    self.assertLess(steps.index(probe), steps.index(setup))
                    self.assertLess(steps.index(setup), steps.index(prepare))
                    self.assertLess(steps.index(mapping), steps.index(proposal))
                    self.assertEqual(first_credential, steps.index(mapping))
                    for step in (setup, prepare, mapping, proposal):
                        self.assertEqual(step['if'], "steps.resolve.outputs.changed == 'true'")
                    self.assertIn('--pin "$RUNNER_TEMP/bootc-runtime.json"', probe['run'])
                    self.assertEqual(mapping['env']['CREDENTIAL_MAPPER'], '${{ steps.updater-tools.outputs.mapper }}')
                    self.assertEqual(proposal['with']['token'], '${{ env.MERGE_QUEUE_TOKEN }}')
                    self.assertEqual(proposal['with']['add-paths'], 'sources/bootc-runtime.json')
                    continue
                if name != 'queue-dependabot':
                    source = next(step for step in steps if step.get('id') in ('source', 'resolve'))
                    validate = next(step for step in steps if step.get('name') == 'Validate generated text')
                    changed = "steps." + source['id'] + ".outputs.changed == 'true'"
                    self.assertLess(steps.index(prepare), steps.index(source))
                    self.assertLess(steps.index(source), steps.index(validate))
                    self.assertLess(steps.index(validate), first_credential)
                    self.assertEqual(validate['if'], changed)
                    self.assertIn('steps.updater-tools.outputs.public', validate['env']['PUBLIC_TOOLS'])
                    if name == 'update-flake-lock':
                        lock_validation = next(step for step in steps if step.get('name') == 'Validate synchronized locks')
                        self.assertEqual(lock_validation['if'], changed)
                        self.assertIn('steps.updater-tools.outputs.validate', lock_validation['env']['VALIDATE_TOOL'])
                        self.assertLess(steps.index(lock_validation), first_credential)
                        self.assertIn("steps.update.outputs.pull-request-number != ''", mapping['if'])
                        self.assertIn("steps.update.outputs.pull-request-operation != 'closed'", mapping['if'])
                    else:
                        self.assertEqual(mapping['if'], changed)
                # No always()/failure() escape: public validation failure skips mapping.
                self.assertNotIn('always(', mapping.get('if', ''))
                self.assertNotIn('failure(', mapping.get('if', ''))
                queue = next(step for step in steps if 'QUEUE_TOOL' in step.get('env', {}))
                self.assertIn('steps.updater-tools.outputs.queue', queue['env']['QUEUE_TOOL'])
                self.assertEqual(queue['env']['GH_TOKEN'], '${{ env.MERGE_QUEUE_TOKEN }}')
                self.assertLess(steps.index(mapping), steps.index(queue))

    def run_preparation(self, name, mode='valid'):
        _, job = self.workflow(name)
        step = next(step for step in job['steps'] if step.get('id') == 'updater-tools')
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            nix = directory / 'nix'
            nix.write_text('#!' + sys.executable + '\nimport json,os,sys\n'
                           'names=json.loads(os.environ["FIXTURE_NAMES"])\n'
                           'attr=next(arg.removeprefix(".#") for arg in sys.argv[1:] if arg.removeprefix(".#") in names)\n'
                           'mode=os.environ["FIXTURE_MODE"]\n'
                           'if mode=="failed-build": raise SystemExit(7)\n'
                           'value="/nix/store/"+"a"*32+"-"+names[attr]\n'
                           'print({"relative":"relative/tool", "empty":"", "multiple":value+"\\n"+value, '
                           '"wrong-package":"/nix/store/"+"a"*32+"-unexpected"}.get(mode,value))\n')
            nix.chmod(0o755)
            output = directory / 'output'
            if name == 'update-bootc-runtime':
                (directory / 'sources').mkdir()
                (directory / 'bootc-runtime.json').write_text('verified pin')
            result = subprocess.run(['bash', '-euo', 'pipefail', '-c', step['run']],
                cwd=directory, env={**os.environ, 'RUNNER_TEMP': str(directory),
                     'PATH': str(directory) + os.pathsep + os.environ['PATH'],
                     'GITHUB_OUTPUT': str(output), 'FIXTURE_NAMES': json.dumps(self.TOOL_NAMES), 'FIXTURE_MODE': mode},
                capture_output=True, text=True, timeout=30)
            if name == 'update-bootc-runtime':
                staged = directory / 'sources/bootc-runtime.json'
                if mode == 'valid':
                    self.assertEqual(staged.read_text(), 'verified pin')
                else:
                    self.assertFalse(staged.exists())
            return result, output.read_text() if output.exists() else ''

    def test_only_valid_immutable_tool_paths_are_exported_and_failures_stop_preparation(self):
        for name in self.WORKFLOWS:
            for mode in ('valid', 'failed-build', 'relative', 'empty', 'multiple', 'wrong-package'):
                with self.subTest(workflow=name, mode=mode):
                    result, output = self.run_preparation(name, mode)
                    if mode == 'valid':
                        self.assertEqual(result.returncode, 0, result.stderr)
                        values = dict(line.split('=', 1) for line in output.splitlines())
                        expected = {'queue', 'mapper'} if name == 'queue-dependabot' else {'update', 'public', 'queue', 'mapper'}
                        if name == 'update-bootc-runtime':
                            expected = {'mapper'}
                        if name == 'update-flake-lock':
                            expected.add('validate')
                        self.assertEqual(set(values), expected)
                        self.assertTrue(all(value.startswith('/nix/store/') for value in values.values()))
                    else:
                        self.assertNotEqual(result.returncode, 0)
                        self.assertEqual(output, '')

    def test_late_mapping_requires_a_credential_and_cleanup_covers_failure(self):
        for name in self.WORKFLOWS:
            _, job = self.workflow(name)
            mapping = next(step for step in job['steps'] if step.get('id') == 'queue-credentials')
            cleanup = next(step for step in job['steps'] if step.get('name') == 'Clear queue credential')
            self.assertEqual(cleanup['if'], "always() && steps.queue-credentials.outcome != 'skipped'")
            for token, mapper_status in (('', '0'), ('fixture-token', '0'), ('fixture-token', '9')):
                with self.subTest(workflow=name, token=bool(token), mapper_status=mapper_status), tempfile.TemporaryDirectory() as temporary:
                    directory = Path(temporary)
                    (directory / 'bin').mkdir()
                    mapper = directory / 'bin/finite-github-actions-secrets'
                    mapper.write_text('#!/bin/sh\nprintf "mapped\\n" >"$FIXTURE_LOG"\nexit "$FIXTURE_STATUS"\n')
                    mapper.chmod(0o755)
                    log, exported = directory / 'calls', directory / 'env'
                    env = {**os.environ, 'CREDENTIAL_MAPPER': str(directory),
                           'GITHUB_ACTIONS_MERGE_QUEUE_TOKEN': token, 'GITHUB_ENV': str(exported),
                           'FIXTURE_LOG': str(log), 'FIXTURE_STATUS': mapper_status}
                    result = subprocess.run(['bash', '-euo', 'pipefail', '-c', mapping['run']],
                                            env=env, capture_output=True, text=True, timeout=30)
                    self.assertEqual(result.returncode == 0, bool(token) and mapper_status == '0')
                    self.assertEqual(log.exists(), bool(token))
                    self.assertNotIn('fixture-token', result.stdout + result.stderr)
                    clean = subprocess.run(['bash', '-euo', 'pipefail', '-c', cleanup['run']], env=env,
                                           capture_output=True, text=True, timeout=30)
                    self.assertEqual(clean.returncode, 0, clean.stderr)
                    self.assertEqual(exported.read_text(), 'MERGE_QUEUE_TOKEN=\n')


if __name__ == '__main__':
    unittest.main()
