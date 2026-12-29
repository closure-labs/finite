#!/usr/bin/env python3
"""Exercise authenticated kernel arguments and the Dakota signing boundary."""
import argparse
from contextlib import ExitStack
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
from threading import Barrier
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/bluebuild'))
spec = importlib.util.spec_from_file_location('seal_native', ROOT / 'scripts/bluebuild/seal-native.py')
sealer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sealer)


class KernelArguments(unittest.TestCase):
    def arguments(self, text, *, profile=None, foundation=None, extra=None):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / 'usr/lib/bootc/kargs.d'
            config.mkdir(parents=True)
            (config / '10-native.toml').write_text(text)
            if foundation is not None:
                (config / '20-foundation-apparmor.toml').write_text(foundation)
            if extra is not None:
                (config / '30-vendor.toml').write_text('kargs = ' + json.dumps(extra))
            return sealer.kernel_arguments(root, 'a' * 128, profile=profile)

    def test_strict_native_arguments_include_exact_imported_digest(self):
        self.assertEqual(self.arguments('kargs = ["rw", "quiet"]'),
                         'rw quiet composefs.digest=v1-sha512-12:' + 'a' * 128)

    def test_dakota_selects_apparmor_before_signing_and_on_the_final_uki(self):
        profile = sealer.dakota.PROFILE
        config = (ROOT / 'experiments/dakota-foundation/uki/10-dakota-uki.toml').read_text()
        overlay = os.environ.get('FINITE_TEST_DAKOTA_APPARMOR')
        if overlay is None:
            # Standalone Python runs can exercise the signer without a Nix store.
            self.assertNotEqual(os.environ.get('FINITE_HERMETIC_CHECK'), 'true',
                                'The hermetic check requires the pinned Foundation overlay')
            foundation = 'kargs = ["security=apparmor"]'
        else:
            foundation = (Path(overlay) / 'usr/lib/bootc/kargs.d/20-foundation-apparmor.toml').read_text()
        args = self.arguments(config, profile=profile, foundation=foundation,
                              extra=['rhgb', 'quiet', 'lockdown=integrity'])
        self.assertEqual(args.split().count('security=apparmor'), 1)
        self.assertIn('lockdown=integrity', args.split())
        digest = sealer.verification.digest_arguments
        self.assertEqual(digest(args + '\0', profile=profile), 'a' * 128)
        for extra in ('security=apparmor', 'security=selinux', 'lsm=lockdown', 'apparmor=0',
                      'apparmor.mode=complain', 'systemd.mask=apparmor.service', 'audit=0',
                      'enforcing=0', 'selinux=0', '--', 'quiet"'):
            with self.subTest(extra=extra, stage='before'), self.assertRaisesRegex(ValueError, 'AppArmor'):
                self.arguments(config, profile=profile, foundation=foundation, extra=[extra])
            with self.subTest(extra=extra, stage='after'), self.assertRaisesRegex(ValueError, 'AppArmor'):
                digest(extra + ' ' + args, profile=profile)
        with self.assertRaisesRegex(ValueError, 'AppArmor'):
            self.arguments(config, profile=profile)
        for invalid in ('', 'security=selinux', 'quiet\0 security=apparmor'):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, 'AppArmor'):
                digest(args.replace('security=apparmor', invalid), profile=profile)

    def test_other_native_profiles_keep_their_own_security_defaults(self):
        for profile in ('finite-native', 'finite-native-dev'):
            args = self.arguments('kargs = ["rw", "security=selinux"]', profile=profile)
            self.assertEqual(sealer.verification.digest_arguments(args, profile=profile), 'a' * 128)

    def test_graphical_unlock_uses_native_renderer_for_gpt_discovered_luks(self):
        config = ROOT / 'files/scripts/lib/native-kargs.toml'
        command_line = self.arguments(config.read_text()).split()
        self.assertIn('rhgb', command_line)
        self.assertIn('plymouth.use-simpledrm=0', command_line)
        self.assertEqual(command_line[-1], 'composefs.digest=v1-sha512-12:' + 'a' * 128)
        self.assertFalse(any(arg.startswith(('rd.luks.', 'console=', 'plymouth.enable='))
                             for arg in command_line))

    def test_existing_digest_ostree_readonly_and_unsupported_encoding_are_rejected(self):
        for text in ['kargs = ["ro"]', 'kargs = ["rw", "ro"]',
                     'kargs = ["rw", "ostree=/old"]', 'kargs = ["rw", "composefs=?wrong"]',
                     'kargs = ["rw", "composefs.digest=v1:wrong"]',
                     'kargs = ["rw", "two args"]', 'kargs = "rw"',
                     'kargs = ["rw"]\nunknown = true']:
            with self.subTest(text=text), self.assertRaises(ValueError):
                self.arguments(text)


