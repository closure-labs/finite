#!/usr/bin/env python3
"""Dakota stable image and installer observation fixtures, with no network."""
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, call, patch
import zipfile

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/ci'))
import dakota_upstream as upstream

watch = runpy.run_path(str(ROOT / 'scripts/ci/dakota-uki-watch.py'))
REPO, SOURCE, WORKFLOW = (watch[key] for key in ('REPO', 'INSTALLER', 'WORKFLOW'))
TYPE1 = """class Installer:
    def _move(self):
        entry = f'{e}/loader/entries/bootc.conf'
        return (f'linux /EFI/Linux/{bootdir}/vmlinuz'
                f'initrd /EFI/Linux/{bootdir}/initrd'
                f'options {options}')
"""
UKI = """class Installer:
    def _move(self):
        run('ukify', 'build', '--output', f'{e}/EFI/Linux/os.efi')
"""


class StableImageTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / 'sources/dakota.json'
        self.source.parent.mkdir()
        self.pin = {'image': upstream.IMAGE, 'repository': upstream.WEB, 'release': 'stable-20261215',
                    'osVersion': '20261212', 'revision': 'a' * 40,
                    'digest': 'sha256:' + hashlib.sha256(b'base').hexdigest(),
                    'update': {'digest': 'sha256:' + hashlib.sha256(b'older').hexdigest()}}
        self.source.write_text(json.dumps(self.pin))
        self.tag, self.revision = 'stable-20261217', 'c' * 40
        self.inspect = Mock(return_value=b'hotfix')
        self.proof = {'workflowRevision': 'd' * 40, 'osVersion': '20261217'}

    def read(self, endpoint):
        return {f'{REPO}/releases/latest': {'tag_name': self.tag, 'draft': False, 'prerelease': False,
                                            'target_commitish': 'testing'},
                f'{REPO}/commits/{self.tag}': {'sha': self.revision}}[endpoint]

    def hosted(self, **changes):
        return patch.dict(os.environ, dict({
            'GITHUB_WORKFLOW_REF': 'closure-labs/finite/.github/workflows/update-bluefin.yml@refs/heads/main',
            'GITHUB_REF': 'refs/heads/main', 'GITHUB_REF_PROTECTED': 'true', 'GITHUB_ACTIONS': 'true',
            'GITHUB_REPOSITORY': 'closure-labs/finite', 'GITHUB_REPOSITORY_ID': '1293375784',
            'GITHUB_EVENT_NAME': 'schedule', 'GITHUB_OUTPUT': str(self.root / 'output'),
            'FINITE_DAKOTA_METADATA_TOKEN': 'fixture-read-only',
        }, **changes), clear=True)

    def test_discovery_and_reverification_isolate_the_github_token(self):
        workflow = yaml.safe_load((ROOT / '.github/workflows/update-bluefin.yml').read_text())
        for name, consumer in [('dakota', 'resolve'), ('dakota-proposal', 'refresh')]:
            job = workflow['jobs'][name]
            self.assertIn('github.ref_protected', job['if'])
            self.assertEqual(set(job.get('permissions', workflow['permissions']).values()), {'read'})
            steps = job['steps']
            lookup, = [step for step in steps if 'FINITE_DAKOTA_METADATA_TOKEN' in str(step)]
            self.assertEqual(lookup['id'], 'metadata')
            self.assertEqual(lookup['env'], {'FINITE_DAKOTA_METADATA_TOKEN': '${{ github.token }}'})
            self.assertEqual(lookup['run'], 'python3 -E -s -B scripts/ci/dakota_upstream.py')
            check = steps[steps.index(lookup) + 1]
            self.assertEqual(check['id'], consumer)
            self.assertEqual(check.get('if'), lookup.get('if'))
            self.assertNotIn('github.token', str(check))
            for field in ('release', 'revision'):
                self.assertEqual(check['env']['FINITE_DAKOTA_' + field.upper()],
                                 '${{ steps.metadata.outputs.' + field + ' }}')

        def gh(argv, *, env, timeout, **kwargs):
            self.assertNotIn('FINITE_DAKOTA_METADATA_TOKEN', os.environ)
            self.assertNotIn('fixture-read-only', str(argv))
            self.assertEqual(argv[:5], ['gh', 'api', '--method', 'GET', '--include'])
            self.assertLessEqual(timeout, 30)
            self.assertEqual(env['GH_TOKEN'], 'fixture-read-only')
            self.assertEqual(env['GH_HOST'], 'github.com')
            self.assertEqual(env['GH_CONFIG_DIR'], env['HOME'])
            self.assertNotIn('GH_DEBUG', env)
            self.assertNotIn('GITHUB_TOKEN', env)
            value = self.read(argv[-1])
            return subprocess.CompletedProcess(argv, 0, 'HTTP/2 200 OK\n\n' + json.dumps(value))

        for event in ('schedule', 'workflow_dispatch'):
            out = self.root / 'output'
            out.unlink(missing_ok=True)
            with (self.hosted(GITHUB_EVENT_NAME=event, GH_HOST='other', GH_DEBUG='api', GITHUB_TOKEN='other'),
                  patch.object(subprocess, 'run', side_effect=gh) as command):
                upstream.workflow_metadata()
                self.assertEqual(command.call_count, 2)
                self.assertNotIn('FINITE_DAKOTA_METADATA_TOKEN', os.environ)
                self.assertEqual(out.read_text(), f'release={self.tag}\nrevision={self.revision}\n')
                os.environ.update(FINITE_DAKOTA_RELEASE=self.tag, FINITE_DAKOTA_REVISION=self.revision)
                with patch.object(subprocess, 'check_output', return_value=json.dumps(self.proof)) as verify:
                    upstream.observe(self.root, self.inspect)
                self.assertEqual(command.call_count, 2)
                self.assertEqual(verify.call_args.args[0][-1], self.revision)

    def test_credential_is_never_used_for_another_ref_workflow_event_or_endpoint(self):
        for change in (dict(GITHUB_WORKFLOW_REF='other'), dict(GITHUB_ACTIONS='false'), dict(GITHUB_EVENT_NAME='push'),
                       dict(GITHUB_REF='refs/heads/topic'), dict(GITHUB_REF_PROTECTED='false'),
                       dict(GITHUB_REPOSITORY='other/finite'), dict(GITHUB_REPOSITORY_ID='1'),
                       dict(FINITE_DAKOTA_METADATA_TOKEN='')):
            with self.hosted(**change), patch.object(subprocess, 'run') as command:
                with self.assertRaises(ValueError):
                    upstream.workflow_metadata()
                command.assert_not_called()
                self.assertNotIn('FINITE_DAKOTA_METADATA_TOKEN', os.environ)
        for endpoint in ('repos/other/dakota/releases/latest', f'{REPO}/actions/runs',
                         f'{REPO}/commits/main', f'{REPO}/commits/{self.tag}?extra'):
            with (self.hosted(), patch.object(subprocess, 'run') as command,
                  patch.object(upstream, 'stable_release', side_effect=lambda read: read(endpoint)),
                  self.assertRaisesRegex(ValueError, 'endpoint')):
                upstream.workflow_metadata()
            command.assert_not_called()

    def test_errors_do_not_fall_back_or_authorize_unverified_step_outputs(self):
        api = upstream.github_api
        with self.hosted(), patch.object(api, 'get_json', side_effect=api.GitHubReadError('limited')) as get:
            with self.assertRaises(api.GitHubReadError):
                upstream.workflow_metadata()
            get.assert_called_once()
            self.assertFalse((self.root / 'output').exists())
        for changes in ({}, {'FINITE_DAKOTA_RELEASE': self.tag},
                        {'FINITE_DAKOTA_RELEASE': 'testing', 'FINITE_DAKOTA_REVISION': self.revision},
                        {'FINITE_DAKOTA_RELEASE': self.tag, 'FINITE_DAKOTA_REVISION': 'main'}):
            with self.hosted(**changes), patch.object(api, 'get_json') as get:
                del os.environ['FINITE_DAKOTA_METADATA_TOKEN']
                with self.assertRaises(ValueError):
                    upstream.observe(self.root, self.inspect)
                self.inspect.assert_not_called()
                get.assert_not_called()

    def test_local_metadata_uses_the_public_reader_even_if_gh_is_configured(self):
        with (patch.dict(os.environ, {'GH_TOKEN': 'fixture'}, clear=True),
              patch.object(upstream.github_api, 'get_json',
                           side_effect=lambda endpoint, **options: self.read(endpoint)) as get):
            self.assertEqual(upstream.release_for_observation(), (self.tag, self.revision))
            self.assertEqual(get.call_args_list, [call(f'{REPO}/releases/latest', public=True),
                                                  call(f'{REPO}/commits/{self.tag}', public=True)])

    def test_hotfix_emits_warning_and_leaves_pins_unchanged(self):
        digest = 'sha256:' + hashlib.sha256(b'hotfix').hexdigest()
        with patch.object(subprocess, 'check_output', return_value=json.dumps(self.proof)) as verify, \
                patch('builtins.print') as warning:
            result = upstream.observe(self.root, self.inspect, self.read)
        self.assertTrue(result['changed'])
        self.assertEqual(result['candidate'], dict(self.proof, digest=digest, release=self.tag, revision=self.revision))
        self.assertEqual(self.inspect.call_args_list, [
            call('ghcr.io/projectbluefin/dakota:' + tag, raw=True) for tag in ('stable', self.revision)])
        self.assertEqual(verify.call_args.args[0][-3:], ['observe', digest, self.revision])
        self.assertIn('::warning file=sources/dakota.json::', warning.call_args.args[0])
        self.assertEqual(self.source.read_text(), json.dumps(self.pin))

    def test_current_base_still_requires_verification(self):
        self.tag, self.revision = self.pin['release'], self.pin['revision']
        self.inspect.return_value = b'base'
        proof = {'workflowRevision': self.revision, 'osVersion': self.pin['osVersion']}
        with patch.object(subprocess, 'check_output', return_value=json.dumps(proof)) as verify:
            self.assertFalse(upstream.observe(self.root, self.inspect, self.read)['changed'])
            verify.assert_called_once()
            verify.side_effect = subprocess.CalledProcessError(1, 'cosign')
            with self.assertRaises(subprocess.CalledProcessError):
                upstream.observe(self.root, self.inspect, self.read)

    def test_rollback_retargeting_and_inconsistent_promotion_fail(self):
        with patch.object(subprocess, 'check_output', return_value=json.dumps(self.proof)) as verify:
            for tag in ('testing', 'stable-20261201'):
                self.tag = tag
                with self.assertRaises(ValueError):
                    upstream.observe(self.root, self.inspect, self.read)
            self.tag = 'stable-20261217'
            self.inspect.side_effect = [b'base', b'hotfix']
            with self.assertRaisesRegex(ValueError, 'does not match'):
                upstream.observe(self.root, self.inspect, self.read)
            verify.assert_not_called()
            self.inspect.side_effect = None
            self.inspect.return_value = b'older'
            with self.assertRaisesRegex(ValueError, 'rollback'):
                upstream.observe(self.root, self.inspect, self.read)
            self.tag = self.pin['release']
            self.inspect.return_value = b'hotfix'
            with self.assertRaisesRegex(ValueError, 'changed in place'):
                upstream.observe(self.root, self.inspect, self.read)

    def test_read_only_job_is_independent_of_classic_and_dx(self):
        workflow = yaml.safe_load((ROOT / '.github/workflows/update-bluefin.yml').read_text())
        job = workflow['jobs']['dakota']
        self.assertEqual(job['name'], 'Resolve Dakota stable')
        self.assertNotIn('needs', job)
        self.assertEqual(job.get('permissions', workflow['permissions']), {'contents': 'read'})
        self.assertIn("github.ref == 'refs/heads/main'", job['if'])
        self.assertIn("github.repository == 'closure-labs/finite'", job['if'])
        self.assertNotIn('update', workflow['jobs'])
        self.assertTrue(any(step.get('run', '').endswith('bluefin-upstream.py dakota') for step in job['steps']))
        self.assertEqual(job['steps'][-1]['with']['path'], '.bluebuild/dakota-upstream-check.json')


