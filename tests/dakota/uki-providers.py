"""Exercise UKI test admission and guest evidence checks without a signing key or KVM."""
import contextlib
import errno
import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import yaml

ROOT = Path(__file__).resolve().parents[2]
VM = runpy.run_path(str(ROOT / 'scripts/dakota/qualify-uki-vm.py'))
WORKFLOW = yaml.safe_load((ROOT / '.github/workflows/dakota-pilot.yml').read_text())
IMAGE = dict(manifest='manifest', root='root', ukiSha256='sha', signerDerSha256='signer')
APPARMOR = 'FINITE_UKI_VM_APPARMOR_ENFORCING\n'
AUDIT = 'FINITE_UKI_VM_AUDIT_COLLECTED\n'
FAILED_AUDIT = 'FINITE_UKI_VM_AUDIT_FAILED\n'
BOOT = ('FINITE_UKI_VM_EVIDENCE {"manifest":"manifest","composefs":{"verity":"root"},"StubPcrKernelImage":"11"}\n'
        'FINITE_UKI_VM_BOOTED_SHA sha\n' + APPARMOR + AUDIT)
USER = 'FINITE_UKI_VM_NIX_UNPRIVILEGED\n'


class ProviderChecks(unittest.TestCase):
    def test_qemu_filter_only_blocks_ring_creation_and_precedes_exec(self):
        seccomp = Mock()
        policy = seccomp.SyscallFilter.return_value
        with patch.dict(sys.modules, seccomp=seccomp), patch.object(os, 'execvp') as execute:
            launch = runpy.run_path(str(ROOT / 'scripts/dakota/tpm-qemu.py'))['main']
            args = ['-tpmdev', 'emulator,id=tpm0,chardev=chrtpm', '-device', 'tpm-tis,tpmdev=tpm0']
            policy.load.side_effect = OSError('filter rejected')
            with self.assertRaisesRegex(OSError, 'filter rejected'):
                launch(args)
            execute.assert_not_called()
            seccomp.reset_mock()
            policy.load.side_effect = None
            launch(args)
            seccomp.SyscallFilter.assert_called_once_with(defaction=seccomp.ALLOW)
            seccomp.ERRNO.assert_called_once_with(errno.EPERM)
            policy.add_rule.assert_called_once_with(seccomp.ERRNO.return_value, 'io_uring_setup')
            policy.load.assert_called_once_with()
            execute.assert_called_once_with('qemu-system-x86_64', ['qemu-system-x86_64', *args])

    def test_filtered_signed_boot_still_requires_pcr11(self):
        for bad in ('', ',"StubPcrKernelImage":"9"', ',"StubPcrKernelImage":11'):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, 'PCR 11'):
                VM['compare'](BOOT.replace(',"StubPcrKernelImage":"11"', bad), IMAGE)
        with tempfile.TemporaryDirectory() as directory, patch('subprocess.Popen') as qemu:
            work = Path(directory)
            (work / 'fresh.records').write_text('FINITE_UKI_VM_PCR11_FAILED\nFINITE_UKI_VM_EXIT 1\n')
            qemu.return_value.__enter__.return_value.wait.return_value = 0
            args = ['-tpmdev', 'emulator,id=tpm0,chardev=chrtpm']
            with self.assertRaisesRegex(ValueError, 'fresh failed measured boot'):
                VM['guest'](work, 'fresh', args, 30)
            qemu.assert_called_once()
            command = qemu.call_args.args[0]
            self.assertEqual(command[:3], ['/usr/bin/python3', '-I', str(ROOT / 'scripts/dakota/tpm-qemu.py')])
            self.assertEqual(command[-2:], args)
            self.assertIn('q35,accel=kvm,smm=on', command)

    def test_guest_requires_firmware_to_report_pcr11_before_nix(self):
        script = VM['GUEST']
        start = script.index('def variable(name):')
        probe = script[start:script.index('facts = {', start)]
        self.assertLess(start, script.index('bash "$kit/provision-nix.sh"'))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'StubPcrKernelImage-4a67b082-0a4c-41cf-b6c7-440b29bb8c4f'
            for raw in (None, b'', b'1', '9'.encode('utf-16-le'), '11'.encode('utf-16-le')):
                if raw is not None:
                    path.write_bytes(bytes(4) + raw + bytes(2))
                result = subprocess.run([sys.executable, '-c',
                                         'from pathlib import Path\nefi = Path.cwd()\n' + probe],
                                        cwd=directory, text=True, capture_output=True)
                valid = raw == '11'.encode('utf-16-le')
                self.assertEqual(result.returncode, 0 if valid else 1, result.stderr)
                self.assertEqual(result.stdout, '' if valid else 'FINITE_UKI_VM_PCR11_FAILED\n')

    def test_bootstrap_uses_create_pull_policy_and_pinned_dakota(self):
        prepare = VM['prepare']
        pin = json.loads((ROOT / 'sources/dakota-uki-verifier.json').read_text())
        image = pin['sourceImage'] + '@' + pin['sourceDigest']
        run = Mock()
        with tempfile.TemporaryDirectory() as directory, \
                patch.dict(prepare.__globals__, run=run, sparse=Mock(), sha256=Mock(return_value='wrong')):
            with self.assertRaisesRegex(ValueError, 'Bootstrap MOK'):
                prepare(Path(directory), pin)
            run.assert_called_once_with('podman', 'unshare', 'bash', '-c', VM['BOOTSTRAP'], 'bootstrap',
                                        image, pin['kernelRelease'], cwd=Path(directory))
        self.assertIn('podman create --pull=missing "$1" /bin/true', VM['BOOTSTRAP'])

    def test_validation_only_workflow_is_paired_and_has_no_secrets(self):
        self.assertEqual(WORKFLOW['permissions'], {'contents': 'read'})
        self.assertEqual(set(WORKFLOW[True]), {'push', 'workflow_dispatch'})
        self.assertNotIn('secrets.', json.dumps(WORKFLOW))
        job = WORKFLOW['jobs']['uki']
        self.assertEqual(job['needs'], 'prepare')
        self.assertNotIn('environment', job)
        self.assertNotIn('permissions', job)
        self.assertIs(job['strategy']['fail-fast'], False)
        self.assertEqual(job['name'], '${{ matrix.name }}')
        self.assertEqual(job['env']['FINITE_NIX_PROVIDER'], '${{ matrix.provider }}')
        matrix = job['strategy']['matrix']
        self.assertEqual(set(matrix), {'include'})
        self.assertCountEqual([(row['lane'], row['provider']) for row in matrix['include']],
                              [('determinate', 'determinate'), ('community', 'community'), ('installer', 'community')])
        download, = [s for s in job['steps'] if 'actions/download-artifact@' in s.get('uses', '')]
        self.assertEqual(download['with']['artifact-ids'], '${{ needs.prepare.outputs.kit-id }}')
        self.assertEqual(download['with']['digest-mismatch'], 'error')
        self.assertNotIn('github-token', download['with'])
        source = (ROOT / 'scripts/dakota/qualify-uki-providers.sh').read_text()
        self.assertIn('--validation-only --validation-key', source)
        self.assertLess(source.index('prepared-inputs.py verify-uki'), source.index('tar --extract'))
        self.assertNotIn('prepare-kit.sh', source)
        self.assertIn('--provider-roundtrip', source)

    def test_unsigned_root_and_home_export_overlap_before_sequential_seals(self):
        # Require both builders to start before either can finish. The fixture
        # runs the hosted script with no real keys, container engine or KVM.
        harness = r"""
        git() { echo "$GITHUB_SHA"; }
        install() { :; }
        wait() { touch waiting.started; builtin wait "$@"; }
        meet() {
            touch "$1.started"
            for ((i=0; i<200; i++)); do
                if [[ -f $2.started ]]; then return; fi
                sleep 0.01
            done
            return 90
        }
        nix() {
            meet home root
            [[ $FAIL != build ]] || return 17
            printf '/nix/store/%032d-home-manager-generation\n' 0
        }
        nix-store() {
            if [[ $1 == --query ]]; then
                [[ $FAIL != query ]] || return 17
                echo "$3"
            else
                [[ $1 == --export && $2 == "$(<"$kit/home")" ]]
                # Hold the export until its parent joins it, including on
                # unsigned build failure, before the cleanup trap drops the key.
                meet export waiting
                [[ -f $key ]]
                echo exported
                touch home.finished
                [[ $FAIL != export ]] || return 17
            fi
        }
        bash() {
            [[ $1 == */build-uki-root.sh ]]
            [[ $FINITE_DETERMINATE_RELEASE == "$kit/determinate-nix.json" ]]
            meet root home
            [[ $FAIL != root ]] || return 18
            touch "$2"
        }
        podman() { return 70; }
        df() { echo 'fixture 0 0 90000000'; }
        awk() {
            if [[ $1 == *MemAvailable* ]]; then
                if [[ $FAIL == serial ]]; then echo 100; else echo 9000000; fi
            else
                command awk "$@"
            fi
        }
        jq() {
            if [[ $* == *--slurpfile* && $FAIL == mismatch ]]; then return 21; fi
            echo checked
        }
        python3() {
            [[ $1 == */qualify-uki-vm.py && $(<"$kit/home.export") == exported ]]
            if [[ $2 == bootstrap ]]; then
                meet bootstrap base
                touch bootstrap.finished
                [[ $FAIL != bootstrap ]] || return 20
                return 0
            fi
            [[ ! -e $key && $FINITE_UKI_QA_REVISION == "$GITHUB_SHA" ]]
            if [[ $FAIL == serial ]]; then
                [[ ! -e bootstrap.started && $* != *--bootstrap-dir* ]]
            else
                [[ -e bootstrap.finished && $* == *--bootstrap-dir* ]]
            fi
            echo vm >> stages
        }
        source "$1" qualify
        """
        seal = r"""
        set -eu
        [[ -f home.finished && -f provider-qa/qualify-key.pem ]]
        while [[ $1 != --source ]]; do shift; done
        [[ -f $2 && $2 == */base.oci.tar ]]
        [[ $3 == --work && $4 == */base-seal && $5 == --output && $6 == */base-sealed.oci.tar ]]
        [[ $7 == --dakota-qa-successor && $8 == */update-seal && $9 == */update-sealed.oci.tar ]]
        echo base >> stages
        if [[ $FAIL != serial ]]; then
            touch base.started
            for ((i=0; i<200; i++)); do
                if [[ -f bootstrap.started ]]; then break; fi
                sleep 0.01
            done
            [[ -f bootstrap.started ]]
        fi
        [[ $FAIL != base ]] || exit 19
        echo update >> stages
        [[ $FAIL != update ]] || exit 19
        """
        for failure, code, stages in (('', 0, ['base', 'update', 'vm']), ('build', 17, []), ('query', 17, []),
                                      ('export', 17, []), ('root', 18, []), ('base', 19, ['base']),
                                      ('update', 19, ['base', 'update']), ('bootstrap', 20, ['base', 'update']),
                                      ('mismatch', 21, ['base', 'update']), ('serial', 0, ['base', 'update', 'vm'])):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                tools = root / 'uki-tools/bin'
                tools.mkdir(parents=True)
                for tool, script in [('virt-fw-vars', 'exit 0'), ('openssl', 'exit 0'), ('python3', seal)]:
                    (tools / tool).write_text('#!' + shutil.which('bash') + '\n' + script)
                    (tools / tool).chmod(0o700)
                (root / 'provider-qa/nix-provisioning').mkdir(parents=True)
                (root / 'provider-qa/kit.sha256').write_text('a' * 64)
                key = root / 'provider-qa/qualify-key.pem'
                key.touch()
                (root / 'stages').touch()
                env = dict(os.environ, RUNNER_TEMP=directory, GITHUB_SHA='1' * 40, GITHUB_RUN_ID='42',
                           GITHUB_RUN_ATTEMPT='1', FINITE_NIX_PROVIDER='community', FAIL=failure,
                           FINITE_VM_FIRMWARE_DIR=str(tools.parent / 'share/finite-vm/firmware'))
                result = subprocess.run(['bash', '-c', harness, 'test', ROOT / 'scripts/dakota/qualify-uki-providers.sh'],
                                        env=env, cwd=root, timeout=10, capture_output=True, text=True)
                self.assertEqual(result.returncode, code, result.stderr)
                self.assertEqual((root / 'stages').read_text().splitlines(), stages)
                self.assertFalse(key.exists())
                if failure == 'root':
                    self.assertTrue((root / 'home.finished').exists())
                if failure in ('base', 'update', 'bootstrap'):
                    self.assertTrue((root / 'bootstrap.finished').exists())

    def test_update_marker_is_present_only_during_successor_boot(self):
        revision = 'b' * 40
        source = VM['GUEST']
        start = source.index('if [[ -e $CREDENTIALS_DIRECTORY/finite-qa-revision')
        script = source[start:source.index('\nfi\n', start) + 4]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'finite-qa-revision').write_text(revision)
            marker = root / 'qa-update'
            script = script.replace('/usr/share/finite/qa-update', '"$CREDENTIALS_DIRECTORY/qa-update"')
            for content in (None, 'stale\n', revision + '\n', revision + '\n\n'):
                if content is not None:
                    marker.write_text(content)
                for action in ('verify', 'stage', 'rollback', 'roundtrip'):
                    with self.subTest(action=action, content=content):
                        result = subprocess.run(['bash', '-euc', script, 'guest', action],
                                                env=dict(os.environ, CREDENTIALS_DIRECTORY=directory),
                                                capture_output=True)
                        expected = content == revision + '\n' if action == 'rollback' else content is None
                        self.assertEqual(result.returncode == 0, expected, result.stderr)

    def test_revision_credential_is_bound_to_the_hosted_commit(self):
        installed = VM['installed']
        revision = 'c' * 40
        credentials = Mock(return_value=[])
        iso = dict(tpm=lambda path: contextlib.nullcontext([]), credentials=credentials)
        with patch.dict(installed.__globals__, guest=Mock(), ISO=iso, apparmor_verifier=lambda: 'verifier'), \
                patch.dict(os.environ, GITHUB_SHA=revision, FINITE_UKI_QA_REVISION=revision):
            installed(ROOT, 'updated', 'rollback')
            self.assertEqual(credentials.call_args.args[2]['finite-qa-revision'], revision)
            installed(ROOT, 'missing-mok', 'verify', negative=True)
            self.assertNotIn('finite-qa-revision', credentials.call_args.args[2])
            os.environ['GITHUB_SHA'] = 'd' * 40
            with self.assertRaisesRegex(ValueError, 'marker'):
                installed(ROOT, 'updated', 'rollback')

    def test_only_overlay_receives_switch_authority(self):
        installed = VM['installed']
        verifier = 'test verifier'
        for action in ('verify', 'stage', 'rollback', 'roundtrip', 'installer-install', 'installer-verify'):
            with self.subTest(action=action):
                guest, credentials = Mock(), Mock(return_value=[])
                iso = dict(tpm=lambda path: contextlib.nullcontext([]), credentials=credentials)
                provider = None if action.startswith('installer-') else 'community'
                with patch.dict(installed.__globals__, guest=guest, ISO=iso, apparmor_verifier=lambda: verifier):
                    installed(ROOT, action, action, provider=provider)
                args = guest.call_args.args[2]
                target, = [arg for arg in args if 'file=target.raw' in arg]
                fields = credentials.call_args.args[2]
                self.assertEqual(fields.get('finite-nix-provider'), provider)
                self.assertEqual(fields['foundation-apparmor-verify'], verifier)
                self.assertEqual(credentials.call_args.args[1].split()[-1], hashlib.sha256(verifier.encode()).hexdigest())
                self.assertEqual('snapshot=on' in target, action == 'roundtrip')
                self.assertEqual('finite-provider-roundtrip' in fields, action == 'roundtrip')

    def test_boot_needs_selected_provider_and_unprivileged_access(self):
        marker = 'FINITE_UKI_VM_PROVIDER community\n'
        self.assertEqual(VM['compare'](BOOT + USER + marker, IMAGE, 'community')['provider'], 'community')
        for missing in (marker, USER, USER + 'FINITE_UKI_VM_PROVIDER determinate\n',
                        marker + 'Foundation user output | ' + USER, marker + USER * 2):
            with self.assertRaises(ValueError):
                VM['compare'](BOOT + missing, IMAGE, 'community')

    def test_nix_checks_require_independent_guest_records(self):
        provisioned = 'FINITE_UKI_VM_NIX_PROVISIONED\r\n'
        self.assertTrue(VM['compare'](BOOT + provisioned, IMAGE)['firstProvisioning'])
        for field in ('firstProvisioning', 'nixDaemonTrusted', 'appArmorEnforcing'):
            with self.assertRaisesRegex(ValueError, 'Boot metadata'):
                VM['compare'](BOOT.replace('"composefs"', f'"{field}":false,"composefs"'), IMAGE)
        lifecycle = VM['lifecycle']
        stage = BOOT + 'FINITE_UKI_VM_STAGED {"manifest":"manifest","root":"root"}\n'
        for invalid in ('Foundation user output | ' + provisioned, provisioned * 2, 'output\r' + provisioned):
            with patch.dict(lifecycle.__globals__, installed=Mock(side_effect=[stage, BOOT + invalid, BOOT])):
                with self.assertRaises(ValueError):
                    lifecycle(ROOT, IMAGE, IMAGE, ['kit'])

    def test_restricted_user_manager_precedes_activation(self):
        check = VM['verify_activation']
        manager = 'FINITE_UKI_VM_RESTRICTED_USER_MANAGER\r\n'
        activated = 'FINITE_UKI_VM_FOUNDATION_ACTIVATED\n'
        check(manager + 'other output\n' + activated)
        for invalid in ('', manager, activated, activated + manager, manager * 2 + activated,
                        manager + activated * 2, 'prefix ' + manager + activated):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                check(invalid)

    @staticmethod
    def activation_status(subject, status):
        source = (ROOT / 'scripts/dakota/qualify-uki-home.sh').read_text()
        verify = source[source.index('verify_user_status() {'):source.index('verify_user_status manager <')]
        command = ['bash', '-euc', 'uid=1001\n' + verify + 'verify_user_status "$1"', 'check', subject]
        return subprocess.run(command, input=status, text=True, capture_output=True)

    def test_activation_rejects_privileged_or_incomplete_manager_and_child_status(self):
        fields = ['Uid:\t1001\t1001\t1001\t1001', 'NoNewPrivs:\t1']
        fields.extend(f'Cap{field}:\t0000000000000000' for field in ('Inh', 'Prm', 'Eff', 'Amb'))
        status = '\n'.join(fields)
        for subject in ('manager', 'child'):
            self.activation_status(subject, status).check_returncode()
            for field in fields:
                bad = field.replace('1001', '0', 1) if field.startswith('Uid:') else field[:-1] + str(1 - int(field[-1]))
                for replacement in ('', bad):
                    with self.subTest(subject=subject, field=field, replacement=replacement):
                        result = self.activation_status(subject, status.replace(field, replacement))
                        self.assertNotEqual(result.returncode, 0)

    def test_activation_rejects_pam_wake_alarm_and_reports_only_the_subject_and_field(self):
        # The pinned PAM stack defaults to CAP_WAKE_ALARM (bit 35) for user@.
        status = ('Name:\tprivate-value\nUid:\t1001\t1001\t1001\t1001\nNoNewPrivs:\t1\n'
                  'CapInh:\t0000000800000000\nCapPrm:\t0000000800000000\n'
                  'CapEff:\t0000000800000000\nCapAmb:\t0000000000000000\n')
        for subject in ('manager', 'child'):
            with self.subTest(subject=subject):
                result = self.activation_status(subject, status)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, '')
                self.assertEqual(result.stderr, f'Foundation {subject} failed the CapInh check\n')

    def test_launcher_only_writes_diagnostics_and_preserves_exit_status(self):
        source = (ROOT / 'scripts/dakota/qualify-uki-home.sh').read_text()
        session = source[source.index('session() {'):source.index('for ((attempt=0;')]
        shim = r'''
uid=1001
id() { echo 1001; }
setpriv() {
    [[ /proc/self/fd/0 -ef /dev/null && -p /proc/self/fd/1 && /proc/self/fd/1 -ef /proc/self/fd/2 ]] || exit 10
    echo FINITE_UKI_VM_NIX_PROVISIONED
    echo FINITE_UKI_VM_NIX_UNPRIVILEGED >&2
    return 23
}
'''
        with tempfile.TemporaryFile() as port:
            result = subprocess.run(['bash', '-euo', 'pipefail', '-c', shim + session + 'session test'],
                                    stdout=port, stderr=port)
            self.assertEqual(result.returncode, 23)
            port.seek(0)
            console = port.read().decode()
        self.assertEqual(console.count('Foundation launcher | '), 2)
        self.assertNotIn('firstProvisioning', VM['compare'](BOOT + console, IMAGE))
        self.assertNotIn('nixDaemonTrusted', VM['compare'](BOOT + console, IMAGE))

    def test_activation_does_not_pass_the_evidence_port_or_trust_journal_output(self):
        source = (ROOT / 'scripts/dakota/qualify-uki-home.sh').read_text()
        runner = source[source.index('as_user() {'):source.index('# Check a real child')]
        shim = r'''
uid=1001
runtime=/nix/store/fixture
session() {
    [[ $1 == systemd-run && $2 == --user ]] || exit 10
    [[ " $* " != *" --pipe "* ]] || exit 11
    for arg in --wait --property=StandardInput=null --property=StandardOutput=journal --property=StandardError=journal; do
        [[ " $* " == *" $arg "* ]] || exit 12
    done
    [[ " $* " == *" --unit=$unit "* ]] || exit 13
    return "$service_rc"
}
journalctl() {
    if [[ $1 == --sync ]]; then return 0; fi
    [[ " $* " == *" _UID=$uid _SYSTEMD_USER_UNIT=$unit _TRANSPORT=stdout "* ]] || exit 14
    echo FINITE_UKI_VM_RESTRICTED_USER_MANAGER
    echo FINITE_UKI_VM_FOUNDATION_ACTIVATED
    return "$journal_rc"
}
'''
        for service, journal in ((0, 0), (23, 0), (0, 41)):
            command = shim + runner + 'service_rc=$1; journal_rc=$2; as_user /usr/bin/true'
            result = subprocess.run(['bash', '-euo', 'pipefail', '-c', command, 'check', str(service), str(journal)],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, service or journal, result.stderr)
            self.assertIn('Foundation user output | FINITE_UKI_VM_FOUNDATION_ACTIVATED', result.stdout)
            with self.assertRaises(ValueError):
                VM['verify_activation'](result.stdout)

    def test_activation_requires_a_single_untrusted_daemon_response(self):
        source = (ROOT / 'scripts/dakota/qualify-uki-home.sh').read_text()
        command = source.split('echo FINITE_UKI_VM_RESTRICTED_USER_MANAGER\n', 1)[1].split('as_user "$home/activate"', 1)[0]
        self.assertIn('/usr/bin/nix store info --store daemon --json', command)
        command = command.replace('/usr/bin/nix store info --store daemon --json', 'cat')
        command = command.replace('/usr/bin/jq', 'jq').replace('/usr/bin/bash', 'bash')
        valid = '{"trusted":false,"url":"daemon"}'
        for response in (valid, '', 'garbage', '{}', valid + '\n' + valid,
                         valid.replace('false', 'true'), valid.replace('daemon', 'local')):
            with self.subTest(response=response):
                result = subprocess.run(['bash', '-euc', 'as_user() { "$@"; }\n' + command],
                                        input=response, capture_output=True, text=True)
                self.assertEqual(result.returncode == 0, response == valid, result.stderr)

    def test_offline_activation_requires_the_generated_nami_set_and_user_history(self):
        source = (ROOT / 'scripts/dakota/qualify-uki-home.sh').read_text()
        self.assertLess(source.index('--property=PrivateNetwork=yes'), source.index('as_user "$home/activate"'))
        self.assertLess(source.index('as_user "$home/activate"'), source.index('declare -f verify_nami_activation'))
        self.assertLess(source.index('declare -f verify_nami_activation'), source.index('echo FINITE_UKI_VM_FOUNDATION_ACTIVATED'))
        verify = source.split('verify_nami_activation() {', 1)[1].split('\n}', 1)[0]
        probe = r'''
cli_fixture() {
    case "$*" in
        "status --json") echo "$status" ;;
        "config --user path") echo "$PWD/user.nami" ;;
        "history --json") echo "$history" ;;
        *) return 1 ;;
    esac
}
verify_nami_activation() {
''' + verify.replace('/usr/bin/jq', 'jq') + '\n}\nverify_nami_activation cli_fixture expected\n'
        valid = dict(status='{"daemon":true}', history='[{"current":true,"packages":0}]',
                     selection='    ./foundation.nami', body='managed')
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'expected').write_text('managed\n')
            for change in ({}, dict(status='{"daemon":false}'), dict(status=''), dict(selection='./personal.nami'),
                           dict(body='different'), dict(history='[]'), dict(history=valid['history'] * 2),
                           dict(history='[{"current":false,"packages":0}]'), dict(history='[{"current":true,"packages":1}]')):
                with self.subTest(change=change):
                    case = valid | change
                    (root / 'user.nami').write_text(case['selection'] + '\n')
                    (root / 'foundation.nami').write_text('// Generated\n' + case['body'] + '\n')
                    result = subprocess.run(['bash', '-euo', 'pipefail', '-c', probe], cwd=root,
                                            env=dict(os.environ, **case), capture_output=True)
                    self.assertEqual(result.returncode == 0, not change, result.stderr)

    def test_round_trip_requires_both_directions_and_all_controls(self):
        round_trip = VM['round_trip']
        for provider, other in (('community', 'determinate'), ('determinate', 'community')):
            evidence = {'from': provider, 'via': other, 'restored': provider, 'databaseSchema': 10,
                        'profiles': True, 'sandbox': True, 'completedResume': True, 'signedNars': True}
            roots = (f'FINITE_UKI_VM_LIVE_GC {provider} initial\n'
                     f'FINITE_UKI_VM_LIVE_GC {other} alternate\n'
                     f'FINITE_UKI_VM_LIVE_GC {provider} restored\n')
            console = BOOT + USER + f'FINITE_UKI_VM_PROVIDER {provider}\n' + roots + 'FINITE_UKI_VM_ROUNDTRIP '
            installed = Mock(return_value=console + json.dumps(evidence))
            with patch.dict(round_trip.__globals__, installed=installed):
                self.assertEqual(round_trip(ROOT, IMAGE, [], provider),
                                 dict(evidence, liveGc=True, appArmorEnforcing=True))
                for wrong in ('', roots * 2, roots.replace(other, provider), roots.replace('restored', 'initial')):
                    with self.subTest(provider=provider, roots=wrong), self.assertRaisesRegex(ValueError, 'live GC'):
                        installed.return_value = console.replace(roots, wrong) + json.dumps(evidence)
                        round_trip(ROOT, IMAGE, [], provider)
                for key, value in evidence.items():
                    with self.subTest(provider=provider, key=key), self.assertRaises(ValueError):
                        installed.return_value = console + json.dumps({**evidence, key: False if value is True else ''})
                        round_trip(ROOT, IMAGE, [], provider)

    def test_download_controls_are_bound_to_both_kit_executables(self):
        check = VM['download_evidence']
        order = ('determinate', 'community')
        with tempfile.TemporaryDirectory() as directory:
            kit = Path(directory)
            records = []
            for provider in order:
                runtime = '/nix/store/' + provider
                payload = kit / 'usr/lib/finite/dakota-nix' / ('payload' if provider == 'determinate' else 'payload-community')
                payload.mkdir(parents=True)
                (payload / 'runtime.json').write_text(json.dumps(dict(provider=provider, runtime=runtime)))
                resume = dict(binary=runtime + '/bin/nix', status='pass', ranges=[None, 'bytes=262144-'],
                              exitStatus=0, payloadBytes=262144, delivered=True)
                cases = [dict(case=name, accepted=name.startswith('signed'), narRequests=requests)
                         for name, requests in (('signed', 1), ('unsigned', 0), ('wrong-key', 0),
                                                ('bad-hash', 1), ('signed-complete', 2))]
                signed = dict(target='daemon', status='pass', persistentTrustChanged=False,
                              requireSignatures=True, cases=cases)
                records.append(f'FINITE_UKI_VM_DOWNLOADS {runtime}\n' + json.dumps(resume, indent=2)
                               + '\n' + json.dumps(signed) + '\n')
            self.assertEqual(tuple(check(''.join(records), kit, order)), order)
            for bad in ('', records[0], records[1].replace('community/bin', 'installer/bin'),
                        records[1].replace('bytes=262144-', 'bytes=262143-'),
                        records[1].replace('wrong-key', 'signed'), records[1].replace('daemon', 'local'),
                        records[1].replace('"narRequests": 0', '"narRequests": 1'),
                        records[1].replace('"persistentTrustChanged": false', '"persistentTrustChanged": true'),
                        records[1].replace('"narRequests": 2', '"narRequests": 1')):
                with self.assertRaises(ValueError):
                    check(records[0] + bad, kit, order)

    def test_native_root_checks_both_runtime_paths_before_build(self):
        source = (ROOT / 'experiments/dakota-foundation/build-uki-root.sh').read_text()
        check = source[source.index('    pin=$FINITE_DETERMINATE_RELEASE'):source.index('    podman build --tag')]
        determinate = '/nix/store/' + 'a' * 32 + '-determinate-nix-4.1.2'
        community = '/nix/store/' + 'b' * 32 + '-nix-2.36.1'
        installer = '/nix/store/' + 'c' * 32 + '-nix-2.36.1'
        with tempfile.TemporaryDirectory() as directory:
            sources = Path(directory) / 'sources'
            sources.mkdir()
            (sources / 'stable.json').write_text(json.dumps(dict(version='4.1.2')))
            for declared, evaluated, native in ((community, community, determinate), (community, installer, determinate),
                                                (installer, installer, determinate), (community, community, community)):
                (sources / 'dakota-community-nix.json').write_text(json.dumps(
                    dict(version='2.36.1', runtime=declared, installer=dict(runtime=installer))))
                command = """
                    repo=$PWD
                    FINITE_DETERMINATE_RELEASE=$PWD/sources/stable.json
                    NIX_PATHS=$1
                    nix() { [[ $* == *communityRuntime.outPath* ]] || exit 1; echo "$NIX_PATHS"; }
                """ + check
                result = subprocess.run(['bash', '-euc', command, 'test',
                                         json.dumps(dict(determinate=native, community=evaluated))],
                                        cwd=directory, capture_output=True, text=True)
                self.assertEqual(result.returncode == 0, declared == evaluated == community and native == determinate)

    def test_native_image_requires_preparation_and_only_uki_selects_apparmor(self):
        folder = ROOT / 'experiments/dakota-foundation'
        native = folder / 'native'
        images = [(folder / name / 'Containerfile').read_text() for name in ('native', 'uki')]
        pin = json.loads((ROOT / 'sources/dakota.json').read_text())
        builder = (folder / 'build-uki-root.sh').read_text()
        self.assertEqual(images[0].splitlines()[0], f"FROM {pin['image']}@{pin['digest']}")
        self.assertIn('FROM ${ROOT_IMAGE}', images[1])
        self.assertIn('native_tag="localhost/finite-dakota-foundation:${digest#sha256:}"', builder)
        self.assertIn('podman build --tag "$native_tag" "$here/native"', builder)
        self.assertIn('--build-arg "ROOT_IMAGE=$native_tag"', builder)
        self.assertNotIn('10-snap-confine.conf', images[1])
        self.assertIn('COPY policy/etc/apparmor.d/ /etc/apparmor.d/', images[1])
        self.assertIn('test ! -e /usr/lib/snapd', images[1])
        self.assertIn('test -s /etc/apparmor.d/bin.ping', images[1])
        self.assertIn('dakota_apparmor.py', builder)
        self.assertIn('/usr/lib/bootc/kargs.d/20-foundation-apparmor.toml', images[1])
        self.assertNotIn('apparmor', (folder / 'uki/10-dakota-uki.toml').read_text())
        self.assertFalse((folder / 'uki/10-snap-confine.conf').exists())
        self.assertNotIn('apparmor', images[0])
        self.assertNotIn('apparmor', VM['BOOTSTRAP'])
        self.assertIn('finite-nix-daemon.socket.d/10-prepare.conf', images[0])
        self.assertIn('finite-nix-companion.socket.d/10-prepare.conf', images[0])
        dependency = (native / 'require-nix-prepare.conf').read_text().splitlines()
        for directive in ('After', 'Requires'):
            self.assertIn(directive + '=finite-nix-prepare.service', dependency)
        unit = (native / 'build-hook.conf').read_text().splitlines()
        for directive in ('ProtectSystem=yes', 'PrivateMounts=yes', 'NoNewPrivileges=yes'):
            self.assertIn(directive, unit)
        install = VM['run_install']
        guest = Mock()
        with patch.dict(install.__globals__, guest=guest):
            install(ROOT)
        for source in [*images, (folder / 'uki/10-dakota-uki.toml').read_text(), ' '.join(guest.call_args.args[2])]:
            self.assertNotRegex(source, 'enforcing=0|selinux=0|audit=0|fedora-bootc|foundation-selinux')

    def test_only_portable_foundation_verifier_can_be_delivered(self):
        verifier = VM['apparmor_verifier'].__wrapped__
        store = '/nix/store/' + 'a' * 32 + '-foundation-dakota-apparmor-verify'
        script = '#!/nix/store/bash/bin/bash\nprofiles=(ping /usr/lib/snapd/snap-confine)\nexit 0\n'
        with patch.object(subprocess, 'check_output', return_value=store) as build, \
                patch.object(Path, 'read_text', return_value=script) as read:
            self.assertIn('profiles=(ping)\n', verifier())
            self.assertNotIn('profiles=(ping /usr/lib/snapd/snap-confine)', verifier())
            self.assertEqual(build.call_args.args[0][-2:], [
                ROOT / 'experiments/dakota-foundation/uki/apparmor.nix', 'verifier'])
            for invalid in ('', '#!/bin/bash\n', script + '/nix/store/example/bin/cat', script * 2,
                            script.replace('snap-confine', 'unknown')):
                read.return_value = invalid
                with self.assertRaises(ValueError):
                    verifier()
            for invalid in ('', '/tmp/verifier', store + '\n' + store):
                build.return_value = invalid
                with self.assertRaises(ValueError):
                    verifier()

    def test_snap_free_verifier_preserves_enforcement_and_rejects_partial_snap(self):
        policy = runpy.run_path(str(ROOT / 'scripts/dakota/dakota_apparmor.py'))
        source = (ROOT / 'files/dakota/apparmor/foundation-dakota-apparmor-verify').read_text()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)

            def create(path, contents):
                target = root / path
                target.parent.mkdir(exist_ok=True, parents=True)
                target.write_text(contents)
                return target

            script = policy['verifier'](source).replace("root=''", f"root='{root}'")
            # Nix provides these binaries on PATH, outside the guest's /usr/bin.
            script = script.replace('coreutils=/usr/bin', 'coreutils="$root/usr/bin"')
            tools = root / 'usr/bin'
            tools.mkdir(parents=True)
            for name in ('cat', 'timeout'):
                (tools / name).symlink_to(shutil.which(name))

            def check(expected):
                result = subprocess.run(['bash', '-c', script, 'verifier', '--verify'], capture_output=True)
                self.assertEqual(result.returncode, expected, result.stderr)

            create('sys/module/apparmor/parameters/enabled', 'Y')
            mode = create('sys/module/apparmor/parameters/mode', 'enforce')
            create('sys/kernel/security/lsm', 'capability,apparmor')
            create('proc/cmdline', 'quiet security=apparmor')
            # Nix Coreutils dispatches by argv[0], so a renamed link to true
            # cannot stand in for systemctl. Check the exact service calls.
            unit = create('usr/bin/systemctl', f'#!{shutil.which("bash")}\n'
                          '[[ $# == 4 && $1 == --system && ( $2 == is-enabled || $2 == is-active ) && '
                          '$3 == --quiet && $4 == apparmor.service ]]\n')
            unit.chmod(0o755)
            loaded = create('sys/kernel/security/apparmor/profiles', 'ping (enforce)\n')
            check(0)
            for path in policy['SNAP'][:3]:
                entry = create(path, 'partial')
                check(1)
                entry.unlink()
            mode.write_text('complain')
            check(1)
            mode.write_text('enforce')
            loaded.write_text('ping (complain)\n')
            check(1)
            loaded.write_text('ping (enforce)\n')
            unit.unlink()
            check(1)

    def test_enforcement_requires_intact_credential_and_successful_strict_check(self):
        source = VM['GUEST']
        start = source.index('verifier=${CREDENTIALS_DIRECTORY')
        probe = source[start:source.index(APPARMOR, start) + len(APPARMOR)]
        good = '[[ $# == 1 && $1 == --verify ]]\n'
        failed = 'exit 1\n'
        with tempfile.TemporaryDirectory() as directory:
            credential = Path(directory) / 'foundation-apparmor-verify'
            for content, expected, success in ((None, good, False), ('', '', False), (good, failed, False),
                                               (failed, failed, False), (good, good, True)):
                with self.subTest(content=content, expected=expected):
                    if content is not None:
                        credential.write_text(content)
                    result = subprocess.run([
                        'bash', '-euc', 'CREDENTIALS_DIRECTORY=$1; journalctl() { echo private; }\n' + probe,
                        'guest', directory, hashlib.sha256(expected.encode()).hexdigest(),
                    ], text=True, capture_output=True)
                    self.assertEqual(result.returncode == 0, success, result.stderr)
                    self.assertEqual(result.stdout, APPARMOR if success else '')
                    self.assertNotIn('private', result.stderr)

    def test_apparmor_evidence_must_be_a_unique_guest_marker(self):
        self.assertIs(VM['compare'](BOOT, IMAGE)['appArmorEnforcing'], True)
        for invalid in ('', 'Foundation user output | ' + APPARMOR, APPARMOR * 2):
            with self.assertRaises(ValueError):
                VM['compare'](BOOT.replace(APPARMOR, invalid), IMAGE)
        for invalid in ('', FAILED_AUDIT + AUDIT, AUDIT + 'FINITE_UKI_VM_AVC apparmor="DENIED" comm="nix"\n'):
            with self.assertRaises(ValueError):
                VM['compare'](BOOT.replace(AUDIT, invalid), IMAGE)

    def test_positive_boot_requires_unique_exit_on_the_private_port(self):
        success = 'FINITE_UKI_VM_EXIT 0\n'
        for evidence in (None, '', success, success * 2, FAILED_AUDIT + success, success + 'FINITE_UKI_VM_EXIT 1\n'):
            with self.subTest(evidence=evidence), tempfile.TemporaryDirectory() as directory, \
                    patch('subprocess.Popen') as qemu:
                work = Path(directory)
                def finish_guest(timeout):
                    (work / 'fresh.log').write_text(success)
                    return 0

                qemu.return_value.__enter__.return_value.wait.side_effect = finish_guest
                if evidence is not None:
                    (work / 'fresh.records').write_text(evidence)
                if evidence == success:
                    self.assertEqual(VM['guest'](work, 'fresh', [], 30), success)
                else:
                    with self.assertRaises(ValueError):
                        VM['guest'](work, 'fresh', [], 30)

    def test_provider_receipt_requires_enforcement_on_all_five_boots(self):
        source = (ROOT / 'scripts/dakota/qualify-uki-providers.sh').read_text()
        script = source[source.index('jq -e --arg provider '):]
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            (work / 'kit.sha256').write_text('a' * 64)
            (work / 'base-vm').mkdir()
            boot = dict(provider='community', appArmorEnforcing=True)
            fresh = dict(boot, firstProvisioning=True)
            trip = dict(boot, liveGc=True, restored='community', completedResume=True, signedNars=True,
                        **{'from': 'community'})
            phases = {phase: boot.copy() for phase in ('original', 'rolledBack', 'updated')}
            evidence = dict(freshBoot=fresh, roundTrip=trip, lifecycle=phases, serviceIsolation=True)
            command = ('work=$PWD; provider=community; GITHUB_SHA=abc; GITHUB_RUN_ID=123; '
                       'GITHUB_RUN_ATTEMPT=1\n' + script)

            def issue():
                (work / 'base-vm/qualification.json').write_text(json.dumps(evidence))
                return subprocess.run(['bash', '-euc', command], cwd=work, capture_output=True)

            issue().check_returncode()
            self.assertIs(json.loads((work / 'uki-qualification.json').read_text())['appArmorEnforcing'], True)
            for phase in (fresh, *phases.values(), trip):
                phase['appArmorEnforcing'] = False
                self.assertNotEqual(issue().returncode, 0)
                phase['appArmorEnforcing'] = True

    def test_guest_audit_needs_synced_complete_journal_without_disclosing_records(self):
        source = VM['GUEST']
        probe = source[source.index('finish() {'):source.index('esp_device() {')]
        harness = r"""
sync() { :; }
systemctl() { :; }
journalctl() {
    if [[ $* == --sync ]]; then
        synced=true
        return "$sync_status"
    fi
    [[ $synced == true && $* == '--boot --quiet --no-pager --output=cat _TRANSPORT=kernel + _TRANSPORT=audit' ]] || return 2
    printf '%s\n' "$records"
    return "$read_status"
}
synced=false
installed_boot=$1
sync_status=$2
read_status=$3
records=$4
""" + probe + 'exit "$5"\n'

        def run(records, boot='installed', sync='0', read='0', previous='0'):
            result = subprocess.run(['bash', '-Eeuo', 'pipefail', '-c', harness,
                                     'qa', boot, sync, read, records, previous], text=True, capture_output=True)
            self.assertEqual(result.stderr, '')
            self.assertTrue(result.stdout.endswith(f'FINITE_UKI_VM_EXIT {result.returncode}\n'))
            return result.stdout

        clean = 'kernel ready\napparmor="STATUS" name="/nix/store/private"\napparmor="DENIED" comm="other"'
        self.assertEqual(run(clean), AUDIT + 'FINITE_UKI_VM_EXIT 0\n')
        self.assertEqual(run(clean, previous='7'), AUDIT + 'FINITE_UKI_VM_EXIT 7\n')
        self.assertEqual(run('', boot=''), 'FINITE_UKI_VM_EXIT 0\n')
        failed = FAILED_AUDIT + 'FINITE_UKI_VM_EXIT 1\n'
        self.assertEqual(run(clean, sync='1'), failed)
        self.assertEqual(run(clean, read='1'), failed)
        self.assertEqual(run('', previous='7'), FAILED_AUDIT + 'FINITE_UKI_VM_EXIT 7\n')
        for empty in ('', '   ', '-- No entries --'):
            self.assertEqual(run(empty), failed)
        for event in ('audit: audit_lost=1', 'audit: backlog limit exceeded',
                      'apparmor="DENIED" comm="nix-daemon"', 'apparmor="KILLED" comm="determinate-nix"',
                      'apparmor="ERROR" comm="home-manager"', 'apparmor="DENIED" comm="foundation"',
                      'apparmor="DENIED" comm="nami"', 'apparmor="KILLED" name="/run/nami/daemon.sock"',
                      'apparmor="DENIED" profile="ping"', 'apparmor="DENIED" profile="/usr/lib/snapd/snap-confine"',
                      'apparmor="DENIED" comm="worker" name="/nix/store/file"',
                      'avc:  denied  { read } comm="nix"', 'avc: denied scontext=finite_nix_build_t'):
            with self.subTest(event=event):
                self.assertEqual(run(clean + '\n' + event + ' path="/private"'), failed)

    def test_live_mount_checks_reject_host_writes_and_missing_or_shadowed_binds(self):
        guest = VM['GUEST']
        checks = {}
        exec(guest[guest.index('def verify_mounts('):guest.index("proc = Path('/proc')")], checks)
        verify = checks['verify_mounts']
        paths = ('/var', '/run', '/usr', '/.finite-nix', '/.os-release-stage', '/nix', '/tmp')
        mounts = [f'1 2 3:4 / {path} {access},nosuid shared:1 - tmpfs tmpfs rw'
                  for path, access in zip(paths, ['ro'] * 5 + ['rw', 'rw'])]
        verify(mounts)
        for i, path in enumerate(paths):
            line = mounts[i]
            flipped = line.replace('ro,', 'rw,') if 'ro,' in line else line.replace('rw,', 'ro,')
            for replacements in ([], [line, line], [flipped]):
                with self.subTest(path=path, replacements=replacements), self.assertRaises(ValueError):
                    verify(mounts[:i] + replacements + mounts[i + 1:])
        with self.assertRaises(ValueError):
            verify(mounts[:-1] + [mounts[-1].replace('tmpfs', 'ext4')])

    def test_audit_requires_live_isolation_and_zero_denials_on_every_boot(self):
        # A once-exempt sandbox denial must also fail on a native image.
        denial = ('FINITE_UKI_VM_AVC avc:  denied  { add_name } for pid=1 '
                  'scontext=system_u:system_r:finite_nix_build_t:s0 '
                  'tcontext=system_u:object_r:finite_nix_store_t:s0 tclass=dir permissive=1\n')
        collected = 'FINITE_UKI_VM_AUDIT_COLLECTED\n'
        isolated = 'FINITE_UKI_VM_SERVICE_ISOLATED community\n'
        valid = isolated + collected
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            paths = [work / (phase + '.records') for phase in ('fresh', 'stage', 'updated', 'rolled-back', 'roundtrip')]
            for path in paths:
                path.write_text(valid)
            self.assertIs(VM['audit'](work, 'community'), True)
            for path in paths:
                for bad in (isolated, collected, collected + valid, isolated + valid, FAILED_AUDIT + valid,
                            'Foundation user output | ' + valid, valid.replace('community', 'determinate'),
                            denial + valid, denial.replace('permissive=1', 'permissive=0') + valid,
                            'FINITE_UKI_VM_AVC malformed\n' + valid):
                    with self.subTest(path=path, bad=bad), self.assertRaises(ValueError):
                        path.write_text(bad)
                        VM['audit'](work, 'community')
                path.write_text(valid)

    def test_installer_requires_post_reboot_evidence(self):
        trial = VM['installer_trial']
        first = BOOT + 'FINITE_COMMUNITY_INSTALLER_INSTALL_OK\n'
        verified = BOOT + 'FINITE_COMMUNITY_INSTALLER_VERIFY_OK\n'
        for second in (verified, BOOT, first, verified.replace(AUDIT, ''), verified.replace(APPARMOR, ''),
                       verified + 'FINITE_UKI_VM_AVC apparmor="DENIED" comm="nix"\n',
                       BOOT + 'diagnostic FINITE_COMMUNITY_INSTALLER_VERIFY_OK\n'):
            with patch.dict(trial.__globals__, installed=Mock(side_effect=[first, second])):
                if second == verified:
                    self.assertEqual(set(trial(ROOT, IMAGE, [])), {'install', 'verify'})
                else:
                    with self.assertRaises(ValueError):
                        trial(ROOT, IMAGE, [])


if __name__ == '__main__':
    unittest.main()
