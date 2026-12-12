#!/usr/bin/env python3
"""No package manager mutations: mock the bounded transaction boundary."""
import copy
import importlib.util
from pathlib import Path
import subprocess
import tempfile
import re
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('remediate', ROOT / 'files/scripts/security-remediate.py')
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
POLICY = mod.load_policy(ROOT / 'files/scripts/security-remediation.json')


def fixture_compare(a, b):
    # These fixtures share epoch/release/suffix; native RPM covers the full EVR
    # grammar independently. Numeric components make 3.14.10 newer than 3.14.8.
    key = lambda value: tuple(map(int, re.findall(r'\d+', value)))
    return (key(a) > key(b)) - (key(a) < key(b))


class Remediation(unittest.TestCase):
    def test_inventory_preserves_signing_key_pseudo_package(self):
        output = 'gpg-pubkey\t0:38ab71f4-60242b08\t(none)\npython3\t0:3.14.8-1.fc44\tx86_64'
        calls = []
        def runner(command):
            calls.append(command)
            return output
        inventory = mod.inventory(runner)
        self.assertEqual(inventory['gpg-pubkey'], [('0:38ab71f4-60242b08', '(none)')])
        self.assertEqual(inventory['python3'], [('0:3.14.8-1.fc44', 'x86_64')])
        self.assertEqual(calls[0][:2], ['rpm', '-qa'])

    def test_inventory_rejects_other_missing_arch_and_malformed_fields(self):
        for output in ('python3\t0:3.14.8-1.fc44\t(none)', 'gpg-pubkey\tinvalid\t(none)',
                       'python3\t0:3.14.8-1.fc44', 'python3\t0:3.14.8-1.fc44\tx86_64\textra'):
            with self.subTest(output=output), self.assertRaisesRegex(ValueError, 'Malformed RPM inventory record:'):
                mod.inventory(lambda command: output)

    def test_native_signing_key_inventory_if_available(self):
        import shutil
        if not shutil.which('rpm'):
            self.skipTest('RPM not present')
        result = subprocess.run(['rpm', '-q', 'gpg-pubkey', '--qf', '%{NAME}\t%{EPOCHNUM}:%{VERSION}-%{RELEASE}\t%{ARCH}\n'],
                                text=True, capture_output=True)
        if result.returncode:
            self.skipTest('No installed signing-key pseudo-package')
        inventory = mod.inventory(lambda command: result.stdout.strip())
        self.assertTrue(inventory['gpg-pubkey'])

    def test_reviewed_targets(self):
        self.assertEqual(set(POLICY['packages']), {
            'hplip', 'hplip-common', 'hplip-libs', 'libsane-hpaio',
            'python-unversioned-command', 'python3', 'python3-libs',
            'libX11', 'libX11-common', 'libX11-xcb',
            'tesseract-common', 'tesseract-libs', 'freerdp-libs', 'libwinpr',
            'sudo', 'sudo-python-plugin', 'curl', 'libcurl', 'libcurl-minimal',
            'python3-pillow', 'libsoup3',
        })

    def exercise(self, after=None, current='0:3.14.7-1.fc44', failure=False, fedora='44'):
        current = current.replace('.fc44', '.fc' + fedora)
        before = {'python3': [(current, 'x86_64')], 'kernel-core': [('0:7.2.5-200.fc44', 'x86_64')]}
        if after is None:
            after = copy.deepcopy(before)
            after['python3'] = [('0:3.14.10-1.fc' + fedora, 'x86_64')]
        commands = []
        def run(args):
            commands.append(args)
            if args[:2] == ['dnf5', '-y']:
                if failure:
                    raise subprocess.CalledProcessError(1, args)
                return ''
            self.assertEqual(args, ['rpm', '--eval', '%{fedora}'])
            return fedora
        with patch.object(mod, 'run', run), patch.object(mod, 'inventory', side_effect=[before, after]), patch.object(mod, 'compare', fixture_compare):
            mod.remediate(POLICY)
        return commands

    def test_installed_only_bounded_transaction(self):
        command = self.exercise()[-1]
        self.assertIn('python3 >= 0:3.14.10-1.fc44', command)
        self.assertFalse(any(arg.startswith('hplip ') for arg in command))
        for arg in ('--disable-repo=*', '--enable-repo=fedora', '--enable-repo=updates', '--setopt=*.gpgcheck=1', '--setopt=*.skip_if_unavailable=False', '--no-allow-downgrade', '--exclude=kernel*,bootc*,rpm-ostree*,ostree*'):
            self.assertIn(arg, command)
        self.assertNotIn('--allowerasing', command)
        self.assertNotIn('--skip-unavailable', command)

    def test_curl_floor_preserves_the_installed_library_variant(self):
        before = {'curl': [('0:8.18.0-10.fc44', 'x86_64')],
                  'libcurl-minimal': [('0:8.18.0-10.fc44', 'x86_64')],
                  'kernel-core': [('0:7.2.9-201.fc44', 'x86_64')]}
        after = copy.deepcopy(before)
        for name in ('curl', 'libcurl-minimal'):
            after[name] = [('0:8.18.0-12.fc44', 'x86_64')]
        commands = []
        def run(args):
            commands.append(args)
            return '44' if args == ['rpm', '--eval', '%{fedora}'] else ''
        with patch.object(mod, 'run', run), patch.object(mod, 'inventory', side_effect=[before, after]), \
                patch.object(mod, 'compare', lambda a,b: (a>b)-(a<b)):
            mod.remediate(POLICY)
        self.assertIn('curl >= 0:8.18.0-12.fc44', commands[-1])
        self.assertIn('libcurl-minimal >= 0:8.18.0-12.fc44', commands[-1])
        self.assertFalse(any(arg.startswith('libcurl ') for arg in commands[-1]))
        replaced = {key:value for key,value in after.items() if key != 'libcurl-minimal'}
        replaced['libcurl'] = [('0:8.18.0-12.fc44', 'x86_64')]
        with patch.object(mod, 'run', run), patch.object(mod, 'inventory', side_effect=[before, replaced]), \
                patch.object(mod, 'compare', lambda a,b: (a>b)-(a<b)), self.assertRaisesRegex(ValueError, 'floor not satisfied'):
            mod.remediate(POLICY)

    def test_no_network_if_current(self):
        self.assertEqual(len(self.exercise(current='0:3.14.10-1.fc44')), 1)

    def test_pillow_and_soup_floors_preserve_signed_stable_repositories_and_architectures(self):
        expected = {'python3-pillow': '0:12.3.0-7.fc44', 'libsoup3': '0:3.6.6-11.fc44'}
        self.assertEqual({name: POLICY['packages'][name]['minimumEVR'] for name in expected}, expected)
        before = {'python3-pillow': [('0:12.3.0-4.fc44', 'x86_64')],
                  'libsoup3': [('0:3.6.6-10.fc44', 'i686'), ('0:3.6.6-10.fc44', 'x86_64')],
                  'kernel-core': [('0:7.2.9-201.fc44', 'x86_64')]}
        fixed = {name: [(expected[name], arch) for _, arch in values] if name in expected else values
                 for name, values in before.items()}
        commands = []
        def run(args):
            commands.append(args)
            return '44' if args == ['rpm', '--eval', '%{fedora}'] else ''
        def attempt(after):
            with patch.object(mod, 'run', run), patch.object(mod, 'inventory', side_effect=[before, after]), \
                    patch.object(mod, 'compare', lambda a, b: (a > b) - (a < b)):
                mod.remediate(POLICY)
        attempt(fixed)
        command = commands[-1]
        for name, floor in expected.items():
            self.assertIn(f'{name} >= {floor}', command)
        for flag in ('--refresh', '--disable-repo=*', '--enable-repo=fedora', '--enable-repo=updates',
                     '--setopt=gpgcheck=1', '--setopt=*.gpgcheck=1', '--setopt=*.skip_if_unavailable=False',
                     '--no-allow-downgrade', '--exclude=kernel*,bootc*,rpm-ostree*,ostree*'):
            self.assertIn(flag, command)
        self.assertEqual([arg for arg in command if ' >= ' in arg],
                         ['libsoup3 >= 0:3.6.6-11.fc44', 'python3-pillow >= 0:12.3.0-7.fc44'])
        for name in expected:
            old = copy.deepcopy(fixed); old[name] = before[name]
            with self.subTest(package=name, failure='old'), self.assertRaisesRegex(ValueError, 'floor not satisfied'):
                attempt(old)
            missing = copy.deepcopy(fixed); del missing[name]
            with self.subTest(package=name, failure='missing'), self.assertRaisesRegex(ValueError, 'floor not satisfied'):
                attempt(missing)
        reduced = copy.deepcopy(fixed); reduced['libsoup3'] = [('0:3.6.6-11.fc44', 'x86_64')]
        with self.assertRaisesRegex(ValueError, 'installed architectures'):
            attempt(reduced)

    def test_python_family_floor_applies_to_both_profiles_and_fails_closed(self):
        names = ('python-unversioned-command', 'python3', 'python3-libs')
        floor = '0:3.14.10-1.fc44'
        for name in names:
            self.assertEqual(POLICY['packages'][name]['minimumEVR'], floor)
            self.assertIn('CVE-2026-12345', POLICY['packages'][name]['advisories'])
            self.assertIn('CVE-2026-19445', POLICY['packages'][name]['advisories'])
            self.assertEqual(POLICY['packages'][name]['source'],
                             'https://bodhi.fedoraproject.org/updates/FEDORA-2026-2a34d74310')
        self.assertIn('security-remediate.py', (ROOT/'recipes/shared/base.yml').read_text())
        for profile in ('finite', 'finite-dev'):
            self.assertIn('from-file: shared/base.yml', (ROOT/f'recipes/{profile}.yml').read_text())
            for old in ('0:3.14.8-1.fc44', '0:3.14.9-1.fc44'):
                before = {'python-unversioned-command': [(old, 'noarch')],
                          'python3': [(old, 'x86_64')],
                          'python3-libs': [(old, 'i686'), (old, 'x86_64')],
                          'kernel-core': [('0:7.2.11-200.fc44', 'x86_64')]}
                fixed = {name: [(floor, arch) for _,arch in values] if name in names else values
                         for name,values in before.items()}
                commands = []
                def run(args):
                    commands.append(args)
                    return '44' if args == ['rpm', '--eval', '%{fedora}'] else ''
                def attempt(after):
                    with patch.object(mod, 'run', run), patch.object(mod, 'inventory', side_effect=[before,after]), \
                            patch.object(mod, 'compare', fixture_compare):
                        mod.remediate(POLICY)
                with self.subTest(profile=profile, old=old):
                    attempt(fixed)
                    command = commands[-1]
                    self.assertEqual([arg for arg in command if ' >= ' in arg],
                                     [f'{name} >= {floor}' for name in names])
                    for flag in ('--refresh', '--disable-repo=*', '--enable-repo=fedora', '--enable-repo=updates',
                                 '--setopt=gpgcheck=1', '--setopt=*.gpgcheck=1', '--setopt=*.skip_if_unavailable=False',
                                 '--no-allow-downgrade', '--exclude=kernel*,bootc*,rpm-ostree*,ostree*'):
                        self.assertIn(flag, command)
                    for name in names:
                        stale = copy.deepcopy(fixed); stale[name] = before[name]
                        with self.assertRaisesRegex(ValueError, 'floor not satisfied'): attempt(stale)
                        absent = copy.deepcopy(fixed); del absent[name]
                        with self.assertRaisesRegex(ValueError, 'floor not satisfied'): attempt(absent)
                    reduced = copy.deepcopy(fixed); reduced['python3-libs'] = [(floor, 'x86_64')]
                    with self.assertRaisesRegex(ValueError, 'installed architectures'): attempt(reduced)
        self.assertEqual(len(self.exercise(current='0:3.14.11-1.fc44')), 1)

    def test_missing_package_fails(self):
        with self.assertRaisesRegex(ValueError, 'floor not satisfied'):
            self.exercise(after={'kernel-core': [('0:7.2.5-200.fc44', 'x86_64')]})

    def test_old_package_fails(self):
        with self.assertRaisesRegex(ValueError, 'floor not satisfied'):
            self.exercise(after={'python3': [('0:3.14.7-1.fc44', 'x86_64')], 'kernel-core': [('0:7.2.5-200.fc44', 'x86_64')]})

    def test_boot_stack_changed_fails(self):
        with self.assertRaisesRegex(ValueError, 'protected boot stack'):
            self.exercise(after={'python3': [('0:3.14.10-1.fc44', 'x86_64')]})

    def test_new_vulnerable_family_dependency_fails(self):
        with self.assertRaisesRegex(ValueError, 'floor not satisfied for dependency'):
            self.exercise(after={
                'python3': [('0:3.14.10-1.fc44', 'x86_64')],
                'kernel-core': [('0:7.2.5-200.fc44', 'x86_64')],
                'python3-libs': [('0:3.14.7-1.fc44', 'x86_64')],
            })

    def test_transaction_failure_fails(self):
        with self.assertRaises(subprocess.CalledProcessError):
            self.exercise(failure=True)

    def test_invalid_policy(self):
        import json
        for mutate in (lambda p: p.update(schema=True), lambda p: p.update(packages={}), lambda p: p['packages']['python3'].update(minimumEVR='0:1-1.fc45'), lambda p: p['packages'].update({'kernel-core': p['packages']['python3']}), lambda p: p['packages']['python3'].update(minimumEVR='";evil')):
            p = copy.deepcopy(POLICY)
            mutate(p)
            with patch.object(Path, 'read_text', return_value=json.dumps(p)), self.assertRaises(ValueError):
                mod.load_policy('unused')

    def test_lua_injection_rejected(self):
        with self.assertRaises(ValueError):
            mod.compare('";evil', '0:1-1.fc44')

    def test_comparator_fail_closed(self):
        with patch.object(mod, 'run', return_value='unexpected'), self.assertRaises(ValueError):
            mod.compare('0:1-1.fc44', '0:2-1.fc44')

    def test_upstream_base_selects_repository_release_without_rewriting_security_floors(self):
        for fedora in ('44', '45', '46'):
            with self.subTest(fedora=fedora):
                command = self.exercise(fedora=fedora)[-1]
                self.assertIn('--releasever=' + fedora, command)
                self.assertIn('python3 >= ' + POLICY['packages']['python3']['minimumEVR'], command)
                self.assertEqual(len(self.exercise(current='0:3.15.0-1.fc44', fedora=fedora)), 1)

    def test_invalid_base_release_fails_before_inventory_or_transaction(self):
        for fedora in ('%{fedora}', '', '45;evil', '45\n46', '045', 'rawhide'):
            with self.subTest(fedora=fedora), patch.object(mod, 'run', return_value=fedora) as run, \
                    patch.object(mod, 'inventory') as inventory, self.assertRaises(ValueError):
                mod.remediate(POLICY)
            inventory.assert_not_called()
            self.assertEqual(run.call_count, 1)

    def test_fedora45_uses_the_reviewed_security_updates_for_installed_packages(self):
        updates = mod.load_policy(ROOT / 'files/scripts/security-remediation-fedora45.json')
        before = {'curl': [('0:8.21.0-12.fc45', 'x86_64')],
                  'freerdp-libs': [('2:3.33.1-1.fc45', 'x86_64')],
                  'gdm': [('1:51.1.1-1.fc45', 'x86_64')],
                  'libcurl': [('0:8.21.0-12.fc45', 'x86_64')],
                  'libwinpr': [('2:3.33.1-1.fc45', 'x86_64')],
                  'rpm-sequoia': [('0:1.10.3-1.fc45', 'x86_64')]}
        after = {'curl': [('0:8.21.0-13.fc45', 'x86_64')],
                 'freerdp-libs': [('2:3.34.1-1.fc45', 'x86_64')],
                 'gdm': [('1:51.2-1.fc45', 'x86_64')],
                 'libcurl': [('0:8.21.0-13.fc45', 'x86_64')],
                 'libwinpr': [('2:3.34.1-1.fc45', 'x86_64')],
                 'rpm-sequoia': [('0:1.10.3-2.fc45', 'x86_64')]}
        for fedora in ('44', '45'):
            with self.subTest(fedora=fedora), patch.object(mod, 'base_fedora', return_value=fedora), \
                    patch.object(mod, 'inventory', side_effect=[before, after]), \
                    patch.object(mod, 'compare', fixture_compare), patch.object(mod, 'run') as run:
                mod.remediate(POLICY, updates)
                if fedora == '45':
                    command = run.call_args.args[0]
                    self.assertIn('--releasever=45', command)
                    self.assertEqual(command[command.index('--no-allow-downgrade') + 1:], [
                        'curl >= 0:8.21.0-13.fc45', 'freerdp-libs >= 2:3.34.1-1.fc45',
                        'gdm >= 1:51.2-1.fc45', 'libcurl >= 0:8.21.0-13.fc45',
                        'libwinpr >= 2:3.34.1-1.fc45', 'rpm-sequoia >= 0:1.10.3-2.fc45'])
                else:
                    run.assert_not_called()

    def test_rclone_candidate_checks_digest_signer_identity_and_architecture(self):
        release = mod.load_policy(ROOT / 'files/scripts/security-remediation-fedora45.json')
        entry = release['packages']['rclone']
        pin = entry['pinnedRpm']
        old = [('0:1.75.2-2.fc45', 'x86_64')]
        signed = f"Header OpenPGP V4 RSA/SHA256 signature, key fingerprint: {pin['openPgpFingerprint'].lower()}: OK"
        identity = 'rclone\t0:1.76.1-6.fc45\tx86_64'
        def attempt(checksum=pin['sha256'], signature=signed, metadata=identity, installed=old):
            def run(args):
                if '--import' in args:
                    self.assertEqual(args[-1], '/usr/share/pki/rpm-gpg/RPM-GPG-KEY-fedora-45-primary')
                if '--checksig' in args:
                    return signature
                if '-qp' in args:
                    return metadata
                return ''
            with tempfile.TemporaryDirectory() as tmp, patch.object(mod, 'download') as download, \
                    patch.object(mod, 'digest', return_value=checksum), patch.object(mod, 'run', run):
                path = mod.fedora_candidate(Path(tmp), '45', 'rclone', entry, installed)
                url, destination, _ = download.call_args.args
                self.assertEqual(url, 'https://kojipkgs.fedoraproject.org/packages/rclone/1.76.1/6.fc45/'
                                      'data/signed/f577861e/x86_64/rclone-1.76.1-6.fc45.x86_64.rpm')
                self.assertEqual(path, str(destination))
        attempt()
        for change, message in (({'checksum': '0' * 64}, 'digest mismatch'),
                                ({'signature': 'Header SHA256 digest: OK'}, 'signature was not authenticated'),
                                ({'metadata': identity.replace('x86_64', 'aarch64')}, 'Unexpected Fedora RPM metadata'),
                                ({'installed': [(old[0][0], 'aarch64')]}, 'installed architectures')):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, message):
                attempt(**change)

    def test_rclone_candidate_transaction_and_skip(self):
        release = mod.load_policy(ROOT / 'files/scripts/security-remediation-fedora45.json')
        old = {'rclone': [('0:1.75.2-2.fc45', 'x86_64')]}
        fixed = {'rclone': [(release['packages']['rclone']['minimumEVR'], 'x86_64')]}
        with patch.object(mod, 'base_fedora', return_value='45'), patch.object(mod, 'compare', fixture_compare), \
                patch.object(mod, 'inventory', side_effect=[old, fixed, fixed, {}]), \
                patch.object(mod, 'fedora_candidate', return_value='/tmp/rclone.rpm') as prepare, \
                patch.object(mod, 'run') as run:
            for _ in range(3):
                mod.remediate(POLICY, release)
            prepare.assert_called_once()
            run.assert_called_once()
            args = run.call_args.args[0]
            self.assertIn('--setopt=localpkg_gpgcheck=1', args)
            self.assertEqual(args[-1], '/tmp/rclone.rpm')
            self.assertNotIn('--enable-repo=updates-testing', args)

    def test_native_rpm_comparison_if_available(self):
        import shutil
        if not shutil.which('rpm'):
            self.skipTest('RPM not in test environment; command boundary covered by mocks')
        self.assertEqual(mod.compare('2:3.31.1-1.fc44', '2:3.32.1-1.fc44'), -1)
        self.assertEqual(mod.compare('1:1.0-1.fc44', '0:99.0-1.fc44'), 1)
        self.assertEqual(mod.compare('0:1.9.17-8.p2.fc44', '0:1.9.17-10.p2.fc44'), -1)
        self.assertEqual(mod.compare('10:1-1.fc44', '2:99-1.fc44'), 1)
        self.assertEqual(mod.compare('0:1.0~rc1-1.fc44', '0:1.0-1.fc44'), -1)
        self.assertEqual(mod.compare('0:12.3.0-4.fc44', '0:12.3.0-7.fc44'), -1)
        self.assertEqual(mod.compare('0:3.6.6-10.fc44', '0:3.6.6-11.fc44'), -1)
        for old in ('0:3.14.8-1.fc44', '0:3.14.9-1.fc44'):
            self.assertEqual(mod.compare(old, '0:3.14.10-1.fc44'), -1)
        self.assertEqual(mod.compare('0:3.14.10-1.fc44', '0:3.14.10-1.fc44'), 0)
        self.assertEqual(mod.compare('0:3.14.11-1.fc44', '0:3.14.10-1.fc44'), 1)


unittest.main()