class DakotaWatchTests(unittest.TestCase):
    def setUp(self):
        build = io.BytesIO()
        with zipfile.ZipFile(build, 'w') as archive:
            archive.writestr(watch['ISO_METADATA'], json.dumps({
                'image_reference': watch['IMAGE'], 'manifest_digest': 'sha256:' + '1' * 64,
            }))
        self.build = build.getvalue()
        self.release_revision = 'a' * 40
        self.installer_revision = 'b' * 40
        self.run = {
            'id': 19, 'head_sha': self.installer_revision, 'path': WORKFLOW,
            'event': 'workflow_dispatch', 'conclusion': 'success',
            'head_repository': {'full_name': watch['UPSTREAM']},
        }
        self.artifact = {
            'id': 93, 'name': 'daily-iso-logs', 'expired': False,
            'digest': 'sha256:' + hashlib.sha256(self.build).hexdigest(),
            'workflow_run': {'id': 19, 'head_sha': self.installer_revision},
        }
        self.issue_state = 'open'
        self.reads = []

    def read(self, endpoint, *, missing=False):
        self.reads.append(endpoint)
        if endpoint.startswith(f'{REPO}/contents/'):
            self.assertTrue(missing)
            return {
                'path': SOURCE, 'type': 'file', 'encoding': 'base64',
                'content': base64.encodebytes(TYPE1.encode()).decode(),
            }
        return {
            f'{REPO}/issues/2017': {'number': 2017, 'state': self.issue_state},
            f'{REPO}/releases/latest': {'tag_name': 'stable-20261210', 'draft': False, 'prerelease': False},
            f'{REPO}/commits/stable-20261210': {'sha': self.release_revision},
            f'{REPO}/actions/workflows/daily-iso.yml/runs?event=workflow_dispatch&status=success&per_page=5':
                {'workflow_runs': [self.run]},
            f'{REPO}/actions/runs/19/artifacts?per_page=10': {'artifacts': [self.artifact]},
        }[endpoint]

    def download(self, artifact_id):
        self.assertEqual(artifact_id, 93)
        return self.build

    def test_release_tag_and_installer_build_can_have_different_revisions(self):
        report = watch['observe'](self.read, self.download)
        self.assertEqual(report['release']['revision'], self.release_revision)
        self.assertEqual(report['stableIso']['build']['installerSourceRevision'], self.installer_revision)
        self.assertIn(f'{REPO}/contents/{SOURCE}?ref={self.installer_revision}', self.reads)
        self.assertEqual(report['installerSource']['format'], 'type-1-entry-in-source')
        self.assertEqual(report['installerSource']['lines'], {'entry': 3, 'linux': 4, 'initrd': 5, 'options': 6})
        self.assertEqual(report['qualification'], 'not-performed')

    def test_closed_issue_leaves_type_one_evidence_and_qualification_unchanged(self):
        self.issue_state = 'closed'
        report = watch['observe'](self.read, self.download)
        self.assertEqual(report['issue']['state'], 'closed')
        self.assertEqual(report['installerSource']['format'], 'type-1-entry-in-source')
        self.assertEqual(report['qualification'], 'not-performed')

    def test_unavailable_archive_uses_labelled_release_source_and_no_observed_build(self):
        def unavailable(_):
            raise OSError('unavailable')

        report = watch['observe'](self.read, unavailable)
        self.assertIsNone(report['stableIso']['build'])
        self.assertIn(f'{REPO}/contents/{SOURCE}?ref={self.release_revision}', self.reads)
        self.assertEqual(report['installerSource']['scope'], 'release-tag-only')

    def test_mismatched_archive_or_run_cannot_supply_evidence(self):
        self.artifact['digest'] = 'sha256:' + '2' * 64
        with self.assertRaisesRegex(ValueError, 'does not match'):
            watch['observe'](self.read, self.download)
        self.artifact['workflow_run']['head_sha'] = self.release_revision
        with self.assertRaisesRegex(ValueError, 'another build'):
            watch['observe'](self.read, self.download)

    def test_source_format_requires_explicit_markers_in_install_method(self):
        for text, expected in [
            (TYPE1.replace('initrd /EFI/Linux', 'device /EFI/Linux'), 'unknown'),
            (UKI, 'possible-type-2-in-source'),
            (TYPE1.replace('        return', "        run('ukify', 'build', '--output', f'{e}/EFI/Linux/os.efi')\n        return"),
             'mixed-source-markers'),
            (TYPE1.replace('_move', '_unrelated'), 'unknown'),
            (None, 'unknown'),
        ]:
            self.assertEqual(watch['installer_evidence'](text)['format'], expected)


