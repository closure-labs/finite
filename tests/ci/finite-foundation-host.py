"""Exercise the privileged worker on a temporary filesystem with no external processes."""
from contextlib import nullcontext
import fcntl
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts/ci'))
import finite_foundation_host as host


def write(path, text, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(mode)


def digest(data):
    return hashlib.sha256(data).hexdigest()


class Host(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

        def rooted(*parts):
            path = Path(*parts)
            if path == Path('/nix'):
                path = Path('/var/home/nix')  # The native bind mount.
            return path if path.is_relative_to(self.root) else self.root / path.relative_to('/')

        # Keep real modes, hardlinks and symlinks while simulating root ownership.
        lstat = Path.lstat

        def owned(path):
            self.assertTrue(path.is_relative_to(self.root), path)
            info = list(lstat(path))
            info[stat.ST_UID] = info[stat.ST_GID] = 0
            return os.stat_result(info)

        paths = ('STATE', 'CONTROL', 'CONFIG', 'SYSTEM', 'ROOTS', 'TOOLS', 'RECEIPT', 'SOURCE',
                 'MANAGED', 'PENDING', 'BACKUP', 'UJUST')
        self.enterContext(patch.multiple(host, Path=rooted, STORE=re.escape(str(self.root)) + host.STORE,
                                        HOME_TOOLS=re.escape(str(self.root)) + host.HOME_TOOLS,
                                        LINKS={rooted(key): value for key, value in host.LINKS.items()},
                                        DRIVERS=tuple(map(rooted, host.DRIVERS)),
                                        **{key: rooted(getattr(host, key)) for key in paths}))
        self.enterContext(patch.object(Path, 'lstat', owned))
        self.enterContext(patch.object(os, 'geteuid', return_value=0))
        self.enterContext(patch.dict(os.environ))
        self.unpack = self.enterContext(patch.object(subprocess, 'Popen', side_effect=self.gzip))
        self.enterContext(patch.object(subprocess, 'check_output', side_effect=self.command))
        self.tar = self.enterContext(patch.object(subprocess, 'run', side_effect=self.extract_kit))
        self.prepare_kit = self.enterContext(patch.object(host.kits, 'prepare', side_effect=self.kit_files))
        self.restart = self.enterContext(patch.object(host.kits, 'restart_needed', side_effect=bool))
        self.stop = self.enterContext(patch.object(host.kits, 'stop'))
        self.seed = self.enterContext(patch.object(host.kits, 'seed'))
        self.start = self.enterContext(patch.object(host.kits, 'start'))
        self.standalone = False
        self.enterContext(patch.object(host.manager, 'detect', side_effect=lambda pin: self.standalone))
        self.deactivate = self.enterContext(patch.object(host.manager, 'deactivate', side_effect=self.remove_manager))
        self.restore = self.enterContext(patch.object(host.manager, 'restore', side_effect=self.enable_manager))
        self.socket_path = rooted('/run/nami/daemon.sock')
        self.enterContext(patch.object(Path, 'is_socket', lambda path: path == self.socket_path and path.exists()))
        for path in (host.CONTROL, host.CONFIG, host.SYSTEM / 'multi-user.target.wants', host.ROOTS,
                     host.UJUST.parent, self.socket_path.parent, rooted('/proc/123'), rooted('/usr')):
            path.mkdir(parents=True, exist_ok=True)
        rooted('/usr/local').symlink_to(host.UJUST.parent.parent)
        self.events = []
        self.fail_start = False
        self.unpack_status = 0
        self.catalog = 42
        self.daemon = True
        self.enterContext(patch.dict(os.environ, SUDO_UID='1001', SUDO_GID='1002'))
        self.requisites = None
        self.store = rooted('/nix/store')
        self.runtime = str(self.store / ('a' * 32 + '-nix-2.34.1'))
        self.kit_bytes = b'kit'
        self.kit = digest(self.kit_bytes)
        self.markers = (host.CONTROL / 'payload.sha256', host.CONFIG / 'payload.sha256')
        self.runtime_change = False
        self.binary = host.STATE / 'bin/finite-nix'
        self.configuration = host.CONTROL / 'config/nix.conf'
        self.link = host.STATE / 'kit-current'
        write(self.configuration, 'old configuration')
        write(self.binary, '', 0o755)
        self.binary.write_bytes(b'\xff\0old')
        write(rooted('/proc/cmdline'), 'quiet')
        write(rooted('/var/home/nix/.finite-provider'), 'community')
        write(host.STATE / '.provision.lock', '')
        write(host.CONTROL / 'runtime', self.runtime)
        write(host.CONTROL / 'runtime.json', json.dumps(dict(provider='community', runtime=self.runtime)))
        for marker, mode in zip(self.markers, (0o400, 0o600), strict=True):
            write(marker, self.kit + '\n', mode)
        (host.STATE / 'runtime-bin').symlink_to(self.runtime + '/bin')
        previous = self.store / ('b' * 32 + '-finite-dakota-home-tools')
        host.TOOLS.symlink_to(previous)
        (host.ROOTS / previous.name).symlink_to(previous)
        write(host.SOURCE, json.dumps(dict(rev='6' * 40)))
        write(host.RECEIPT, json.dumps(dict(revision='6' * 40, archiveSha256='6' * 64, tools=str(previous))))
        self.originals = {}
        for name in host.ASSETS:
            if name != host.UNIT:
                write(host.CONFIG / name, 'original ' + name)
                self.originals[name] = digest((host.CONFIG / name).read_bytes())
        self.prepare('7')

    def prepare(self, version):
        self.target = self.store / (version * 32 + '-finite-dakota-home-tools')
        self.imported = str(self.target)
        self.archive = gzip.compress(version.encode())
        source = dict(rev=version * 40, upstreamBranch='release-0.7')
        self.plan = dict(tag='v2026.12.29.1', original='6' * 40, originals=self.originals,
                         assets={name: version + name for name in host.ASSETS}, ujust='ujust ' + version,
                         source=source, archive=digest(self.archive), replace=False,
                         kit=self.kit, nextKit=self.kit, provider='community')
        self.share = self.target / 'share/finite'
        for name in ('foundation-source.json', 'home-manager-template/foundation.json'):
            write(self.share / name, json.dumps(source))
        for program in ('nami', 'seed-nami-catalog', 'foundation', 'finite-configure', 'finite-home-update', 'nh'):
            write(self.target / 'bin' / program, program, 0o755)
        write(self.share / 'nami-catalog/index-vendor-version', version)
        rules = []
        for link, suffix in zip(host.DRIVERS, ('', '-32bit'), strict=True):
            driver = self.store / (version * 32 + '-graphics-drivers' + suffix)
            write(driver / 'lib/dri/swrast_dri.so', version)
            rules.append(f'L+ {link} - - - - {driver}\n')
        write(self.share / 'nix-system-graphics.conf', ''.join(rules))

    def extract_kit(self, args, *, stdin, check):
        self.assertTrue(check)
        self.assertEqual(args[:-1], ['/usr/bin/tar', '--extract', '--gzip', '--same-permissions',
                                    '--no-same-owner', '--file', '-', '--directory'])
        self.assertEqual(stdin.read(), self.kit_bytes)
        self.kit_dir = Path(args[-1]) / 'nix-provisioning'
        self.assertTrue(self.kit_dir.is_relative_to(self.root))
        self.kit_dir.mkdir()

    def kit_files(self, kit, provider):
        self.assertEqual((kit, provider), (self.kit_dir, 'community'))
        if self.plan['nextKit'] == self.kit:
            return {}
        binary, config = kit / 'finite-nix', kit / 'nix.conf'
        binary.write_bytes(b'\xfe\0new')
        config.write_text('new configuration')
        files = {self.binary: (binary, 0o755), self.configuration: (config, 0o600), self.link: 'generation-two'}
        if self.runtime_change:
            runtime = str(self.store / ('c' * 32 + '-nix-2.35.1'))
            write(kit / 'runtime', runtime)
            write(kit / 'runtime.json', json.dumps(dict(runtime=runtime, provider=provider)))
            files.update({host.CONTROL / name: (kit / name, 0o600) for name in ('runtime', 'runtime.json')})
            files[host.STATE / 'runtime-bin'] = runtime + '/bin'
        return files

    def gzip(self, args, *, stdin, stdout):
        self.assertEqual(args, ['/usr/bin/gzip', '-dc'])
        self.assertEqual(stdout, subprocess.PIPE)
        data = stdin.read()
        self.assertEqual(data, self.archive)
        return nullcontext(Mock(stdout=io.BytesIO(gzip.decompress(data)), wait=lambda: self.unpack_status))

    def command(self, args, *, text, timeout, stdin=None, **kwargs):
        if args[0] == '/usr/bin/systemctl':
            return self.service(*args[1:])
        if args[0] == host.TOOLS.resolve() / 'bin/nami':
            self.assertEqual(args[1:], ['status', '--json'])
            self.assertEqual((timeout, stdin), (30, subprocess.DEVNULL))
            self.assertEqual(kwargs, dict(user=1001, group=1002, extra_groups=(), cwd='/',
                                          env={'HOME': '/nonexistent', 'LC_ALL': 'C',
                                               'PATH': '/var/lib/finite-nix/runtime-bin:/usr/bin:/bin'}))
            return json.dumps(dict(daemon=self.daemon, catalog=dict(packages=self.catalog)))
        self.assertEqual(list(args[:5]), [host.STATE / 'bin/finite-nix', 'namespace', '/usr/bin/env',
                                         'NIX_REMOTE=local', (host.CONTROL / 'runtime').read_text().strip() + '/bin/nix-store'])
        if args[5] == '--import':
            self.assertEqual(stdin.read(), gzip.decompress(self.archive))
            return self.imported
        if args[5] == '--query':
            self.assertEqual(args[6:], ('--requisites', self.target))
            return self.requisites if self.requisites is not None else str(self.target)
        self.assertEqual(args[5:], ('--verify-path', str(self.target)))
        self.events.append('verify')
        return ''

    def service(self, action, *args):
        if action == 'show':
            return {'FragmentPath': '', 'MainPID': '123'}[args[1]]
        if action == 'is-enabled':
            return 'enabled'
        if action == 'is-active':
            return ''
        self.assertIn(action, ('daemon-reload', 'stop', 'start'))
        self.events.append(action)
        if action == 'stop':
            self.socket_path.unlink(missing_ok=True)
        if action == 'start':
            tools = host.TOOLS.resolve()
            rules = (tools / 'share/finite/nix-system-graphics.conf').read_text().splitlines()
            for link, rule in zip(host.DRIVERS, rules, strict=True):
                host.write(link, {'link': rule.split()[-1]})
            if self.fail_start:
                self.fail_start = False
                raise subprocess.CalledProcessError(1, 'systemctl')
            host.write(self.root / 'proc/123/exe', {'link': str(tools / 'bin/nami')})
            self.socket_path.touch()
        return ''

    def enable_manager(self, pin):
        self.assertEqual(pin, host.manager.STANDALONE)
        self.standalone = True
        for path in (*host.LINKS, *host.DRIVERS):
            host.write(path, {'link': str(self.store / 'standalone' / path.name)})

    def remove_manager(self, pin):
        self.assertEqual(pin, host.manager.STANDALONE)
        self.standalone = False
        for path in (*host.LINKS, *host.DRIVERS):
            host.write(path, None)

    def invoke(self, operation='apply', *, transaction=None, data=None, stream=None):
        plan = self.plan if operation != 'rollback' else transaction
        if stream is None:
            stream = len(self.kit_bytes).to_bytes(8, 'big') + self.kit_bytes + (self.archive if data is None else data)
        return host.run(operation, plan, io.BytesIO(stream))

    def snapshot(self):
        paths = [host.TOOLS, host.SOURCE, host.RECEIPT, host.UJUST, host.MANAGED, *host.LINKS, *host.DRIVERS,
                 *self.markers, self.configuration, self.link, host.STATE / 'runtime-bin',
                 host.CONTROL / 'runtime', host.CONTROL / 'runtime.json',
                 *(host.CONFIG / name for name in host.ASSETS)]
        return {path: host.snapshot(path) for path in paths} | {self.binary: self.binary.read_bytes()}

    def test_apply_is_idempotent_and_explicit_rollback_restores_the_installation(self):
        before = self.snapshot()
        self.assertEqual(self.invoke('check'), dict(current=False, standalone=False, native=False, dispatcherOnly=False))
        transaction = self.invoke()
        self.assertEqual(self.events, ['verify', 'daemon-reload', 'start'])
        self.assertEqual(host.read(host.BACKUP)['transaction'], transaction['transaction'])
        self.assertEqual(host.read(host.RECEIPT), dict(revision='7' * 40, archiveSha256=digest(self.archive),
                                                      tools=str(self.target)))
        self.assertEqual(host.read(host.SOURCE), self.plan['source'])
        self.assertEqual(host.TOOLS.readlink(), self.target)
        self.assertEqual((host.ROOTS / self.target.name).readlink(), self.target)
        self.assertEqual(host.snapshot(host.UJUST), host.contents(self.plan['ujust'], 0o755))
        self.assertEqual(self.invoke('check'), dict(current=True, standalone=False, native=True, dispatcherOnly=False))
        self.assertEqual(self.invoke(data=b''), {})
        self.unpack.assert_called_once()
        with self.assertRaisesRegex(ValueError, 'transaction changed'):
            self.invoke('rollback', transaction={'transaction': 'newer'})
        self.assertEqual(self.invoke('rollback', transaction=transaction), {'restored': True})
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(host.PENDING.exists())
        self.assertFalse(host.BACKUP.exists())
        with self.assertRaisesRegex(ValueError, 'No Foundation transaction'):
            self.invoke('rollback')

    def test_adopted_release_is_bound_to_original_media_and_restored_on_rollback(self):
        self.plan.update(adoptedFrom='a' * 64, originalArchive='e' * 64)
        with self.assertRaisesRegex(ValueError, 'RC archive'):
            self.invoke()
        self.plan['originalArchive'] = '6' * 64
        self.invoke()
        self.assertEqual(host.read(host.MANAGED)['adoptedFrom'], self.plan['adoptedFrom'])
        self.plan['adoptedFrom'] = 'b' * 64
        with self.assertRaisesRegex(ValueError, 'recorded adoption'):
            self.invoke('check')
        self.invoke('rollback')
        self.assertFalse(host.MANAGED.exists())

    def advance_kit(self, *, runtime_change=False):
        self.runtime_change = runtime_change
        self.kit_bytes = b'new kit'
        self.plan['nextKit'] = digest(self.kit_bytes)

    def test_provisioning_upgrade_binds_both_markers_and_rolls_back_binary_and_text(self):
        before = self.snapshot()
        self.advance_kit()
        transaction = self.invoke()
        current = self.plan['nextKit']
        for marker, mode in zip(self.markers, (0o400, 0o600), strict=True):
            self.assertEqual(host.snapshot(marker), host.contents(current + '\n', mode))
        receipt = host.read(host.MANAGED)
        self.assertEqual((receipt['originalKit'], receipt['activeKit']), (self.kit, current))
        self.assertEqual(self.binary.read_bytes(), b'\xfe\0new')
        self.assertEqual(stat.S_IMODE(self.binary.stat().st_mode), 0o755)
        self.assertEqual(host.snapshot(self.configuration), host.contents('new configuration', 0o600))
        self.assertEqual(self.link.readlink(), Path('generation-two'))
        self.stop.assert_called_once_with('community')
        self.start.assert_called_once_with('community')
        self.seed.assert_not_called()
        self.assertTrue(self.invoke('check')['current'])
        self.assertEqual(self.invoke(stream=b''), {})
        self.tar.assert_called_once()
        self.invoke('rollback', transaction=transaction)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(self.invoke('check')['current'])

    def test_runtime_change_seeds_once_even_when_foundation_is_already_current(self):
        self.invoke()
        self.seed.assert_not_called()
        before = self.snapshot()
        self.advance_kit(runtime_change=True)
        state = self.invoke('check')
        self.assertFalse(state['current'] or state['dispatcherOnly'])
        self.invoke()
        self.seed.assert_called_once_with(self.kit_dir, 'community')
        runtime = host.read(host.CONTROL / 'runtime.json')['runtime']
        self.assertNotEqual(runtime, self.runtime)
        self.assertEqual((host.STATE / 'runtime-bin').readlink(), Path(runtime) / 'bin')
        self.assertTrue(self.invoke('check')['current'])
        self.invoke('rollback')
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.seed.call_count, 1)

    def test_failed_service_verification_restores_runtime_and_both_kit_markers(self):
        before = self.snapshot()
        self.advance_kit(runtime_change=True)
        self.catalog = 0
        with self.assertRaisesRegex(ValueError, 'catalog is unavailable'):
            self.invoke()
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(host.PENDING.exists())
        self.seed.assert_called_once_with(self.kit_dir, 'community')
        self.assertEqual(self.start.call_count, 2)
        self.assertEqual(self.stop.call_count, 2)

    def test_tampered_or_truncated_kit_never_reaches_extract_or_import(self):
        before = self.snapshot()
        for stream in (b'', b'bad', bytes(8), (3).to_bytes(8, 'big') + b'for' + self.archive,
                       (3).to_bytes(8, 'big') + b'ki', (1024**3 + 1).to_bytes(8, 'big')):
            with self.subTest(size=len(stream)), self.assertRaises(ValueError):
                self.invoke(stream=stream)
        self.tar.assert_not_called()
        self.prepare_kit.assert_not_called()
        self.unpack.assert_not_called()
        self.stop.assert_not_called()
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(host.PENDING.exists())

    def test_native_refresh_restarts_previous_service_on_failure(self):
        self.invoke()
        previous = self.snapshot()
        self.prepare('8')
        self.events.clear()
        self.fail_start = True
        with self.assertRaises(subprocess.CalledProcessError):
            self.invoke()
        self.assertEqual(self.events, ['verify', 'stop', 'daemon-reload', 'start', 'stop', 'daemon-reload', 'start'])
        self.assertEqual(self.snapshot(), previous)
        self.assertFalse(host.PENDING.exists())
        self.assertFalse(self.invoke('check')['current'])
        self.invoke()
        self.assertEqual(host.UJUST.read_text(), self.plan['ujust'])
        self.assertTrue(self.invoke('check')['current'])
        self.invoke('rollback')
        self.assertEqual(self.snapshot(), previous)

    def test_native_install_gets_ujust_without_an_iso_or_service_restart(self):
        self.invoke()
        # Simulate release-0.7 media with native Nami, before ujust was shipped.
        host.UJUST.unlink()
        host.UJUST.parent.rmdir()
        host.MANAGED.unlink()
        host.BACKUP.unlink()
        self.plan.update(original=self.plan['source']['rev'], originals=host.hashes(host.managed_files(self.plan)))
        self.events.clear()
        self.unpack.reset_mock()
        before = self.snapshot()
        self.assertTrue(self.invoke('check')['dispatcherOnly'])
        self.invoke(stream=b'')
        self.assertTrue(self.invoke('check')['current'])
        self.assertEqual(host.snapshot(host.UJUST), host.contents(self.plan['ujust'], 0o755))
        self.invoke('rollback')
        self.assertEqual(self.snapshot(), before)
        self.unpack.assert_not_called()
        self.assertFalse(self.events)

    def test_existing_ujust_must_be_known_and_local_edits_are_preserved(self):
        write(host.UJUST, self.plan['ujust'], 0o755)
        self.invoke()
        self.plan['ujust'] = 'next release'
        self.events.clear()
        self.invoke(stream=b'')
        self.assertEqual(host.UJUST.read_text(), 'next release')
        self.assertFalse(self.events)
        write(host.UJUST, 'local change', 0o755)
        with self.assertRaisesRegex(ValueError, 'modified Finite ujust'):
            self.invoke()
        self.assertEqual(host.UJUST.read_text(), 'local change')

    def test_standalone_requires_consent_and_can_recover_after_start_failure(self):
        self.enable_manager(host.manager.STANDALONE)
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, 'explicit consent'):
            self.invoke()
        self.deactivate.assert_not_called()
        self.unpack.assert_not_called()
        self.plan['replace'] = True
        self.fail_start = True
        with self.assertRaises(subprocess.CalledProcessError):
            self.invoke()
        self.restore.assert_called_once_with(host.manager.STANDALONE)
        self.assertEqual(self.snapshot(), before)
        self.invoke()
        self.assertEqual(self.invoke('check'), dict(current=True, standalone=False, native=True, dispatcherOnly=False))
        self.invoke('rollback')
        self.assertTrue(self.standalone)
        self.assertEqual(self.snapshot(), before)

    def test_interrupted_rollback_blocks_mutation_and_rejects_drift(self):
        before = self.snapshot()
        self.invoke()
        original_write = host.write

        def interrupt(path, item):
            if path == host.TOOLS:
                raise OSError('interrupted')
            original_write(path, item)

        with patch.object(host, 'write', side_effect=interrupt), self.assertRaisesRegex(OSError, 'interrupted'):
            self.invoke('rollback')
        self.assertTrue(host.PENDING.exists())
        for operation in ('check', 'apply'):
            with self.assertRaisesRegex(ValueError, 'Interrupted Foundation'):
                self.invoke(operation)
        write(host.UJUST, 'local change')
        with self.assertRaisesRegex(ValueError, 'modified path'):
            self.invoke('rollback')
        self.assertEqual(host.UJUST.read_text(), 'local change')
        host.UJUST.unlink()
        self.invoke('rollback')
        self.assertEqual(self.snapshot(), before)

    def test_export_and_store_must_verify_before_mutation(self):
        before = self.snapshot()
        for data in (b'', self.archive + b'changed'):
            with self.assertRaisesRegex(ValueError, 'export changed'):
                self.invoke(data=data)
        self.unpack.assert_not_called()
        for key, value, reason in [('unpack_status', 1, 'Damaged'),
                                   ('imported', str(self.target) + '\n' + str(self.target), 'ambiguous'),
                                   ('imported', str(self.target) + '-other', 'Missing'),
                                   ('requisites', '', 'Incomplete')]:
            with self.subTest(reason=reason), patch.object(self, key, value), self.assertRaisesRegex(ValueError, reason):
                self.invoke()
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(host.PENDING.exists())
        self.assertFalse(self.events)

    def test_gc_root_collision_and_ownership_changes_abort_before_activation(self):
        gc_root = host.ROOTS / self.target.name
        gc_root.symlink_to(host.TOOLS.readlink())
        with self.assertRaisesRegex(ValueError, 'Unexpected Foundation GC root'):
            self.invoke()
        self.assertEqual(gc_root.readlink(), host.TOOLS.readlink())
        gc_root.unlink()
        with (patch.object(host.manager, 'detect', side_effect=[False, True]),
              self.assertRaisesRegex(ValueError, 'ownership changed')):
            self.invoke()
        self.assertFalse(host.PENDING.exists())
        self.assertEqual(self.events, ['verify'])
        self.deactivate.assert_not_called()

    def test_refuse_live_media_concurrent_provisioning_and_redirected_bin(self):
        cmdline = self.root / 'proc/cmdline'
        write(cmdline, 'quiet dakota.live')
        with self.assertRaisesRegex(ValueError, 'provisioned Finite host'):
            self.invoke()
        write(cmdline, 'quiet')
        with (host.STATE / '.provision.lock').open('rb') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with self.assertRaises(BlockingIOError):
                self.invoke()
        host.UJUST.parent.rmdir()
        host.UJUST.parent.symlink_to(host.CONFIG)
        with self.assertRaisesRegex(ValueError, 'Unsafe Finite path'):
            self.invoke()
        self.unpack.assert_not_called()

    def test_incomplete_or_mismatched_payload_never_replaces_live_files(self):
        before = self.snapshot()
        for path, text in [(self.share / 'foundation-source.json', '{}'),
                           (self.share / 'home-manager-template/foundation.json', '{}'),
                           (self.share / 'nami-catalog/index-vendor-version', ''),
                           (self.share / 'nix-system-graphics.conf', 'L+ unexpected-rule\n'),
                           (self.target / 'bin/nami', 'not executable')]:
            saved = host.snapshot(path)
            write(path, text)
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.invoke()
            host.write(path, saved)
        self.assertEqual(self.snapshot(), before)
        self.assertNotIn('start', self.events)

    def test_health_check_requires_a_non_root_daemon_client(self):
        before = self.snapshot()
        for key in ('SUDO_UID', 'SUDO_GID'):
            for invalid in ('0', '', 'root'):
                with self.subTest(key=key, invalid=invalid), patch.dict(os.environ, {key: invalid}):
                    with self.assertRaisesRegex(ValueError, 'ordinary user'):
                        self.invoke()
                    self.assertEqual(self.snapshot(), before)
        self.daemon = False
        with self.assertRaisesRegex(ValueError, 'not using the daemon'):
            self.invoke()
        self.assertEqual(self.snapshot(), before)

    def test_health_check_requires_a_populated_catalog_and_live_graphics_links(self):
        before = self.snapshot()
        self.catalog = 0
        with self.assertRaisesRegex(ValueError, 'catalog is unavailable'):
            self.invoke()
        self.assertEqual(self.snapshot(), before)
        self.catalog = 42
        self.invoke()
        host.DRIVERS[1].unlink()
        with self.assertRaisesRegex(ValueError, 'graphics drivers'):
            self.invoke('check')

    def test_reject_changed_receipts_unsafe_files_and_local_overrides(self):
        for path, text in [(host.CONTROL / 'payload.sha256', 'other'),
                           (host.CONFIG / 'payload.sha256', 'other'),
                           (host.CONTROL / 'runtime', self.runtime + '-other'),
                           (host.SOURCE, '{"rev":"other"}'), (host.CONFIG / 'finite-home-command', 'edited'),
                           (host.SYSTEM / (host.UNIT + '.d'), 'local'),
                           (host.UJUST, 'my existing ujust')]:
            old = host.snapshot(path)
            host.write(path, host.contents(text, 0o644))
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.invoke()
            self.assertEqual(path.read_text(), text)
            host.write(path, old)
        host.SOURCE.chmod(0o666)
        with self.assertRaisesRegex(ValueError, 'Unsafe Finite path'):
            self.invoke()
        host.SOURCE.chmod(0o644)
        (host.CONTROL / 'alias').hardlink_to(host.SOURCE)
        with self.assertRaisesRegex(ValueError, 'Unsafe Finite path'):
            self.invoke()
        self.unpack.assert_not_called()
        self.assertFalse(self.events)


if __name__ == '__main__':
    unittest.main()
