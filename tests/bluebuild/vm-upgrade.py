#!/usr/bin/env python3
"""Exercise bounded VM transfer, failure propagation and durable redaction."""
import importlib.util
import json
import os
import shlex
import subprocess
import sys
import tarfile
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('upgrade', ROOT / 'scripts/bluebuild/vm-upgrade.py')
upgrade = importlib.util.module_from_spec(spec)
spec.loader.exec_module(upgrade)
dev_spec = importlib.util.spec_from_file_location('dev_runtime', ROOT / 'scripts/bluebuild/check-vm-dev.py')
dev_runtime = importlib.util.module_from_spec(dev_spec)
dev_spec.loader.exec_module(dev_runtime)


class DeveloperRuntime(unittest.TestCase):
    def test_opt_in_and_rootless_checks_fail_closed(self):
        package = 'kiri-lite-0.3.0-1.x86_64'
        states = 'ActiveState=inactive\nUnitFileState=disabled'
        cases = ({}, {'profile': 'finite'}, {'serial': 'different guest'}, {'podmanMode': 'false'},
                 {'serviceState': 'ActiveState=active\nUnitFileState=disabled'},
                 {'unrelatedOwner': True}, {'newMember': ['finite-test']})
        for case in cases:
            with self.subTest(case=case), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                profile = root / 'profile'
                profile.write_text(case.get('profile', 'finite-dev'))

                def capture(*args, stdin=None):
                    if args[0] == 'systemd-detect-virt':
                        return 'kvm'
                    if args[:3] == ('sudo', '-n', 'cat'):
                        return case.get('serial', dev_runtime.SERIAL)
                    if args[0] == 'getenforce':
                        return 'Enforcing'
                    if args[0] == 'systemctl':
                        return case.get('serviceState', states)
                    if args[0] == dev_runtime.PODMAN[0]:
                        return case.get('podmanMode', 'true')
                    if args[-1] == dev_runtime.PODMAN[0]:
                        return 'podman'
                    if args[1] == '-qf' and case.get('unrelatedOwner'):
                        return 'other-package'
                    if args[0] == 'rpm':
                        return package
                    self.fail(f'Unexpected command {args}')

                account = SimpleNamespace(pw_name='finite-test', pw_gid=1000)
                group = SimpleNamespace(gr_mem=case.get('newMember', []), gr_gid=701)
                with patch.multiple(dev_runtime, PROFILE=profile, HOST_ACCESS_POLICY=root / 'polkit',
                                    KIRI_SOCKET=root / 'kiri.sock', DOCKER_SOCKET=root / 'docker.sock',
                                    capture=capture), patch.object(dev_runtime, 'check_offline_container') as smoke, \
                        patch.object(dev_runtime.os, 'geteuid', return_value=1000), \
                        patch.object(dev_runtime.pwd, 'getpwuid', return_value=account), \
                        patch.object(dev_runtime.pwd, 'getpwall', return_value=[account]), \
                        patch.object(dev_runtime.grp, 'getgrnam', return_value=group):
                    if case:
                        with self.assertRaises(ValueError):
                            dev_runtime.probe()
                        smoke.assert_not_called()
                    else:
                        self.assertEqual(dev_runtime.probe(), {'schema': 1, 'kiriPackage': package,
                            'kiriDisabled': True, 'rootlessPodman': True, 'offlineContainer': True})
                        smoke.assert_called_once_with()

    def test_local_fixture_uses_exact_image_with_no_pull_and_cleans_up(self):
        image = 'a' * 64
        for prefix, failure in (('', False), ('sha256:', False), ('sha256:', True)):
            with self.subTest(prefix=prefix, failure=failure), tempfile.TemporaryDirectory() as temporary:
                binary = Path(temporary) / 'kiri'
                binary.write_bytes(b'fixture binary')
                commands = []

                def capture(*args, stdin=None):
                    commands.append(args)
                    if args[2] == 'import':
                        with tarfile.open(fileobj=stdin) as archive:
                            self.assertEqual(archive.getnames(), ['kiri'])
                            self.assertEqual(archive.extractfile('kiri').read(), binary.read_bytes())
                        return prefix + image
                    if args[2:3] == ('run',) and failure:
                        raise subprocess.CalledProcessError(1, args)
                    return 'kiri 0.3.0'

                def record_command(*args, stdin=None):
                    if args[0] == binary:
                        return 'kiri 0.3.0'
                    return capture(*args, stdin=stdin)

                with patch.multiple(dev_runtime, KIRI=binary, capture=record_command):
                    if failure:
                        with self.assertRaises(subprocess.CalledProcessError):
                            dev_runtime.check_offline_container()
                    else:
                        dev_runtime.check_offline_container()
                self.assertEqual(commands, [
                    (*dev_runtime.PODMAN, 'import', '--quiet', '--arch=amd64', '--os=linux', '-'),
                    (*dev_runtime.PODMAN, 'run', '--rm', '--pull=never', '--network=none', '--read-only',
                     '--user=65534:65534', '--cap-drop=ALL', '--security-opt=no-new-privileges',
                     image, '/kiri', '--version'),
                    (*dev_runtime.PODMAN, 'image', 'rm', image),
                ])

    def test_local_fixture_rejects_tags_and_incomplete_image_ids(self):
        with tempfile.TemporaryDirectory() as temporary:
            binary = Path(temporary) / 'kiri'
            binary.write_bytes(b'fixture binary')
            for identity in ('localhost/fixture:latest', 'sha256:abc', 'sha512:' + 'a' * 64):
                with self.subTest(identity=identity), patch.multiple(dev_runtime, KIRI=binary), \
                        patch.object(dev_runtime, 'capture', return_value=identity) as command:
                    with self.assertRaisesRegex(ValueError, 'Unexpected fixture image identity'):
                        dev_runtime.check_offline_container()
                    command.assert_called_once()

    def test_candidate_boot_wiring_preserves_predecessor_and_rollback(self):
        source = (ROOT / 'scripts/bluebuild/vm-acceptance.sh').read_text()
        self.assertIn(f"-smbios 'type=1,serial={dev_runtime.SERIAL}'", source)
        self.assertIn('if [[ -z $target ]]; then check_developer_runtime first-boot; fi', source)
        self.assertEqual(source.count('check_developer_runtime updated'), 1)
        self.assertNotIn('check_developer_runtime rollback', source)
        self.assertGreater(source.index('check_developer_runtime updated'),
                           source.index('"$state/target-manifest.json" >/dev/null'))
        self.assertIn('ssh "${ssh_args[@]}" python3 - <scripts/bluebuild/check-vm-dev.py', source)