class FinalImport(unittest.TestCase):
    verifier = sealer.verification

    def test_overlap_needs_memory_and_space_on_the_verification_filesystem(self):
        oci = self.verifier.oci
        work = Path('/scratch')
        gib = 1024**3
        enough = 'MemAvailable:    6291456 kB\n'
        for info, free, allowed in ((enough, 32 * gib, True), (enough, 32 * gib - 1, False),
                                    ('MemAvailable: 6291455 kB', 64 * gib, False),
                                    ('MemAvailable: unknown', 64 * gib, False), ('', 64 * gib, False)):
            with self.subTest(info=info, free=free), patch.object(Path, 'read_text', return_value=info), \
                    patch.object(oci.shutil, 'disk_usage', return_value=argparse.Namespace(free=free)) as usage:
                self.assertIs(oci.can_overlap(work), allowed)
                if allowed:
                    usage.assert_called_once_with(work)
                    self.assertFalse(oci.can_overlap(work, free_gib=64))
        with patch.object(Path, 'read_text', side_effect=OSError):
            self.assertFalse(oci.can_overlap(work))
        with patch.object(Path, 'read_text', return_value=enough), \
                patch.object(oci.shutil, 'disk_usage', side_effect=OSError):
            self.assertFalse(oci.can_overlap(work))

    def test_parallel_readers_use_the_same_final_layout_and_join_even_on_failure(self):
        module = self.verifier
        for failures in ((), ('import',), ('unpack',), ('import', 'unpack')):
            with self.subTest(failures=failures), tempfile.TemporaryDirectory() as directory:
                work = Path(directory)
                layout = f'oci:{work / "oci"}:candidate'
                pin = {'sourceDigest': 'fixture'}
                rendezvous = Barrier(2, timeout=5)
                finished = []

                def read(name):
                    rendezvous.wait()
                    finished.append(name)
                    if name in failures:
                        raise ValueError(name)

                def importer(bootc, source, repo, lock):
                    self.assertEqual((bootc, source, repo, lock), ('bootc', layout, work / 'repo', pin))
                    repo.mkdir()
                    read('import')
                    return 'a' * 128

                def unpack(path):
                    self.assertEqual(path, work)
                    read('unpack')

                def verify():
                    with ExitStack() as workers:
                        return module.import_and_unpack('sealed.tar', 'bootc', work, pin, rootfs_only=True, workers=workers)

                with patch.object(module.oci, 'extract_layout', return_value=layout) as extract, \
                        patch.object(module.oci, 'can_overlap', return_value=True), \
                        patch.object(module, 'import_root', side_effect=importer), \
                        patch.object(module.dakota, 'unpack_validation_root', side_effect=unpack):
                    if failures:
                        with self.assertRaisesRegex(ValueError, failures[-1]) as raised:
                            verify()
                        if len(failures) == 2:
                            self.assertEqual(str(raised.exception.__context__), 'import')
                    else:
                        self.assertEqual(verify(), 'a' * 128)
                    extract.assert_called_once_with('sealed.tar', work / 'oci')
                    self.assertCountEqual(finished, ('import', 'unpack'))
                    if 'import' not in failures:
                        self.assertFalse((work / 'repo').exists())

    def test_repo_cleanup_overlaps_section_checks_but_blocks_evidence_on_failure(self):
        module = self.verifier
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            checks = Barrier(2, timeout=5)

            def cleanup(path):
                self.assertEqual(path, work / 'repo')
                checks.wait()
                raise OSError('repo cleanup failed')

            with patch.object(module.oci, 'extract_layout', return_value='fixture'), \
                    patch.object(module.oci, 'can_overlap', return_value=True), \
                    patch.object(module, 'import_root', return_value='digest'), \
                    patch.object(module.dakota, 'unpack_validation_root') as unpack, \
                    patch.object(module.shutil, 'rmtree', side_effect=cleanup), \
                    self.assertRaisesRegex(OSError, 'repo cleanup failed'):
                with ExitStack() as workers:
                    digest = module.import_and_unpack('sealed.tar', 'bootc', work, None, rootfs_only=True, workers=workers)
                    self.assertEqual(digest, 'digest')
                    unpack.assert_called_once_with(work)
                    checks.wait()
                self.fail('Cannot accept evidence if cleanup fails')

    def test_serial_fallback_and_full_bundle_remove_repository_before_unpack(self):
        module = self.verifier
        for raw in (False, True):
            with self.subTest(raw=raw), tempfile.TemporaryDirectory() as directory:
                work = Path(directory)
                repo = work / 'repo'
                repo.mkdir()
                with patch.object(module.oci, 'extract_layout', return_value='fixture'), \
                        patch.object(module.oci, 'can_overlap', return_value=False) as probe, \
                        patch.object(module, 'ThreadPoolExecutor', side_effect=AssertionError), \
                        patch.object(module, 'import_root', return_value='digest'), \
                        patch.object(module.dakota, 'unpack_validation_root') as unpack, \
                        patch.object(module, 'run') as full:
                    unpack.side_effect = full.side_effect = lambda _: self.assertFalse(repo.exists())
                    with ExitStack() as workers:
                        result = module.import_and_unpack('sealed.tar', 'bootc', work, None, rootfs_only=raw, workers=workers)
                    self.assertEqual(result, 'digest')
                    if raw:
                        probe.assert_called_once_with(work)
                        full.assert_not_called()
                        unpack.assert_called_once_with(work)
                    else:
                        probe.assert_not_called()
                        unpack.assert_not_called()
                        full.assert_called_once_with(['umoci', 'unpack', '--rootless', '--image',
                                                      f'{work / "oci"}:candidate', work / 'bundle'])


