#!/usr/bin/env python3
"""Run the login helper against the Classic sockets and the Dakota daemon."""
import json
import os
from pathlib import Path
import subprocess
import shutil
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]


class FirstLogin(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        binaries = self.root / 'bin'
        binaries.mkdir()
        def executable(name, content):
            path = binaries / name
            path.write_text('#!' + shutil.which('bash') + '\nset -euo pipefail\n' + content)
            path.chmod(0o755)
            return str(path)
        executable('systemctl', '''
printf '%s\\n' "$*" >>"$LOGIN_ROOT/systemctl.log"
[[ $1 == is-active ]] || exit 99
# Deliberately implement systemctl's OR behavior for multiple units.
for unit in "$@"; do
  if [[ $unit == nix-daemon.socket || $unit == determinate-nixd.socket ]]; then
    [[ $ACTIVE == both || $ACTIVE == "$unit" || -f $LOGIN_ROOT/ready ]] && exit 0
  fi
done
exit 3
''')
        executable('sleep', 'touch "$LOGIN_ROOT/slept" "$LOGIN_ROOT/ready"\n')
        executable('zenity', 'touch "$LOGIN_ROOT/diagnostic"\n')
        nix = executable('nix', '''
printf '%s\\n' "$*" >>"$LOGIN_ROOT/nix.log"
[[ "$*" == 'store ping --store daemon' ]]
if [[ ${DAEMON:-ready} == stalled ]]; then
  exec timeout 30 tail -f /dev/null
fi
if [[ ${DAEMON:-ready} != ready && ! -f $LOGIN_ROOT/ready ]]; then
  echo 'Could not open the store database' >&2
  exit 1
fi
''')
        home_init = executable('home-init', """
if [[ ${1:-} == --capabilities ]]; then
  printf '%s\n' '{"schema":1,"initializeSchemas":[3],"normalizeSchemas":[3],"writeSchema":3,"catalogSchemas":[3]}'
  exit 0
fi
[[ $# == 2 && $1 == --profile ]]
cp -- "$2" "$LOGIN_ROOT/initialized"
printf '%s\\n' "$FINITE_NIX_COMMAND" >"$LOGIN_ROOT/nix-command"
""")
        (self.root / 'seed.yaml').write_text('schema: 3\n')
        (self.root / 'running.json').write_text('{}\n')
        self.env = {**os.environ, 'PATH': str(binaries) + ':' + os.environ['PATH'],
                    'LOGIN_ROOT': str(self.root), 'ACTIVE': 'both', 'FINITE_NIX_COMMAND': nix,
                    'FINITE_HOME_INIT_COMMAND': home_init, 'FINITE_NIX_WAIT_SECONDS': '0',
                    'FINITE_PROVISIONED_PROFILE_PATH': str(self.root / 'seed.yaml'),
                    'FINITE_HOME_PROFILE_PATH': str(self.root / 'absent.json'),
                    'FINITE_HOME_FLAKE_PATH': str(self.root / 'home-manager'),
                    'FINITE_RUNNING_PROFILE_PATH': str(self.root / 'running.json')}

    def run_login(self):
        return subprocess.run(['bash', str(ROOT / 'files/system/usr/libexec/finite/home-first-login')],
                              env=self.env, capture_output=True, text=True, timeout=10)

    def test_both_active_initializes(self):
        result = self.run_login()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.root / 'initialized').exists())
        self.assertFalse((self.root / 'slept').exists())

    def test_either_socket_alone_or_neither_times_out_without_initializing(self):
        for active in ('nix-daemon.socket', 'determinate-nixd.socket', 'neither'):
            self.env['ACTIVE'] = active
            with self.subTest(active=active):
                result = self.run_login()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('did not become ready within 0s', result.stderr)
                self.assertTrue((self.root / 'diagnostic').exists())
                self.assertFalse((self.root / 'initialized').exists())
                self.assertFalse((self.root / 'slept').exists())

    def test_delayed_readiness_waits_for_both(self):
        self.env.update(ACTIVE='determinate-nixd.socket', FINITE_NIX_WAIT_SECONDS='5')
        result = self.run_login()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.root / 'slept').exists())
        self.assertTrue((self.root / 'initialized').exists())

    def test_fedora_initializes_with_only_the_standard_nix_socket(self):
        self.env.update(FINITE_NIX_PROVIDER='fedora', ACTIVE='nix-daemon.socket')
        result = self.run_login()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / 'systemctl.log').read_text().splitlines(),
                         ['is-active --quiet nix-daemon.socket'])
        self.assertEqual((self.root / 'nix-command').read_text().strip(), self.env['FINITE_NIX_COMMAND'])
        self.assertTrue((self.root / 'initialized').exists())

    def test_dakota_uses_the_daemon_handshake_without_a_vendor_socket(self):
        self.env.update(FINITE_NIX_PROVIDER='dakota', ACTIVE='neither', DAEMON='failed',
                        FINITE_NIX_WAIT_SECONDS='5')
        result = self.run_login()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / 'nix.log').read_text().splitlines(), ['store ping --store daemon'] * 2)
        self.assertFalse((self.root / 'systemctl.log').exists())
        self.assertTrue((self.root / 'initialized').exists())

    def test_dakota_times_out_when_the_daemon_stalls(self):
        self.env.update(FINITE_NIX_PROVIDER='dakota', DAEMON='stalled')
        result = self.run_login()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('did not become ready within 0s', result.stderr)
        self.assertFalse((self.root / 'initialized').exists())

    def test_fedora_requires_standard_socket_and_defaults_to_rpm_client(self):
        self.env.update(FINITE_NIX_PROVIDER='fedora', ACTIVE='determinate-nixd.socket')
        del self.env['FINITE_NIX_COMMAND']
        result = self.run_login()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('did not become ready within 0s: /usr/bin/nix', result.stderr)
        self.assertFalse((self.root / 'initialized').exists())

    def test_fedora_pilot_uses_the_finite_foundation_for_a_fresh_selection(self):
        (self.root / 'seed.yaml').unlink()
        (self.root / 'running.json').write_text(json.dumps({
            'profile': 'finite-native-fedora-nix-pilot', 'foundation': 'bluefin', 'hardware': 'generic-x86_64'
        }))
        catalog = self.root / 'catalog.json'
        catalog.write_text(json.dumps({
            'schema': 3, 'profileSchema': 3,
            'profileCapabilities': {
                'schema': 1, 'initializeSchemas': [3], 'normalizeSchemas': [3], 'writeSchema': 3, 'catalogSchemas': [3]
            },
            'foundations': {'finite': {'hardware': ['generic-x86_64']}},
            'classifications': {}, 'roles': {}
        }))
        self.env.update(FINITE_NIX_PROVIDER='fedora', ACTIVE='nix-daemon.socket',
                        FINITE_FOUNDATION_CATALOG=str(catalog), FINITE_DMI_ROOT=str(self.root / 'no-dmi'))
        result = self.run_login()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads((self.root / 'initialized').read_text())['foundation'], 'finite')

    def test_existing_configuration_skips_readiness_and_initialization(self):
        config = self.root / 'home-manager'
        config.mkdir()
        for name in ('flake.nix', 'flake.lock', 'profile.json'):
            (config / name).write_text('{}')
        self.env.update(ACTIVE='neither', FINITE_NIX_WAIT_SECONDS='invalid')
        result = self.run_login()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.root / 'systemctl.log').exists())
        self.assertFalse((self.root / 'initialized').exists())


if __name__ == '__main__':
    unittest.main()
