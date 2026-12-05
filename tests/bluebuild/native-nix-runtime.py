"""Offline migration/guest boundaries; native store/NAR behavior is a hosted gate."""
from contextlib import redirect_stdout
import errno
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]


class Migration(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.assets = self.root/'assets'
        self.store = self.root/'store'
        self.profile = self.root/'profile'
        self.bin = self.root/'bin'
        for path in (self.assets/'store', self.store, self.profile/'bin', self.bin):
            path.mkdir(parents=True)
        (self.profile/'manifest.nix').write_text('fixture')
        (self.profile/'CA-certificate').write_text('preserve')
        (self.profile/'etc/ssl/certs').mkdir(parents=True)
        (self.profile/'etc/ssl/certs/ca-bundle.crt').write_text('preserve certificates')
        (self.store/'user-data').write_text('preserve')
        self.runtime = self.store/('a'*32+'-determinate-nix-3.24.1')
        src = self.assets/'store'/self.runtime.name
        (src/'bin').mkdir(parents=True)
        shell = '#!'+shutil.which('bash')+'\nset -euo pipefail\n'
        (src/'bin/nix').write_text(shell+'exit 0\n')
        (src/'bin/nix-store').write_text(shell+'echo "$*" >>"$CALLS"\nif [[ $1 == --load-db ]]; then cat >/dev/null; fi\nif [[ $1 == --verify-path ]]; then exit "${VERIFY_FAIL:-0}"; fi\n')
        (src/'bin/nix-env').write_text(shell+'echo "$*" >>"$CALLS"\nln -sfn "$4/bin/nix" "$2/bin/nix"\n')
        for path in (src/'bin').iterdir(): path.chmod(0o755)
        self.library = self.store/('b'*32+'-library')
        libsrc = self.assets/'store'/self.library.name/'lib'
        libsrc.mkdir(parents=True)
        (libsrc/'libnixstore.so').write_text('library')
        self.manifest = {'schema': 1, 'runtime': str(self.runtime),
            'library': str(self.library/'lib/libnixstore.so'),
            'binarySha256': hashlib.sha256((src/'bin/nix').read_bytes()).hexdigest(),
            'librarySha256': hashlib.sha256((libsrc/'libnixstore.so').read_bytes()).hexdigest()}
        (self.assets/'store-paths').write_text(str(self.runtime)+'\n'+str(self.library)+'\n')
        (self.assets/'registration').write_text('registration fixture')
        self.write_manifest()
        systemctl = self.bin/'systemctl'
        systemctl.write_text(shell+'exit "${DAEMON_STATUS:-3}"\n'); systemctl.chmod(0o755)
        restorecon = self.bin/'restorecon'
        restorecon.write_text(shell+'echo "restorecon $*" >>"$CALLS"\nexit "${RESTORE_FAIL:-0}"\n')
        restorecon.chmod(0o755)
        verifier = self.bin/'image-nix-store'
        # A normalized archive exercises the shell's byte comparison without
        # requiring Nix binaries or a local store in this fixture.
        verifier.write_text(shell+'[[ "$1" == --dump ]]\nexec "'+shutil.which('tar')+'" '
                            '--sort=name --mtime=@0 --owner=0 --group=0 -cf - '
                            '-C "${2%/*}" "${2##*/}"\n')
        verifier.chmod(0o755)
        text = (ROOT/'files/system/usr/libexec/finite/install-native-nix-runtime').read_text()
        text = text.replace('export PATH=/usr/sbin:/usr/bin', 'export PATH')
        for old, new in (('/usr/lib/finite/nix-runtime', self.assets),
                         ('/nix/var/nix/profiles/default', self.profile), ('/nix/store', self.store),
                         ('/usr/bin/nix-store', verifier)):
            text = text.replace(old, str(new))
        self.script = self.root/'migrate'; self.script.write_text(text)
        self.env = dict(os.environ, PATH=str(self.bin)+':'+os.environ['PATH'], CALLS=str(self.root/'calls'))

    def write_manifest(self):
        (self.assets/'runtime.json').write_text(json.dumps(self.manifest))

    def run_migration(self, **env):
        return subprocess.run(['bash', str(self.script)], env=dict(self.env, **env), capture_output=True, text=True)

    def assert_runtime_not_called(self):
        calls = self.root/'calls'
        self.assertFalse(calls.exists() and any(line.startswith('--') for line in calls.read_text().splitlines()))
        self.assertFalse((self.profile/'bin/nix').exists())

    def test_preserves_and_is_idempotent(self):
        for _ in range(2):
            result = self.run_migration(); self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.profile/'CA-certificate').read_text(), 'preserve')
        self.assertEqual((self.store/'user-data').read_text(), 'preserve')
        calls = (self.root/'calls').read_text().splitlines()
        self.assertEqual(sum('--install' in c for c in calls), 1)
        self.assertEqual(sum('--verify-path' in c for c in calls), 2)
        self.assertEqual(sum(c.startswith('restorecon -RFD -- ') for c in calls), 2)

    def test_active_daemon_blocks_before_copy(self):
        self.assertNotEqual(self.run_migration(DAEMON_STATUS='0').returncode, 0)
        self.assertFalse(self.runtime.exists())

    def test_unknown_profile_blocks_before_copy(self):
        (self.profile/'manifest.json').write_text('{}')
        self.assertNotEqual(self.run_migration().returncode, 0)
        self.assertFalse(self.runtime.exists())

    def test_invalid_schema_blocks_before_copy(self):
        self.manifest['schema'] = 2; self.write_manifest()
        self.assertNotEqual(self.run_migration().returncode, 0)
        self.assertFalse(self.runtime.exists())

    def test_nar_verification_failure_blocks_activation(self):
        self.assertNotEqual(self.run_migration(VERIFY_FAIL='1').returncode, 0)
        self.assertFalse((self.profile/'bin/nix').exists())

    def test_selinux_label_failure_blocks_execution_and_activation(self):
        self.assertNotEqual(self.run_migration(RESTORE_FAIL='1').returncode, 0)
        self.assertFalse((self.profile/'bin/nix').exists())
        self.assertNotIn('--load-db', (self.root/'calls').read_text())

    def test_binary_tampering_blocks_activation(self):
        self.manifest['binarySha256'] = '0'*64; self.write_manifest()
        self.assertNotEqual(self.run_migration().returncode, 0)
        self.assert_runtime_not_called()

    def test_library_tampering_blocks_activation(self):
        self.manifest['librarySha256'] = '0'*64; self.write_manifest()
        self.assertNotEqual(self.run_migration().returncode, 0)
        self.assert_runtime_not_called()

    def test_existing_closure_mismatch_blocks_all_runtime_execution(self):
        shutil.copytree(self.assets/'store'/self.runtime.name, self.runtime)
        shutil.copytree(self.assets/'store'/self.library.name, self.library)
        mismatched = self.library/'extra-file'
        mismatched.write_text('different contents')
        result = self.run_migration()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(str(self.library), result.stderr)
        self.assert_runtime_not_called()
        self.assertEqual(mismatched.read_text(), 'different contents')

    def test_store_symlink_is_rejected_before_runtime_execution(self):
        self.runtime.symlink_to(self.assets/'store'/self.runtime.name)
        result = self.run_migration()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(str(self.runtime), result.stderr)
        self.assert_runtime_not_called()
        self.assertTrue(self.runtime.is_symlink())

    def test_interrupted_copy_leaves_no_partial_store_object(self):
        copy = self.bin/'cp'
        copy.write_text(f'#!{sys.executable}\nimport pathlib, sys\n'
                        '(pathlib.Path(sys.argv[-1]) / pathlib.Path(sys.argv[-2]).name).mkdir()\n'
                        'raise SystemExit(1)\n')
        copy.chmod(0o755)
        self.assertNotEqual(self.run_migration().returncode, 0)
        self.assertFalse(self.runtime.exists())
        copy.unlink()
        result = self.run_migration()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_existing_store_bytes_not_overwritten(self):
        self.runtime.mkdir(); (self.runtime/'marker').write_text('preserve')
        self.assertNotEqual(self.run_migration().returncode, 0)
        self.assertEqual((self.runtime/'marker').read_text(), 'preserve')

    def test_retired_backport_leaves_the_installer_profile_alone(self):
        # nativeBackport null: the image has no runtime seed at all. The boot
        # service must succeed without touching the store, database or profile,
        # even while a daemon from the installer-provided Nix is already active.
        shutil.rmtree(self.assets)
        result = self.run_migration(DAEMON_STATUS='0')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout,
                         'No image-pinned native Nix runtime: keeping the installer-provided Nix.\n')
        self.assertFalse((self.root/'calls').exists())
        self.assertFalse(self.runtime.exists())
        self.assertFalse((self.profile/'bin/nix').exists())
        self.assertEqual((self.store/'user-data').read_text(), 'preserve')

    def test_image_build_never_accepts_a_missing_runtime(self):
        # The image-build caller only runs this script when the pin declares a
        # backport, so a missing seed there is a broken payload.
        shutil.rmtree(self.assets)
        result = subprocess.run(['bash', str(self.script), '--image-build'], env=self.env,
                                capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.root/'calls').exists())


