"""Hermetic approval, path, privilege, publication and rollback checks."""
import contextlib
import grp
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import types
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / 'files/system/usr/libexec/finite/password-manager-setup'
LOADER = importlib.machinery.SourceFileLoader('password_manager_setup', str(SOURCE))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
setup = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(setup)


class SetupTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.store = self.base / 'store'
        self.store.mkdir()
        self.state = self.base / 'state/1password'
        self.package = self.store / ('a' * 32 + '-1password-wrapped')
        self.helper_root = self.store / ('b' * 32 + '-1password')
        self.wrapper_root = self.store / ('c' * 32 + '-browser-security-wrapper')
        self.generation = self.store / ('d' * 32 + '-home-manager-generation')
        self.helper = self.helper_root / 'share/1password/1Password-BrowserSupport'
        self.wrapper = self.wrapper_root / 'bin/1Password-BrowserSupport'
        self.helper.parent.mkdir(parents=True)
        self.helper.write_bytes(b'\x7fELF reviewed vendor helper\n')
        self.helper.chmod(0o555)
        self.package.mkdir()
        (self.package / 'share').symlink_to(self.helper_root / 'share')
        self.wrapper.parent.mkdir(parents=True)
        self.selected_target = str(self.package / 'share/1password/1Password-BrowserSupport')
        self.wrapper.write_bytes(b'\x7fELF static security wrapper\0' + self.selected_target.encode() + b'\0')
        self.wrapper.chmod(0o555)
        self.generation.mkdir()
        self.requirement_path = self.generation / 'foundation-password-managers.json'
        self.value = {
            'schema': 1, 'manager': '1password', 'package': str(self.package),
            'helper': str(self.helper), 'helperSha256': self.digest(self.helper),
            'wrapper': str(self.wrapper), 'wrapperSha256': self.digest(self.wrapper),
            'hostPath': str(self.state / self.wrapper_root.name / '1Password-BrowserSupport'),
        }
        self.write_requirement(self.value)
        self.calls = []
        self.fail = None
        self.extra_roots = ''
        self.referrers = ''
        self.group_exists = True
        self.group_gid = 1001
        self.group_members = []
        self.installer = self.make_installer()
        # Never change ownership or set special bits in the test host. Keep
        # ordinary permissions, file types, and the caller's UID real.
        self.groups = {}
        self.special_modes = {}
        self.real_stat, self.real_lstat, self.real_fstat = os.stat, os.lstat, os.fstat
        self.real_chmod, self.real_fchmod = os.chmod, os.fchmod
        for name, replacement in (
                ('stat', lambda *a, **kw: self.mode_info(self.real_stat(*a, **kw))),
                ('lstat', lambda *a, **kw: self.mode_info(self.real_lstat(*a, **kw))),
                ('fstat', lambda *a, **kw: self.mode_info(self.real_fstat(*a, **kw))),
                ('chmod', self.chmod), ('fchmod', self.fchmod), ('fchown', self.fchown)):
            mock = patch.object(os, name, replacement)
            mock.start()
            self.addCleanup(mock.stop)

    def make_installer(self, *, dakota=False):
        return setup.Installer(store_root=self.store, state_root=self.state,
            state_anchor=self.base, trusted_uid=os.getuid(), effective_uid=lambda: 0,
            run=self.run_command, group_lookup=self.group_lookup, dakota=dakota)

    def use_dakota(self):
        self.installer = self.make_installer(dakota=True)
        self.reverse_group = self.enterContext(patch.object(grp, 'getgrgid',
            return_value=types.SimpleNamespace(gr_name='onepassword')))
        self.group_entries = self.enterContext(patch.object(grp, 'getgrall', return_value=[]))
        self.users = self.enterContext(patch.object(setup.pwd, 'getpwall',
            return_value=[types.SimpleNamespace(pw_gid=1000)]))
        self.mount = self.enterContext(patch.object(os, 'statvfs',
            return_value=types.SimpleNamespace(f_flag=0)))
        self.enforce = self.base / 'enforce'
        self.lsm = self.base / 'lsm'
        self.current = self.base / 'current'
        self.lsm.write_text('capability,landlock,selinux,bpf\n')
        self.current.write_bytes(b'kernel\0\n')
        paths = {'/sys/fs/selinux/enforce': self.enforce, '/sys/kernel/security/lsm': self.lsm,
                 '/proc/self/attr/current': self.current}
        self.enterContext(patch.object(setup, 'Path', lambda path: paths.get(path, Path(path))))

    def mode_info(self, info):
        key = info.st_dev, info.st_ino
        if key not in self.special_modes and key not in self.groups:
            return info
        fields = list(info)
        if key in self.special_modes:
            fields[stat.ST_MODE] = (info.st_mode & ~0o7000) | self.special_modes[key]
        fields[stat.ST_GID] = self.groups.get(key, info.st_gid)
        return os.stat_result(fields)

    def fchown(self, fd, uid, gid):
        self.assertEqual((uid, gid), (os.getuid(), self.group_gid))
        info = self.real_fstat(fd)
        self.groups[info.st_dev, info.st_ino] = gid

    def chmod(self, path, mode, **kwargs):
        self.real_chmod(path, mode & ~0o7000, **kwargs)
        info = self.real_stat(path, **kwargs)
        self.special_modes[info.st_dev, info.st_ino] = mode & 0o7000

    def fchmod(self, fd, mode):
        self.real_fchmod(fd, mode & ~0o7000)
        info = self.real_fstat(fd)
        self.special_modes[info.st_dev, info.st_ino] = mode & 0o7000

    @staticmethod
    def digest(path):
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def write_requirement(self, value):
        self.requirement_path.write_text(json.dumps(value))

    def read_requirement(self):
        return self.installer.requirement(str(self.requirement_path))

    def group_lookup(self, name):
        self.assertEqual(name, 'onepassword')
        if not self.group_exists:
            raise KeyError(name)
        return types.SimpleNamespace(gr_gid=self.group_gid, gr_mem=self.group_members)

    def run_command(self, command, **kwargs):
        self.calls.append(command)
        self.assertEqual(kwargs['env'], {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin',
            'HOME': '/root', 'LANG': 'C', 'LC_ALL': 'C'})
        self.assertTrue(kwargs['check'])
        self.assertEqual(kwargs['timeout'], 60)
        self.assertEqual(kwargs['cwd'], '/')
        if self.installer.dakota:
            nix_store = '/var/lib/finite-nix/bin/nix-store'
            groupadd = ['/usr/bin/groupadd', '-K', 'GID_MIN=1001', 'onepassword']
        else:
            nix_store = '/nix/var/nix/profiles/default/bin/nix-store'
            groupadd = ['/usr/sbin/groupadd', 'onepassword']
        self.assertIn(command[0], (nix_store, setup.RESTORECON, groupadd[0]))
        if self.fail and self.fail(command):
            raise subprocess.CalledProcessError(9, command)
        output = ''
        if command[0] == groupadd[0]:
            self.assertEqual(command, groupadd)
            self.group_exists = True
        elif '--add-root' in command:
            self.assertEqual(command[3:5], ['--indirect', '--realise'])
            Path(command[2]).symlink_to(command[-1])
            output = command[-1] + '\n'
        elif '--referrers-closure' in command:
            output = self.referrers
        elif '--roots' in command:
            roots = self.state / '.roots' / self.wrapper_root.name
            output = ''.join(str(roots / key) + ' -> ' + str(source) + '\n'
                for key, source in self.installer.root_sources(self.value).items()
                if str(source) == command[-1]) + self.extra_roots
        return subprocess.CompletedProcess(command, 0, output)

    def install(self, value=None, **changes):
        value = value or self.read_requirement()
        approvals = {'approve_package': value['package'],
                     'approve_helper_sha256': value['helperSha256'],
                     'approve_wrapper_sha256': value['wrapperSha256']}
        approvals.update(changes)
        return self.installer.install(value, **approvals)

    def test_install_is_explicit_idempotent_and_never_executes_artifacts(self):
        requirement = self.read_requirement()
        self.assertTrue(self.install(requirement)['installed'])
        destination = Path(requirement['hostPath'])
        self.assertEqual(destination.read_bytes(), self.wrapper.read_bytes())
        info = destination.stat()
        self.assertEqual(stat.S_IMODE(info.st_mode), 0o2755)
        self.assertEqual(info.st_uid, os.getuid())
        self.assertEqual(info.st_gid, self.group_gid)
        self.assertFalse(info.st_mode & stat.S_ISUID)
        self.assertEqual(stat.S_IMODE(self.real_stat(destination).st_mode), 0o755)
        self.assertTrue(self.installer.status(requirement)['installed'])
        before = list(self.calls)
        self.assertTrue(self.install(requirement)['installed'])
        self.assertEqual(self.calls, before)
        self.assertEqual(sum('--add-root' in command for command in self.calls), 3)
        self.assertEqual(self.calls[-1], [setup.RESTORECON, '-RF', str(destination.parent)])

    def test_cli_selects_dakota_only_from_immutable_finite_identity(self):
        release = self.base / 'os-release'
        for contents, expected in ((None, False), ('IMAGE_ID="dakota"\nIMAGE_NAME="bluefin"', False),
                ('IMAGE_ID="classic"\nIMAGE_NAME="finite"', False),
                ('NAME=Finite\nIMAGE_NAME="finite"\nIMAGE_ID="dakota"\n', True)):
            with self.subTest(contents=contents), patch.object(setup, 'Path', return_value=release) as path, \
                    patch.dict(os.environ, IMAGE_NAME='finite', IMAGE_ID='dakota'), \
                    patch.object(setup, 'Installer') as installer, patch.object(os, 'umask') as mask, \
                    contextlib.redirect_stdout(io.StringIO()):
                if contents is not None:
                    release.write_text(contents)
                installer.return_value.install.return_value = {'installed': True}
                self.assertEqual(setup.main(['install', '--requirement', str(self.requirement_path),
                    '--approve-package', str(self.package), '--approve-helper-sha256', self.value['helperSha256'],
                    '--approve-wrapper-sha256', self.value['wrapperSha256']]), 0)
                path.assert_called_once_with('/usr/lib/os-release')
                installer.assert_called_once_with(dakota=expected)
                mask.assert_called_once_with(0o022)

    def test_stock_dakota_uses_native_store_and_initial_kernel_sid_without_policy(self):
        self.use_dakota()
        self.group_exists = False
        self.assertTrue(self.install()['installed'])
        self.assertEqual(self.calls[0], ['/usr/bin/groupadd', '-K', 'GID_MIN=1001', 'onepassword'])
        self.reverse_group.assert_called_with(1001)
        self.assertEqual(Path(self.value['hostPath']).stat().st_gid, 1001)
        self.assertFalse(self.installer.remove(self.value,
            approve_wrapper_sha256=self.value['wrapperSha256'])['installed'])
        self.assertEqual(sum('--add-root' in command for command in self.calls), 3)
        self.assertEqual(sum('--query' in command for command in self.calls), 6)
        self.assertTrue(all(command[0] == '/var/lib/finite-nix/bin/nix-store' for command in self.calls[1:]))

    def test_dakota_rejects_unsafe_new_groups_aliases_and_user_memberships(self):
        self.use_dakota()
        self.group_exists = False
        self.group_gid = 1000
        with self.assertRaisesRegex(setup.SetupError, 'larger than 1000'):
            self.install()
        self.group_gid = 1001
        for alias, members, primary in [('staff', [], 1000), ('onepassword', ['user'], 1000),
                                         ('onepassword', [], 1001)]:
            with self.subTest(alias=alias, members=members, primary=primary):
                self.reverse_group.return_value.gr_name = alias
                self.group_members = members
                self.users.return_value = [types.SimpleNamespace(pw_gid=primary)]
                with self.assertRaisesRegex(setup.SetupError, 'dedicated'):
                    self.install()
        self.users.return_value = []
        self.group_entries.return_value = [types.SimpleNamespace(gr_gid=1001, gr_name='alias')]
        with self.assertRaisesRegex(setup.SetupError, 'dedicated'):
            self.install()
        self.assertEqual(self.calls, [['/usr/bin/groupadd', '-K', 'GID_MIN=1001', 'onepassword']])
        self.assertFalse((self.state / '.roots').exists())

    def test_dakota_rejects_nosuid_or_noexec_before_install_and_on_status(self):
        self.use_dakota()
        self.group_exists = False
        for installed in (False, True):
            if installed:
                self.mount.return_value.f_flag = 0
                self.install()
            before = list(self.calls)
            for flag in (os.ST_NOSUID, os.ST_NOEXEC):
                with self.subTest(installed=installed, flag=flag):
                    self.mount.return_value.f_flag = flag
                    with self.assertRaisesRegex(setup.SetupError, 'supports setgid'):
                        self.install()
                    self.mount.assert_called_with(Path(self.value['hostPath']) if installed else self.state)
                    self.assertEqual(self.calls, before)

    def test_dakota_rolls_back_on_failed_relabel_or_unknown_policy(self):
        self.use_dakota()
        self.fail = lambda command: command[0] == setup.RESTORECON
        version = Path(self.value['hostPath']).parent
        for policy in ('enforce-file', 'non-kernel-context', 'unreadable-context'):
            with self.subTest(policy=policy):
                if policy == 'enforce-file':
                    self.enforce.write_text('0')
                elif policy == 'non-kernel-context':
                    self.enforce.unlink()
                    self.current.write_bytes(b'system_u:system_r:kernel_t:s0\0')
                else:
                    self.current.unlink()
                if policy == 'unreadable-context':
                    with self.assertRaises(FileNotFoundError):
                        self.install()
                else:
                    with self.assertRaises(subprocess.CalledProcessError):
                        self.install()
                    self.assertEqual(self.calls[-1], [setup.RESTORECON, '-RF', str(version)])
                self.assertFalse(version.exists())
                self.assertFalse((self.state / '.roots' / version.name).exists())
                self.assertEqual(list(self.state.glob('.install-*')), [])

    def test_read_only_inspect_and_missing_status_do_not_create_state(self):
        requirement = self.read_requirement()
        with self.installer.sources(requirement):
            pass
        self.assertFalse(self.installer.status(requirement)['installed'])
        self.assertFalse(self.state.exists())
        self.assertEqual(self.calls, [])

    def test_top_level_store_json_output_is_a_valid_requirement(self):
        path = self.store / ('f' * 32 + '-foundation-password-managers.json')
        path.write_text(json.dumps(self.value))
        path.chmod(0o444)
        requirement = self.installer.requirement(str(path))
        self.assertEqual(requirement, self.value)
        with self.installer.sources(requirement):
            pass
        self.assertFalse(self.state.exists())
        self.assertEqual(self.calls, [])

    def test_cli_requires_all_literal_approvals(self):
        for omitted in ('--approve-package', '--approve-helper-sha256', '--approve-wrapper-sha256'):
            args = ['install', '--requirement', str(self.requirement_path)]
            for flag, value in [('--approve-package', str(self.package)),
                                ('--approve-helper-sha256', self.value['helperSha256']),
                                ('--approve-wrapper-sha256', self.value['wrapperSha256'])]:
                if flag != omitted:
                    args.extend((flag, value))
            with self.subTest(omitted=omitted), contextlib.redirect_stderr(io.StringIO()), \
                    self.assertRaises(SystemExit) as error:
                setup.main(args)
            self.assertEqual(error.exception.code, 2)
        self.assertFalse(self.state.exists())

    def test_nonroot_or_mismatched_approvals_cannot_install(self):
        for changes in ({'approve_package': str(self.helper_root)},
                        {'approve_helper_sha256': '0' * 64},
                        {'approve_wrapper_sha256': '0' * 64}):
            with self.subTest(changes=changes), self.assertRaises(setup.SetupError):
                self.install(**changes)
            self.assertFalse(self.state.exists())
        self.installer.effective_uid = lambda: 1000
        with self.assertRaisesRegex(setup.SetupError, 'Administrator'):
            self.install()
        self.assertEqual(self.calls, [])

    def test_requirement_rejects_hostile_json_and_noncanonical_paths(self):
        cases = [{'schema': True}, {'schema': 2}, {'manager': 'arbitrary'}, {'extra': 'field'},
                 {'helperSha256': 'bad'}, {'wrapperSha256': 42},
                 {'helper': str(self.base / 'external')},
                 {'package': str(self.store) + '/a/../' + self.package.name},
                 {'hostPath': str(self.base / 'escape')},
                 {'wrapper': str(self.wrapper.parent / 'different-command')}]
        for changes in cases:
            with self.subTest(changes=changes):
                self.write_requirement({**self.value, **changes})
                with self.assertRaises((setup.SetupError, OSError)):
                    self.read_requirement()
        self.requirement_path.write_text('{"schema":1,"schema":1}')
        with self.assertRaisesRegex(setup.SetupError, 'Duplicate'):
            self.read_requirement()
        self.requirement_path.write_text('x' * (setup.MAX_JSON + 1))
        with self.assertRaisesRegex(setup.SetupError, 'size limit'):
            self.read_requirement()
        self.assertFalse(self.state.exists())

    def test_requires_immutable_requirement_and_no_writable_artifact_parent(self):
        self.requirement_path.chmod(0o666)
        with self.assertRaisesRegex(setup.SetupError, 'writable'):
            self.read_requirement()
        self.requirement_path.chmod(0o644)
        self.helper.parent.chmod(0o775)
        with self.assertRaisesRegex(setup.SetupError, 'writable'):
            self.read_requirement()
        self.helper.parent.chmod(0o755)
        self.wrapper.chmod(0o777)
        with self.assertRaisesRegex(setup.SetupError, 'writable'):
            self.read_requirement()

    def test_wrong_owner_or_symlinked_requirement_is_rejected(self):
        with patch.object(self.installer, 'uid', os.getuid() + 1):
            with self.assertRaisesRegex(setup.SetupError, 'ownership'):
                self.read_requirement()
        alternate = self.requirement_path.with_name('actual.json')
        self.requirement_path.rename(alternate)
        self.requirement_path.symlink_to(alternate)
        with self.assertRaisesRegex(setup.SetupError, 'file type'):
            self.read_requirement()

    def test_selected_package_symlink_must_resolve_to_approved_store_helper(self):
        self.assertEqual(self.read_requirement()['helper'], str(self.helper))
        (self.package / 'share').unlink()
        (self.package / 'share').symlink_to(self.base / 'mutable')
        with self.assertRaisesRegex(setup.SetupError, 'escapes'):
            self.read_requirement()

    def test_missing_helper_and_artifact_leaf_symlinks_are_rejected(self):
        saved = self.helper.read_bytes()
        self.helper.unlink()
        with self.assertRaises(FileNotFoundError):
            self.read_requirement()
        self.helper.write_bytes(saved)
        self.helper.chmod(0o555)
        self.wrapper.unlink()
        self.wrapper.symlink_to(self.helper)
        with self.assertRaisesRegex(setup.SetupError, 'file type'):
            self.read_requirement()

    def test_helper_hash_wrapper_hash_and_fixed_target_are_required(self):
        for key in ('helperSha256', 'wrapperSha256'):
            with self.subTest(key=key):
                value = {**self.value, key: '0' * 64}
                self.write_requirement(value)
                with self.assertRaisesRegex(setup.SetupError, 'hash differs'):
                    self.install()
                self.assertFalse(self.state.exists())
        self.wrapper.chmod(0o755)
        self.wrapper.write_bytes(b'\x7fELF points to /arbitrary/command\0')
        self.value['wrapperSha256'] = self.digest(self.wrapper)
        self.write_requirement(self.value)
        with self.assertRaisesRegex(setup.SetupError, 'fixed helper target'):
            self.install()

    def test_raw_helper_target_is_also_valid_and_shell_wrappers_are_not(self):
        self.wrapper.chmod(0o755)
        self.wrapper.write_bytes(b'\x7fELF native wrapper\0' + str(self.helper).encode() + b'\0')
        self.value['wrapperSha256'] = self.digest(self.wrapper)
        self.write_requirement(self.value)
        with self.installer.sources(self.read_requirement()):
            pass
        self.wrapper.write_text('#!/bin/sh\nexec /arbitrary/command\n')
        self.value['wrapperSha256'] = self.digest(self.wrapper)
        self.write_requirement(self.value)
        with self.assertRaisesRegex(setup.SetupError, 'native ELF'):
            self.install()

    def test_failed_root_creation_or_labeling_never_leaves_a_published_install(self):
        for failure in ('roots', 'label'):
            with self.subTest(failure=failure):
                self.fail = lambda command: (failure == 'label' and command[0] == setup.RESTORECON) or (
                    failure == 'roots' and '--add-root' in command and command[2].endswith('/helper'))
                with self.assertRaises(subprocess.CalledProcessError):
                    self.install()
                self.assertFalse(Path(self.value['hostPath']).parent.exists())
                self.assertFalse((self.state / '.roots' / self.wrapper_root.name).exists())
                self.assertEqual(list(self.state.glob('.install-*')), [])

    def test_existing_unreceipted_root_is_preserved(self):
        roots = self.state / '.roots' / self.wrapper_root.name
        self.installer.directory(roots)
        root = roots / 'package'
        root.write_text('unrecognized administrator file')
        with self.assertRaisesRegex(setup.SetupError, 'Unreceipted'):
            self.install()
        self.assertEqual(root.read_text(), 'unrecognized administrator file')

    def test_failed_or_lost_special_mode_never_leaves_a_published_install(self):
        for failure in ('denied', 'lost'):
            with self.subTest(failure=failure):
                def set_mode(fd, mode):
                    if mode & 0o7000:
                        if failure == 'denied':
                            raise PermissionError('special mode denied')
                        mode &= ~0o7000
                    self.fchmod(fd, mode)
                with patch.object(os, 'fchmod', set_mode):
                    expected = PermissionError if failure == 'denied' else setup.SetupError
                    with self.assertRaisesRegex(expected, 'special mode denied|permissions'):
                        self.install()
                self.assertFalse(Path(self.value['hostPath']).parent.exists())
                self.assertFalse((self.state / '.roots' / self.wrapper_root.name).exists())
                self.assertEqual(list(self.state.glob('.install-*')), [])

    def test_mutable_or_symlinked_state_parents_are_rejected(self):
        parent = self.state.parent
        parent.mkdir()
        parent.chmod(0o777)
        with self.assertRaisesRegex(setup.SetupError, 'writable'):
            self.install()
        parent.chmod(0o755)
        parent.rmdir()
        other = self.base / 'other'
        other.mkdir()
        parent.symlink_to(other)
        with self.assertRaisesRegex(setup.SetupError, 'file type'):
            self.install()

    def test_artifact_change_during_root_creation_aborts_publication(self):
        normal = self.run_command
        def change(command, **kwargs):
            result = normal(command, **kwargs)
            if '--add-root' in command and command[2].endswith('/wrapper'):
                self.helper.chmod(0o755)
                self.helper.write_bytes(b'\x7fELF changed after approval')
            return result
        self.installer.run = change
        with self.assertRaisesRegex(setup.SetupError, 'content changed'):
            self.install()
        self.assertFalse(Path(self.value['hostPath']).parent.exists())

    def test_status_checks_receipt_hash_permissions_and_roots(self):
        self.install()
        destination = Path(self.value['hostPath'])
        for mode in (0o755, 0o4755, 0o6755, 0o2750, 0o2775):
            with self.subTest(mode=oct(mode)):
                destination.chmod(mode)
                with self.assertRaisesRegex(setup.SetupError, 'permissions|writable'):
                    self.installer.status(self.value)
        destination.chmod(0o2755)
        self.group_gid += 1
        with self.assertRaisesRegex(setup.SetupError, 'permissions or group'):
            self.installer.status(self.value)
        self.group_gid -= 1
        receipt = destination.parent / 'receipt.json'
        receipt.write_text('{}')
        with self.assertRaisesRegex(setup.SetupError, 'receipt'):
            self.installer.status(self.value)
        receipt.write_text(json.dumps(self.value))
        root = self.state / '.roots' / self.wrapper_root.name / 'helper'
        root.unlink()
        with self.assertRaisesRegex(setup.SetupError, 'closure root'):
            self.installer.status(self.value)

    def test_existing_identity_group_is_used_and_missing_group_created_without_members(self):
        self.group_exists = False
        self.install()
        self.assertEqual(self.calls.count([setup.GROUPADD, 'onepassword']), 1)
        self.assertFalse(any('usermod' in command or 'gpasswd' in command for command in self.calls))

    def test_identity_group_requires_gid_larger_than_1000(self):
        with patch.object(setup, 'MIN_GID', 1000):
            for gid in (0, 946, 1000):
                with self.subTest(gid=gid):
                    self.group_gid = gid
                    with self.assertRaisesRegex(setup.SetupError, 'larger than 1000'):
                        self.installer.group()
            self.group_gid = 1001
            self.assertEqual(self.installer.group(), 1001)
        self.assertEqual(self.calls, [])

    def test_new_identity_group_is_validated_after_creation(self):
        self.group_exists = False
        self.group_gid = 946
        with patch.object(setup, 'MIN_GID', 1000):
            with self.assertRaisesRegex(setup.SetupError, 'larger than 1000'):
                self.installer.group()
        self.assertEqual(self.calls, [[setup.GROUPADD, 'onepassword']])
        self.assertFalse(self.state.exists())

    def test_status_and_idempotent_install_reject_invalid_existing_group(self):
        self.install()
        before = list(self.calls)
        with patch.object(setup, 'MIN_GID', 1000):
            for gid in (946, 1000):
                with self.subTest(gid=gid):
                    self.group_gid = gid
                    with self.assertRaisesRegex(setup.SetupError, 'larger than 1000'):
                        self.installer.status(self.value)
                    with self.assertRaisesRegex(setup.SetupError, 'larger than 1000'):
                        self.install()
        self.assertEqual(self.calls, before)

    def test_removal_preserves_external_roots_and_generation_rollback(self):
        self.install()
        destination = Path(self.value['hostPath'])
        self.referrers = str(self.generation) + '\n'
        with self.assertRaisesRegex(setup.SetupError, 'Home Manager generation'):
            self.installer.remove(self.value, approve_wrapper_sha256=self.value['wrapperSha256'])
        self.referrers = ''
        self.extra_roots = '/unrelated/administrator/gc-root -> /nix/store/object\n'
        with self.assertRaisesRegex(setup.SetupError, 'external GC root'):
            self.installer.remove(self.value, approve_wrapper_sha256=self.value['wrapperSha256'])
        self.assertTrue(destination.exists())
        self.extra_roots = ''
        with self.assertRaisesRegex(setup.SetupError, 'literal approval'):
            self.installer.remove(self.value, approve_wrapper_sha256='0' * 64)
        self.assertFalse(self.installer.remove(self.value,
            approve_wrapper_sha256=self.value['wrapperSha256'])['installed'])
        self.assertFalse(destination.exists())
        self.assertFalse(self.installer.status(self.value)['installed'])


if __name__ == '__main__':
    unittest.main()