class CanonicalCleanup(unittest.TestCase):
    def test_drain_cleanup_before_verification_even_when_writing_fails(self):
        for failure in (None, 'cleanup', 'write'):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as temp:
                work = Path(temp)
                barrier = Barrier(2, timeout=5)
                finished = []

                def remove(path):
                    self.assertEqual(path, work / 'canonical-root')
                    barrier.wait()
                    finished.append('cleanup')
                    if failure == 'cleanup':
                        raise OSError('cleanup')

                def write():
                    with sealer.release_canonical(work, direct=True, keep=False):
                        barrier.wait()
                        if failure == 'write':
                            raise OSError('write')

                with patch.object(sealer.oci, 'can_overlap', return_value=True), \
                        patch.object(sealer.shutil, 'rmtree', side_effect=remove):
                    if failure:
                        with self.assertRaisesRegex(OSError, failure):
                            write()
                    else:
                        write()
                self.assertEqual(finished, ['cleanup'])

    def test_serial_and_debug_paths(self):
        for direct, keep in ((True, False), (False, False), (False, True)):
            with self.subTest(direct=direct, keep=keep), tempfile.TemporaryDirectory() as temp:
                work = Path(temp)
                repo, layout = work / 'canonical-root', work / 'layout-canonical-root'
                repo.mkdir()
                layout.mkdir()
                with patch.object(sealer.oci, 'can_overlap', return_value=False), \
                        patch.object(sealer, 'ThreadPoolExecutor', side_effect=AssertionError), \
                        sealer.release_canonical(work, direct=direct, keep=keep):
                    self.assertEqual(repo.exists(), keep)
                    self.assertEqual(layout.exists(), direct or keep)