class Switch(unittest.TestCase):
    def test_pin_declares_the_switch_and_image_build_binds_it(self):
        pin = json.loads((ROOT/'sources/determinate-nix.json').read_text())
        self.assertIn('nativeBackport', pin)
        backport = pin['nativeBackport']
        if backport is not None:
            self.assertEqual(set(backport), {'patchSha256', 'revision'})
            self.assertRegex(backport['revision'], r'^[0-9a-f]{40}$')
            self.assertRegex(backport['patchSha256'], r'^[0-9a-f]{64}$')
        script = (ROOT/'files/scripts/lib/install-determinate-nix.sh').read_text()
        pinned = script.index('object)\n\tcp -a "${asset_root}/nix-runtime" /usr/lib/finite/nix-runtime\n'
                              '\tbash /usr/libexec/finite/install-native-nix-runtime --image-build\n')
        retired = script.index('null)\n')
        self.assertLess(pinned, retired)
        self.assertIn('\ttest ! -e "${asset_root}/nix-runtime"\n', script[retired:])
        self.assertEqual(script.count('install-native-nix-runtime'), 1)

    def test_host_passes_the_pinned_mode_to_the_guest_check(self):
        script = (ROOT/'scripts/bluebuild/vm-acceptance.sh').read_text()
        self.assertIn('null) native_backport_args=(--retired) ;;', script)
        self.assertIn('sudo python3 - "${native_backport_args[@]}" <scripts/bluebuild/check-native-nix-guest.py', script)
        functional = (ROOT/'scripts/bluebuild/vm-functional.sh').read_text()
        self.assertIn('readlink -f /nix/var/nix/profiles/default/bin/nix', functional)
        self.assertIn('--runtime "$runtime"', functional)


