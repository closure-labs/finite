#!/usr/bin/env python3
"""Exercise the reviewed importer and final Native OCI verification."""
import importlib.util
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import yaml

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('verify_native', ROOT / 'scripts/bluebuild/verify-native-oci.py')
native = importlib.util.module_from_spec(spec)
spec.loader.exec_module(native)
DIGEST = 'a' * 128
ARG = 'composefs.digest=v1-sha512-12:' + DIGEST


class NativeDigest(unittest.TestCase):
    def test_strict_native_root(self):
        self.assertEqual(native.digest_arguments('quiet rw ' + ARG + '\0'), DIGEST)

    def test_optional_or_ambiguous_root_is_rejected(self):
        for args in ['rw composefs=?' + DIGEST, 'rw composefs=' + DIGEST,
                     'rw ' + ARG.replace('=v1', '=?v1'), 'rw ' + ARG + ' ' + ARG,
                     'rw ' + ARG + ' composefs=' + DIGEST,
                     'ro ' + ARG, 'rw ro ' + ARG,
                     'rw ostree=/ostree/boot.0/default ' + ARG,
                     'rw composefs.digest=v1-sha512-12:' + 'a' * 127]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                native.digest_arguments(args)


class ImporterCache(unittest.TestCase):
    reference = '/nix/store/' + 'a' * 32 + '-library'
    derivation = '/nix/store/984p9r80q6wxz26n4wlmcqb32cx7lgrq-finite-native-bootc-importer-1.17.1.drv'

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        workflow = ROOT / '.github/workflows/native-qualification-inputs.yml'
        self.runtime = yaml.safe_load(workflow.read_text())['jobs']['runtime']
        self.steps = {step['id']: step for step in self.runtime['steps'] if 'id' in step}
        self.prepare = next(step for step in self.runtime['steps'] if step.get('name') == 'Prepare the reviewed host importer')
        self.trace = self.root / 'nix-calls'
        self.artifact = self.root / 'importer'
        self.result = self.root / 'output'
        bash = shutil.which('bash')
        self.binary = (f'#!{bash}\n' + '''
[[ $1 == --version && $0 != */finite-native-importer/bin/bootc ]] || exit 1
printf '%s\\n' 'bootc fixture'
''').encode()
        scripts = self.root / 'scripts/native-installer'
        scripts.mkdir(parents=True)
        self.script = scripts / 'shared-importer.sh'
        self.script.symlink_to(ROOT / 'scripts/native-installer/shared-importer.sh')
        (scripts / 'watch-memory.py').write_text('import os, sys\nos.execvp(sys.argv[1], sys.argv[1:])\n')
        sources = self.root / 'sources'
        sources.mkdir()
        pin = sources / 'native-composefs-verifier.json'
        pin.write_text(json.dumps({'bootcSha256': hashlib.sha256(self.binary).hexdigest(),
                                   'bootcVersion': 'bootc fixture'}))
        self.lock_hash = hashlib.sha256(pin.read_bytes()).hexdigest()
        realization = self.root / 'realization'
        (realization / 'bin').mkdir(parents=True)
        self.built = realization / 'bin/bootc'
        self.built.write_bytes(self.binary)
        self.built.chmod(0o755)
        commands = self.root / 'commands'
        commands.mkdir()
        nix = commands / 'nix'
        nix.write_text(f'#!{bash}\n' + '''
printf '%s\\n' "$*" >> "$FIXTURE_TRACE"
case $1 in
  eval) printf '%s\\n' "$FIXTURE_DERIVATION" ;;
  build) printf '%s\\n' "$FIXTURE_REALIZATION" ;;
  *) exit 1 ;;
esac
''')
        store = commands / 'nix-store'
        store.write_text(f'#!{bash}\n' + '''
printf '%s\\n' "$*" >> "$FIXTURE_TRACE"
[[ $1 != --realise ]] || exit 0
[[ $1 == --query && $2 == --references ]] || exit 1
printf '%s\\n' "$FIXTURE_REALIZATION" "$FIXTURE_REFERENCE"
''')
        nix.chmod(0o755)
        store.chmod(0o755)
        self.env = dict(os.environ, PATH=str(commands) + os.pathsep + os.environ['PATH'],
                        RUNNER_TEMP=str(self.root), RUNNER_OS='Linux', RUNNER_ARCH='X64',
                        GITHUB_OUTPUT=str(self.result), VERIFIER_LOCK_HASH=self.lock_hash,
                        FIXTURE_TRACE=str(self.trace), FIXTURE_REALIZATION=str(realization),
                        FIXTURE_DERIVATION=self.derivation, FIXTURE_REFERENCE=self.reference)

    def step(self, step, **environment):
        return subprocess.run(['bash', '-e', '-o', 'pipefail', '-c', step['run']],
                              cwd=self.root, env=dict(self.env, **environment), capture_output=True, text=True, timeout=15)

    def restored(self, binary, references):
        self.artifact.mkdir(exist_ok=True)
        (self.artifact / 'bootc').write_bytes(binary)
        (self.artifact / 'references').write_text(references)

    def test_key_uses_evaluated_derivation_and_verifier_lock(self):
        key = self.steps['importer-key']
        result = self.step(key)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.result.read_text(),
                         f'key=native-importer-v1-Linux-X64-984p9r80q6wxz26n4wlmcqb32cx7lgrq-{self.lock_hash}\n')
        self.assertEqual(self.trace.read_text(), 'eval --raw --file lib/ci-tools.nix native-bootc.drvPath\n')
        self.result.unlink()
        invalid = self.step(key, FIXTURE_DERIVATION=self.derivation.removesuffix('.drv'))
        self.assertNotEqual(invalid.returncode, 0)
        self.assertFalse(self.result.exists())

    def test_exact_hit_skips_nix_build_and_keeps_same_run_artifact(self):
        self.restored(self.binary, self.reference + '\n')
        result = self.step(self.prepare, IMPORTER_CACHE_HIT='true')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.trace.exists())
        uploaded = self.steps['importer']['with']
        self.assertEqual(uploaded['name'], 'native-importer-${{ github.run_id }}-${{ github.run_attempt }}')
        self.assertEqual(self.runtime['outputs']['importer_id'], '${{ steps.importer.outputs.artifact-id }}')
        self.assertEqual(self.steps['importer-cache']['with']['path'], uploaded['path'])
        self.assertEqual(self.steps['save-importer-cache']['with']['path'], uploaded['path'])
        self.assertNotIn('restore-keys', self.steps['importer-cache']['with'])
        key_scope = self.steps['importer-key']['if']
        self.assertIn('closure-labs/finite/.github/workflows/build.yml@refs/heads/main', key_scope)
        for event in ('push', 'schedule', 'workflow_dispatch'):
            self.assertIn(f"github.event_name == '{event}'", key_scope)

    def test_rejected_cache_or_miss_falls_back_to_the_locked_build(self):
        for hit, binary, references in (
                ('false', self.binary, self.reference + '\n'),
                ('true', b'different binary', self.reference + '\n'),
                ('true', self.binary, self.reference + '.drv\n'),
                ('true', self.binary, self.reference + '\n' + 'a' * 16384)):
            with self.subTest(hit=hit, binary=binary, references_size=len(references)):
                self.trace.unlink(missing_ok=True)
                self.restored(binary, references)
                result = self.step(self.prepare, IMPORTER_CACHE_HIT=hit)
                self.assertEqual(result.returncode, 0, result.stderr)
                calls = self.trace.read_text()
                self.assertIn('build --max-jobs 1 --cores 2 --file lib/ci-tools.nix native-bootc', calls)
                self.assertNotIn('--realise', calls)
                self.assertEqual((self.artifact / 'bootc').read_bytes(), self.binary)
                self.assertEqual((self.artifact / 'references').read_text(), self.reference + '\n')

    def test_unreviewed_cold_build_fails_before_handoff(self):
        self.built.write_bytes(b'different binary')
        result = self.step(self.prepare, IMPORTER_CACHE_HIT='')
        self.assertNotEqual(result.returncode, 0)

    def test_staging_rebuilds_when_substituted_references_do_not_run_bootc(self):
        self.restored(self.binary, self.reference + '\n')
        result = subprocess.run(['bash', self.script, 'stage', self.artifact], cwd=self.root,
                                env=self.env, capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), str(self.built.parent))
        calls = self.trace.read_text().splitlines()
        self.assertEqual(calls[0], f'--realise --max-jobs 0 {self.reference}')
        self.assertIn('build --max-jobs 1 --cores 2 --file lib/ci-tools.nix native-bootc', calls[1])


