"""Local recipe and image configuration contracts for the Fedora Nix pilot."""
from contextlib import nullcontext
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import yaml

from prepare import BACKPORT, BACKPORT_BASE, BACKPORT_FILES, BACKPORT_SCRIPT, PROFILE, SCRIPT, pilot_recipe, prepare
import preflight

DIRECTORY = Path(__file__).resolve().parent
ROOT = DIRECTORY.parents[1]
SOURCE = ROOT / 'recipes/finite-native.yml'


class Pilot(unittest.TestCase):
    def test_backport_replaces_only_the_pilot_base_and_runs_before_finite_configuration(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'recipes/shared').mkdir(parents=True)
            (root / 'files/scripts').mkdir(parents=True)
            (root / 'recipes/finite-native.yml').write_text(SOURCE.read_text())
            stock_path = root / 'recipes/shared/base.yml'
            stock = (ROOT / 'recipes/shared/base.yml').read_text()
            stock_path.write_text(stock)
            rpms = root / 'rpms'
            rpms.mkdir()
            checksums = []
            for name in sorted(BACKPORT_FILES):
                content = name.encode()
                (rpms / name).write_bytes(content)
                checksums.append(f'{hashlib.sha256(content).hexdigest()}  {name}\n')
            (rpms / 'SHA256SUMS').write_text(''.join(checksums))

            changed = rpms / sorted(BACKPORT_FILES)[0]
            changed.write_text('wrong RPM')
            with self.assertRaisesRegex(ValueError, 'checksum differs'):
                prepare(root, rpms)
            self.assertFalse((root / 'recipes' / BACKPORT_BASE).exists())
            changed.write_text(changed.name)
            recipe = yaml.safe_load(prepare(root, rpms).read_text())
            self.assertEqual(recipe['labels']['io.finite.fedora-nix-backport'], BACKPORT)
            self.assertIn({'from-file': BACKPORT_BASE}, recipe['modules'])
            self.assertEqual(stock_path.read_text(), stock)
            modules = yaml.safe_load((root / 'recipes' / BACKPORT_BASE).read_text())['modules']
            index = modules.index({'type': 'script@v1', 'scripts': [BACKPORT_SCRIPT]})
            self.assertEqual(modules[index - 1]['type'], 'dnf@v1')
            self.assertEqual(modules[:index] + modules[index + 1:], yaml.safe_load(stock)['modules'])
            self.assertEqual({path.name for path in (root / 'files/fedora-nix-pilot-rpms').iterdir()},
                             BACKPORT_FILES | {'SHA256SUMS'})

    def test_uses_the_exact_native_pin_and_a_validation_only_identity(self):
        native = yaml.safe_load(SOURCE.read_text())
        pilot = pilot_recipe(SOURCE.read_text())
        for field in ('base-image', 'image-version', 'blue-build-tag', 'cosign-version'):
            self.assertEqual(pilot[field], native[field])
        self.assertEqual(pilot['modules'][:-1], native['modules'])
        self.assertEqual(pilot['modules'][-1], {'type': 'script@v1', 'scripts': [SCRIPT]})
        self.assertEqual(pilot['name'], PROFILE)
        self.assertEqual(pilot['labels']['io.finite.profile'], PROFILE)
        self.assertEqual(pilot['labels']['io.finite.validation-only'], 'true')
        self.assertEqual(pilot['alt-tags'], ['local-validation'])

    def test_rejects_floating_base_and_an_already_staged_context(self):
        native = yaml.safe_load(SOURCE.read_text())
        native['image-version'] = 'latest'
        with self.assertRaisesRegex(ValueError, 'digest-pinned'):
            pilot_recipe(yaml.safe_dump(native))
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'recipes').mkdir()
            (root / 'files/scripts').mkdir(parents=True)
            baseline = root / 'recipes/finite-native.yml'
            source = SOURCE.read_text()
            baseline.write_text(source)
            recipe = prepare(root)
            self.assertEqual(yaml.safe_load(recipe.read_text()), pilot_recipe(source))
            self.assertEqual((root / 'files/scripts' / SCRIPT).read_text(), (DIRECTORY / SCRIPT).read_text())
            with self.assertRaisesRegex(ValueError, 'already exists'):
                prepare(root)
            self.assertEqual(baseline.read_text(), source)

    def test_build_module_and_guest_probe_are_valid_bash(self):
        for path in (DIRECTORY / SCRIPT, DIRECTORY / BACKPORT_SCRIPT, DIRECTORY / 'probe.sh',
                     DIRECTORY / 'hosted-preflight.sh', DIRECTORY / 'hosted-roundtrip.sh',
                     DIRECTORY / 'first-login-fixture.sh'):
            with self.subTest(path=path):
                subprocess.run(['bash', '-n', path], check=True)

    def test_hosted_preflight_rejects_other_sources_before_building(self):
        trusted = {'GITHUB_ACTIONS': 'true', 'GITHUB_REPOSITORY': 'closure-labs/finite',
                   'GITHUB_EVENT_NAME': 'workflow_dispatch', 'GITHUB_REF': 'refs/heads/main',
                   'GITHUB_WORKFLOW_REF': 'closure-labs/finite/.github/workflows/fedora-nix-pilot.yml@refs/heads/main',
                   'GITHUB_SHA': 'a' * 40, 'GITHUB_WORKFLOW_SHA': 'a' * 40}
        for key, value in {'GITHUB_ACTIONS': 'false', 'GITHUB_REPOSITORY': 'fork/finite',
                           'GITHUB_EVENT_NAME': 'pull_request', 'GITHUB_REF': 'refs/heads/candidate',
                           'GITHUB_WORKFLOW_REF': 'closure-labs/finite/.github/workflows/build.yml@refs/heads/main',
                           'GITHUB_WORKFLOW_SHA': 'b' * 40,
                           'GITHUB_SHA': 'main'}.items():
            with self.subTest(key=key), tempfile.TemporaryDirectory() as directory:
                result = subprocess.run(['bash', DIRECTORY / 'hosted-preflight.sh'], cwd=directory,
                                        env={**os.environ, **trusted, key: value, 'RUNNER_TEMP': directory},
                                        capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 2)
                self.assertIn('dedicated hosted workflow', result.stderr)
                self.assertEqual(list(Path(directory).iterdir()), [])

    def test_hosted_preflight_accepts_only_a_matching_workflow_and_checkout(self):
        revision = 'a' * 40
        for ref in ('refs/heads/main', 'refs/heads/qualification/fedora-nix-pilot',
                    'refs/heads/qualification/fedora-nix-first-login'):
            with self.subTest(ref=ref), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                (root / 'bin').mkdir()
                (root / 'scripts/bluebuild').mkdir(parents=True)
                (root / 'scripts/bluebuild/install-cli.sh').write_text('exit 91\n')
                git = root / 'bin/git'
                git.write_text('#!/bin/sh\nprintf "%s\\n" "$CHECKOUT_SHA"\n')
                git.chmod(0o755)
                env = {**os.environ, 'PATH': f'{git.parent}:{os.environ["PATH"]}', 'RUNNER_TEMP': directory,
                       'GITHUB_ACTIONS': 'true', 'GITHUB_REPOSITORY': 'closure-labs/finite',
                       'GITHUB_EVENT_NAME': 'workflow_dispatch', 'GITHUB_REF': ref,
                       'GITHUB_WORKFLOW_REF': f'closure-labs/finite/.github/workflows/fedora-nix-pilot.yml@{ref}',
                       'GITHUB_SHA': revision, 'GITHUB_WORKFLOW_SHA': revision, 'CHECKOUT_SHA': 'b' * 40}
                command = ['bash', DIRECTORY / 'hosted-preflight.sh']
                result = subprocess.run(command, cwd=directory, env=env, capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 2)
                evidence = root / 'fedora-nix-pilot-evidence/source-revision.txt'
                self.assertFalse(evidence.exists())
                result = subprocess.run(command, cwd=directory, env={**env, 'CHECKOUT_SHA': revision},
                                        capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 91)
                self.assertEqual(evidence.read_text(), revision + '\n')

    def test_hosted_preflight_is_manual_and_keeps_only_runner_evidence(self):
        workflow = yaml.load((ROOT / '.github/workflows/fedora-nix-pilot.yml').read_text(), Loader=yaml.BaseLoader)
        self.assertEqual(set(workflow['on']), {'workflow_dispatch'})
        self.assertEqual(workflow['on']['workflow_dispatch']['inputs']['backport']['default'], 'false')
        self.assertEqual(workflow['on']['workflow_dispatch']['inputs']['roundtrip']['default'], 'false')
        self.assertEqual(workflow['permissions'], {'contents': 'read'})
        job = workflow['jobs']['preflight']
        self.assertNotIn('permissions', job)
        self.assertNotIn('environment', job)
        for branch in ('qualification/fedora-nix-pilot', 'qualification/fedora-nix-first-login'):
            self.assertIn(f"github.ref == 'refs/heads/{branch}'", job['if'])
        self.assertEqual(job['steps'][0]['with'], {'ref': '${{ github.sha }}', 'persist-credentials': 'false'})
        upload = job['steps'][-1]
        self.assertEqual(upload['if'], 'always()')
        self.assertEqual(upload['with']['path'], '${{ runner.temp }}/fedora-nix-pilot-evidence/')

    def test_roundtrip_requires_the_reviewed_pilot_branch_and_backport(self):
        revision = 'a' * 40
        for ref, backport in (('refs/heads/main', 'true'),
                              ('refs/heads/qualification/fedora-nix-pilot', 'false'),
                              ('refs/heads/qualification/fedora-nix-first-login', 'false')):
            with self.subTest(ref=ref, backport=backport), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                git = root / 'git'
                git.write_text(f'#!/bin/sh\nprintf "%s\\n" "{revision}"\n')
                git.chmod(0o755)
                env = {**os.environ, 'PATH': f'{directory}:{os.environ["PATH"]}', 'RUNNER_TEMP': directory,
                       'GITHUB_ACTIONS': 'true', 'GITHUB_REPOSITORY': 'closure-labs/finite',
                       'GITHUB_EVENT_NAME': 'workflow_dispatch', 'GITHUB_REF': ref,
                       'GITHUB_WORKFLOW_REF': f'closure-labs/finite/.github/workflows/fedora-nix-pilot.yml@{ref}',
                       'GITHUB_SHA': revision, 'GITHUB_WORKFLOW_SHA': revision,
                       'FINITE_FEDORA_NIX_BACKPORT': backport, 'FINITE_FEDORA_NIX_ROUNDTRIP': 'true'}
                result = subprocess.run(['bash', DIRECTORY / 'hosted-preflight.sh'], cwd=directory,
                                        env=env, capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 2)
                self.assertIn('Encrypted round trip requires the backport', result.stderr)
                self.assertEqual(list(root.iterdir()), [git])

    def test_native_iso_accepts_both_fedora_pilot_refs_with_exact_workflow_identity(self):
        revision = 'a' * 40
        digest = 'sha256:' + 'b' * 64
        workflow = 'closure-labs/finite/.github/workflows/fedora-nix-pilot.yml@'
        historical = 'refs/heads/qualification/fedora-nix-pilot'
        first_login = 'refs/heads/qualification/fedora-nix-first-login'
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / 'native-iso.12345678/sealed.oci.tar'
            archive.parent.mkdir()
            archive.write_bytes(b'validation archive fixture')
            archive_hash = hashlib.sha256(archive.read_bytes()).hexdigest()
            seal = root / 'sealed.json'
            seal.write_text(json.dumps({'schema': 1, 'validationOnly': True, 'profile': 'finite-native',
                                        'sourceRevision': revision, 'archiveSha256': archive_hash,
                                        'bootableRootDigest': 'root-identity',
                                        'integrity': {'strictVerity': True, 'archiveSha256': archive_hash,
                                                      'bootableRootDigest': 'root-identity'}}))
            sudo = root / 'sudo'
            sudo.write_text(f'#!{sys.executable}\nimport sys\n'
                            'if sys.argv[1:3] == ["skopeo", "copy"]:\n    sys.exit(91)\n'
                            'assert sys.argv[1:3] == ["rm", "-rf"]\n')
            sudo.chmod(0o755)
            env = {**os.environ, 'PATH': f'{root}:{os.environ["PATH"]}', 'RUNNER_TEMP': directory,
                   'ISO_OUTPUT_DIR': str(root / 'iso'), 'GITHUB_ACTIONS': 'true',
                   'GITHUB_REPOSITORY': 'closure-labs/finite', 'GITHUB_EVENT_NAME': 'workflow_dispatch',
                   'GITHUB_SHA': revision, 'GITHUB_WORKFLOW_SHA': revision}
            script = ROOT / 'scripts/native-installer/build-iso.sh'
            for ref, workflow_ref, profile, extra, accepted in (
                    (historical, workflow + historical, 'finite-native', {}, True),
                    (first_login, workflow + first_login, 'finite-native', {}, True),
                    ('refs/heads/qualification/other', workflow + first_login, 'finite-native', {}, False),
                    (first_login, workflow + historical, 'finite-native', {}, False),
                    (first_login, workflow + first_login, 'finite-native-dev', {}, False),
                    (first_login, workflow + first_login, 'finite-native', {'GITHUB_EVENT_NAME': 'push'}, False),
                    (first_login, workflow + first_login, 'finite-native', {'GITHUB_WORKFLOW_SHA': 'c' * 40}, False),
                    (first_login, workflow + first_login, 'finite-native',
                     {'GITHUB_SHA': 'c' * 40, 'GITHUB_WORKFLOW_SHA': 'c' * 40}, False)):
                with self.subTest(ref=ref, workflow_ref=workflow_ref, profile=profile, extra=extra):
                    result = subprocess.run(['bash', script, 'ghcr.io/closure-labs/finite', profile, digest,
                                             archive, seal], cwd=root, capture_output=True, text=True, timeout=10,
                                            env={**env, 'GITHUB_REF': ref, 'GITHUB_WORKFLOW_REF': workflow_ref,
                                                 **extra})
                    self.assertIn(result.returncode, (91,) if accepted else (1, 2), result.stderr)

    def test_hosted_preflight_reclaims_docker_storage_after_export(self):
        script = (DIRECTORY / 'hosted-preflight.sh').read_text()
        milestones = ('export_roundtrip_root "$work" "$image" "$archive" pilot',
                      'root-archive.sha256', 'image rm --force "$image_id"',
                      'buildx prune --builder bluebuild --all --force', 'builder prune --all --force',
                      'preflight.py "$archive" "$revision"', 'qualify_hosted_roundtrip "$work" "$evidence" "$revision" "$archive"')
        positions = [script.index(milestone) for milestone in milestones]
        self.assertEqual(positions, sorted(positions))

    def test_roundtrip_rechecks_archive_and_both_preflight_results_before_preparing_media(self):
        revision = 'a' * 40
        manifest = 'sha256:' + 'c' * 64
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / 'root.oci.tar'
            index = json.dumps({'manifests': [{'digest': manifest}]}).encode()
            member = tarfile.TarInfo('index.json')
            member.size = len(index)
            with tarfile.open(archive, 'w') as content:
                content.addfile(member, io.BytesIO(index))
            nix = root / 'nix'
            nix.write_text('#!/bin/sh\necho "preparing VM" >&2\nexit 91\n')
            nix.chmod(0o755)
            command = ['bash', '-c', 'source "$1"; shift; qualify_hosted_roundtrip "$@"',
                       'roundtrip', DIRECTORY / 'hosted-roundtrip.sh', directory, directory, revision, archive]
            env = {**os.environ, 'PATH': f'{directory}:{os.environ["PATH"]}'}
            sha = hashlib.sha256(archive.read_bytes()).hexdigest()
            receipt = {'sourceRevision': revision, 'status': 'pass', 'manifestDigest': manifest,
                       'fedoraNixBackport': BACKPORT, 'downloadResume': {'status': 'pass', 'delivered': True},
                       'signedNar': {'status': 'pass', 'requireSignatures': True, 'persistentTrustChanged': False}}
            for digest, result, expected in (
                    ('b' * 64, receipt, 1),
                    (sha, {**receipt, 'manifestDigest': 'sha256:' + 'd' * 64}, 1),
                    (sha, {**receipt, 'fedoraNixBackport': ''}, 1),
                    (sha, {**receipt, 'downloadResume': {'status': 'pass', 'delivered': False}}, 1),
                    (sha, {**receipt, 'signedNar': {**receipt['signedNar'], 'status': 'fail'}}, 1),
                    (sha, receipt, 91)):
                with self.subTest(digest=digest, result=result):
                    (root / 'root-archive.sha256').write_text(digest + '\n')
                    (root / 'nix-preflight.json').write_text(json.dumps(result))
                    call = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True, timeout=10)
                    self.assertEqual(call.returncode, expected, call.stderr)
                    self.assertEqual('preparing VM' in call.stderr, expected == 91)

    def test_daemon_uses_immutable_policy_and_preserves_the_store_mount(self):
        script = (DIRECTORY / SCRIPT).read_text()
        self.assertIn('ExecStart=/usr/bin/nix-daemon\n', script)
        self.assertIn('Requires=nix-daemon.socket finite-nix-runtime.service\n', script)
        self.assertIn('Environment=NIX_CONF_DIR=/usr/lib/finite/fedora-nix-pilot\n', script)
        self.assertIn('UnsetEnvironment=NIX_CONFIG\n', script)
        for setting in ('build-users-group = nixbld', 'trusted-users = root', 'require-sigs = true', 'sandbox = true'):
            self.assertIn(setting+'\n', script)
        self.assertIn('ExecStart=/usr/bin/test -d /nix/store\n', script)
        self.assertIn('"$units/multi-user.target.wants/determinate-nixd.socket"', script)
        self.assertNotIn('provision-determinate-nix', script)

    def test_pilot_first_login_uses_the_fedora_client_and_daemon_policy(self):
        script = (DIRECTORY / SCRIPT).read_text()
        drop_in = script.split('cat >/usr/lib/systemd/user/finite-home-first-login.service.d/'
                               "90-fedora-nix-pilot.conf <<'EOF'\n", 1)[1].split('\nEOF', 1)[0]
        self.assertEqual(drop_in.splitlines(), [
            '[Service]',
            'Environment=FINITE_NIX_PROVIDER=fedora',
            'Environment=PATH=/usr/bin:/usr/sbin',
            'Environment=NIX_CONF_DIR=/usr/lib/finite/fedora-nix-pilot',
            'Environment=NIX_USER_CONF_FILES=',
            'Environment=NIX_REMOTE=daemon',
            'UnsetEnvironment=NIX_CONFIG',
        ])


