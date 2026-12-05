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
NATIVE_MODULES = ['bootc', 'crypt', 'systemd-cryptsetup', 'systemd-ask-password', 'fido2', 'drm', 'plymouth']
CONTENTS = f'lrwxrwxrwx 1 root root 23 init -> usr/lib/systemd/systemd\nusr/lib/modules/{RELEASE}/kernel/dm-crypt.ko.xz\n'
CONSOLE_PATH = ('lrwxrwxrwx 1 root root 36 usr/lib/systemd/system/sysinit.target.wants/'
                'systemd-ask-password-console.path -> ../systemd-ask-password-console.path\n')
CONSOLE_SERVICE = '-rw-r--r-- 1 root root 846 usr/lib/systemd/system/systemd-ask-password-console.service\n'
GRAPHICAL_FILES = ('usr/lib/systemd/system/plymouth-start.service',
                   'usr/lib/systemd/system/systemd-ask-password-plymouth.path',
                   'usr/lib/systemd/system/systemd-ask-password-plymouth.service',
                   'usr/share/plymouth/themes/spinner/spinner.plymouth')
TIMEOUT_PATH = r'usr/lib/systemd/system/dev-gpt\x2dauto\x2droot.device.d/90-finite-unlock.conf'
TIMEOUT_FILE = f'-rw-r--r-- 1 root root 34 {TIMEOUT_PATH}\n'
NATIVE_CONTENTS = CONTENTS + CONSOLE_PATH + CONSOLE_SERVICE + TIMEOUT_FILE + ''.join(
    f'-rw-r--r-- 1 root root 100 {path}\n' for path in GRAPHICAL_FILES)


class Initramfs(unittest.TestCase):
    def check(self, *, missing=None, empty=False, modules=MODULES, contents=CONTENTS, unreadable=False,
              backend='ostree', timeout_dropin='[Unit]\nJobRunningTimeoutSec=2min\n',
              theme='[Daemon]\nTheme=spinner\n'):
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
            (root / 'theme').write_text(theme)
            tool = root / 'lsinitrd'
            tool.write_text('#!' + shutil.which('bash') + '\n' + ('exit 1\n' if unreadable else
                            'case "$1" in\n'
                            '  -m) cat "$FIXTURE/included" ;;\n'
                            '  -f) case "$2" in\n'
                            "    'usr/lib/systemd/system/dev-gpt\\x2dauto\\x2droot.device.d/90-finite-unlock.conf') "
                            'cat "$FIXTURE/timeout" ;;\n'
                            '    etc/plymouth/plymouthd.conf) cat "$FIXTURE/theme" ;;\n'
                            '    *) exit 1 ;;\n'
                            '  esac ;;\n'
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

    def test_native_backend_requires_graphical_and_console_agents(self):
        for missing in ('drm', 'plymouth', 'systemd-ask-password'):
            with self.subTest(module=missing):
                result = self.check(modules=[m for m in NATIVE_MODULES if m != missing],
                                    contents=NATIVE_CONTENTS, backend='native')
                self.assertIn('lacks required graphical or console unlock module: ' + missing, result.stderr)
        for missing in (CONSOLE_PATH, CONSOLE_SERVICE):
            result = self.check(modules=NATIVE_MODULES, contents=NATIVE_CONTENTS.replace(missing, ''), backend='native')
            self.assertIn('lacks the enabled console password agent', result.stderr)

    def test_native_backend_requires_spinner_and_graphical_agent_files(self):
        result = self.check(modules=NATIVE_MODULES, contents=NATIVE_CONTENTS, backend='native',
                            theme='[Daemon]\nTheme=bgrt\n')
        self.assertIn('does not select the Plymouth spinner', result.stderr)
        for missing in GRAPHICAL_FILES:
            result = self.check(modules=NATIVE_MODULES, contents=NATIVE_CONTENTS.replace(missing, ''),
                                backend='native')
            self.assertIn('lacks graphical unlock file: ' + missing, result.stderr)

    def test_native_backend_requires_time_to_unlock_gpt_root(self):
        for timeout in ('', '[Unit]\nJobRunningTimeoutSec=45s\n'):
            with self.subTest(timeout=timeout):
                result = self.check(modules=NATIVE_MODULES, contents=NATIVE_CONTENTS, backend='native',
                                    timeout_dropin=timeout)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('lacks the GPT root unlock timeout', result.stderr)
        self.assertEqual(self.check(timeout_dropin='').returncode, 0)

    def test_native_backend_requires_public_read_permissions_for_timeout_dropin(self):
        for entry in ('', TIMEOUT_FILE.replace('-rw-r--r--', '-rw-------')):
            with self.subTest(entry=entry):
                result = self.check(modules=NATIVE_MODULES, backend='native',
                                    contents=NATIVE_CONTENTS.replace(TIMEOUT_FILE, entry))
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('timeout drop-in must be a regular file with mode 0644', result.stderr)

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