class QualifiedImageTests(unittest.TestCase):
    def test_daily_observation_uses_the_read_only_upstream_checkout(self):
        flow = yaml.safe_load((ROOT / '.github/workflows/upstream-health.yml').read_text())
        self.assertIn('schedule', flow[True])
        self.assertEqual(flow['permissions'], {'actions': 'read', 'contents': 'read'})
        steps = flow['jobs']['freshness']['steps']
        source, = [s for s in steps if 'actions/checkout@' in s.get('uses', '')]
        self.assertIs(source['with']['persist-credentials'], False)
        tracker, = [s for s in steps if 'dakota-uki-watch.py' in s.get('run', '')]
        self.assertNotIn('env', tracker)
        self.assertIn("steps." + source['id'] + ".outcome == 'success'", tracker['if'])
        self.assertIn('!cancelled()', tracker['if'])

    def test_new_push_supersedes_only_its_own_qualification_branch(self):
        pilot = yaml.safe_load((ROOT / '.github/workflows/dakota-pilot.yml').read_text())
        self.assertEqual(pilot['concurrency'], {
            'group': 'finite-dakota-qualification-${{ github.ref }}',
            'cancel-in-progress': "${{ github.event_name == 'push' && github.run_attempt == 1 }}",
        })

    def test_stock_home_inventory_stays_outside_signed_qualification_receipts(self):
        pilot = yaml.safe_load((ROOT / '.github/workflows/dakota-pilot.yml').read_text())
        stock = pilot['jobs']['stock']
        self.assertEqual(pilot['permissions'], {'contents': 'read'})
        self.assertNotIn('permissions', stock)
        self.assertEqual(set(stock['strategy']['matrix']['provider']), {'community', 'determinate'})
        receipt, inventory = [step for step in stock['steps'] if 'actions/upload-artifact@' in step.get('uses', '')]
        self.assertEqual(receipt['with']['path'], '${{ runner.temp }}/finite-dakota-evidence/stock-qualification.json')
        self.assertEqual(inventory['uses'], receipt['uses'])
        self.assertEqual(inventory['with']['path'], '${{ runner.temp }}/finite-dakota-evidence/home-closure.json')
        self.assertEqual(inventory['with']['name'],
                         'finite-home-closure-${{ matrix.provider }}-${{ github.run_id }}-${{ github.run_attempt }}')
        self.assertEqual(inventory['with']['if-no-files-found'], 'error')
        package = pilot['jobs']['package']
        pattern, = [step['with']['pattern'] for step in package['steps'] if 'pattern' in step.get('with', {})]
        self.assertTrue(pattern.startswith('finite-{stock,uki}-{community,determinate}-'))

    def test_stock_and_uki_check_pinned_qemu_before_launch(self):
        spec = yaml.safe_load((ROOT / '.github/workflows/dakota-pilot.yml').read_text())
        for job in ('stock', 'uki'):
            with self.subTest(job=job):
                steps = spec['jobs'][job]['steps']
                tools, = [i for i, step in enumerate(steps) if step.get('uses') == '$/.github/actions/setup-vm-tools']
                host, = [i for i, step in enumerate(steps) if step.get('name') == 'Prepare the disposable VM host']
                download, = [i for i, step in enumerate(steps)
                             if step.get('name') == "Download the current workflow run's prepared inputs"]
                self.assertLess(tools, host)
                self.assertLess(host, download)
                self.assertEqual(steps[download]['with']['digest-mismatch'], 'error')
                prepare = steps[host]['run']
                self.assertLess(prepare.index('python3-seccomp'), prepare.index('python3 tests/dakota/tpm-qemu.py'))

    def test_clean_installer_is_required_in_parallel_without_emitting_a_provider_receipt(self):
        jobs = yaml.safe_load((ROOT / '.github/workflows/dakota-pilot.yml').read_text())['jobs']
        job = jobs['uki']
        self.assertFalse(job.get('continue-on-error', False))
        self.assertIn('uki', jobs['package']['needs'])
        self.assertEqual(jobs['package'].get('if', 'success()'), 'success()')
        steps = job['steps']
        verify, = [s for s in steps if s.get('name') == 'Verify the embedded Nix kit']
        trial, = [s for s in steps if s.get('name') == 'Exercise the upstream installer on a clean Dakota UKI']
        lifecycle, = [s for s in steps if s.get('name') == 'Boot and qualify the selected UKI provider']
        upload, = [s for s in steps if s.get('name') == 'Retain UKI qualification evidence']
        diagnostics, = [s for s in steps if s.get('name') == 'Retain disposable UKI VM diagnostics']
        self.assertEqual(verify.get('if', 'success()'), 'success()')
        for step in (trial, lifecycle, upload):
            self.assertLess(steps.index(verify), steps.index(step))
            self.assertFalse(step.get('continue-on-error', False))
        self.assertEqual(trial['if'], "matrix.lane == 'installer'")
        self.assertTrue(trial['run'].endswith('qualify-uki-providers.sh installer'))
        self.assertEqual(lifecycle['if'], "matrix.lane != 'installer'")
        self.assertTrue(lifecycle['run'].endswith('qualify-uki-providers.sh qualify'))
        self.assertEqual(upload['if'], lifecycle['if'])
        self.assertLess(steps.index(lifecycle), steps.index(upload))
        self.assertEqual(diagnostics['if'], 'failure()')
        self.assertIn('${{ matrix.lane }}', diagnostics['with']['name'])

    def test_raw_iso_is_the_verified_pilot_and_summary_rejects_digest_drift(self):
        pilot = yaml.safe_load((ROOT / '.github/workflows/dakota-pilot.yml').read_text())
        job = pilot['jobs']['package']
        self.assertEqual(set(job['needs']), {'prepare', 'stock', 'uki'})
        previous, summary = job['steps'][-2:]
        prep = pilot['jobs']['prepare']
        steps = prep['steps']
        i, = [i for i, step in enumerate(steps) if step.get('id') == 'complete-iso']
        upload, check = steps[i:i + 2]
        self.assertFalse(any(step.get('with', {}).get('archive') is False for step in job['steps']))
        self.assertEqual(previous['name'], 'Retain the installer metadata')
        self.assertEqual(upload['uses'], previous['uses'])
        self.assertIs(upload['with']['archive'], False)
        self.assertEqual(upload['with']['if-no-files-found'], 'error')
        self.assertEqual(upload['with']['retention-days'], 7)
        self.assertEqual(prep['outputs']['iso-sha256'], '${{ steps.complete-iso.outputs.artifact-digest }}')
        self.assertEqual(prep['outputs']['iso-id'], '${{ steps.complete-iso.outputs.artifact-id }}')
        self.assertEqual(summary['env']['ISO_SHA256'], '${{ needs.prepare.outputs.iso-sha256 }}')
        self.assertEqual(summary['env']['ISO_ID'], '${{ needs.prepare.outputs.iso-id }}')
        bind, = [s for s in job['steps'] if 'FINITE_DAKOTA_ISO_SHA256' in s.get('env', {})]
        self.assertEqual(bind['env']['FINITE_DAKOTA_ISO_SHA256'], summary['env']['ISO_SHA256'])
        with tempfile.TemporaryDirectory() as tmp:
            prepared = Path(tmp) / 'finite-dakota-prepared'
            image = prepared / 'pilot/iso/dakota-live.iso'
            output = Path(tmp) / 'summary.md'
            image.parent.mkdir(parents=True)
            digest = hashlib.sha256(b'qualified disk image').hexdigest()
            for name in ('prepared-inputs.json', 'iso-update-integrity.json', 'pilot/inputs.json'):
                (prepared / name).write_text('{}')
            (prepared / 'prepared-inputs.json').write_text(json.dumps({'files': {
                'pilot/iso/dakota-live.iso': {'sha256': digest}}}))
            (Path(tmp) / 'receipt').write_text(json.dumps({'isoSha256': digest}))
            env = dict(os.environ, RUNNER_TEMP=tmp, GITHUB_RUN_ID='42', GITHUB_RUN_ATTEMPT='2',
                       GITHUB_SHA='b' * 40, GITHUB_REPOSITORY='closure-labs/finite', GITHUB_ACTIONS='true',
                       GITHUB_EVENT_NAME='push', GITHUB_REF='refs/heads/fix/dakota-qualification/test',
                       GITHUB_STEP_SUMMARY=str(output), GITHUB_SERVER_URL='https://github.com', ISO_ID='71')
            subprocess.run(['bash', '-ec', check['run']], env=dict(env, ISO_SHA256=digest), check=True)
            # The checkpoint and provider validators have independent fixtures.
            # Run the packaging and file movement with their successful result.
            package = """
                git() { echo "$GITHUB_SHA"; }
                python3() {
                    case "$1" in
                      scripts/dakota/prepared-inputs.py) [[ $2 == verify-package ]] ;;
                      scripts/ci/dakota_provider_evidence.py) cp "$RUNNER_TEMP/receipt" "$4" ;;
                      *) return 2 ;;
                    esac
                }
                source scripts/dakota/qualify-hosted.sh package
            """
            subprocess.run(['bash', '-ec', package], env=env, cwd=ROOT, check=True)
            path = upload['with']['path'].replace('${{ runner.temp }}', tmp).replace(
                '${{ github.run_id }}', '42').replace('${{ github.run_attempt }}', '2')
            self.assertEqual(Path(path).name, 'finite-42-2.iso')
            self.assertFalse(Path(path).exists())
            metadata = Path(previous['with']['path'].replace('${{ runner.temp }}', tmp))
            self.assertEqual([p.name for p in metadata.rglob('*') if p.is_file()], ['inputs.json'])
            for step in (check, summary):
                for invalid in (dict(ISO_SHA256=''), dict(ISO_SHA256='0' * 64),
                                dict(ISO_ID='0', ISO_SHA256=digest), dict(ISO_ID='71x', ISO_SHA256=digest)):
                    result = subprocess.run(['bash', '-ec', step['run']], env=dict(env, **invalid))
                    self.assertNotEqual(result.returncode, 0)
                    self.assertFalse(output.exists())
            subprocess.run(['bash', '-ec', summary['run']], env=dict(env, ISO_SHA256=digest), check=True)
            self.assertIn('https://github.com/closure-labs/finite/actions/runs/42/artifacts/71', output.read_text())
            self.assertIn(digest, output.read_text())
            coordinator = yaml.safe_load((ROOT / '.github/workflows/finite-delivery.yml').read_text())
            self.assertIn(coordinator['name'], output.read_text())
            self.assertIn('qualification_pr', output.read_text())
            output.unlink()
            subprocess.run(['bash', '-ec', summary['run']], check=True,
                           env=dict(env, ISO_SHA256=digest, GITHUB_EVENT_NAME='workflow_dispatch'))
            self.assertNotIn('qualification_pr', output.read_text())


class UpstreamVerificationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.pin = json.loads((ROOT / 'sources/dakota.json').read_text())
        self.digest = 'sha256:' + '1' * 64
        self.source = 'a' * 40
        self.workflow = 'b' * 40
        self.version = '20260101'
        for name, body in {
            'cosign': '''
operation=$1
case "$operation" in
  verify) [[ $2 == --new-bundle-format=false && $SIGNED == yes ]]; shift 2 ;;
  verify-attestation) [[ $2 == --type && $3 == slsaprovenance1 ]]; shift 3 ;;
  *) exit 2 ;;
esac
[[ $# == 5 && $1 == --certificate-identity && $2 == "$IDENTITY" &&
   $3 == --certificate-oidc-issuer && $4 == "$ISSUER" && $5 == "$REFERENCE" ]]
echo "$operation" >> "$CALLS"
if [[ $operation == verify-attestation ]]; then cat "$ATTESTATION"; fi''',
            'skopeo': '''
[[ "$*" == "inspect --config docker://$REFERENCE" ]]
echo inspect >> "$CALLS"
cat "$CONFIG"''',
        }.items():
            tool = self.work / name
            tool.write_text('#!' + shutil.which('bash') + '\nset -eu\n' + body + '\n')
            tool.chmod(0o755)

    def verify(self, *args, subject_digest=None, image_revision=None, workflows=None,
               workflow_ref='refs/heads/testing', signed=True):
        repo = self.pin['repository']
        image = self.pin['image']
        config = {'os': 'linux', 'architecture': 'amd64', 'config': {'Labels': {
            'containers.bootc': '1', 'org.opencontainers.image.source': repo,
            'org.opencontainers.image.revision': image_revision or self.source,
            'org.opencontainers.image.version': self.version}}}
        statement = {
            'predicateType': 'https://slsa.dev/provenance/v1',
            'subject': [{'name': image, 'digest': {'sha256': (subject_digest or self.digest)[7:]}}],
            'predicate': {'buildDefinition': {
                'externalParameters': {'workflow': {'repository': repo, 'path': '.github/workflows/publish.yml',
                                                    'ref': workflow_ref}},
                'resolvedDependencies': [{'uri': f'git+{repo}@{workflow_ref}', 'digest': {'gitCommit': sha}}
                                         for sha in (workflows or [self.workflow])]}}}
        attestation, config_file, calls = (self.work / name for name in ('attestation', 'config', 'calls'))
        attestation.write_text(json.dumps({'payload': base64.b64encode(json.dumps(statement).encode()).decode()}))
        config_file.write_text(json.dumps(config))
        calls.write_text('')
        env = {'PATH': str(self.work) + os.pathsep + os.environ['PATH'], 'REFERENCE': f'{image}@{self.digest}',
               'IDENTITY': self.pin['certificateIdentity'], 'ISSUER': self.pin['issuer'], 'SIGNED': 'yes' if signed else 'no',
               'CALLS': str(calls), 'CONFIG': str(config_file), 'ATTESTATION': str(attestation)}
        return subprocess.run(['bash', ROOT / 'scripts/dakota/upstream.sh', *args],
                              capture_output=True, text=True, env=env, timeout=10)

    def test_observe_requires_matching_image_and_unique_signed_hotfix_workflow(self):
        args = ('observe', self.digest, self.source)
        result = self.verify(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {'workflowRevision': self.workflow, 'osVersion': self.version})
        self.assertEqual((self.work / 'calls').read_text().splitlines(), ['verify', 'verify-attestation', 'inspect'])
        for changed in ({'signed': False}, {'subject_digest': 'sha256:' + '2' * 64}, {'image_revision': self.workflow},
                        {'workflow_ref': 'refs/heads/untrusted'}, {'workflows': [self.workflow, self.source]}):
            with self.subTest(changed=changed):
                result = self.verify(*args, **changed)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, '')

    def test_observe_cannot_request_an_archive(self):
        target = self.work / 'image.tar'
        result = self.verify('observe', self.digest, self.source, '--archive', target)
        self.assertEqual(result.returncode, 2)
        self.assertFalse(target.exists())
        self.assertEqual((self.work / 'calls').read_text(), '')

    def test_both_pinned_variants_require_their_reviewed_workflow_revision(self):
        for variant, selected in [('base', self.pin), ('update', self.pin['update'])]:
            with self.subTest(variant=variant):
                self.digest, self.source = selected['digest'], selected['revision']
                self.workflow = selected.get('workflowRevision', self.source)
                result = self.verify(variant)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.strip(), self.pin['image'] + '@' + self.digest)
                self.assertNotEqual(self.verify(variant, workflows=['e' * 40]).returncode, 0)


if __name__ == '__main__':
    unittest.main()