class GuestCheck(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.runtime = self.root/'nix/store'/('a'*32+'-determinate-nix-3.24.1')
        self.binary = self.runtime/'bin/nix'
        self.library = self.root/'nix/store'/('b'*32+'-library/lib/libnixstore.so')
        for path, data in ((self.binary, b'fixed Nix binary'), (self.library, b'fixed library')):
            path.parent.mkdir(parents=True)
            path.write_bytes(data)
        self.manifest = {'schema': 1, 'runtime': str(self.runtime), 'library': str(self.library),
            'binarySha256': hashlib.sha256(self.binary.read_bytes()).hexdigest(),
            'librarySha256': hashlib.sha256(self.library.read_bytes()).hexdigest(),
            'sourceRevision': 'c'*40, 'patchedSourceSha256': 'd'*64}
        manifest = self.root/'usr/lib/finite/nix-runtime/runtime.json'
        manifest.parent.mkdir(parents=True)
        manifest.write_text(json.dumps(self.manifest))
        profile = self.root/'nix/var/nix/profiles/default/bin/nix'
        profile.parent.mkdir(parents=True)
        profile.symlink_to(self.binary)
        self.cgroup = self.root/'sys/fs/cgroup/system.slice/nix-daemon.service/cgroup.procs'
        self.cgroup.parent.mkdir(parents=True)
        self.cgroup.write_text('100\n200\n')
        for pid in ('100', '200'):
            process = self.root/'proc'/pid
            process.mkdir(parents=True)
            (process/'exe').symlink_to(self.binary)
            (process/'maps').write_text(str(self.library)+'\n')
        self.verified = self.root/'var/lib/finite-vm/native-nix-verified'
        self.verified.parent.mkdir(parents=True)
        source = ROOT/'scripts/bluebuild/check-native-nix-guest.py'
        text = source.read_text()
        # Run the actual guest checker against an isolated filesystem fixture.
        for path in ('/usr/lib/finite/nix-runtime/runtime.json', '/nix/var/nix/profiles/default/bin/nix',
                     '/sys/fs/cgroup', '/proc', '/nix/store', '/var/home/nix/finite-predecessor-fixture',
                     '/var/lib/finite-vm/native-nix-verified'):
            text = text.replace(repr(path), repr(str(self.root/path.lstrip('/'))))
        self.checker = compile(text, str(source), 'exec')
        self.journal = 'Prior native Nix: '+str(self.binary)+'\n'
        self.arguments = []

    def check_output(self, command, **kwargs):
        self.assertEqual(kwargs, {'text': True})
        if command[0] in ('matchpathcon', 'stat'):
            self.assertIn(command[-1], (str(self.binary), str(self.library)))
            return 'system_u:object_r:nix_store_t:s0\n'
        if command == ['systemctl', 'show', '--property=ControlGroup', '--value', 'nix-daemon.service']:
            return '/system.slice/nix-daemon.service\n'
        if command == ['journalctl', '-b', '-u', 'finite-nix-runtime.service', '--output=cat', '--no-pager']:
            return self.journal
        self.fail('Unexpected guest command: '+repr(command))

    def run_guest(self, method='read_text', target=None, error=None):
        original = getattr(Path, method)

        def read(path, *args, **kwargs):
            if path == target:
                raise error
            return original(path, *args, **kwargs)

        self.verified.unlink(missing_ok=True)
        self.output = io.StringIO()
        with patch.object(Path, method, read), patch('subprocess.check_output', self.check_output), \
                patch.object(sys, 'argv', ['-']+self.arguments), \
                patch('subprocess.run') as ping, redirect_stdout(self.output):
            exec(self.checker, {'__name__': '__main__'})
        ping.assert_called_once_with([str(self.binary), '--extra-experimental-features',
            'nix-command', '--store', 'daemon', 'store', 'ping'], check=True, capture_output=True, timeout=30)
        receipt = json.loads(self.output.getvalue())
        self.assertEqual(receipt['status'], 'pass')
        self.assertTrue(receipt['runningDaemonMatched'])
        self.assertEqual(receipt['binarySha256'], self.manifest['binarySha256'])
        if self.arguments:
            self.assertEqual((receipt['nativeBackport'], receipt['librarySha256'], receipt['sourceRevision']),
                             ('retired', None, None))
        else:
            self.assertEqual(receipt['nativeBackport'], 'pinned')
            self.assertEqual(receipt['librarySha256'], self.manifest['librarySha256'])
        self.assertTrue(self.verified.exists())

    def retire(self):
        # The retired image has no runtime directory; the service logs one line.
        shutil.rmtree(self.root/'usr/lib/finite/nix-runtime')
        self.journal = 'No image-pinned native Nix runtime: keeping the installer-provided Nix.\n'
        self.arguments = ['--retired']

    def assert_failed(self):
        self.assertEqual(self.output.getvalue(), '')
        self.assertFalse(self.verified.exists())

    def test_live_daemon_passes(self):
        self.run_guest()

    def test_retired_backport_binds_the_installer_provided_daemon(self):
        self.retire()
        self.run_guest()
        # Preserved predecessor state is not replaced once the backport is retired.
        (self.root/'var/home/nix').mkdir(parents=True)
        (self.root/'var/home/nix/finite-predecessor-fixture').write_text('sha256:'+'e'*64+'\n')
        self.run_guest()
        self.assertTrue(json.loads(self.output.getvalue())['predecessorStatePresent'])

    def test_retired_backport_still_requires_a_matching_live_daemon(self):
        self.retire()
        executable = self.root/'proc/100/exe'
        executable.unlink(); executable.symlink_to('/unrelated-program')
        self.cgroup.write_text('100\n')
        with self.assertRaisesRegex(AssertionError, 'No running fixed Nix daemon'):
            self.run_guest()
        self.assert_failed()

    def test_image_and_pin_must_agree_about_the_runtime(self):
        # Pin says retired, image still ships the runtime.
        self.arguments = ['--retired']
        with self.assertRaisesRegex(AssertionError, 'still ships a runtime'):
            self.run_guest()
        self.assert_failed()
        # Pin says pinned, image has no runtime.
        self.retire(); self.arguments = []
        with self.assertRaises(FileNotFoundError):
            self.run_guest()
        self.assert_failed()

    def test_service_journal_must_match_the_mode(self):
        retired_line = 'No image-pinned native Nix runtime: keeping the installer-provided Nix.\n'
        self.journal = self.journal+retired_line
        with self.assertRaises(AssertionError):
            self.run_guest()
        self.assert_failed()
        self.retire()
        for journal in ('', 'Prior native Nix: '+str(self.binary)+'\n'+retired_line, retired_line*2):
            with self.subTest(journal=journal):
                self.journal = journal
                with self.assertRaises(AssertionError):
                    self.run_guest()
                self.assert_failed()

    def test_retired_profile_must_select_a_determinate_store_path(self):
        self.retire()
        other = self.root/'nix/store'/('f'*32+'-nix-2.35.6')/'bin/nix'
        other.parent.mkdir(parents=True); other.write_bytes(b'other Nix')
        profile = self.root/'nix/var/nix/profiles/default/bin/nix'
        profile.unlink(); profile.symlink_to(other)
        with self.assertRaisesRegex(AssertionError, 'installer-provided Determinate Nix'):
            self.run_guest()
        self.assert_failed()

    def test_disappearing_member_still_requires_verified_live_daemon(self):
        for method, name in (('resolve', 'exe'), ('read_text', 'maps'), ('read_bytes', 'exe')):
            for code in (errno.ENOENT, errno.ESRCH):
                for pids in ('100\n200\n', '200\n100\n'):
                    with self.subTest(method=method, errno=code, pids=pids):
                        self.cgroup.write_text(pids)
                        self.run_guest(method, self.root/'proc/100'/name, OSError(code, os.strerror(code)))

    def test_all_daemons_disappearing_fails_closed(self):
        self.cgroup.write_text('100\n')
        for code in (errno.ENOENT, errno.ESRCH):
            with self.subTest(errno=code):
                with self.assertRaisesRegex(AssertionError, 'No running fixed Nix daemon'):
                    self.run_guest(target=self.root/'proc/100/maps', error=OSError(code, os.strerror(code)))
                self.assert_failed()

    def test_exiting_member_with_empty_maps_does_not_hide_a_verified_daemon(self):
        process = self.root/'proc/200'
        read_text = Path.read_text

        def exit_during_read(path, *args, **kwargs):
            if path == process/'maps':
                (process/'exe').unlink()
                return ''
            return read_text(path, *args, **kwargs)

        with patch.object(Path, 'read_text', exit_during_read):
            self.run_guest()

    def test_empty_or_unrelated_cgroup_fails_closed(self):
        executable = self.root/'proc/100/exe'
        executable.unlink()
        executable.symlink_to('/unrelated-program')
        for pids in ('', '100\n'):
            with self.subTest(pids=pids):
                self.cgroup.write_text(pids)
                with self.assertRaisesRegex(AssertionError, 'No running fixed Nix daemon'):
                    self.run_guest()
                self.assert_failed()

    def test_unexpected_proc_errors_fail_even_after_a_verified_daemon(self):
        for method, name in (('resolve', 'exe'), ('read_text', 'maps'), ('read_bytes', 'exe')):
            for code in (errno.EACCES, errno.EIO):
                with self.subTest(method=method, errno=code):
                    with self.assertRaises(OSError) as raised:
                        self.run_guest(method, self.root/'proc/200'/name, OSError(code, os.strerror(code)))
                    self.assertEqual(raised.exception.errno, code)
                    self.assert_failed()

    def test_daemon_library_mismatch_fails_even_with_a_verified_daemon(self):
        for maps in ('', '/wrong-library\n'):
            with self.subTest(maps=maps):
                (self.root/'proc/200/maps').write_text(maps)
                with self.assertRaisesRegex(AssertionError, 'Live Nix daemon PID 200 did not map'):
                    self.run_guest()
                self.assert_failed()

    def test_daemon_binary_mismatch_fails_even_with_a_verified_daemon(self):
        read_bytes = Path.read_bytes

        def tampered(path):
            return b'tampered daemon' if path == self.root/'proc/200/exe' else read_bytes(path)

        with patch.object(Path, 'read_bytes', tampered), self.assertRaises(AssertionError):
            self.run_guest()
        self.assert_failed()


if __name__ == '__main__': unittest.main()