class Upgrade(unittest.TestCase):
    def test_home_initializer_cannot_consume_following_remote_script_commands(self):
        source = (ROOT / 'scripts/bluebuild/vm-functional.sh').read_text()
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            initializer = home / 'initializer.py'
            initializer.write_text('import pathlib,sys\npathlib.Path.home().joinpath("initializer-input").write_text(sys.stdin.read())\n')
            for entry in ('home-init --capabilities', 'home-init --profile', 'home-first-login'):
                with self.subTest(entry=entry):
                    program = '/usr/libexec/finite/' + entry.split()[0]
                    command = next(line for line in source.splitlines() if '/usr/libexec/finite/' + entry in line)
                    command = command.replace(program, shlex.join([sys.executable, str(initializer)]))
                    script = command + '\nprintf "created\\n" >"$HOME/following-command"\n'
                    subprocess.run(['bash', '-s'], input=script, text=True, check=True,
                                   env={**os.environ, 'HOME': str(home)})
                    self.assertEqual((home / 'initializer-input').read_text(), '')
                    self.assertEqual((home / 'following-command').read_text(), 'created\n')

    def test_guest_first_login_selector_returns_only_the_fixture_selection(self):
        source = (ROOT / 'scripts/bluebuild/vm-functional.sh').read_text()
        selector = source.split("<<'SELECTOR'\n", 1)[1].split('\nSELECTOR', 1)[0]
        for selection, mode, expected in (('base', '--list', ''), ('developer', '--list', 'developer\n'),
                                          ('developer', '--error', '')):
            with self.subTest(selection=selection, mode=mode), tempfile.TemporaryDirectory() as temporary:
                receipt = Path(temporary) / 'used'
                result = subprocess.run(['bash', '-c', selector, 'zenity', mode], text=True,
                                        capture_output=True, check=True,
                                        env={**os.environ, 'FINITE_VM_SELECTION': selection,
                                             'FINITE_VM_SELECTOR_RECEIPT': str(receipt)})
                self.assertEqual(result.stdout, expected)
                self.assertEqual(receipt.exists(), mode == '--list')

    def test_foundation_timings_are_optional_bounded_and_preserve_partial_failure(self):
        import io
        timing_spec = importlib.util.spec_from_file_location('foundation_guest_timing', ROOT / 'scripts/bluebuild/guest-timings.py')
        timing = importlib.util.module_from_spec(timing_spec)
        timing_spec.loader.exec_module(timing)
        record = {'schema': 1, 'kind': 'foundation-stage-timing', 'authorizesPublication': False,
                  'stage': 'initialization', 'startedAt': '2026-10-27T01:00:00+00:00',
                  'seconds': 12.5, 'outcome': 'error', 'status': 7}
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'timings.json'
            stream = 'FOUNDATION_TIMING ' + json.dumps(record) + '\nFINITE_GUEST_STAGE home-init 13 7\n'
            rows = timing.collect(io.StringIO(stream), path, io.StringIO())
            self.assertEqual(rows, [{'stage': 'home-init', 'seconds': 13, 'status': 7}])
            self.assertEqual(json.loads(path.read_text())['foundation'], {'schema': 1, 'stages': [record], 'rejectedRecords': 0})
            invalid = [record, {**record, 'stage': '/private/path'}, {**record, 'seconds': float('nan')},
                       {**record, 'seconds': 10**800}, {**record, 'authorizesPublication': True}]
            stream = ''.join('FOUNDATION_TIMING ' + json.dumps(row) + '\n' for row in invalid)
            stream += 'FOUNDATION_TIMING ' + 'x' * 2048 + '\nFOUNDATION_TIMING invalid-json\n'
            stream += 'FOUNDATION_TIMING {"schema":1,"schema":1}\n'
            timing.collect(io.StringIO(stream), path, io.StringIO())
            value = json.loads(path.read_text())['foundation']
            self.assertEqual(value['stages'], [record])
            self.assertEqual(value['rejectedRecords'], 7)
            self.assertNotIn('/private/path', path.read_text())
            timing.collect(io.StringIO('FINITE_GUEST_STAGE home-init 1 0\n'), path, io.StringIO())
            self.assertNotIn('foundation', json.loads(path.read_text()))

    def test_optional_foundation_write_failure_does_not_fail_guest_stream(self):
        import io
        timing_spec = importlib.util.spec_from_file_location('unwritable_foundation_timing', ROOT / 'scripts/bluebuild/guest-timings.py')
        timing = importlib.util.module_from_spec(timing_spec)
        timing_spec.loader.exec_module(timing)
        class Unwritable:
            def write_text(self, value):
                raise OSError('fixture disk error')
        self.assertEqual(timing.collect(io.StringIO('FOUNDATION_TIMING invalid-json\n'), Unwritable(), io.StringIO()), [])

    def test_guest_timing_preserves_partial_failure_and_initializer_configuration(self):
        import io
        timing_spec = importlib.util.spec_from_file_location('guest_timing', ROOT / 'scripts/bluebuild/guest-timings.py')
        timing = importlib.util.module_from_spec(timing_spec)
        timing_spec.loader.exec_module(timing)
        source = (ROOT / 'scripts/bluebuild/vm-functional.sh').read_text()
        self.assertEqual(source.count('/usr/libexec/finite/home-init --profile'), 1)
        self.assertIn('export NIX_CONFIG="${NIX_CONFIG:-}', source)
        guest = source.split("<<'GUEST' 2>&1 | python3 scripts/bluebuild/guest-timings.py", 1)[1].split('\n', 1)[1].split('\nGUEST', 1)[0]
        timers = guest[:guest.index('guest_begin startup-checks')]
        script = timers + 'guest_begin startup-checks\nguest_begin home-init\nexit 7\n'
        result = subprocess.run(['bash', '-s'], input=script, text=True, capture_output=True)
        self.assertEqual(result.returncode, 7)
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'timings.json'
            timing.collect(io.StringIO(result.stdout), path, io.StringIO())
            rows = json.loads(path.read_text())['stages']
            self.assertEqual([r['stage'] for r in rows], ['startup-checks', 'home-init'])
            self.assertEqual([r['status'] for r in rows], [0, 7])
            self.assertNotIn('homebrew-setup', [r['stage'] for r in rows])

    def test_marker_is_verified_after_initialization_before_upgrade(self):
        source = (ROOT / 'scripts/bluebuild/vm-functional.sh').read_text()
        probe = source.split("<<'HOME_INITIALIZED'\n", 1)[1].split('\nHOME_INITIALIZED', 1)[0]
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            sentinel = home / 'nix-marker'
            sentinel.write_text('persistent-nix-state\n')
            configuration = home / '.config/home-manager'
            configuration.mkdir(parents=True)
            for name in ('flake.nix', 'flake.lock', 'profile.json', 'customize.nix'):
                (configuration / name).write_text('existing user fixture\n')
            probe = probe.replace("Path('/var/home/nix/finite-acceptance')", f'Path({str(sentinel)!r})')
            result = subprocess.run([sys.executable, '-c', probe, 'upgrade', 'base'], env={**os.environ, 'HOME': str(home)},
                                    text=True, capture_output=True, check=True)
            receipt = json.loads(result.stdout)
            self.assertEqual(receipt['status'], 'pass')
            self.assertTrue(receipt['checks']['nixState'])
            self.assertTrue(receipt['checks']['homeCustomization'])
            self.assertRegex(receipt['customizationSha256'], r'^[0-9a-f]{64}$')
            customization = configuration / 'customize.nix'
            self.assertTrue(customization.read_text().startswith('existing user fixture\n'))
            customization.unlink()
            result = subprocess.run([sys.executable, '-c', probe, 'upgrade', 'base'], env={**os.environ, 'HOME': str(home)},
                                    text=True, capture_output=True, check=False)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('required configuration file: customize.nix', result.stderr)
            self.assertFalse(customization.exists())

    def test_fresh_first_login_receipt_binds_preset_roles_and_bundled_source(self):
        source = (ROOT / 'scripts/bluebuild/vm-functional.sh').read_text()
        probe = source.split("<<'HOME_INITIALIZED'\n", 1)[1].split('\nHOME_INITIALIZED', 1)[0]
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            sentinel = home / 'nix-marker'
            sentinel.write_text('persistent-nix-state\n')
            configuration = home / '.config/home-manager'
            configuration.mkdir(parents=True)
            image = home / 'image'
            image.mkdir()
            probe = probe.replace("Path('/var/home/nix/finite-acceptance')", f'Path({str(sentinel)!r})')
            probe = probe.replace("Path('/usr/share/finite')", f'Path({str(image)!r})')
            (configuration / 'flake.nix').touch()
            customization = configuration / 'customize.nix'
            (image / 'profile.json').write_text(json.dumps({'foundation': 'bluefin'}))
            foundation = {'rev': 'a' * 40, 'narHash': 'sha256-fixture'}
            (image / 'foundation-source.json').write_text(json.dumps(foundation))

            for preset, roles, locked, expected in (
                ('finite', [], foundation, None),
                ('bluefin', [], foundation, 'expected preset and roles'),
                ('finite', ['developer'], foundation, 'expected preset and roles'),
                ('finite', [], {**foundation, 'rev': 'b' * 40}, 'does not match the image source'),
            ):
                with self.subTest(preset=preset, roles=roles, expected=expected):
                    customization.write_text('fixture\n')
                    (image / 'home-profile-catalog.json').write_text(json.dumps({'foundations': {'finite': {}}}))
                    (configuration / 'profile.json').write_text(json.dumps({'foundation': preset, 'roles': roles}))
                    lock = {'root': 'root', 'nodes': {'root': {'inputs': {'foundation': 'locked-foundation'}},
                                                      'locked-foundation': {'locked': locked}}}
                    (configuration / 'flake.lock').write_text(json.dumps(lock))
                    result = subprocess.run([sys.executable, '-c', probe, 'fresh', 'base'],
                                            env={**os.environ, 'HOME': str(home), 'XDG_CONFIG_HOME': str(home / '.config')},
                                            text=True, capture_output=True)
                    if expected:
                        self.assertNotEqual(result.returncode, 0)
                        self.assertIn(expected, result.stderr)
                        self.assertEqual(customization.read_text(), 'fixture\n')
                    else:
                        self.assertEqual(result.returncode, 0, result.stderr)
                        receipt = json.loads(result.stdout)
                        self.assertTrue(receipt['checks']['firstLogin'])
                        self.assertEqual(receipt['foundation'], {**foundation, 'preset': 'finite', 'roles': []})

    def test_post_upgrade_persistence_receipt_identifies_failures(self):
        source = (ROOT / 'scripts/bluebuild/vm-functional.sh').read_text()
        probe = source.split("<<'HOME_PERSISTENCE'\n", 1)[1].split('\nHOME_PERSISTENCE', 1)[0]
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            sentinel = home / 'nix-marker'
            customization = home / '.config/home-manager/customize.nix'
            customization.parent.mkdir(parents=True)
            probe = probe.replace("Path('/var/home/nix/finite-acceptance')", f'Path({str(sentinel)!r})')
            for mode in ('pass', 'missing-nix', 'changed-nix', 'missing-customization', 'changed-customization'):
                with self.subTest(mode=mode):
                    sentinel.write_text('persistent-nix-state\n')
                    customization.write_text('# VM acceptance customization\n')
                    if mode == 'missing-nix': sentinel.unlink()
                    if mode == 'changed-nix': sentinel.write_text('fixture-sensitive-data')
                    if mode == 'missing-customization': customization.unlink()
                    if mode == 'changed-customization': customization.write_text('fixture-sensitive-data')
                    result = subprocess.run([sys.executable, '-c', probe], text=True, capture_output=True,
                                            env={**os.environ, 'HOME': str(home)}, check=False)
                    receipt = json.loads(result.stdout)
                    self.assertEqual(result.returncode, int(mode != 'pass'))
                    self.assertEqual(receipt['status'], 'pass' if mode == 'pass' else 'fail')
                    self.assertEqual(receipt['checks']['nixState'], mode not in ('missing-nix', 'changed-nix'))
                    self.assertEqual(receipt['checks']['homeCustomization'], mode not in ('missing-customization', 'changed-customization'))
                    self.assertNotIn('fixture-sensitive-data', result.stdout + result.stderr)
                    if mode != 'pass':
                        self.assertIn('Post-upgrade persistence check failed:', result.stderr)

    def test_functional_failure_is_recorded_without_stopping_os_lifecycle(self):
        source = (ROOT / 'scripts/bluebuild/vm-acceptance.sh').read_text()
        functions = source.split('functional_status=0\n', 1)[1].split('activation_started=', 1)[0]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            helper = root / 'scripts/bluebuild/vm-functional.sh'
            helper.parent.mkdir(parents=True)
            # Prove a nested command failure cannot be swallowed by the caller's ||.
            helper.write_text('set -euo pipefail\nfalse\nprintf unreachable\n')
            script = 'set -euo pipefail\nstate=$PWD; secrets=$PWD; profile=finite; phase_name=upgrade; ssh_args=(); functional_status=0\n'
            script += functions + '\nrun_functional initialize\nprintf continued >os-lifecycle\nfinish_functional\n'
            for separate in ('false', 'true'):
                result = subprocess.run(['bash', '-c', 'separate_functional=' + separate + '\n' + script], cwd=root,
                                        capture_output=True, text=True, env={**os.environ, 'GITHUB_OUTPUT': str(root / ('output-' + separate))})
                self.assertEqual((root / ('output-' + separate)).read_text(), 'functional_passed=false\n')
                self.assertEqual(result.returncode, 1 if separate == 'false' else 0)
                self.assertEqual((root / 'os-lifecycle').read_text(), 'continued')
                self.assertEqual(json.loads((root / 'functional-initialize.json').read_text()),
                                 {'schema': 1, 'operation': 'initialize', 'exitCode': 1})
                self.assertNotIn('unreachable', result.stdout)

    def test_functional_helper_preserves_pipeline_failure_with_real_capture(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'luks-key').write_text('synthetic-key')
            fake = root / 'ssh'
            fake.write_text('#!' + sys.executable + '\nimport sys\n'
                            'if "tee" in sys.argv: sys.stdin.read(); sys.exit(0)\n'
                            'if "jq -er .runtime" in sys.argv[-1]:\n'
                            '    print("/nix/store/"+"a"*32+"-determinate-nix-3.24.1"); sys.exit(0)\n'
                            'if "--runtime" in sys.argv: print("{} "); sys.exit(0)\n'
                            'print("FINITE_GUEST_STAGE home-init 1 7")\nsys.exit(7)\n')
            fake.chmod(0o700)
            result = subprocess.run(['bash', 'scripts/bluebuild/vm-functional.sh', 'initialize', str(root),
                                     'finite', 'fresh', str(root / 'luks-key')], cwd=ROOT,
                                    env={**os.environ, 'PATH': str(root) + ':' + os.environ['PATH']},
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 7, result.stderr)
            self.assertFalse((root / 'initialized-home.json').exists())
            self.assertTrue(json.loads((root / 'home-init-log.json').read_text())['captureComplete'])

    def exercise(self, mode):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state = root / 'private'
            state.mkdir()
            evidence = root / 'evidence'
            (state / 'boot.log').write_text('fixture-secret')
            ssh = root / 'ssh'
            ssh.write_text('''import os, signal, sys, time
if 'bootc' not in sys.argv:
 print('guest memory and disk metrics'); sys.exit(0)
if sys.argv[-4:] != ['bootc', 'switch', '--enforce-container-sigpolicy', 'image']:
 sys.exit('missing signed upgrade or wrong target')
print('transfer fixture-secret', flush=True)
mode = sys.argv[1]
if mode == 'cancel':
 os.kill(os.getppid(), signal.SIGTERM)
if mode in ('hang', 'cancel'):
 time.sleep(30)
sys.exit(17 if mode == 'fail' else 0)
''')
            result = upgrade.supervise(state, evidence, b'fixture-secret', [sys.executable, str(ssh), mode],
                                       'image', limit=0.5, interval=0.1)
            self.assertEqual((state / 'boot.log').read_text(), 'fixture-secret')
            self.assertEqual((evidence / 'boot.log').read_text(), '[REDACTED]')
            for path in evidence.rglob('*'):
                if path.is_file():
                    self.assertNotIn(b'fixture-secret', path.read_bytes())
            self.assertIn('[REDACTED]', (evidence / 'upgrade-transfer.log').read_text())
            return result

    def test_remote_probe_shell_syntax(self):
        command = 'sudo sh -c ' + upgrade.shlex.quote(upgrade.DIAGNOSTICS)
        subprocess.run(['sh', '-n', '-c', command], check=True)

    def test_success(self):
        self.assertEqual(self.exercise('success'), 0)

    def test_failure_is_not_accepted(self):
        self.assertEqual(self.exercise('fail'), 17)

    def test_hang_is_bounded_and_retains_logs(self):
        self.assertEqual(self.exercise('hang'), 124)

    def test_cancellation_retains_logs(self):
        self.assertEqual(self.exercise('cancel'), 143)

    def test_empty_key_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaises(ValueError):
                upgrade.redactor.snapshot_logs(root, b'', root / 'output')
            self.assertFalse((root / 'output').exists())


if __name__ == '__main__':
    unittest.main()
