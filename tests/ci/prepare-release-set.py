#!/usr/bin/env python3
"""Release preparation validates both profiles and excludes refreshed evidence."""
from contextlib import contextmanager
import copy
import hashlib
import importlib.util
import io
import json
import os
import types
from unittest.mock import patch
from pathlib import Path
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/ci'))
spec = importlib.util.spec_from_file_location('prepare_release_set', ROOT / 'scripts/ci/prepare-release-set.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class PrepareTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.output = Path(self.tmp.name)
        self.revision = 'a' * 40
        for channel in module.CHANNELS:
            directory = self.output / ('release-' + channel)
            directory.mkdir()
            iso = channel + '.iso'
            (directory / iso).write_bytes(channel.encode())
            digest = hashlib.sha256(channel.encode()).hexdigest()
            image = 'ghcr.io/closure-labs/finite@sha256:' + digest
            provenance = {'revision': self.revision, 'isoMatchesQualification': True,
                          'qualification': {'qualifiedIso': {'name': iso, 'sha256': digest}},
                          'image': image, 'buildRun': 'https://github.com/closure-labs/finite/actions/runs/1',
                          'isoRun': 'https://github.com/closure-labs/finite/actions/runs/1'}
            (directory / 'provenance.json').write_text(json.dumps(provenance))
            (directory / 'SHA256SUMS').write_text('derived and refreshed')
            (directory / 'SHA256SUMS.bundle.json').write_text('{}')
            security = self.output / ('security-' + channel)
            security.mkdir()
            scan = {'status': 'pass', 'image': image, 'observations': []}
            (security / 'security-result.json').write_text(json.dumps(scan))

    def test_both_channels_immutable_assets_and_review_envelope(self):
        document = module.assemble(self.output, '1.2.3', self.revision)
        self.assertEqual(set(document['payload']['channels']), set(module.CHANNELS))
        self.assertEqual(document['payload']['channels']['finite']['assets'].keys(), {'finite.iso'})
        proposal = json.loads((self.output / 'release-set-proposal.json').read_text())
        self.assertEqual(proposal, {'schema': 1, 'kind': 'release-set', 'payload': document['payload']})
        self.assertIn('Both images', (self.output / 'summary.md').read_text())

    def test_development_packet_binds_both_prerelease_tags_and_labels_review(self):
        document = module.assemble(self.output, '1.2.3-dev', self.revision)
        self.assertEqual(document['payload']['version'], '1.2.3-dev')
        self.assertEqual([entry['tag'] for entry in document['payload']['channels'].values()],
                         ['finite-1.2.3-dev', 'finite-dev-1.2.3-dev'])
        self.assertIn('# Paired prerelease review', (self.output / 'summary.md').read_text())

    def test_missing_stable_pair_blocks_prerelease_before_product_downloads(self):
        (self.output / 'VERSION').write_text('1.2.3-dev\n')
        with patch.object(module, 'ROOT', self.output), patch.object(Path, 'cwd', return_value=self.output), \
                patch.dict(os.environ, {'GITHUB_REPOSITORY': 'closure-labs/finite',
                                        'GITHUB_REF': 'refs/heads/main', 'GITHUB_SHA': self.revision}), \
                patch.object(sys, 'argv', ['prepare-release-set.py', '--build-run', '5',
                                          '--output-directory', str(self.output / 'packet')]), \
                patch.object(module, 'prerelease_base', return_value=None) as baseline, \
                patch.object(module, 'helper_module') as helper:
            with self.assertRaisesRegex(ValueError, 'latest earlier stable pair'):
                module.main()
            baseline.assert_called_once_with('1.2.3-dev')
            helper.assert_not_called()

    def test_refreshed_scan_and_derived_files_do_not_change_identity(self):
        original = module.assemble(self.output, '1.2.3', self.revision)
        (self.output / 'release-finite' / 'SHA256SUMS').write_text('new derived checksums')
        scan_path = self.output / 'security-finite' / 'security-result.json'
        scan = json.loads(scan_path.read_text())
        scan['scannedAt'] = 'fresh'
        scan_path.write_text(json.dumps(scan))
        updated = module.assemble(self.output, '1.2.3', self.revision)
        self.assertEqual(module.payload_digest(original), module.payload_digest(updated))
        self.assertNotEqual(original['evidence'], updated['evidence'])

    def test_old_qualified_source_or_regenerated_iso_is_rejected(self):
        path = self.output / 'release-finite' / 'provenance.json'
        original = json.loads(path.read_text())
        for field, value in [('revision', 'b' * 40), ('isoMatchesQualification', False)]:
            changed = copy.deepcopy(original)
            changed[field] = value
            path.write_text(json.dumps(changed))
            with self.assertRaises(ValueError):
                module.assemble(self.output, '1.2.3', self.revision)

    def test_low_severity_review_findings_are_retained_with_cve_links(self):
        path = self.output / 'security-finite' / 'security-result.json'
        scan = json.loads(path.read_text())
        scan['status'] = 'blocked'
        scan['observations'] = [{'component': 'pkg:rpm/fedora/demo@1',
                                 'advisory': 'CVE-2026-12345', 'aliases': [],
                                 'locations': ['/usr/bin/demo'], 'locationCoverage': 'complete',
                                 'severity': 'Low', 'knownExploited': False, 'fixVersions': []}]
        path.write_text(json.dumps(scan))
        module.assemble(self.output, '1.2.3', self.revision)
        summary = (self.output / 'summary.md').read_text()
        self.assertIn('Low:', summary)
        self.assertIn('https://www.cve.org/CVERecord?id=CVE-2026-12345', summary)
        self.assertEqual(len(json.loads((self.output / 'findings.json').read_text())), 1)

    def test_large_iso_parts_are_frozen_before_approval(self):
        iso = self.output / 'release-finite' / 'finite.iso'
        iso.write_bytes(b'0123456789')
        assets = module.product_assets(iso, split_threshold=8, part_size=4)
        self.assertEqual(list(assets), ['finite.iso.part-000', 'finite.iso.part-001', 'finite.iso.part-002'])
        self.assertEqual(b''.join((iso.parent / name).read_bytes() for name in assets), iso.read_bytes())
        self.assertEqual(assets['finite.iso.part-002'], hashlib.sha256(b'89').hexdigest())
        with self.assertRaises(FileExistsError):
            module.product_assets(iso, split_threshold=8, part_size=4)

    def test_main_consumes_native_healthy_complete_and_legacy_blocked_but_rejects_technical_failure(self):
        document = module.assemble(self.output, '1.2.3', self.revision)
        real_validate = module.helper_module().validate_release_build
        run = {'conclusion': 'success', 'status': 'completed', 'head_branch': 'main',
               'head_sha': self.revision, 'path': '.github/workflows/build.yml',
               'head_repository': {'full_name': 'closure-labs/finite'}, 'event': 'schedule'}
        run.update(id=17, run_attempt=2)
        helper = types.SimpleNamespace(validate_release_build=real_validate)
        (self.output / 'VERSION').write_text('1.2.3')
        previous = Path.cwd()
        self.addCleanup(os.chdir, previous)
        os.chdir(self.output)
        cases = [(0, 'complete', 'healthy', True), (2, 'blocked', None, False),
                 (0, 'complete', None, False), (1, 'blocked', None, True),
                 (0, 'covered', None, False), (2, 'missing', None, False),
                 (0, 'missing', None, False), (2, 'malformed', None, False)]
        for index, (code, status, health, allowed) in enumerate(cases):
            with self.subTest(code=code, status=status, health=health):
                packet = self.output / ('packet-' + str(index))
                def subprocess_run(argv, **kwargs):
                    if argv[0] == 'python3':
                        channel = argv[2]
                        self.assertEqual(argv[2:], [channel, '17/2'])
                        workspace = self.output / '.bluebuild/release'
                        workspace.mkdir(parents=True)
                        image = 'ghcr.io/closure-labs/finite@sha256:' + ('a' if channel == 'finite' else 'b') * 64
                        (workspace / 'provenance.json').write_text(json.dumps({'isoMatchesQualification': True, 'image': image}))
                        return types.SimpleNamespace(returncode=0)
                    scan_directory = Path(argv[3])
                    scan_directory.mkdir()
                    scan = {'status': status, 'image': argv[2], 'observations': []}
                    if health is not None:
                        scan['scannerHealth'] = health
                    if status != 'missing':
                        (scan_directory / 'security-result.json').write_text(
                            '{' if status == 'malformed' else json.dumps(scan))
                    return types.SimpleNamespace(returncode=code)
                with patch.object(module, 'ROOT', self.output), patch.object(module, 'helper_module', return_value=helper), \
                        patch.object(module, 'read_build_run', return_value=run), \
                        patch.object(module.release_scans, 'from_build', return_value=False), \
                        patch.object(module, 'assemble', return_value=document) as assemble, \
                        patch.object(module.subprocess, 'run', side_effect=subprocess_run), \
                        patch.object(sys, 'argv', ['prepare-release-set.py', '--build-run', '5', '--output-directory', str(packet)]), \
                        patch.dict(os.environ, GITHUB_REPOSITORY='closure-labs/finite', GITHUB_REF='refs/heads/main',
                                   GITHUB_SHA=self.revision, GITHUB_OUTPUT=''):
                    if allowed:
                        module.main()
                        assemble.assert_called_once()
                        self.assertTrue((packet / 'security-finite-dev/security-result.json').is_file())
                    else:
                        message = ('finite did not produce a readable result' if status in ('missing', 'malformed')
                                   else 'Release security scan failed technically')
                        with self.assertRaisesRegex(ValueError, message):
                            module.main()
                        assemble.assert_not_called()

    def test_other_image_scan_and_technical_failure_rejected(self):
        path = self.output / 'security-finite' / 'security-result.json'
        scan = json.loads(path.read_text())
        scan['image'] = 'ghcr.io/closure-labs/finite@sha256:' + 'b' * 64
        path.write_text(json.dumps(scan))
        with self.assertRaises(ValueError):
            module.assemble(self.output, '1.2.3', self.revision)
        scan['image'] = json.loads((self.output / 'release-finite' / 'provenance.json').read_text())['image']
        scan['status'] = 'scanner-error'
        path.write_text(json.dumps(scan))
        with self.assertRaises(ValueError):
            module.assemble(self.output, '1.2.3', self.revision)

    def test_release_scan_reuses_verified_inputs_and_refreshes_only_on_obsolescence(self):
        scans = module.release_scans
        profile = 'finite'
        original = {'schema': 1, 'status': 'complete', 'scannerHealth': 'healthy',
                    'image': 'ghcr.io/closure-labs/finite@sha256:' + 'a' * 64,
                    'approvedBaseline': {'profile': profile}, 'scanner': '1.2.3',
                    'policySha256': scans.reuse.security.file_sha256(scans.POLICY)}
        origin = self.output / 'security-finite'
        (origin / 'security-result.json').write_text(json.dumps(original))
        with patch.object(scans.reuse, 'require_fresh') as freshness, \
                patch.object(scans.inventory, 'verify') as inventory, \
                patch.object(scans.subprocess, 'check_output', return_value='{"version":"1.2.3"}') as version, \
                patch.object(scans.reuse.security, 'evaluate_evidence', return_value=original) as evaluate:
            self.assertTrue(scans.usable(origin, profile, original['image']))
            evaluate.assert_called_once()
            with self.assertRaisesRegex(ValueError, 'profile and digest'):
                scans.usable(origin, 'finite-dev', original['image'])
            with self.assertRaisesRegex(ValueError, 'exact digest'):
                scans.usable(origin, profile, 'ghcr.io/closure-labs/finite@sha256:' + 'b' * 64)
            evaluate.return_value = {**original, 'matches': 99}
            with self.assertRaisesRegex(ValueError, 'differs from its raw evidence'):
                scans.usable(origin, profile, original['image'])
            version.return_value = '{"version":"1.2.4"}'
            self.assertFalse(scans.usable(origin, profile, original['image']))
            inventory.side_effect = ValueError('Inventory content hash/size/path mismatch')
            with self.assertRaisesRegex(ValueError, 'hash/size/path mismatch'):
                scans.usable(origin, profile, original['image'])
            freshness.side_effect = scans.reuse.Unavailable('database expired')
            self.assertFalse(scans.usable(origin, profile, original['image']))
            (origin / 'security-result.json').write_text(json.dumps({**original, 'policySha256': 'b' * 64}))
            self.assertFalse(scans.usable(origin, profile, original['image']))
            (origin / 'security-result.json').write_text(json.dumps({**original, 'scannerHealth': 'error'}))
            with self.assertRaisesRegex(ValueError, 'healthy observation'):
                scans.usable(origin, profile, original['image'])
            (origin / 'security-result.json').write_text(json.dumps({'schema': 1, 'status': 'pass', 'image': original['image']}))
            self.assertFalse(scans.usable(origin, profile, original['image']))

    def test_security_archive_requires_qualified_job_subject_and_exact_download(self):
        scans = module.release_scans
        image = 'ghcr.io/closure-labs/finite@sha256:' + 'a' * 64
        run = {'id': 17, 'run_attempt': 2, 'head_sha': self.revision}
        job = {'name': 'Publish (finite) / security', 'status': 'completed', 'conclusion': 'success',
               'run_id': 17, 'run_attempt': 2, 'id': 34, 'head_sha': self.revision}
        data = io.BytesIO()
        with zipfile.ZipFile(data, 'w') as archive:
            for name in scans.reuse.REQUIRED:
                archive.writestr(name, '{}')
        size = len(data.getvalue())
        artifact = {'name': 'security-finite-17-2', 'id': 9, 'expired': False, 'size_in_bytes': size,
                    'digest': 'sha256:' + hashlib.sha256(data.getvalue()).hexdigest(),
                    'workflow_run': {'id': 17, 'head_sha': self.revision}}
        def metadata(endpoint, *, collection):
            return [{collection: [job] if collection == 'jobs' else [artifact]}]
        @contextmanager
        def download(*args, **kwargs):
            yield data
        with patch.object(scans, 'get_metadata', side_effect=metadata), \
                patch.object(scans, 'single_archive_reader', side_effect=download) as transfer, \
                patch.object(scans, 'usable', return_value=True):
            target = self.output / 'candidate-scan'
            self.assertTrue(scans.from_build(run, 'finite', image, target))
            self.assertTrue((target / 'security-result.json').is_file())
            artifact['expired'] = True
            self.assertFalse(scans.from_build(run, 'finite', image, self.output / 'missing-scan'))
            artifact['expired'] = False
            job['run_attempt'] = 1
            with self.assertRaisesRegex(ValueError, 'did not succeed'):
                scans.from_build(run, 'finite', image, self.output / 'wrong-attempt')
            transfer.assert_called_once()
            job['run_attempt'] = 2
            artifact['digest'] = 'sha256:' + '0' * 64
            with self.assertRaisesRegex(ValueError, 'archive SHA256'):
                scans.from_build(run, 'finite', image, self.output / 'wrong-archive')
            self.assertFalse((self.output / 'wrong-archive').exists())

    def test_preparation_waits_for_completion_even_with_all_qualifications(self):
        helper = module.helper_module()
        repo = 'closure-labs/finite'
        run = {'conclusion': None, 'status': 'in_progress', 'head_branch': 'main',
               'head_sha': self.revision, 'path': '.github/workflows/build.yml', 'id': 17, 'run_attempt': 2,
               'repository': {'full_name': repo}, 'head_repository': {'full_name': repo}, 'event': 'push'}
        names = ['Prepare release / prepare', 'CI gate']
        for channel in module.CHANNELS:
            names += [f'Publish ({channel}) / qualification / aggregate', f'Publish ({channel}) / promote']
        jobs = [{'name': name, 'run_id': 17, 'run_attempt': 2, 'head_sha': self.revision,
                 'status': 'completed', 'conclusion': 'success'} for name in names]
        jobs[0].update(status='in_progress', conclusion=None)
        artifacts = [{'name': f'finite-qualified-iso-{channel}-17-2', 'expired': False} for channel in module.CHANNELS]
        with patch.dict(os.environ, GITHUB_WORKFLOW_REF=repo + '/.github/workflows/build.yml@refs/heads/main',
                        GITHUB_RUN_ID='17', GITHUB_RUN_ATTEMPT='2', GITHUB_REF='refs/heads/main',
                        GITHUB_SHA=self.revision, GITHUB_EVENT_NAME='push', GITHUB_JOB='prepare-release'), \
                patch.object(helper, 'artifact_names', return_value=artifacts), \
                patch.object(helper, 'get_metadata', return_value=[{'jobs': jobs}]) as pages:
            with self.assertRaisesRegex(ValueError, 'completed build attempt'):
                helper.validate_release_build(run, self.revision)
            pages.assert_not_called()
            # A historical preparation failure may be retried using the exact
            # completed qualifications and promotions from the same attempt.
            run.update(status='completed', conclusion='failure')
            jobs[0].update(status='completed', conclusion='failure')
            helper.validate_release_build(run, self.revision)
            with self.assertRaisesRegex(ValueError, 'lacks its successful'):
                helper.validate_release_build({**run, 'run_attempt': 1}, self.revision)
            jobs[-1]['conclusion'] = 'skipped'
            with self.assertRaisesRegex(ValueError, 'lacks its successful'):
                helper.validate_release_build(run, self.revision)

    def test_authenticate_build_requires_same_main_revision_and_completed_trusted_event(self):
        run = {'conclusion': 'success', 'status': 'completed', 'head_branch': 'main',
               'head_sha': self.revision, 'path': '.github/workflows/build.yml',
               'head_repository': {'full_name': 'closure-labs/finite'}, 'event': 'schedule'}
        self.assertEqual(module.authenticate_build(run, self.revision), self.revision)
        for field, value in [('event', 'pull_request'), ('status', 'in_progress'), ('head_sha', 'b' * 40)]:
            changed = copy.deepcopy(run)
            changed[field] = value
            with self.assertRaises(ValueError):
                module.authenticate_build(changed, self.revision)


if __name__ == '__main__':
    unittest.main()
