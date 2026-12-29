"""Exercise the real Dakota installer extension and first boot offline."""
import gzip
import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[2]
INSTALL = runpy.run_path(str(ROOT / 'scripts/dakota/iso-installer.py'))
ASSETS = ROOT / 'files/dakota/iso'
REVISION = json.loads((ROOT / 'sources/foundation.json').read_bytes())['rev']
TOOLS = '/nix/store/' + 'a' * 32 + '-finite-dakota-home-tools'
DEPENDENCY = '/nix/store/' + 'b' * 32 + '-foundation'
GC_ROOTS = Path('/var/home/nix/var/nix/gcroots/finite-dakota-runtimes')
RUNTIMES = {'determinate': '/nix/store/' + 'c' * 32 + '-determinate-nix-3.25.0',
            'community': '/nix/store/' + 'd' * 32 + '-nix-2.34.1'}
EXPORT = b'offline Foundation closure'


class Installer(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.vendor = self.root / 'vendor'
        self.work = self.root / 'build'
        self.work.mkdir()
        shutil.copytree(ASSETS, self.work / 'finite-assets')
        self.cleanup = self.vendor / 'var/opt/dakota-installer/cleanup-paths'
        self.cleanup.parent.mkdir(parents=True)
        self.cleanup.write_text('/var/home/live\n/var/opt/dakota-installer\n')
        self.units = self.vendor / 'etc/systemd/system'
        self.wants = self.units / 'multi-user.target.wants'
        self.wants.mkdir(parents=True)
        (self.wants / 'dakota-live-cleanup.service').symlink_to('../dakota-live-cleanup.service')
        kit = self.root / 'nix-provisioning'
        (kit / 'xps9350-webcam').mkdir(parents=True)
        (kit / 'xps9350-webcam/README.md').write_text('hardware')
        # A tiny stand-in for the independently tested Nix provisioner. Use
        # the real tar, verify the restored link and return a provider receipt.
        (kit / 'provision-nix.sh').write_text(r"""set -eu
[[ $# == 3 && $2 == --provider && $1/bin -ef $1/linked ]]
[[ ! -f "$1/../../fail" ]] || exit 19
control=$1/../../../finite-nix/control
mkdir -p "$control" "$control/../bin"
cp "$1/$3-runtime" "$control/runtime"
printf '{"provider":"%s","runtime":"%s"}' "$3" "$(< "$control/runtime")" > "$control/runtime.json"
touch "$control/ready"
""")
        for provider, runtime in RUNTIMES.items():
            (kit / f'{provider}-runtime').write_text(runtime + '\n')
        (kit / 'bin').write_text('cli')
        (kit / 'linked').hardlink_to(kit / 'bin')
        self.archive = self.work / INSTALL['PAYLOAD']
        with tarfile.open(self.archive, 'w:gz') as tar:
            tar.add(kit, 'nix-provisioning')
        self.digest = hashlib.sha256(self.archive.read_bytes()).hexdigest()
        self.export = self.work / INSTALL['FOUNDATION']
        self.export.write_bytes(gzip.compress(EXPORT))
        self.archive_digest = hashlib.sha256(self.export.read_bytes()).hexdigest()
        (self.work / 'foundation.root').write_text(TOOLS + '\n')

    def assemble(self, revision=REVISION):
        tree = INSTALL['installer_tree'](self.vendor, self.work, self.digest, self.archive_digest, revision)
        self.seed = tree / 'var/lib/finite-installer'
        self.config = tree / 'etc/finite-nix'
        self.state = tree / 'var/lib/finite-nix'
        self.embedded = self.seed / INSTALL['PAYLOAD']
        self.foundation = self.seed / INSTALL['FOUNDATION']
        self.receipt = self.config / 'foundation.json'
        self.ready = self.state / 'control/foundation.json'
        self.dropin = tree / 'etc/systemd/system/user@.service.d/50-finite-nix.conf'
        units = tree / 'etc/systemd/system'
        self.nami = [units / 'nami-daemon.service', units / 'multi-user.target.wants/nami-daemon.service']
        self.desktop = [tree / 'etc' / relative for relative in (
            'profile.d/finite-nix.sh', 'systemd/user-environment-generators/90-finite-nix',
            'systemd/user/finite-home-seed.service', 'systemd/user/finite-home-first-login.service',
            'systemd/user/default.target.wants/finite-home-seed.service',
            'systemd/user/graphical-session.target.wants/finite-home-first-login.service',
        )]
        self.roots = tree / GC_ROOTS.relative_to('/')
        return tree

    def first_boot(self, fail=None):
        boot = runpy.run_path(str(self.config / 'first-boot.py'))['provision']
        # Keep production paths and root-only semantics in the installed
        # code. Emulate root ownership only for this test's temporary tree.
        original = Path.lstat

        def stat(path):
            info = list(original(path))
            if path.is_relative_to(self.root):
                info[4:6] = [0, 0]
            return os.stat_result(info)

        def installed_path(path):
            # The real runtime seed creates this directory under /var/home/nix.
            if Path(path) in (Path('/nix'), Path('/var/home/nix')):
                return self.seed.parent if fail == 'other-store' and path == '/nix' else self.roots.parents[3]
            return self.roots if Path(path) == GC_ROOTS else Path(path)

        # Run tar, the stand-in provisioner and gzip. Stub only operations
        # that need the installed store namespace or running system manager.
        run = subprocess.run
        self.operations = []

        def command(args, **kwargs):
            self.assertIs(kwargs.get('check'), True)
            if args[0] in ('/usr/bin/tar', '/usr/bin/bash'):
                result = run(args, **kwargs)
                if args[0] == '/usr/bin/bash':
                    self.roots.mkdir(parents=True, exist_ok=True)
                    if fail == 'runtime':
                        (self.state / 'control/runtime').write_text(RUNTIMES['community'] + '\n')
                return result
            provider = (self.seed / 'provider').read_text().strip()
            namespace = [self.state / 'bin/finite-nix', 'namespace']
            store = [*namespace, '/usr/bin/env', 'NIX_REMOTE=local', RUNTIMES[provider] + '/bin/nix-store']
            output = None
            if args == [*store, '--import']:
                operation = 'import'
                self.assertEqual(kwargs['stdin'].read(), EXPORT)
                output = DEPENDENCY + '\n' + ('' if fail == 'incomplete' else TOOLS + '\n')
            elif args == [*store, '--query', '--requisites', TOOLS]:
                operation = 'query'
                self.assertEqual(os.readlink(self.roots / Path(TOOLS).name), TOOLS)
                output = DEPENDENCY + '\n' + ('' if fail == 'missing' else TOOLS + '\n')
            elif args == [*store, '--verify-path', DEPENDENCY, TOOLS]:
                operation = 'verify'
            elif args == [*namespace, '/usr/bin/cat', TOOLS + '/share/finite/foundation-source.json']:
                operation = 'metadata'
                output = json.dumps({'rev': 'f' * 40 if fail == 'revision' else REVISION}).encode()
            elif args == ['/usr/bin/systemctl', 'is-active', '--quiet', 'nix.mount']:
                operation = 'mount'
                self.assertFalse(os.path.lexists(self.dropin))
                self.assertFalse(os.path.lexists(self.ready))
            elif args == ['/usr/bin/systemctl', 'daemon-reload']:
                operation = 'reload'
                for link in self.nami:
                    self.assertTrue(link.samefile(self.config / 'nami-daemon.service'))
                self.assertFalse(os.path.lexists(self.ready))
            elif args == ['/usr/bin/systemctl', 'start', 'nami-daemon.service']:
                operation = 'start'
            elif args == ['/usr/bin/systemctl', 'is-active', '--quiet', 'nami-daemon.service']:
                operation = 'active'
            else:
                self.fail(f'Unexpected installer command: {args}')
            self.operations.append(operation)
            if operation == fail:
                raise subprocess.CalledProcessError(42, args)
            return subprocess.CompletedProcess(args, 0, output)

        self.addCleanup(os.umask, os.umask(0o077))
        with patch.dict(boot.__globals__, SEED=self.seed, CONFIG=self.config, STATE=self.state, Path=installed_path,
                        setup_webcam=lambda kit: self.assertTrue((kit / 'README.md').is_file())), \
                patch.object(subprocess, 'run', command), \
                patch.object(Path, 'lstat', stat), patch.object(os, 'geteuid', return_value=0), \
                patch.object(os, 'getegid', return_value=0):
            boot()

    def test_installer_keeps_public_camera_key_readable_for_enrollment(self):
        (self.work / 'finite-assets/finite-ipu7.der').write_bytes(b'public')
        self.assemble()
        camera = self.config / 'finite-ipu7.der'
        self.assertEqual(camera.read_bytes(), b'public')
        self.assertEqual(camera.stat().st_mode & 0o777, 0o644)

    def test_webcam_requires_matching_dmi_and_both_acpi_devices(self):
        setup = runpy.run_path(str(ASSETS / 'first-boot.py'))['setup_webcam']
        kit = self.root / 'nix-provisioning/xps9350-webcam'
        sysfs = self.root / 'sys'
        dmi = sysfs / 'class/dmi/id'
        dmi.mkdir(parents=True)
        (dmi / 'sys_vendor').write_text('Dell Inc.\n')
        (dmi / 'product_name').write_text('XPS 13 9350\n')
        devices = sysfs / 'bus/acpi/devices'
        (devices / 'OVTI02C1:00').mkdir(parents=True)
        with patch.dict(setup.__globals__, trusted=lambda path, **kwargs: path), patch.object(subprocess, 'run') as run:
            setup(kit, sysfs)
            run.assert_not_called()
            (devices / 'INTC10DE:00').mkdir()
            (dmi / 'product_name').write_text('Other')
            setup(kit, sysfs)
            run.assert_not_called()
            (dmi / 'product_name').write_text('XPS 13 9350')
            run.side_effect = subprocess.CalledProcessError(1, 'camera')
            with patch('builtins.print') as log:
                setup(kit, sysfs)
                log.assert_called_once()
            run.assert_called_once_with(['/usr/bin/bash', kit / 'install.sh', '--auto'], check=True)

    def test_webcam_driver_selection_without_hardware(self):
        script = (ROOT / 'scripts/dakota/xps9350-webcam/prepare-webcam').read_text()
        sysfs = self.root / 'sys'
        dmi = sysfs / 'class/dmi/id'
        dmi.mkdir(parents=True)
        (dmi / 'sys_vendor').write_text('Dell Inc.')
        (dmi / 'product_name').write_text('XPS 13 9350')
        for device, driver in [('OVTI02C1', 'ov02c10'), ('INTC10DE', 'intel_cvs')]:
            node = sysfs / f'bus/acpi/devices/{device}:00/physical_node'
            node.mkdir(parents=True)
            (node / 'driver').symlink_to('/drivers/' + driver)
        # sysctl paths include /sys/ beneath /proc as well.
        release = self.root / 'kernel.release'
        script = script.replace('/proc/sys/kernel/osrelease', str(release))
        script = script.replace('/sys/', str(sysfs) + '/').replace('/var/lib/', str(self.root) + '/var/lib/')
        script = script.replace('/run/finite-', str(self.root) + '/run/finite-')
        stubs = """modinfo() { [[ $native == yes ]]; }
modprobe() { echo "load $1"; }
insmod() { exit 71; }
"""
        for native in ('yes', 'no'):
            result = subprocess.run(['bash', '-c', 'native=' + native + '\n' + stubs + script],
                                    check=True, capture_output=True, text=True)
            if native == 'yes':
                self.assertIn('load intel_cvs', result.stdout)
            else:
                self.assertIn('No matching intel_cvs', result.stderr)

        state = self.root / 'var/lib/finite-xps9350-webcam'
        state.mkdir(parents=True)
        btf = sysfs / 'kernel/btf/vmlinux'
        btf.parent.mkdir(parents=True)
        module = state / 'intel_cvs.ko'
        for path in (btf, module):
            path.write_bytes(b'qualified')
        expected = hashlib.sha256(b'qualified').hexdigest()
        (state / 'kernel.sha256').write_text(f'{expected}  {btf}\n{expected}  {module}\n')
        stubs = '''modinfo() { [[ $1 == -F ]] || return 1; echo '8.1.3 SMP preempt mod_unload '; }
modprobe() { echo "load $1"; }
insmod() { echo "insert external module"; }
'''
        for version, kernel, driver, accepted in (
            ('8.1.3', b'qualified', b'qualified', True),
            ('8.1.2', b'qualified', b'qualified', False),
            ('8.1.3', b'different', b'qualified', False),
            ('8.1.3', b'qualified', b'different', False),
        ):
            with self.subTest(version=version, kernel=kernel, driver=driver):
                release.write_text(version)
                btf.write_bytes(kernel)
                module.write_bytes(driver)
                result = subprocess.run(['bash', '-c', stubs + script], check=True, capture_output=True, text=True)
                self.assertEqual('insert external module' in result.stdout, accepted)

    def test_vendor_cleanup_and_live_boot(self):
        tree = self.assemble()
        self.assertEqual((tree / self.cleanup.relative_to(self.vendor)).read_bytes(),
                         self.cleanup.read_bytes() + b'/etc/sudoers.d/zz-finite-nix\n')
        grant = tree / 'etc/sudoers.d/zz-finite-nix'
        self.assertEqual(grant.stat().st_mode & 0o777, 0o440)
        self.assertEqual([s for s in grant.read_text().splitlines() if s and not s.startswith('#')],
                         ['live ALL=(root) NOPASSWD: /etc/finite-nix/select-provider community, '
                          '/etc/finite-nix/select-provider determinate'])
        self.assertEqual((self.config / 'select-provider').stat().st_mode & 0o777, 0o755)
        units = tree / 'etc/systemd/system'
        wants = units / 'multi-user.target.wants'
        self.assertTrue((wants / 'dakota-live-cleanup.service').is_symlink())
        unit = units / INSTALL['UNIT']
        self.assertTrue((wants / unit.name).samefile(unit))
        self.assertFalse((self.units / unit.name).exists())
        self.assertIn('ConditionKernelCommandLine=!dakota.live', unit.read_text())
        self.assertIn('ConditionPathExists=/' + str(self.embedded.relative_to(tree)), unit.read_text())
        self.assertIn('After=dakota-live-cleanup.service', unit.read_text())
        self.assertIn('Before=display-manager.service', unit.read_text())
        self.assertEqual(self.seed.stat().st_mode & 0o777, 0o700)
        with patch.object(Path, 'read_text', return_value='ro dakota.live quiet'), self.assertRaises(PermissionError):
            self.first_boot()
        self.assertTrue(self.embedded.exists())
        self.assertTrue(self.foundation.exists())

    def test_live_session_only_stages_the_pinned_template_and_user_services(self):
        tree = self.assemble()
        self.assertEqual(self.foundation.read_bytes(), self.export.read_bytes())
        self.assertEqual(json.loads(self.receipt.read_bytes()),
                         dict(revision=REVISION, archiveSha256=self.archive_digest, tools=TOOLS))
        for path in (self.receipt, self.foundation):
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        for link in self.nami:
            self.assertFalse(os.path.lexists(link))
        for name in ('finite-home-command', 'home-first-login', '90-finite-nix', 'nami-daemon.service'):
            self.assertEqual((self.config / name).read_bytes(), (ASSETS / name).read_bytes())
        self.assertEqual((self.config / 'finite-home-command').stat().st_mode & 0o777, 0o755)
        for link in self.desktop:
            self.assertFalse(os.path.lexists(link))
            self.assertEqual((self.config / link.name).read_bytes(), (ASSETS / link.name).read_bytes())
        self.assertFalse((tree / 'etc/systemd/user').exists())
        for name, action in [('finite-home-seed.service', 'seed'),
                             ('finite-home-first-login.service', 'activate')]:
            unit = self.config / name
            self.assertIn('ConditionKernelCommandLine=!dakota.live', unit.read_text())
            self.assertIn('ConditionPathExists=/var/lib/finite-nix/control/foundation.json', unit.read_text())
            self.assertIn(f'ExecStart=/usr/bin/python3 -I /etc/finite-nix/home-first-login {action}', unit.read_text())
        self.assertFalse(os.path.lexists(self.dropin))
        self.assertFalse(os.path.lexists(self.ready))

    def test_nami_daemon_waits_for_nix_and_uses_verified_payload_before_gdm(self):
        service = (ASSETS / 'nami-daemon.service').read_text().splitlines()
        for line in ('ConditionKernelCommandLine=!dakota.live', 'Before=display-manager.service',
                     'Requires=nix.mount', 'Wants=finite-nix-daemon.socket', 'RuntimeDirectory=nami',
                     'ExecStartPre=/usr/bin/systemctl is-active --quiet finite-nix-daemon.socket',
                     'Environment=NIX_CONF_DIR=/var/lib/finite-nix/control/config',
                     'Environment=PATH=/var/lib/finite-nix/runtime-bin:/usr/bin:/bin'):
            self.assertIn(line, service)
        tools = '/var/lib/finite-nix/home-tools'
        start = service.index(f'ExecStart={tools}/bin/nami daemon')
        self.assertLess(service.index(f'ExecStartPre={tools}/bin/seed-nami-catalog {tools}/bin/nami'), start)
        links = service.index(f'ExecStartPre=/usr/bin/systemd-tmpfiles --create {tools}/share/finite/nix-system-graphics.conf')
        for suffix in ('', '-32'):
            check = service.index(f'ExecStartPre=/usr/bin/test -s /run/opengl-driver{suffix}/lib/dri/swrast_dri.so')
            self.assertLess(links, check)
            self.assertLess(check, start)
        self.assertTrue(any(line.startswith('ExecStartPost=') and '/run/nami/daemon.sock' in line for line in service))

    def test_nami_retry_preserves_verified_import_and_withholds_session_on_failure(self):
        self.assemble()
        for stage in ('reload', 'start', 'active'):
            with self.subTest(stage=stage), self.assertRaises(subprocess.CalledProcessError):
                self.first_boot(stage)
            self.assertFalse(any(os.path.lexists(p) for p in [self.ready, *self.desktop]))
            self.assertTrue(self.embedded.exists() and self.foundation.exists())
        self.first_boot()
        self.assert_installed('determinate')

    def test_nami_declines_conflicting_host_configuration(self):
        tree = self.assemble()
        tmpfiles = tree / 'etc/tmpfiles.d'
        tmpfiles.mkdir()
        for path in [*self.nami, tmpfiles / 'nami.conf', tmpfiles / 'non-nixos-gpu.conf']:
            path.write_text('admin')
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, 'Unexpected|graphics provider'):
                self.first_boot()
            self.assertEqual(path.read_text(), 'admin')
            self.assertFalse(any(os.path.lexists(p) for p in [self.ready, *self.desktop]))
            self.assertNotIn('reload', self.operations)
            path.unlink()

    def test_build_rejects_substitution(self):
        self.archive.write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError, 'embedded'):
            self.assemble()

    def test_build_rejects_wrong_foundation_archive_or_pin(self):
        tree = self.work / 'finite-installer'
        with self.assertRaisesRegex(ValueError, 'Foundation closure'):
            self.assemble('wrong')
        shutil.rmtree(tree)
        (self.work / 'foundation.root').write_text(DEPENDENCY)
        with self.assertRaisesRegex(ValueError, 'Foundation closure'):
            self.assemble()
        shutil.rmtree(tree)
        self.export.write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError, 'embedded'):
            self.assemble()

    def test_rejects_user_unit_link_escape(self):
        (self.units.parent / 'user').symlink_to(self.root)
        self.assemble()
        with self.assertRaisesRegex(ValueError, 'Unsafe'):
            self.first_boot()
        self.assertFalse((self.root / 'finite-home-seed.service').exists())
        self.assertFalse(os.path.lexists(self.dropin))
        self.assertFalse(os.path.lexists(self.ready))

    def test_refuses_desktop_collisions_before_publishing_any_links(self):
        self.assemble()
        for link in self.desktop:
            with self.subTest(link=link):
                link.parent.mkdir(parents=True, exist_ok=True)
                for kind in ('file', 'symlink'):
                    if kind == 'file':
                        link.write_text('keep')
                    else:
                        link.symlink_to('/unexpected')
                    with self.assertRaisesRegex(ValueError, 'Unexpected desktop'):
                        self.first_boot()
                    self.assertEqual([p for p in self.desktop if os.path.lexists(p)], [link])
                    self.assertFalse(os.path.lexists(self.dropin))
                    self.assertFalse(os.path.lexists(self.ready))
                    if kind == 'file':
                        self.assertEqual(link.read_text(), 'keep')
                    else:
                        self.assertEqual(os.readlink(link), '/unexpected')
                    link.unlink()

    def test_refuses_tampered_session_inputs_and_writable_parent(self):
        tree = self.assemble()
        for name in {link.name for link in self.desktop}:
            staged = self.config / name
            staged.chmod(0o666)
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, 'Unsafe'):
                self.first_boot()
            staged.chmod(0o755 if name == '90-finite-nix' else 0o644)
        (tree / 'etc/systemd/user-environment-generators').chmod(0o777)
        with self.assertRaisesRegex(ValueError, 'Unsafe'):
            self.first_boot()
        self.assertFalse(any(os.path.lexists(p) for p in self.desktop + [self.dropin, self.ready]))

    def test_first_boot_resumes_an_interrupted_session_setup(self):
        self.assemble()
        symlink = Path.symlink_to

        def interrupt(path, target, *args, **kwargs):
            if path == self.desktop[-1]:
                raise OSError('interrupted')
            return symlink(path, target, *args, **kwargs)

        with patch.object(Path, 'symlink_to', interrupt), self.assertRaisesRegex(OSError, 'interrupted'):
            self.first_boot()
        self.assertFalse(os.path.lexists(self.ready))
        self.assertTrue(self.embedded.exists() and self.foundation.exists())
        self.assertTrue(self.desktop[0].is_symlink())
        self.first_boot()
        self.assert_installed('determinate')

    def test_build_requires_a_regular_vendor_cleanup_list(self):
        self.cleanup.unlink()
        self.cleanup.symlink_to(self.archive)
        with self.assertRaisesRegex(ValueError, 'cleanup list'):
            self.assemble()
        self.assertEqual(hashlib.sha256(self.archive.read_bytes()).hexdigest(), self.digest)

    def test_finite_ujust_preserves_the_vendor_command(self):
        tree = self.assemble()
        installed = tree / 'var/usrlocal/bin/ujust'
        self.assertEqual(installed.read_bytes(), (ASSETS / 'ujust').read_bytes())
        self.assertEqual(installed.stat().st_mode & 0o777, 0o755)
        self.assertFalse((tree / 'usr/bin/ujust').exists())

    def test_build_rejects_links_and_collisions(self):
        (self.vendor / 'var/lib').symlink_to(self.root)
        with self.assertRaisesRegex(ValueError, 'link'):
            self.assemble()
        self.assertFalse((self.root / 'finite-installer').exists())
        shutil.rmtree(self.work / 'finite-installer')
        (self.vendor / 'var/lib').unlink()
        (self.units / INSTALL['UNIT']).write_text('vendor')
        with self.assertRaises(FileExistsError):
            self.assemble()

    def test_default_and_retry(self):
        self.assemble()
        fail = self.seed / 'fail'
        fail.touch()
        with self.assertRaises(subprocess.CalledProcessError) as error:
            self.first_boot()
        self.assertEqual(error.exception.returncode, 19)
        fail.unlink()
        self.assertEqual(set(self.seed.iterdir()), {self.seed / 'provider', self.embedded, self.foundation})
        self.first_boot()
        self.assert_installed('determinate')
        self.assertEqual((self.state / 'control/payload.sha256').read_text(), self.digest + '\n')
        self.assertTrue((self.state / 'control/provision-nix.sh').is_file())
        self.assertEqual((self.state / 'xps9350-webcam/README.md').read_text(), 'hardware')

    def assert_installed(self, provider):
        self.assertEqual(self.operations, ['import', 'query', 'verify', 'metadata', 'mount', 'reload', 'start', 'active'])
        for link in self.nami:
            self.assertTrue(link.samefile(self.config / 'nami-daemon.service'))
        for link in self.desktop:
            self.assertTrue(link.is_symlink())
            self.assertTrue(link.samefile(self.config / link.name))
            self.assertEqual(link.stat().st_mode & 0o777, 0o755 if link.name == '90-finite-nix' else 0o644)
            self.assertEqual(link.parent.stat().st_mode & 0o777, 0o755)
            if link.parent.name.endswith('.wants'):
                self.assertEqual(os.readlink(link), '../' + link.name)
        self.assertFalse(os.path.lexists(self.dropin))
        self.assertFalse(self.embedded.exists())
        self.assertFalse(self.foundation.exists())
        self.assertFalse(self.ready.is_symlink())
        self.assertEqual(self.ready.stat().st_mode & 0o777, 0o444)
        self.assertEqual(json.loads(self.ready.read_bytes())['rev'], REVISION)
        self.assertEqual(json.loads((self.state / 'control/runtime.json').read_bytes()),
                         {'provider': provider, 'runtime': RUNTIMES[provider]})
        self.assertEqual(os.readlink(self.state / 'home-tools'), TOOLS)
        self.assertEqual(os.readlink(self.state / 'runtime-bin'), RUNTIMES[provider] + '/bin')
        for tool in ('foundation', 'finite-configure', 'finite-home-update', 'nh'):
            self.assertEqual(os.readlink(self.state / 'bin' / tool), '/etc/finite-nix/finite-home-command')
        self.assertEqual(os.readlink(self.roots / Path(TOOLS).name), TOOLS)

    def test_community_and_malformed_selection(self):
        self.assemble()
        for value in ('', 'other\n', 'community\ndeterminate\n', 'community'):
            (self.seed / 'provider').write_text(value)
            with self.assertRaisesRegex(ValueError, 'selection'):
                self.first_boot()
            self.assertFalse(self.state.exists())
        (self.seed / 'provider').write_text('community\n')
        self.first_boot()
        self.assert_installed('community')

    def test_foundation_failures_keep_both_payloads_and_support_retry(self):
        self.assemble()
        for stage in ('import', 'incomplete', 'query', 'missing', 'verify', 'metadata', 'revision', 'mount'):
            with self.subTest(stage=stage):
                error = ValueError if stage in ('incomplete', 'missing', 'revision') else subprocess.CalledProcessError
                with self.assertRaises(error):
                    self.first_boot(stage)
                self.assertFalse(any(os.path.lexists(p) for p in self.desktop))
                self.assertFalse(os.path.lexists(self.ready))
                self.assertEqual(self.embedded.read_bytes(), self.archive.read_bytes())
                self.assertEqual(self.foundation.read_bytes(), self.export.read_bytes())
        self.first_boot()
        self.assert_installed('determinate')

    def test_cannot_publish_readiness_after_failed_copy_or_mismatched_runtime(self):
        self.assemble()
        with patch.object(shutil, 'copytree', side_effect=OSError('copy failed')):
            with self.assertRaisesRegex(OSError, 'copy failed'):
                self.first_boot()
        self.assertFalse(os.path.lexists(self.ready))
        with self.assertRaisesRegex(ValueError, 'runtime'):
            self.first_boot('runtime')
        self.assertFalse(os.path.lexists(self.ready))
        self.assertFalse(os.path.lexists(self.dropin))
        self.assertEqual(self.operations, [])
        self.first_boot()
        self.assert_installed('determinate')

    def test_wrong_native_store_prevents_desktop_hooks(self):
        self.assemble()
        with self.assertRaisesRegex(ValueError, 'Native Nix mount'):
            self.first_boot('other-store')
        self.assertFalse(any(os.path.lexists(p) for p in self.desktop + [self.ready, self.dropin]))
        self.assertTrue(self.embedded.exists() and self.foundation.exists())

    def test_rejects_existing_gc_root_or_manager_override_with_wrong_target(self):
        self.assemble()
        for link in (self.roots / Path(TOOLS).name, self.dropin):
            with self.subTest(link=link):
                link.parent.mkdir(parents=True, exist_ok=True)
                link.symlink_to('/unexpected')
                with self.assertRaisesRegex(ValueError, 'Unexpected'):
                    self.first_boot()
                self.assertEqual(os.readlink(link), '/unexpected')
                self.assertFalse(os.path.lexists(self.ready))
                link.unlink()

    def test_foundation_receipt_and_archive_checked_before_nix_setup(self):
        self.assemble()
        original = json.loads(self.receipt.read_bytes())
        for key, value in (('revision', 'main'), ('tools', DEPENDENCY), ('archiveSha256', '1' * 64)):
            self.receipt.write_text(json.dumps({**original, key: value}))
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, 'Foundation'):
                self.first_boot()
        self.receipt.write_text(json.dumps(original))
        self.foundation.unlink()
        self.foundation.symlink_to(self.export)
        with self.assertRaisesRegex(ValueError, 'Unsafe'):
            self.first_boot()
        self.foundation.unlink()
        self.foundation.write_bytes(b'corrupt')
        with self.assertRaisesRegex(ValueError, 'Foundation'):
            self.first_boot()
        self.assertFalse(self.state.exists())

    def test_refuses_tampered_linked_or_writable_payload_before_extraction(self):
        self.assemble()
        self.embedded.chmod(0o666)
        with self.assertRaisesRegex(ValueError, 'Unsafe'):
            self.first_boot()
        self.embedded.unlink()
        self.embedded.symlink_to(self.archive)
        with self.assertRaisesRegex(ValueError, 'Unsafe'):
            self.first_boot()
        self.embedded.unlink()
        self.embedded.write_bytes(b'corrupt')
        with self.assertRaisesRegex(ValueError, 'digest'):
            self.first_boot()
        self.assertFalse(self.state.exists())


if __name__ == '__main__':
    unittest.main()
