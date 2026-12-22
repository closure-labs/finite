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


class SharedImporter(unittest.TestCase):
    reference = '/nix/store/' + 'a' * 32 + '-library'

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.trace = self.root / 'nix-calls'
        self.artifact = self.root / 'importer'
        bash = shutil.which('bash')
        self.binary = (f'#!{bash}\n' + '''
[[ $1 == --version && $0 != */finite-native-importer/bin/bootc ]] || exit 1
printf '%s\\n' 'bootc fixture'
''').encode()
        self.script = ROOT / 'scripts/native-installer/shared-importer.sh'
        sources = self.root / 'sources'
        sources.mkdir()
        pin = sources / 'native-composefs-verifier.json'
        pin.write_text(json.dumps({'bootcSha256': hashlib.sha256(self.binary).hexdigest(),
                                   'bootcVersion': 'bootc fixture'}))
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
[[ $1 == build ]] || exit 1
printf '%s\\n' "$FIXTURE_REALIZATION"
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
                        RUNNER_TEMP=str(self.root), FIXTURE_TRACE=str(self.trace),
                        FIXTURE_REALIZATION=str(realization), FIXTURE_REFERENCE=self.reference)

    def importer(self, operation):
        return subprocess.run(['bash', self.script, operation, self.artifact], cwd=self.root,
                              env=self.env, capture_output=True, text=True, timeout=15)

    def restored(self, binary, references):
        self.artifact.mkdir(exist_ok=True)
        (self.artifact / 'bootc').write_bytes(binary)
        (self.artifact / 'references').write_text(references)

    def test_create_uses_locked_importer_and_excludes_self_reference(self):
        result = self.importer('create')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('build --max-jobs 1 --cores 2 --file lib/ci-tools.nix native-bootc', self.trace.read_text())
        self.assertEqual((self.artifact / 'bootc').read_bytes(), self.binary)
        self.assertEqual((self.artifact / 'references').read_text(), self.reference + '\n')

    def test_check_accepts_reviewed_importer_without_running_nix(self):
        self.restored(self.binary, self.reference + '\n')
        result = self.importer('check')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.trace.exists())

    def test_untrusted_artifacts_fail_before_reference_resolution(self):
        for binary, references in ((b'different binary', self.reference + '\n'),
                                   (self.binary, self.reference + '.drv\n'),
                                   (self.binary, self.reference + '\n' + 'a' * 16384),
                                   (self.binary, '')):
            with self.subTest(binary=binary, references_size=len(references)):
                self.restored(binary, references)
                for operation in ('check', 'stage'):
                    self.assertNotEqual(self.importer(operation).returncode, 0)
                    self.assertFalse(self.trace.exists())

    def test_unreviewed_cold_build_fails_before_handoff(self):
        self.built.write_bytes(b'different binary')
        result = self.importer('create')
        self.assertNotEqual(result.returncode, 0)

    def test_staging_rebuilds_when_substituted_references_do_not_run_bootc(self):
        self.restored(self.binary, self.reference + '\n')
        result = self.importer('stage')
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
        (root / 'sources/boot-signing.json').write_text(json.dumps({'certificateDerSha256': 'c' * 64}))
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
        self.assertTrue(result['validationOnly'], 'Disposable cert with pinned importer must remain validation-only')
        self.assertEqual(len(result['ukis']), 1)
        self.assertTrue(any('oci' in call and 'pull' in call for call in calls))
        self.assertTrue(any(call[0] == 'sbverify' for call in calls))

    def test_different_signed_root_cannot_create_evidence(self):
        with self.assertRaisesRegex(ValueError, 'differs'):
            self.verify(cmdline='rw ' + ARG.replace('a' * 128, 'b' * 128))

    def test_invalid_signature_cannot_create_evidence(self):
        with self.assertRaises(subprocess.CalledProcessError):
            self.verify(bad_signature=True)

    def test_importer_requires_a_reviewed_digest_even_in_the_nix_store(self):
        actual = 'a' * 64
        bootc = Path('/nix/store/fixture-importer/bin/bootc')
        pin = {'bootcVersion': 'bootc 1.17.1', 'architecture': native.platform.machine(),
               'bootcSha256': 'b' * 64}
        with patch.object(native, 'capture', return_value=pin['bootcVersion']) as invoke, \
                patch.object(native, 'sha256', return_value=actual):
            with self.assertRaisesRegex(ValueError, 'reviewed pin'):
                native.check_importer(bootc, pin)
            invoke.assert_not_called()
            pin['additionalBootcSha256'] = [actual]
            self.assertEqual(native.check_importer(bootc, pin), actual)
            invoke.assert_called_once_with([bootc, '--version'])

    def test_unpinned_importer_cannot_create_evidence(self):
        with self.assertRaisesRegex(ValueError, 'reviewed version'):
            self.verify(bad_importer=True)


if __name__ == '__main__':
    unittest.main()