class Preflight(unittest.TestCase):
    image = 'sha256:' + 'a' * 64
    manifest = 'sha256:' + 'b' * 64
    revision = 'c' * 40
    podman = ['podman', '--remote=false']

    def test_only_the_local_pilot_image_bound_to_the_archive_is_accepted(self):
        manifest = json.dumps({'config': {'digest': self.image}}).encode()
        digest = 'sha256:' + hashlib.sha256(manifest).hexdigest()
        info = {'Id': self.image.removeprefix('sha256:'), 'Digest': digest, 'Labels': {
            'io.finite.profile': PROFILE, 'io.finite.boot-architecture': 'native-composefs',
            'io.finite.validation-only': 'true', 'org.opencontainers.image.revision': self.revision,
        }}
        with patch.object(preflight.subprocess, 'check_output', side_effect=[manifest, json.dumps([info])]) as read, \
                patch.object(preflight.subprocess, 'run') as run:
            with preflight.candidate(Path('root.oci.tar'), self.revision, rootful=True) as candidate:
                self.assertEqual(candidate, (['sudo', '-n', '--', *self.podman], self.image, digest))
        tag = read.call_args.args[0][-1]
        self.assertRegex(tag, r'^localhost/finite-nix-preflight:[0-9a-f]{32}$')
        copy, clean = (call.args[0] for call in run.call_args_list)
        self.assertEqual(copy[:3], ['sudo', '-n', '--'])
        self.assertEqual(copy[4:], ['copy', '--preserve-digests', 'oci-archive:root.oci.tar',
                                    f'containers-storage:{tag}'])
        self.assertEqual(clean, ['sudo', '-n', '--', *self.podman, 'image', 'rm', '--ignore', tag])
        with patch.object(preflight.subprocess, 'check_output', side_effect=[manifest, json.dumps([info])]), \
                patch.object(preflight.subprocess, 'run'):
            with self.assertRaisesRegex(ValueError, 'reviewed pilot archive'):
                with preflight.candidate(Path('root.oci.tar'), self.revision, rootful=True, backport=True):
                    self.fail('Stock image entered the backport preflight')
        for mismatch in ({'Id': 'd' * 64}, {'Digest': self.manifest}, {'Labels': {}}):
            wrong = json.dumps([{**info, **mismatch}])
            with self.subTest(mismatch=mismatch), patch.object(preflight.subprocess, 'run'), \
                    patch.object(preflight.subprocess, 'check_output', side_effect=[manifest, wrong]):
                with self.assertRaisesRegex(ValueError, 'does not match'), \
                        preflight.candidate(Path('root.oci.tar'), self.revision, rootful=False):
                    self.fail('A different local image was admitted')

    def test_failed_resume_blocks_before_the_signed_nar_fixture(self):
        transfer = {'status': 'fail', 'version': 'Nix 2.35.6'}
        with patch.object(preflight, 'candidate', return_value=nullcontext((self.podman, self.image, self.manifest))), \
                patch.object(preflight, 'fixture', return_value=(1, transfer)) as run:
            report = preflight.preflight(Path('root.oci.tar'), self.revision)
        self.assertEqual(report, {'schema': 1, 'sourceRevision': self.revision, 'manifestDigest': self.manifest,
                                  'configDigest': self.image, 'status': 'blocked', 'downloadResume': transfer,
                                  'signedNar': None})
        run.assert_called_once_with(self.podman, self.image, 'tests/nix/completed-resume-416.py', '/usr/bin')

    def test_fixture_uses_an_isolated_container_without_pulling_an_image(self):
        result = subprocess.CompletedProcess([], 0, stdout='{"status":"pass"}', stderr='')
        with patch.object(preflight.subprocess, 'run', return_value=result) as run:
            self.assertEqual(preflight.fixture(self.podman, self.image, 'tests/nix/completed-resume-416.py', '/usr/bin'),
                             (0, {'status': 'pass'}))
        command = run.call_args.args[0]
        self.assertEqual(command[:3], [*self.podman, 'run'])
        for setting in ('--pull=never', '--read-only', '--read-only-tmpfs=false', 'no-new-privileges', 'ALL'):
            self.assertIn(setting, command)
        self.assertEqual(command[command.index('--user') + 1], '65534:65534')
        self.assertNotIn('--cap-add', command)
        self.assertEqual(command[command.index('--network') + 1], 'none')
        self.assertEqual(command[-3:], [self.image.removeprefix('sha256:'), '-', '/usr/bin'])
        self.assertEqual(run.call_args.kwargs['input'], (ROOT / 'tests/nix/completed-resume-416.py').read_text())

    def test_rpm_evidence_runs_in_the_same_verified_image(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(preflight, 'candidate', return_value=nullcontext((self.podman, self.image, self.manifest))), \
                patch.object(preflight.subprocess, 'check_output', return_value='rpm receipt\n') as inventory, \
                patch.object(preflight, 'fixture', return_value=(1, {'status': 'fail'})) as fixture:
            evidence = Path(directory) / 'pilot-rpms.txt'
            preflight.preflight(Path('root.oci.tar'), self.revision, rpm_evidence=evidence)
            self.assertEqual(evidence.read_text(), 'rpm receipt\n')
        command = inventory.call_args.args[0]
        self.assertEqual(command[command.index('--entrypoint') + 2], self.image.removeprefix('sha256:'))
        self.assertEqual(command[command.index('--user') + 1], '65534:65534')
        self.assertEqual(fixture.call_args.args[:2], (self.podman, self.image))

    def test_backport_checks_installed_rpm_even_without_a_receipt_destination(self):
        archive = Path('root.oci.tar')
        with patch.object(preflight, 'candidate', return_value=nullcontext(
                (self.podman, self.image, self.manifest))) as candidate, \
                patch.object(preflight.subprocess, 'check_output', side_effect=subprocess.CalledProcessError(
                    1, 'rpm inventory')) as inventory, patch.object(preflight, 'fixture') as fixture:
            with self.assertRaises(subprocess.CalledProcessError):
                preflight.preflight(archive, self.revision, backport=True)
        candidate.assert_called_once_with(archive, self.revision, False, backport=True)
        self.assertEqual(inventory.call_args.args[0][-1], BACKPORT)
        fixture.assert_not_called()

    def test_pass_requires_both_transfer_and_signed_nar_success(self):
        for code, status, expected in ((0, 'pass', 'pass'), (1, 'fail', 'blocked'), (1, 'pass', 'blocked')):
            with self.subTest(code=code, status=status), \
                    patch.object(preflight, 'candidate', return_value=nullcontext((self.podman, self.image, self.manifest))), \
                    patch.object(preflight, 'fixture', side_effect=[(0, {'status': 'pass'}), (code, {'status': status})]):
                self.assertEqual(preflight.preflight(Path('root.oci.tar'), self.revision)['status'], expected)


if __name__ == '__main__':
    unittest.main()