class CompletedArchive(unittest.TestCase):
    def verify(self, cmdline='rw ' + ARG, bad_signature=False, bad_importer=False):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        (root / 'sources').mkdir()
        bootc = root / 'bootc'
        bootc.write_bytes(b'fixture importer')
        (root / 'sources/native-composefs-verifier.json').write_text(json.dumps({
            'architecture': native.platform.machine(), 'bootcVersion': 'bootc fixture',
            'bootcSha256': hashlib.sha256(bootc.read_bytes()).hexdigest()}))
        archive, cert, output = root / 'final.oci.tar', root / 'production.pem', root / 'verified.json'
        archive.write_bytes(b'completed fixture OCI')
        cert.write_bytes(b'public certificate fixture')
        args = argparse.Namespace(archive=archive, certificate=cert, output=output,
                                  certificate_sha256=hashlib.sha256(b'DER certificate').hexdigest())
        calls = []

        def capture(command):
            if '--version' in command:
                return 'bootc wrong' if bad_importer else 'bootc fixture'
            self.assertIn('compute-id', command)
            return DIGEST

        def run(command):
            command = list(map(str, command))
            calls.append(command)
            if command[0] == str(bootc) and 'init' in command:
                Path(command[command.index('--repo') + 1]).mkdir()
            elif command[0] == 'umoci':
                uki = Path(command[-1]) / 'rootfs/boot/EFI/Linux/fixture.efi'
                self.assertFalse((Path(command[-1]).parent / 'repo').exists())
                uki.parent.mkdir(parents=True)
                uki.write_bytes(b'signed UKI fixture')
            elif command[0] == 'objcopy':
                Path(command[-1]).write_text(cmdline)
            elif command[0] == 'sbverify' and bad_signature:
                raise subprocess.CalledProcessError(1, command)

        patches = [patch.object(native, 'ROOT', root), patch.object(native.shutil, 'which', return_value=str(bootc)),
                   patch.object(native, 'capture', side_effect=capture), patch.object(native, 'run', side_effect=run),
                   patch.object(native.oci, 'extract_layout', return_value='oci:fixture:candidate'),
                   patch.object(native.subprocess, 'check_output', return_value=b'DER certificate')]
        import contextlib
        with contextlib.ExitStack() as stack:
            for replacement in patches:
                stack.enter_context(replacement)
            try:
                native.verify(args)
            except (ValueError, subprocess.CalledProcessError):
                self.assertFalse(output.exists())
                raise
        return json.loads(output.read_text()), calls

    def test_independent_final_import_and_signature_bind_evidence(self):
        result, calls = self.verify()
        self.assertEqual(result['bootableRootDigest'], DIGEST)
        self.assertEqual(len(result['ukis']), 1)
        self.assertTrue(any('oci' in call and 'pull' in call for call in calls))
        self.assertTrue(any(call[0] == 'sbverify' for call in calls))

    def test_different_signed_root_cannot_create_evidence(self):
        with self.assertRaisesRegex(ValueError, 'differs'):
            self.verify(cmdline='rw ' + ARG.replace('a' * 128, 'b' * 128))

    def test_invalid_signature_cannot_create_evidence(self):
        with self.assertRaises(subprocess.CalledProcessError):
            self.verify(bad_signature=True)

    def test_runner_digest_is_limited_to_disposable_branch(self):
        actual = 'a' * 64
        bootc = Path('/nix/store/fixture-importer/bin/bootc')
        pin = {'bootcVersion': 'bootc 1.17.1', 'architecture': native.platform.machine(),
               'bootcSha256': 'b' * 64}
        env = {'GITHUB_ACTIONS': 'true', 'GITHUB_REPOSITORY': 'closure-labs/finite',
               'GITHUB_REF': 'refs/heads/qualification/native-iso', 'GITHUB_EVENT_NAME': 'push'}
        with patch.object(native, 'capture', return_value=pin['bootcVersion']) as invoke, \
                patch.object(native, 'sha256', return_value=actual), patch.dict(native.os.environ, env):
            self.assertEqual(native.check_importer(bootc, pin, actual), actual)
            with self.assertRaisesRegex(ValueError, 'reviewed pin'):
                native.check_importer(bootc, pin)
            with self.assertRaisesRegex(ValueError, 'reviewed pin'):
                native.check_importer(bootc, pin, 'f' * 64)
            with patch.dict(native.os.environ, GITHUB_REF='refs/heads/main'), \
                    self.assertRaisesRegex(ValueError, 'disposable'):
                native.check_importer(bootc, pin, actual)
            invoke.assert_called_once_with([bootc, '--version'])

    def test_finite_gnome_validation_importer_requires_hosted_candidate_or_main_dispatch(self):
        actual = 'a' * 64
        bootc = Path('/nix/store/fixture-importer/bin/bootc')
        pin = {'bootcVersion': 'bootc 1.17.1', 'architecture': native.platform.machine(),
               'bootcSha256': 'b' * 64}
        cases = (
            ('refs/heads/feat/finite-gnome-promotion', 'push', True),
            ('refs/heads/main', 'workflow_dispatch', True),
            ('refs/heads/main', 'push', False),
            ('refs/pull/1/merge', 'pull_request', False),
        )
        for ref, event, allowed in cases:
            with self.subTest(ref=ref, event=event), \
                    patch.object(native, 'capture', return_value=pin['bootcVersion']), \
                    patch.object(native, 'sha256', return_value=actual), \
                    patch.dict(native.os.environ, GITHUB_ACTIONS='true', GITHUB_REPOSITORY='closure-labs/finite',
                               GITHUB_REF=ref, GITHUB_EVENT_NAME=event):
                if allowed:
                    self.assertEqual(native.check_importer(bootc, pin, actual), actual)
                else:
                    with self.assertRaisesRegex(ValueError, 'disposable'):
                        native.check_importer(bootc, pin, actual)

    def test_unpinned_importer_cannot_create_evidence(self):
        with self.assertRaisesRegex(ValueError, 'reviewed version'):
            self.verify(bad_importer=True)

    def test_kiri_validation_importer_requires_the_exact_disposable_push(self):
        actual = 'a' * 64
        bootc = Path('/nix/store/fixture-importer/bin/bootc')
        pin = {'bootcVersion': 'bootc 1.17.1', 'architecture': native.platform.machine(),
               'bootcSha256': 'b' * 64}
        ref = 'refs/heads/feat/finite-gnome-kiri-lite'
        env = {'GITHUB_ACTIONS': 'true', 'GITHUB_REPOSITORY': 'closure-labs/finite',
               'GITHUB_REF': ref, 'GITHUB_EVENT_NAME': 'push', 'FINITE_DAKOTA_SCOPE': 'kiri',
               'GITHUB_WORKFLOW_REF': f'closure-labs/finite/.github/workflows/dakota-qualification.yml@{ref}'}
        with patch.object(native, 'capture', return_value=pin['bootcVersion']), \
                patch.object(native, 'sha256', return_value=actual), patch.dict(native.os.environ, env):
            self.assertEqual(native.check_importer(bootc, pin, actual), actual)
            for key, value in (('GITHUB_EVENT_NAME', 'workflow_dispatch'), ('FINITE_DAKOTA_SCOPE', 'fresh'),
                               ('GITHUB_WORKFLOW_REF', f'closure-labs/finite/.github/workflows/build.yml@{ref}'),
                               ('GITHUB_REF', f'{ref}-other'), ('GITHUB_REPOSITORY', 'example/finite'),
                               ('GITHUB_ACTIONS', 'false')):
                with self.subTest(key=key), patch.dict(native.os.environ, {key: value}), \
                        self.assertRaisesRegex(ValueError, 'disposable'):
                    native.check_importer(bootc, pin, actual)


if __name__ == '__main__':
    unittest.main()
