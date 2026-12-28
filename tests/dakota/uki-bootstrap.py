"""Exercise the private UKI installer handoff without Podman or a guest."""
import argparse
from contextlib import redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import tempfile
from threading import Barrier
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
VM = runpy.run_path(str(ROOT / 'scripts/dakota/qualify-uki-vm.py'))


class ProvisioningMedia(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.media = self.root / 'kit'
        self.media.mkdir()
        self.work = self.root / 'vm'
        self.work.mkdir()
        self.installer = self.work / 'installer.raw'
        self.disk = self.work / 'provision-nix.raw'
        self.args = argparse.Namespace(provisioning_kit=self.media, installer_trial=None, vm_tools=self.root)

    def test_overlap_requires_room_for_guest_and_kit_and_disjoint_paths(self):
        probe = VM['can_overlap_media']
        needed = 24 * 1024**3 + 512 * 1024**2 + 123
        for mib, free, kit, expected in ((8192, needed, self.media, True),
                                          (8191, needed, self.media, False),
                                          (8192, needed - 1, self.media, False),
                                          (8192, needed, self.root, False)):
            with self.subTest(mib=mib, free=free, kit=kit), \
                    patch.dict(VM['ISO']['ISO'], available_mib=lambda: mib), \
                    patch('subprocess.check_output', return_value='123 kit'), \
                    patch('shutil.disk_usage', return_value=argparse.Namespace(free=free)):
                self.assertIs(probe(self.work, kit), expected)
        with patch.dict(VM['ISO']['ISO'], available_mib=Mock(side_effect=OSError)):
            self.assertFalse(probe(self.work, self.media))

    def test_worker_and_installer_overlap_join_and_propagate_either_failure(self):
        for failures in ((), ('install',), ('media',), ('install', 'media')):
            self.installer.touch()
            barrier = Barrier(2, timeout=5)
            completed = []
            devices = ['-drive', 'id=nixkit,readonly=on']

            def finish(name):
                barrier.wait()
                completed.append(name)
                if name in failures:
                    raise ValueError(name)

            def build(source, work):
                self.assertEqual((source, work), (self.media, self.work))
                self.disk.touch(exist_ok=False)
                finish('media')
                return devices

            def guest(work, phase, arguments, seconds):
                self.assertEqual((work, phase, seconds), (self.work, 'install', 1200))
                self.assertEqual([arguments[i + 1].split('file=')[-1] for i, arg in enumerate(arguments)
                                  if arg == '-drive'], ['installer.raw', 'target.raw', 'candidate.oci.tar'])
                finish('install')

            firmware = Mock()
            install = VM['install_with_media']
            with self.subTest(failures=failures), patch.dict(VM['ISO'], provisioning_media=build), \
                    patch.dict(install.__globals__, guest=guest, make_firmware=firmware,
                               can_overlap_media=Mock(return_value=True)):
                if failures:
                    with self.assertRaisesRegex(ValueError, failures[-1]) as raised:
                        install(self.work, self.args, 'cert')
                    if len(failures) == 2:
                        self.assertEqual(str(raised.exception.__context__), 'install')
                    self.assertFalse(self.disk.exists())
                else:
                    self.assertIs(install(self.work, self.args, 'cert'), devices)
                    self.disk.unlink()
                self.assertCountEqual(completed, ['install', 'media'])
                self.assertEqual(self.installer.exists(), 'install' in failures)
                if 'install' in failures:
                    firmware.assert_not_called()
                else:
                    firmware.assert_called_once_with(self.work, self.root, 'cert')

    def test_serial_fallback_and_clean_trial_build_media_only_after_install(self):
        for trial in (False, True):
            self.installer.touch()
            firmware = Mock()
            probe = Mock(return_value=False)
            if trial:
                self.args.provisioning_kit, self.args.installer_trial = None, self.media

            def build(source, work):
                self.assertFalse(self.installer.exists())
                firmware.assert_called_once()
                return ['kit']

            install = VM['install_with_media']
            with self.subTest(trial=trial), patch.dict(VM['ISO'], provisioning_media=build), \
                    patch.dict(install.__globals__, run_install=Mock(), make_firmware=firmware,
                               can_overlap_media=probe, ThreadPoolExecutor=Mock(side_effect=AssertionError)):
                self.assertEqual(install(self.work, self.args, 'cert'), ['kit'])
                self.assertEqual(probe.call_count, 0 if trial else 1)


class Bootstrap(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.stage = self.root / 'bootstrap'
        self.work = self.root / 'base-vm'
        self.pin = {
            'sourceImage': 'example.invalid/system', 'sourceDigest': 'sha256:' + 'a' * 64, 'kernelRelease': '7',
            'bootFiles': {
                'usr/lib/modules/7/vmlinuz': hashlib.sha256(b'kernel').hexdigest(),
                'usr/lib/dakota/secure-boot/dakota-secure-boot.der': hashlib.sha256(b'der').hexdigest(),
            },
        }
        (self.root / 'sources').mkdir()
        (self.root / 'sources/dakota-uki-verifier.json').write_text(json.dumps(self.pin))
        for name in ('cert', 'base', 'update'):
            (self.root / name).touch()

        def run(program, *args, cwd, **kwargs):
            if program == 'podman':
                self.assertEqual(args[-2:], ('example.invalid/system@sha256:' + 'a' * 64, '7'))
                (cwd / 'kernel').write_bytes(b'kernel')
                (cwd / 'dakota.der').write_bytes(b'der')
            else:
                self.assertEqual(program, 'debugfs')
                self.assertIn(b'finite-uki-install.service', kwargs['input'])

        self.run_tool = Mock(side_effect=run)
        globals_patch = patch.dict(VM['main'].__globals__, run=self.run_tool, REPO=self.root)
        globals_patch.start()
        self.addCleanup(globals_patch.stop)
        self.args = ['--archive', self.root / 'base', '--certificate', self.root / 'cert',
                     '--receipt', 'receipt', '--update-archive', self.root / 'update',
                     '--update-receipt', 'update-receipt', '--vm-tools', self.root, '--work-dir', self.work]

    def cli(self, *args):
        VM['main'](argparse.ArgumentParser(), [str(arg) for arg in args])

    def test_early_and_inline_use_fresh_target_after_both_seals(self):
        self.cli('bootstrap', '--work-dir', self.stage)
        self.assertFalse((self.stage / 'target.raw').exists())
        disk = (self.stage / 'installer.raw').stat().st_ino
        for staged in (True, False):
            work = self.work if staged else self.root / 'inline'
            args = [*self.args[:-1], work]
            if staged:
                args.extend(['--bootstrap-dir', self.stage])
            verify = Mock(side_effect=[dict(root='a', manifest='a'), dict(root='b', manifest='b')])
            with patch.dict(VM['qualify'].__globals__, verified=verify,
                            run_install=Mock(side_effect=RuntimeError('guest entry'))):
                with self.assertRaisesRegex(RuntimeError, 'guest entry'):
                    self.cli(*args)
            self.assertEqual(verify.call_count, 2)
            self.assertFalse(self.stage.exists())
            self.assertEqual(self.run_tool.call_count, 2 if staged else 4)
            self.assertEqual((work / 'target.raw').stat().st_size, 40 * 1024**3)
            self.assertEqual((work / 'installer.raw').stat().st_ino == disk, staged)

    def test_unverified_or_identical_successor_never_consumes_disk(self):
        VM['bootstrap'](self.stage, self.pin)
        base = dict(root='a', manifest='a')
        for successor in (ValueError('invalid receipt'), dict(root='a', manifest='b'), dict(root='b', manifest='a')):
            guest = Mock()
            with patch.dict(VM['qualify'].__globals__, verified=Mock(side_effect=[base, successor]), run_install=guest):
                with self.assertRaises(ValueError):
                    self.cli(*self.args, '--bootstrap-dir', self.stage)
            guest.assert_not_called()
            self.assertTrue((self.stage / 'ready').exists())
            self.assertFalse(self.work.exists())

    def test_no_completion_on_failure_or_reusing_scratch(self):
        with patch.dict(VM['bootstrap'].__globals__, prepare=Mock(side_effect=OSError('failed'))):
            with self.assertRaises(OSError):
                VM['bootstrap'](self.stage, self.pin)
        with self.assertRaises(FileExistsError):
            VM['bootstrap'](self.stage, self.pin)
        with self.assertRaisesRegex(ValueError, 'incomplete'):
            VM['take_bootstrap'](self.stage, self.work, self.pin)

    def test_no_stale_untrusted_or_modified_inputs(self):
        for change in ('attempt', 'digest', 'target', 'directory', 'symlink', 'hardlink', 'replacement',
                       'truncated', 'kernel', 'dakota.der', 'verify.sh', 'install.service', 'ready'):
            with self.subTest(change=change):
                path = self.root / change
                pin = self.pin.copy()
                VM['bootstrap'](path, pin)
                disk = path / 'installer.raw'
                if change == 'digest':
                    pin['sourceDigest'] = 'sha256:' + 'f' * 64
                elif change == 'target':
                    (path / 'target.raw').touch()
                elif change == 'directory':
                    path.chmod(0o755)
                elif change == 'symlink':
                    (path / 'kernel').unlink()
                    (path / 'kernel').symlink_to(path / 'dakota.der')
                elif change == 'hardlink':
                    os.link(disk, self.root / 'duplicate')
                elif change == 'replacement':
                    disk.rename(self.root / 'original')
                    VM['sparse'](disk, 28)
                elif change == 'truncated':
                    disk.write_bytes(b'changed')
                elif change != 'attempt':
                    (path / change).write_bytes(b'changed')
                env = {'GITHUB_RUN_ATTEMPT': 'different'} if change == 'attempt' else {}
                with patch.dict(os.environ, env), self.assertRaises(ValueError):
                    VM['take_bootstrap'](path, self.work, pin)
                self.assertTrue((path / 'ready').is_file())

    def test_timings_are_bounded_and_do_not_mask_failures(self):
        output = io.StringIO()
        with redirect_stdout(output), patch('time.monotonic', side_effect=[10, 14.25]):
            with self.assertRaises(ValueError), VM['timing']('private host output'):
                self.fail()
            with self.assertRaisesRegex(RuntimeError, 'private error'), VM['timing']('fresh'):
                raise RuntimeError('private error')
        self.assertEqual(output.getvalue(), 'Finite UKI timing fresh 4.250s\n')


if __name__ == '__main__':
    unittest.main()
