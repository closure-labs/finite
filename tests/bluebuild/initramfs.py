#!/usr/bin/env python3
"""Reject missing boot payloads and incomplete encrypted-root initramfs images."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / 'files/system/usr/libexec/finite/check-initramfs'
RELEASE = '7.2.6-300.fc45.x86_64'
MODULES = ['ostree', 'crypt', 'systemd-cryptsetup', 'fido2']
NATIVE_MODULES = ['bootc', 'crypt', 'systemd-cryptsetup', 'systemd-ask-password', 'fido2']
CONTENTS = f'lrwxrwxrwx 1 root root 23 init -> usr/lib/systemd/systemd\nusr/lib/modules/{RELEASE}/kernel/dm-crypt.ko.xz\n'
CONSOLE_PATH = ('lrwxrwxrwx 1 root root 36 usr/lib/systemd/system/sysinit.target.wants/'
                'systemd-ask-password-console.path -> ../systemd-ask-password-console.path\n')
CONSOLE_SERVICE = '-rw-r--r-- 1 root root 846 usr/lib/systemd/system/systemd-ask-password-console.service\n'
NATIVE_CONTENTS = CONTENTS + CONSOLE_PATH + CONSOLE_SERVICE


class Initramfs(unittest.TestCase):
    def check(self, *, missing=None, empty=False, modules=MODULES, contents=CONTENTS, unreadable=False,
              backend='ostree', timeout_dropin='[Unit]\nJobRunningTimeoutSec=2min\n'):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            kernel = root / 'modules' / RELEASE
            kernel.mkdir(parents=True)
            for name in ('vmlinuz', 'initramfs.img'):
                if name != missing:
                    (kernel / name).write_bytes(b'' if empty else b'fixture')
            (root / 'included').write_text('\n'.join(modules) + '\n')
            (root / 'contents').write_text(contents)
            (root / 'timeout').write_text(timeout_dropin)
            tool = root / 'lsinitrd'
            tool.write_text('#!' + shutil.which('bash') + '\n' + ('exit 1\n' if unreadable else
                            'case "$1" in\n'
                            '  -m) cat "$FIXTURE/included" ;;\n'
                            "  -f) [[ $2 == 'usr/lib/systemd/system/dev-gpt\\x2dauto\\x2droot.device.d/90-finite-unlock.conf' ]] "
                            '&& cat "$FIXTURE/timeout" ;;\n'
                            '  *) cat "$FIXTURE/contents" ;;\n'
                            'esac\n'))
            tool.chmod(0o755)
            return subprocess.run(['bash', str(SCRIPT), RELEASE, str(root / 'modules'), backend],
                                  env={**os.environ, 'PATH': str(root) + ':' + os.environ['PATH'],
                                       'FIXTURE': str(root)}, capture_output=True, text=True)

    def test_complete_boot_payload(self):
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_native_backend_requires_bootc_and_rejects_ostree(self):
        self.assertEqual(self.check(modules=NATIVE_MODULES, contents=NATIVE_CONTENTS, backend='native').returncode, 0)
        self.assertNotEqual(self.check(backend='native').returncode, 0)
        self.assertNotEqual(self.check(modules=[*NATIVE_MODULES, 'ostree'], contents=NATIVE_CONTENTS,
                                       backend='native').returncode, 0)

    def test_native_backend_requires_enabled_console_agent_without_plymouth(self):
        for modules in ([*NATIVE_MODULES, 'plymouth'], [m for m in NATIVE_MODULES if m != 'systemd-ask-password']):
            with self.subTest(modules=modules):
                result = self.check(modules=modules, contents=NATIVE_CONTENTS, backend='native')
                self.assertIn('must use the console password agent', result.stderr)
        for missing in (CONSOLE_PATH, CONSOLE_SERVICE):
            result = self.check(modules=NATIVE_MODULES, contents=NATIVE_CONTENTS.replace(missing, ''), backend='native')
            self.assertIn('lacks the enabled console password agent', result.stderr)

    def test_native_backend_requires_time_to_unlock_gpt_root(self):
        for timeout in ('', '[Unit]\nJobRunningTimeoutSec=45s\n'):
            with self.subTest(timeout=timeout):
                result = self.check(modules=NATIVE_MODULES, contents=NATIVE_CONTENTS, backend='native',
                                    timeout_dropin=timeout)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('lacks the GPT root unlock timeout', result.stderr)
        self.assertEqual(self.check(timeout_dropin='').returncode, 0)

    def test_missing_or_empty_boot_payload(self):
        for missing in ('vmlinuz', 'initramfs.img'):
            result = self.check(missing=missing)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('Missing or empty boot payload', result.stderr)
        self.assertNotEqual(self.check(empty=True).returncode, 0)

    def test_missing_encrypted_root_or_ostree_support(self):
        for missing in MODULES:
            result = self.check(modules=[m for m in MODULES if m != missing])
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('required dracut module: ' + missing, result.stderr)

    def test_unreadable_archive_missing_init_and_wrong_kernel(self):
        self.assertNotEqual(self.check(unreadable=True).returncode, 0)
        self.assertNotEqual(self.check(contents=CONTENTS.split('\n', 1)[1]).returncode, 0)
        self.assertNotEqual(self.check(contents=CONTENTS.replace(RELEASE, 'old-kernel')).returncode, 0)


if __name__ == '__main__':
    unittest.main()