class PairedSealing(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.args = argparse.Namespace(
            profile=sealer.dakota.PROFILE, validation_only=True, keep_work=False,
            work=self.root / 'base', output=self.root / 'base.tar',
            dakota_qa_successor=(self.root / 'update', self.root / 'update.tar'))

    @staticmethod
    def unpack(work):
        (work / 'bundle/rootfs').mkdir(parents=True)

    def test_one_unsigned_tree_two_checks_and_fresh_successor_workspace(self):
        observations = []
        environment = (os.environ['PATH'], os.getenv('TMPDIR'))

        def check(args, secret, output, *, pair):
            self.assertEqual((os.environ['PATH'], os.getenv('TMPDIR')), environment)
            os.environ.update(PATH='fixture', TMPDIR=str(args.work / 'tmp'))
            args.work.mkdir()
            pair.unpack(args.work, args.dakota_qa_image, 'same archive')
            root = args.work / 'bundle/rootfs'
            observations.append((args.dakota_qa_image, root.stat().st_ino))
            output.write_text(args.dakota_qa_image)

        with patch.object(sealer, 'seal_and_verify', side_effect=check), \
                patch.object(sealer.dakota, 'unpack_validation_root', side_effect=self.unpack) as unpack:
            sealer.seal_pair(self.args, '')
        unpack.assert_called_once_with(self.args.work)
        self.assertEqual(observations, [('base', observations[0][1]), ('update', observations[0][1])])
        for name in ('base', 'update'):
            self.assertFalse((self.root / name / 'bundle').exists())
            self.assertEqual((self.root / (name + '.tar')).read_text(), name)

    def test_discarded_tree_reextracts_but_changed_archive_never_hands_off(self):
        for discard in (True, False):
            with self.subTest(discard=discard), \
                    patch.object(sealer.dakota, 'unpack_validation_root', side_effect=self.unpack) as unpack:
                pair = sealer.LifecycleSource()
                pair.unpack(self.args.work, 'base', 'original')
                if discard:
                    pair.release()
                update = self.root / 'update'
                update.mkdir(exist_ok=True)
                with self.assertRaisesRegex(ValueError, 'changed between'):
                    pair.unpack(update, 'update', 'different')
                self.assertFalse((update / 'bundle').exists())
                pair.unpack(update, 'update', 'original')
                self.assertEqual(unpack.call_count, 2 if discard else 1)
                pair.release()

    def test_failed_seal_cleans_retained_root_and_never_publishes_that_image(self):
        def fail(args, secret, output, *, pair):
            pair.unpack(args.work, args.dakota_qa_image, 'source')
            output.write_bytes(b'not verified')
            raise ValueError('verification failed')

        with patch.object(sealer, 'seal_and_verify', side_effect=fail), \
                patch.object(sealer.dakota, 'unpack_validation_root', side_effect=self.unpack):
            with self.assertRaisesRegex(ValueError, 'verification failed'):
                sealer.seal_pair(self.args, '')
        self.assertFalse((self.args.work / 'bundle').exists())
        self.assertFalse(self.args.output.exists())
        self.assertFalse((self.root / 'update.tar').exists())

    def test_only_disposable_fresh_pairs_are_admitted(self):
        for change in ({'profile': 'finite-native'}, {'keep_work': True}, {'validation_only': False},
                       {'output': self.args.work}, {'output': self.root / 'subdir/base.tar'}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                sealer.seal_pair(argparse.Namespace(**(vars(self.args) | change)), '')
        self.args.dakota_qa_successor[1].symlink_to('unrelated')
        with self.assertRaisesRegex(ValueError, 'fresh siblings'):
            sealer.seal_pair(self.args, '')


class DakotaProfile(unittest.TestCase):
    def test_validation_unpack_requires_a_fresh_private_root_and_checks_umoci(self):
        module = sealer.dakota
        with tempfile.TemporaryDirectory() as directory, patch.object(module.subprocess, 'run') as run:
            work = Path(directory)
            module.unpack_validation_root(work)
            self.assertEqual((work / 'bundle').stat().st_mode & 0o777, 0o700)
            run.assert_called_once_with(['umoci', 'raw', 'unpack', '--rootless', '--image',
                                        f'{work / "oci"}:candidate', work / 'bundle/rootfs'], check=True)
            with self.assertRaises(FileExistsError):
                module.unpack_validation_root(work)
            self.assertEqual(run.call_count, 1)

    def test_only_the_successor_may_have_the_exact_revision_in_a_regular_marker(self):
        module = sealer.dakota
        revision = 'e' * 40
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            marker = root / module.UPDATE_MARKER
            marker.parent.mkdir(parents=True)
            module.check_update_marker(root)
            with self.assertRaises(ValueError):
                module.check_update_marker(root, revision)
            marker.write_text(revision + '\n')
            module.check_update_marker(root, revision)
            with self.assertRaises(ValueError):
                module.check_update_marker(root)
            for value in (revision, revision + '\n\n', 'f' * 40 + '\n'):
                marker.write_text(value)
                with self.assertRaises(ValueError):
                    module.check_update_marker(root, revision)
            marker.unlink()
            marker.symlink_to(root / 'target')
            with self.assertRaises(ValueError):
                module.check_update_marker(root)
            (root / 'target').write_text(revision + '\n')
            with self.assertRaises(ValueError):
                module.check_update_marker(root, revision)
            marker.unlink()
            marker.parent.rename(root / 'redirect')
            marker.parent.symlink_to(root / 'redirect')
            with self.assertRaises(ValueError):
                module.check_update_marker(root)

    def test_dakota_importer_and_labels_match_the_specific_upstream(self):
        module = sealer.dakota
        pin = module.verifier_pin(module.PROFILE)
        upstream = json.loads((ROOT / 'sources/dakota.json').read_text())
        revision = 'b' * 40
        labels = {'io.finite.dakota.base-digest': upstream['digest'],
                  'io.finite.profile': module.PROFILE, 'io.finite.boot-architecture': 'native-composefs',
                  'org.opencontainers.image.revision': revision}
        module.check_labels(labels, pin, revision)
        for key in labels:
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, 'candidate'):
                module.check_labels({**labels, key: 'stale'}, pin, revision)
        self.assertNotEqual(pin['bootcSha256'], module.verifier_pin('finite-native')['bootcSha256'])

    def test_dakota_importer_rejects_the_offline_switch_image_and_workflow_revision(self):
        module = sealer.dakota
        upstream = json.loads((ROOT / 'sources/dakota.json').read_text())
        lock = module.verifier_pin(module.PROFILE)
        # A hotfix can be built by a different revision of the publishing workflow.
        upstream['workflowRevision'] = 'a' * 40
        with tempfile.TemporaryDirectory() as directory:
            sources = Path(directory) / 'sources'
            sources.mkdir()
            (sources / 'dakota.json').write_text(json.dumps(upstream))
            for mismatch in ({'sourceDigest': upstream['update']['digest']},
                             {'sourceRevision': upstream['update']['revision']},
                             {'sourceRevision': upstream['workflowRevision']}):
                (sources / 'dakota-uki-verifier.json').write_text(json.dumps({**lock, **mismatch}))
                with self.subTest(mismatch=mismatch), self.assertRaisesRegex(ValueError, 'boot input pins'):
                    module.verifier_pin(module.PROFILE, Path(directory))

    def test_sealer_rejects_production_signing_before_loading_any_input(self):
        args = dict(validation_only=True, validation_key=Path('key'), validation_certificate=Path('cert'))
        for changes, secret in (({'validation_only': False}, ''), ({}, 'production-key'),
                                ({'validation_key': None}, ''), ({'validation_certificate': None}, '')):
            with self.subTest(changes=changes, has_secret=bool(secret)), self.assertRaisesRegex(ValueError, 'disposable'):
                sealer.seal_and_verify(argparse.Namespace(**(args | changes)), secret, Path('output'))

    def test_container_import_mounts_only_the_named_layout_and_repository(self):
        module = sealer.dakota
        pin = module.verifier_pin(module.PROFILE)
        flags = module.podman_command(pin, '/usr/bin/bootc', [
            ('/source/layout', '/layout', 'ro'), ('/work/repo', '/repo', 'rw')])
        self.assertIn('--network=none', flags)
        self.assertIn('--cap-drop=all', flags)
        self.assertIn('--pull=never', flags)
        self.assertIn('--read-only', flags)
        self.assertEqual([flags[i + 1] for i, v in enumerate(flags) if v == '--volume'],
                         ['/source/layout:/layout:ro', '/work/repo:/repo:rw'])
        self.assertEqual(flags[-1], pin['sourceImage'] + '@' + pin['sourceDigest'])

    def test_boot_file_mismatch_fails_before_signing_or_import(self):
        module = sealer.dakota
        pin = module.verifier_pin(module.PROFILE)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            importer = root / 'usr/bin/bootc'
            importer.parent.mkdir(parents=True)
            importer.write_bytes(b'fixture importer')
            pin = {**pin, 'bootcSha256': hashlib.sha256(importer.read_bytes()).hexdigest()}
            kernel = root / 'usr/lib/modules' / pin['kernelRelease'] / 'vmlinuz'
            kernel.parent.mkdir(parents=True)
            kernel.touch()
            with self.assertRaisesRegex(ValueError, 'differs from the pinned Dakota image'):
                module.check_boot_files(root, pin, root)

    def test_dakota_checks_installed_branding_before_and_after_sealing(self):
        import branding
        module = sealer.dakota
        pin = module.verifier_pin(module.PROFILE)
        source = module.source_pin()
        self.assertEqual(pin['bootFiles'][branding.initrd_path(source)], source['vendorInitrdSha256'])
        for sealed in (False, True):
            with self.subTest(sealed=sealed), tempfile.TemporaryDirectory() as directory:
                root = Path(directory) / 'root'
                branding.stage(root)
                import dakota_apparmor
                dakota_apparmor.stage(root / 'staged')
                (root / 'staged/etc').rename(root / 'etc')
                unit = 'usr/lib/systemd/system/apparmor.service'
                (root / unit).parent.mkdir(parents=True, exist_ok=True)
                (root / unit).write_bytes(b'fixture')
                link = root / 'etc/systemd/system/multi-user.target.wants/apparmor.service'
                link.parent.mkdir(parents=True)
                link.symlink_to('/' + unit)
                expected = (ROOT / json.loads((ROOT / 'sources/boot-signing.json').read_text())['certificate'])
                for relative in ('usr/bin/bootc', module.CERT, *pin['bootFiles']):
                    path = root / (relative.replace('usr/lib/modules/', 'kernel/') if sealed else relative)
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(expected.read_bytes() if relative == module.CERT else b'fixture')
                digest = hashlib.sha256(b'fixture').hexdigest()
                lock = {**pin, 'bootcSha256': digest, 'bootFiles': dict.fromkeys(pin['bootFiles'], digest)}
                with patch.object(module.subprocess, 'run'):
                    module.check_boot_files(root, lock, root.parent, sealed=sealed)
                    profile = root / 'etc/apparmor.d/bin.ping'
                    profile.write_bytes(b'changed')
                    with self.assertRaisesRegex(ValueError, 'AppArmor policy'):
                        module.check_boot_files(root, lock, root.parent, sealed=sealed)
                    profile.write_bytes(dakota_apparmor.profiles()['etc/apparmor.d/bin.ping'])
                    (root / 'usr/lib/os-release').write_text('PRETTY_NAME="Bluefin"\n')
                    with self.assertRaisesRegex(ValueError, 'os-release'):
                        module.check_boot_files(root, lock, root.parent, sealed=sealed)

    def test_dakota_signed_sections_bind_branding_and_original_vendor_bytes(self):
        import branding
        kernel = b'pinned kernel'
        vendor = b'pinned initramfs fixture'
        selected = dict(vendorInitrdSha256=hashlib.sha256(vendor).hexdigest(),
                        nativeInitrdSha256=hashlib.sha256(branding.append_watermark(vendor)).hexdigest())
        with tempfile.TemporaryDirectory() as directory, patch.object(sealer.dakota, 'source_pin', return_value=selected):
            root = Path(directory)
            initrd = root / 'kernel/release/initramfs.img'
            initrd.parent.mkdir(parents=True)
            initrd.write_bytes(vendor)
            pin = {'kernelRelease': 'release', 'bootFiles': {
                'usr/lib/modules/release/vmlinuz': hashlib.sha256(kernel).hexdigest(),
                'usr/lib/modules/release/initramfs.img': selected['vendorInitrdSha256']}}
            release = root / 'usr/lib/os-release'
            release.parent.mkdir(parents=True)
            release.write_text('PRETTY_NAME="Finite"\n')
            branded = sealer.dakota.branded_initrd(initrd, pin)
            self.assertEqual(initrd.read_bytes(), vendor)
            self.assertTrue(branded.startswith(vendor))
            self.assertIn((ROOT / 'files/dakota/branding/watermark.png').read_bytes(), branded[len(vendor):])
            sections = {'.linux': kernel, '.osrel': release.read_bytes(), '.initrd': branded}

            def extract(command):
                section = command[3].removeprefix('--only-section=')
                command[-1].write_bytes(sections[section])

            def verify():
                sealer.verification.verify_dakota_sections(root / 'fixture.efi', root, pin, root)

            with patch.object(sealer.verification, 'run', side_effect=extract):
                verify()
                for section, wrong in (('.linux', b'other kernel'), ('.osrel', b'PRETTY_NAME="Bluefin"\n'),
                                       ('.initrd', vendor), ('.initrd', branded + b'extra'),
                                       ('.initrd', b'X' + branded[1:])):
                    with self.subTest(section=section), patch.dict(sections, {section: wrong}), \
                            self.assertRaisesRegex(ValueError, 'unexpected Dakota ' + section):
                        verify()
                for key in selected:
                    with self.subTest(pin=key), patch.dict(selected, {key: '0' * 64}), self.assertRaises(ValueError):
                        verify()
                initrd.write_bytes(branded)
                with self.assertRaisesRegex(ValueError, 'vendor initramfs'):
                    verify()

    def test_failed_final_verification_leaves_no_candidate_archive(self):
        def fail(args, secret, output, *, pair):
            self.assertIsNone(pair)
            output.write_bytes(b'unverified')
            raise ValueError('wrong final root')
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            args = argparse.Namespace(output=root / 'final.tar', work=root / 'work')
            with patch.object(sealer, 'seal_and_verify', side_effect=fail), self.assertRaises(ValueError):
                sealer.seal(args, '')
            self.assertEqual(list(root.iterdir()), [])


if __name__ == '__main__':
    unittest.main()
