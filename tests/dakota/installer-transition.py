"""Exercise the exact vendor display transition before building an ISO.

No display, D-Bus, credentials or device access. The VM independently
requires the successful order, a usable seat, and a real account.
"""
import ast
import hashlib
import os
import runpy
import shutil
import stat
from pathlib import Path
from types import SimpleNamespace
import sys
import tempfile
import unittest


BRAND = runpy.run_path(str(Path(__file__).resolve().parents[2] / 'scripts/dakota/installer-branding.py'))['brand']


class Branding(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.build = Path(temp.name) / 'build.py'
        shutil.copy(INSTALLER.parent / 'build.py', self.build)
        self.installer = shutil.copytree(INSTALLER, Path(temp.name) / 'installer', symlinks=True)

    def test_only_changes_display_names_and_icon_source(self):
        BRAND(self.installer)
        original = (INSTALLER.parent / 'build.py').read_bytes()
        self.assertEqual(self.build.read_bytes(), original.replace(b':Bluefin Live:', b':Finite Live:'))
        self.assertEqual(self.build.read_bytes().count(b':Finite Live:'), 1)
        counts = {'data/org.projectbluefin.Installer.desktop': 2, 'ui/disk-selector.ui': 2,
                  'ui/install-or-live.ui': 3, 'ui/installer-window.ui': 1,
                  'ui/status-display.ui': 2, 'ui/installer.py': 7}
        for source in INSTALLER.rglob('*'):
            if not source.is_file():
                continue
            name = source.relative_to(INSTALLER).as_posix()
            original = source.read_bytes()
            actual = (self.installer / name).read_bytes()
            if name == 'icon.py':
                self.assertEqual(actual, original.replace(b'/usr/share/ublue-os/bluefin-logos',
                                                         b'/usr/share/finite/branding')
                                 .replace(b'"chicken.png"', b'"finite.png"'))
            elif name in counts:
                self.assertEqual(actual.count(b'Finite'), counts.pop(name))
                self.assertEqual(actual.replace(b'Finite', b'Bluefin'), original)
            else:
                self.assertEqual(actual, original)
        self.assertFalse(counts)
        ui = self.installer / 'ui/installer.py'
        self.assertIn("Bluefin's key", ui.read_text())
        self.assertEqual(ast.dump(method(ui, '_maybe_hand_over')),
                         ast.dump(method(INSTALLER / 'ui/installer.py', '_maybe_hand_over')))

    def test_source_drift_is_rejected_before_any_edits(self):
        path = self.installer / 'ui/installer.py'
        original = path.read_bytes()
        for altered in (original.replace(b'Bluefin Is Installed', b'Installed'), original * 2):
            path.write_bytes(altered)
            with self.assertRaisesRegex(ValueError, 'display strings'):
                BRAND(self.installer)
            self.assertEqual(path.read_bytes(), altered)
            self.assertEqual(self.build.read_bytes(), (INSTALLER.parent / 'build.py').read_bytes())


def method(path, name):
    tree = ast.parse(path.read_text())
    found, = (node for node in ast.walk(tree)
              if isinstance(node, ast.FunctionDef) and node.name == name)
    return found


def simulate(accept_display, ready_at):
    events = []
    now = 0

    def sleep(delay):
        nonlocal now
        now += delay
        if now > 60:
            raise AssertionError('Unbounded vendor wait')

    def command(*args):
        if args[0] == 'busctl' and args[-1] == 'CreateTransientDisplay':
            events.append('request')
            return SimpleNamespace(returncode=int(not accept_display), stderr='test', stdout='')
        if args == ('pgrep', '-f', 'libexec/gnome-initial-setup'):
            if now >= ready_at:
                events.append('setup')
                return SimpleNamespace(returncode=0)
            return SimpleNamespace(returncode=1)
        if args == ('loginctl', 'terminate-user', 'live'):
            events.append('logout')
            return
        raise AssertionError('Unexpected handover action')

    daemon = INSTALLER / 'daemon.py'
    env = {'__builtins__': {}, 'quiet': command, 'log': lambda _: None,
           'time': SimpleNamespace(sleep=sleep, monotonic=lambda: now)}
    for node in ast.parse(daemon.read_text()).body:
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            key = node.targets[0].id
            if key in ('LIVE_USER', 'SETUP_PROCESS', 'SETUP_WAIT_SECONDS', 'SETUP_SETTLE_SECONDS'):
                env[key] = ast.literal_eval(node.value)
    fragment = ast.Module(body=[method(daemon, '_hand_over')], type_ignores=[])
    exec(compile(fragment, str(daemon), 'exec'), env)
    env['_hand_over'](None)
    return events


class Transition(unittest.TestCase):
    def test_embedded_media_preserves_vendor_session(self):
        # Compare the exact pinned live-session builder twice in temporary
        # trees. The two archives are tiny offline fixtures, never real disks.
        vendor = runpy.run_path(str(INSTALLER.parent / 'build.py'))
        fixture = runpy.run_path(str(Path(__file__).with_name('iso-installer.py')))['Installer']()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        for source in ('daemon.py', 'ui/installer.py'):
            shutil.copyfile(INSTALLER / source, fixture.cleanup.parent / Path(source).name)
        sudoers = fixture.vendor / 'etc/sudoers.d'
        sudoers.mkdir()
        (sudoers / 'zz-dakota-live').write_text('# vendor mode fixture\n')

        def assemble(name, tree):
            root = fixture.root / name
            etc = root / 'etc'
            etc.mkdir(parents=True)
            for path in ('passwd', 'group', 'shadow', 'gshadow'):
                (etc / path).write_text('wheel:x:10:\n' if path == 'group' else '')
            vendor['live_session'](etc, root / 'var', tree)
            return {path.relative_to(root): os.readlink(path) if path.is_symlink() else
                    (stat.S_IMODE(path.stat().st_mode), hashlib.sha256(path.read_bytes()).hexdigest())
                    for path in root.rglob('*') if path.is_symlink() or path.is_file()}

        original = assemble('original', fixture.vendor)
        extension = fixture.assemble()
        embedded = assemble('embedded', extension)
        listing = fixture.cleanup.relative_to(fixture.vendor)
        self.assertEqual([p for p in original if original[p] != embedded.get(p)], [listing])
        self.assertEqual((fixture.root / 'embedded' / listing).read_bytes(),
                         fixture.cleanup.read_bytes() + b'/etc/sudoers.d/zz-finite-nix\n')
        for hook in [*fixture.desktop, fixture.dropin]:
            self.assertNotIn(hook.relative_to(extension), embedded)
        seed = Path('var/lib/finite-installer')
        self.assertEqual(embedded[seed / 'nix-provisioning.tar.gz'], (0o600, fixture.digest))
        self.assertEqual(embedded[seed / 'foundation.export.gz'], (0o600, fixture.archive_digest))

    def test_live_session_survives_until_setup(self):
        self.assertEqual(simulate(True, 4), ['request', 'setup', 'logout'])

    def test_fallback_is_not_evidence_of_handover(self):
        # Neither fallback may count as successful order in the guest.
        self.assertEqual(simulate(False, 4), ['request', 'logout'])
        self.assertEqual(simulate(True, 300), ['request', 'logout'])

    def test_gtk_requests_handover_during_migration(self):
        func = method(INSTALLER / 'ui/installer.py', '_maybe_hand_over')
        text = ast.unparse(func)
        self.assertIn("self.installer.status()[0] != 'installing'", text)
        self.assertIn('self._cover.present()', text)
        self.assertIn('GLib.timeout_add(COVER_LEAD_MS, self._hand_over)', text)
        self.assertIn('self.installer.hand_over()', ast.unparse(method(INSTALLER / 'ui/installer.py', '_hand_over')))


if __name__ == '__main__':
    INSTALLER = Path(sys.argv.pop(1))
    unittest.main()
