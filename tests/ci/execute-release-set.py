#!/usr/bin/env python3
"""Official publication verifies human authority, signed bytes and producer identities."""
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/ci'))
spec = importlib.util.spec_from_file_location('execute_release_set', ROOT / 'scripts/ci/execute-release-set.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
from release_set import prepare


class ReleaseAuthorityChecksTests(unittest.TestCase):
    def throttled(self, retry_at=1800000900):
        read_error = module.GitHubReadError('GitHub rate limit', transient=True, rate_limited=True, retry_at=retry_at)
        wrapped = ValueError('Authority read failed')
        wrapped.__cause__ = read_error
        return wrapped

    def test_restarts_read_only_verification_once_after_quota_reset(self):
        checks = module.ReleaseAuthorityChecks()
        results = iter([self.throttled(), 'fresh receipt', self.throttled()])
        calls = []

        def verify(proposal):
            calls.append(proposal)
            result = next(results)
            if isinstance(result, ValueError):
                raise result
            return result

        with patch.object(module.time, 'time', return_value=1800000000), \
             patch.object(module.time, 'sleep') as sleep, \
             patch.object(module, 'report_release_status') as report:
            self.assertEqual(checks.run(verify, 'same immutable proposal'), 'fresh receipt')
            with self.assertRaises(ValueError):
                checks.run(verify, 'same immutable proposal')
        self.assertEqual(calls, ['same immutable proposal'] * 3)
        sleep.assert_called_once_with(901)
        self.assertIn('2027-01-15 08:15:01 UTC', report.call_args.args[0])
        self.assertIn('signed recovery packet', report.call_args.args[0])

    def test_long_delay_and_lease_boundary_report_retry_without_sleep(self):
        with patch.object(module.time, 'time', return_value=1800000000), \
             patch.object(module.time, 'sleep') as sleep, \
             patch.object(module, 'report_release_status') as report:
            for can_wait, error in ((True, self.throttled(1800003600)), (False, self.throttled())):
                def verify():
                    raise error
                with self.subTest(can_wait=can_wait), self.assertRaises(ValueError):
                    module.ReleaseAuthorityChecks().run(verify, can_wait=can_wait)
        sleep.assert_not_called()
        self.assertEqual(report.call_count, 2)

    def test_policy_denials_permission_errors_and_unknown_reset_never_retry(self):
        for error in (ValueError('Maintainer approval missing'),
                      module.GitHubReadError('Permission denied'),
                      self.throttled(retry_at=None)):
            def verify():
                raise error
            with self.subTest(error=error), patch.object(module.time, 'sleep') as sleep, \
                 patch.object(module, 'report_release_status') as report, self.assertRaises(type(error)):
                module.ReleaseAuthorityChecks().run(verify)
            sleep.assert_not_called()
            if error.__cause__ is None:
                report.assert_not_called()
            else:
                self.assertIn('without a usable retry time', report.call_args.args[0])


class PairedAdmissionTests(unittest.TestCase):
    def test_reports_both_blocked_channels_with_concrete_requirements(self):
        policy = module.module('release_execution_policy', ROOT / 'scripts/bluebuild/security-policy.py')
        document = {'payload': {'channels': {'finite': {'imageDigest': 'sha256:' + 'a' * 64},
                                             'finite-dev': {'imageDigest': 'sha256:' + 'b' * 64}}}}
        findings = [{'advisory': 'CVE-2026-1234', 'severity': 'Critical'}] * 2
        stable = policy.MaintainerAdmissionDenied({'status': 'review-required', 'decision': None,
                                                   'new': findings, 'worsened': []})
        development = policy.MaintainerAdmissionDenied({'status': 'revoked', 'decision': {'proposalHash': 'c' * 64},
                                                        'new': [], 'worsened': [{'finding': findings[0]}]})
        with patch.object(module, 'module', return_value=policy), \
             patch.object(policy, 'verify', side_effect=[stable, development]) as verify, \
             patch.object(module, 'report_release_status') as report, \
             self.assertRaisesRegex(ValueError, 'failed for finite, finite-dev'):
            module.verify_scans(Path('/trusted/execution'), document)
        self.assertEqual([call.args[0].name for call in verify.call_args_list], ['security-finite', 'security-finite-dev'])
        first, second = (call.args[0] for call in report.call_args_list)
        self.assertIn('2 uncovered findings, 0 worsened findings', first)
        self.assertEqual(first.count('CVE-2026-1234'), 1)
        self.assertIn('decision absent', first)
        self.assertIn('exact scan', first)
        self.assertIn('revoked', second)
        self.assertIn('0 uncovered findings, 1 worsened findings', second)
        self.assertIn('superseding', second)


class ArchiveDownloadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / 'product.iso').write_bytes(b'qualified product')
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, 'w') as zipped:
            zipped.writestr('product.iso', b'qualified product')
        self.raw = archive.getvalue()
        self.artifact = {'id': 10, 'size_in_bytes': len(self.raw),
                         'digest': 'sha256:' + hashlib.sha256(self.raw).hexdigest()}

    def test_partial_transport_failures_restart_clean_and_still_authenticate_bytes(self):
        errors = [subprocess.TimeoutExpired(['gh', 'api'], 1800),
                  subprocess.CalledProcessError(1, ['gh', 'api'], stderr='read tcp: read: connection timed out'),
                  subprocess.CalledProcessError(1, ['gh', 'api'], stderr='HTTP 503')]
        for error in errors:
            attempts = []
            def download(command, **kwargs):
                output = kwargs['stdout']
                output.seek(0, 2)
                self.assertEqual(output.tell(), 0, 'Partial bytes must be discarded before each request')
                attempts.append(command)
                if len(attempts) == 1:
                    output.write(b'partial bytes that must not survive the retry')
                    raise error
                output.write(self.raw)
            with self.subTest(error=str(error)), patch.object(module.archive_read.subprocess, 'run', side_effect=download), \
                    patch.object(module.archive_read.time, 'sleep') as sleep:
                files = module.release_artifact.verify_archive(self.root, self.artifact)
                self.assertEqual(files['product.iso']['sha256'], hashlib.sha256(b'qualified product').hexdigest())
                self.assertEqual(len(attempts), 2)
                self.assertEqual(attempts[0], attempts[1])
                self.assertEqual(attempts[0][:2], ['gh', 'api'])
                sleep.assert_called_once_with(2)

    def test_persistent_transport_failure_exhausts_three_attempts(self):
        error = subprocess.CalledProcessError(1, ['gh', 'api'], stderr='read tcp: read: connection timed out')
        with patch.object(module.archive_read.subprocess, 'run', side_effect=error) as run, \
                patch.object(module.archive_read.time, 'sleep') as sleep:
            with self.assertRaises(subprocess.CalledProcessError):
                module.release_artifact.verify_archive(self.root, self.artifact)
            self.assertEqual(run.call_count, 3)
            self.assertEqual([call.args[0] for call in sleep.call_args_list], [2, 4])

    def test_authorization_missing_artifact_and_other_command_errors_never_retry(self):
        for stderr in ('HTTP 401', 'HTTP 403: connection timed out', 'HTTP 404', 'authentication required'):
            error = subprocess.CalledProcessError(1, ['gh', 'api'], stderr=stderr)
            with self.subTest(stderr=stderr), patch.object(module.archive_read.subprocess, 'run', side_effect=error) as run, \
                    patch.object(module.archive_read.time, 'sleep') as sleep:
                with self.assertRaises(subprocess.CalledProcessError):
                    module.release_artifact.verify_archive(self.root, self.artifact)
                self.assertEqual(run.call_count, 1)
                sleep.assert_not_called()

    def test_size_digest_and_product_mismatches_never_retry(self):
        for mismatch in ('size', 'digest', 'product'):
            artifact = self.artifact.copy()
            (self.root / 'product.iso').write_bytes(b'forged' if mismatch == 'product' else b'qualified product')
            if mismatch == 'size':
                artifact['size_in_bytes'] += 1
            if mismatch == 'digest':
                artifact['digest'] = 'sha256:' + '0' * 64
            def download(command, **kwargs):
                kwargs['stdout'].write(self.raw)
            with self.subTest(mismatch=mismatch), patch.object(module.archive_read.subprocess, 'run', side_effect=download) as run, \
                    patch.object(module.archive_read.time, 'sleep') as sleep:
                with self.assertRaises(ValueError):
                    module.release_artifact.verify_archive(self.root, artifact)
                self.assertEqual(run.call_count, 1)
                sleep.assert_not_called()

    def test_retried_download_still_rejects_changed_archive_without_a_third_request(self):
        attempts = []
        def download(command, **kwargs):
            attempts.append(command)
            if len(attempts) == 1:
                kwargs['stdout'].write(b'partial')
                raise subprocess.CalledProcessError(1, command, stderr='HTTP 502')
            kwargs['stdout'].write(b'X' + self.raw[1:])
        with patch.object(module.archive_read.subprocess, 'run', side_effect=download), \
                patch.object(module.archive_read.time, 'sleep') as sleep:
            with self.assertRaisesRegex(ValueError, 'digest mismatch'):
                module.release_artifact.verify_archive(self.root, self.artifact)
            self.assertEqual(len(attempts), 2)
            sleep.assert_called_once_with(2)

    def test_staged_archive_reuses_transport_but_rechecks_size_digest_and_product_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            cached = Path(directory) / 'original.zip'
            def download(command, **kwargs):
                kwargs['stdout'].write(self.raw)
            with patch.object(module.archive_read.subprocess, 'run', side_effect=download) as run:
                module.release_artifact.verify_archive(self.root, self.artifact, cached_archive=cached)
                module.release_artifact.verify_archive(self.root, self.artifact, cached_archive=cached)
                self.assertEqual(run.call_count, 1)
                (self.root / 'product.iso').write_bytes(b'forged product')
                with self.assertRaisesRegex(ValueError, 'authenticated original Actions archive'):
                    module.release_artifact.verify_archive(self.root, self.artifact, cached_archive=cached)
                cached.write_bytes(b'X' + self.raw[1:])
                with self.assertRaisesRegex(ValueError, 'digest mismatch'):
                    module.release_artifact.verify_archive(self.root, self.artifact, cached_archive=cached)
                cached.write_bytes(self.raw + b'extra')
                with self.assertRaisesRegex(ValueError, 'size mismatch'):
                    module.release_artifact.verify_archive(self.root, self.artifact, cached_archive=cached)
                self.assertEqual(run.call_count, 1, 'Invalid staged bytes must fail rather than be replaced')

    def test_total_deadline_prevents_another_attempt(self):
        with patch.object(module.archive_read.time, 'monotonic', side_effect=[0, 0, 5399]), \
                patch.object(module.archive_read.time, 'sleep') as sleep, \
                patch.object(module.archive_read.subprocess, 'run', side_effect=subprocess.TimeoutExpired('gh', 1800)) as run:
            with self.assertRaisesRegex(TimeoutError, '90-minute deadline'):
                module.release_artifact.verify_archive(self.root, self.artifact)
            self.assertEqual(run.call_count, 1)
            sleep.assert_not_called()

    def test_final_attempt_uses_remaining_deadline(self):
        calls = []
        def download(command, **kwargs):
            calls.append(kwargs['timeout'])
            if len(calls) < 3:
                raise subprocess.TimeoutExpired(command, kwargs['timeout'])
            kwargs['stdout'].write(self.raw)
        with patch.object(module.archive_read.time, 'monotonic', side_effect=[0, 0, 1800, 1802, 3602, 3606, 5399]), \
                patch.object(module.archive_read.time, 'sleep'), \
                patch.object(module.archive_read.subprocess, 'run', side_effect=download):
            module.release_artifact.verify_archive(self.root, self.artifact)
        self.assertEqual(calls, [1800, 1800, 1794])


class ExecutionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        payload = {'version': '1.2.3', 'sourceRevision': 'a' * 40, 'channels': {}}
        evidence = {}
        for channel in ('finite', 'finite-dev'):
            directory = self.root / ('release-' + channel)
            directory.mkdir()
            (directory / 'image.iso').write_bytes(channel.encode())
            digest = hashlib.sha256(channel.encode()).hexdigest()
            payload['channels'][channel] = {'tag': channel + '-1.2.3', 'imageDigest': 'sha256:' + digest,
                                          'isoSha256': digest, 'assets': {'image.iso': digest}}
            evidence[channel] = {'status': 'qualified', 'sourceRevision': 'a' * 40,
                                 'imageDigest': 'sha256:' + digest, 'isoSha256': digest}
        self.document = prepare(payload, evidence)
        (self.root / 'release-set.json').write_text(json.dumps(self.document))
        self.proposal = {'schema': 1, 'kind': 'release-set', 'payload': payload}
        self.manifest = {'producer': {'repository': 'closure-labs/finite', 'workflow': 'release-set.yml',
                                      'runId': 5, 'runAttempt': 1, 'headSha': 'a' * 40, 'artifacts': []}, 'files': {}}
        self.artifact = {'id': 10, 'name': 'release-set-packet-5-1', 'digest': 'sha256:' + 'b' * 64}
        self.manifest['producer']['artifacts'] = [self.artifact.copy()]
        self.binding = patch.object(module.release_artifact, 'bound_artifact', return_value=self.artifact)
        self.archive_check = patch.object(module.release_artifact, 'verify_archive')
        self.binding.start()
        self.archive_check.start()
        self.addCleanup(self.binding.stop)
        self.addCleanup(self.archive_check.stop)
        self.run = {'id': 5, 'run_attempt': 1, 'head_sha': 'a' * 40, 'head_branch': 'main',
                    'head_repository': {'full_name': 'closure-labs/finite'}, 'status': 'completed',
                    'conclusion': 'success', 'event': 'workflow_dispatch', 'path': '.github/workflows/release-set.yml'}

    def test_initial_product_requires_exact_approved_payload_and_trusted_producer(self):
        document = module.check_product(self.root, self.proposal, self.manifest, github=lambda _: self.run)
        self.assertEqual(document, self.document)
        self.run['head_repository']['full_name'] = 'attacker/repo'
        with self.assertRaises(ValueError):
            module.check_product(self.root, self.proposal, self.manifest, github=lambda _: self.run)

    def test_compact_manifest_requires_exact_bytes_and_the_successful_release_job(self):
        producer = self.manifest['producer']
        producer['transport'] = module.release_artifact.MANIFEST_FORMAT
        self.manifest['files'] = module.decision_packets.inventory(self.root)
        receipt = module.release_artifact.product_manifest(producer, self.manifest['files'])
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, 'w') as zipped:
            zipped.writestr(module.release_artifact.MANIFEST_MEMBER, json.dumps(receipt))
        raw = archive.getvalue()
        self.artifact.update(name='release-set-manifest-5-1', size_in_bytes=len(raw),
                             digest='sha256:' + hashlib.sha256(raw).hexdigest())
        producer['artifacts'] = [{key: self.artifact[key] for key in ('name', 'id', 'digest')}]
        run = {**self.run, 'path': '.github/workflows/build.yml', 'event': 'push'}
        job = {'name': 'Prepare release / prepare', 'status': 'completed', 'conclusion': 'success',
               'run_id': 5, 'run_attempt': 1, 'head_sha': run['head_sha'],
               'steps': [{'name': name, 'conclusion': 'success'} for name in
                         ('Retain qualified product manifest', 'Propose the single official release approval')]}
        jobs = [job]
        with patch.object(module.controller, 'collection', return_value=jobs), \
                patch.object(module.archive_read.subprocess, 'run',
                             side_effect=lambda cmd, **kw: kw['stdout'].write(raw)) as download, \
                patch.object(module.release_artifact, 'verify_archive') as bulk:
            with tempfile.TemporaryDirectory() as tmp:
                cache = Path(tmp) / 'manifest.zip'
                def read():
                    return module.check_product(self.root, self.proposal, self.manifest,
                                                github=lambda _: run, cached_archive=cache)
                self.assertEqual(read(), self.document)
                self.assertEqual(read(), self.document)
                download.assert_called_once()
                run['conclusion'] = 'failure'
                jobs.append({'name': 'Native production / seal', 'status': 'completed', 'conclusion': 'failure'})
                self.assertEqual(read(), self.document)
                jobs[-1]['name'] = 'CI gate'
                with self.assertRaisesRegex(ValueError, 'unsuccessful product lane'):
                    read()
                jobs.pop()
                run['conclusion'] = 'success'
                self.manifest['files']['forged'] = {'size': 1, 'sha256': 'a' * 64}
                with self.assertRaisesRegex(ValueError, 'authenticated native product manifest'):
                    read()
                self.manifest['files'].pop('forged')
                job['name'] = 'Publish (finite) / prepare'
                with self.assertRaisesRegex(ValueError, 'native release product preparation'):
                    read()
                job['name'] = 'Prepare release / prepare'
                job['steps'][0]['conclusion'] = 'skipped'
                with self.assertRaisesRegex(ValueError, 'native release product preparation'):
                    read()
                run['event'] = 'pull_request'
                with self.assertRaisesRegex(ValueError, 'trusted release-set producer'):
                    read()
            bulk.assert_not_called()

    def test_release_manifest_keeps_bulk_products_out_of_both_signing_preparation_passes(self):
        evidence = self.root / 'security-finite/report'
        evidence.parent.mkdir()
        evidence.write_bytes(b'authenticated scan')
        directory = self.root / 'packet-source'
        directory.mkdir()
        for path in list(self.root.iterdir()):
            if path != directory:
                path.rename(directory / path.name)
        receipt_files = module.decision_packets.inventory(directory)
        producer = self.manifest['producer']
        producer['transport'] = module.release_artifact.MANIFEST_FORMAT
        receipt = module.release_artifact.product_manifest(producer, receipt_files)
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, 'w') as zipped:
            zipped.writestr(module.release_artifact.MANIFEST_MEMBER, json.dumps(receipt))
        raw = stream.getvalue()
        self.artifact.update(name='release-set-manifest-5-1', size_in_bytes=len(raw),
                             digest='sha256:' + hashlib.sha256(raw).hexdigest())
        producer['artifacts'] = [{key: self.artifact[key] for key in ('name', 'id', 'digest')}]
        packet = {'schema': 1, 'producer': producer, 'files': receipt_files}
        blobs = {name: (directory / name).read_bytes() for name in receipt_files}
        blobs['decision-packet.json'] = json.dumps(packet).encode()
        layers = [{'annotations': {'org.opencontainers.image.title': name}, 'size': len(data),
                   'digest': 'sha256:' + hashlib.sha256(data).hexdigest()} for name, data in blobs.items()]
        manifest = json.dumps({'schemaVersion': 2, 'artifactType': module.decision_packets.TYPE, 'layers': layers}).encode()
        reference = module.decision_packets.REGISTRY + '@sha256:' + hashlib.sha256(manifest).hexdigest()
        by_digest = {hashlib.sha256(data).hexdigest(): data for data in blobs.values()}
        def registry(args, **kwargs):
            if args[1:3] == ['manifest', 'fetch']:
                return manifest
            Path(args[-1]).write_bytes(by_digest[args[3].split(':')[-1]])
        job = {'name': 'Prepare release / prepare', 'run_id': 5, 'run_attempt': 1, 'head_sha': self.run['head_sha'],
               'status': 'completed', 'conclusion': 'success',
               'steps': [{'name': name, 'conclusion': 'success'} for name in
                         ('Retain qualified product manifest', 'Propose the single official release approval')]}
        run = {**self.run, 'path': '.github/workflows/build.yml', 'event': 'push'}
        out = self.root / 'staged'
        with patch.object(module.controller, 'api', return_value=run), patch.object(module.controller, 'collection', return_value=[job]), \
                patch.object(module.decision_packets, 'command', side_effect=registry) as oras, \
                patch.object(module.subprocess, 'run', side_effect=lambda cmd, **kw: kw['stdout'].write(raw)) as native:
            self.assertEqual(module.materialize_products(out, self.proposal, reference, retain_archive=True),
                             (self.document, False, True))
            self.assertEqual((out / 'packet/security-finite/report').read_bytes(), b'authenticated scan')
            for channel in module.CHANNELS:
                self.assertFalse((out / 'packet' / f'release-{channel}/image.iso').exists())
            oras.reset_mock()
            self.assertEqual(module.materialize_products(out, self.proposal, reference, staged=True),
                             (self.document, False, True))
            self.assertEqual([call.args[0][1:3] for call in oras.call_args_list], [['manifest', 'fetch']])
            native.assert_called_once()

    def test_origin_pilot_missing_falls_back_but_invalid_never_does(self):
        with patch.object(module.release_origin, 'verify', return_value=False), patch.object(module.release_artifact, 'verify_archive') as legacy:
            module.check_product(self.root, self.proposal, self.manifest, github=lambda _: self.run, origin_pilot=True)
            legacy.assert_called_once()
        with patch.object(module.release_origin, 'verify', side_effect=ValueError('invalid receipt')), patch.object(module.release_artifact, 'verify_archive') as legacy:
            with self.assertRaisesRegex(ValueError, 'invalid receipt'):
                module.check_product(self.root, self.proposal, self.manifest, github=lambda _: self.run, origin_pilot=True)
            legacy.assert_not_called()
        with patch.object(module.release_origin, 'verify', return_value=True), patch.object(module.release_artifact, 'verify_archive') as legacy:
            module.check_product(self.root, self.proposal, self.manifest, github=lambda _: self.run, origin_pilot=True)
            legacy.assert_not_called()

    def test_transport_outliving_app_token_uses_job_reads_then_fresh_live_authority(self):
        files = {path.relative_to(self.root).as_posix(): path.read_bytes()
                 for path in self.root.rglob('*') if path.is_file()}
        self.manifest['files'] = {name: {'size': len(raw), 'sha256': hashlib.sha256(raw).hexdigest()}
                                  for name, raw in files.items()}
        blobs = files.copy()
        # Bind the producer's actual uploaded ZIP before producing the OCI manifest.
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, 'w') as zipped:
            for name, raw in files.items():
                zipped.writestr(name, raw)
        raw_zip = archive.getvalue()
        self.artifact.update(size_in_bytes=len(raw_zip), digest='sha256:' + hashlib.sha256(raw_zip).hexdigest())
        self.manifest['producer']['artifacts'] = [{k: self.artifact[k] for k in ('id', 'name', 'digest')}]
        blobs['decision-packet.json'] = json.dumps({'schema': 1, **self.manifest}).encode()
        layers = [{'annotations': {'org.opencontainers.image.title': name}, 'size': len(raw),
                   'digest': 'sha256:' + hashlib.sha256(raw).hexdigest()} for name, raw in blobs.items()]
        raw_manifest = json.dumps({'schemaVersion': 2, 'artifactType': module.decision_packets.TYPE, 'layers': layers}).encode()
        reference = module.decision_packets.REGISTRY + '@sha256:' + hashlib.sha256(raw_manifest).hexdigest()
        by_digest = {hashlib.sha256(raw).hexdigest(): raw for raw in blobs.values()}
        identity = module.canonical_hash(self.proposal)
        self.archive_check.stop()
        try:
            for revoked in (False, True):
                with self.subTest(revoked=revoked):
                    output = self.root / ('execution-revoked' if revoked else 'execution-good')
                    elapsed, scans, downloads, blob_reads = [0], [], [], []
                    def authority(_):
                        token = os.environ['GH_TOKEN']
                        if token == 'old-app' and elapsed[0] >= 3600:
                            raise ValueError('HTTP 401: expired App token')
                        if token == 'fresh-app' and revoked:
                            raise ValueError('Maintainer dismissed approval')
                        self.assertIn(token, ('old-app', 'fresh-app'))
                        return self.proposal, {'tokenGeneration': token}, reference
                    def registry(command, **kwargs):
                        if command[1:3] == ['manifest', 'fetch']:
                            return raw_manifest
                        blob_reads.append(command)
                        Path(command[-1]).write_bytes(by_digest[command[3].split(':')[-1]])
                        return b''
                    def github(_):
                        self.assertIn(os.environ['GH_TOKEN'], ('job-reader', 'fresh-app'))
                        return self.run
                    def run(command, **kwargs):
                        if command[:2] == ['gh', 'api']:
                            self.assertEqual(os.environ['GH_TOKEN'], 'job-reader')
                            downloads.append(command)
                            kwargs['stdout'].write(raw_zip)
                            elapsed[0] = 3700
                        else:
                            self.assertEqual(command[0], 'bash')
                            self.assertEqual(os.environ['GH_TOKEN'], 'fresh-app')
                            self.assertNotIn('ARTIFACT_READ_TOKEN', os.environ)
                            scans.append(command)
                    with self.dispatch(identity), patch.object(module, 'approved', side_effect=authority), \
                            patch.object(module.controller, 'api', side_effect=github), \
                            patch.object(module.decision_packets, 'command', side_effect=registry), \
                            patch.object(module.subprocess, 'run', side_effect=run), \
                            patch.object(module, 'verify_scans', return_value={'finite': {}, 'finite-dev': {}}), \
                            patch.object(module, 'stage_signing') as signing:
                        with patch.dict(os.environ, GH_TOKEN='old-app', ARTIFACT_READ_TOKEN='job-reader'), \
                                patch.object(sys, 'argv', ['execute', 'stage', '--proposal-hash', identity, '--directory', str(output)]):
                            module.main()
                            self.assertEqual(os.environ['GH_TOKEN'], 'old-app')
                        transferred = len(blob_reads)
                        with patch.dict(os.environ, GH_TOKEN='fresh-app'), \
                                patch.object(sys, 'argv', ['execute', 'prepare', '--staged', '--proposal-hash', identity,
                                                          '--directory', str(output)]):
                            if revoked:
                                with self.assertRaisesRegex(ValueError, 'dismissed'):
                                    module.main()
                                signing.assert_not_called()
                            else:
                                module.main()
                                signing.assert_called_once()
                                self.assertFalse((output / 'transport/original.zip').exists())
                        self.assertEqual(len(downloads), 1)
                        self.assertEqual(len(blob_reads), transferred)
                        self.assertEqual(len(scans), 0 if revoked else 2)
        finally:
            self.archive_check.start()

    def test_artifact_reader_token_is_restored_on_staging_failure(self):
        with patch.dict(os.environ, GH_TOKEN='app', ARTIFACT_READ_TOKEN='job'):
            with self.assertRaisesRegex(RuntimeError, 'transport failed'):
                with module.artifact_reader_credentials():
                    self.assertEqual(os.environ['GH_TOKEN'], 'job')
                    raise RuntimeError('transport failed')
            self.assertEqual(os.environ['GH_TOKEN'], 'app')
        self.run['head_repository']['full_name'] = 'closure-labs/finite'
        (self.root / 'release-finite/image.iso').write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError, 'asset mismatch'):
            module.check_product(self.root, self.proposal, self.manifest, github=lambda _: self.run)

    def test_known_real_producer_cannot_authorize_forged_packet_product_bytes(self):
        original = io.BytesIO()
        with zipfile.ZipFile(original, 'w') as zipped:
            for path in self.root.rglob('*'):
                if path.is_file():
                    zipped.writestr(path.relative_to(self.root).as_posix(), path.read_bytes())
        raw = original.getvalue()
        self.artifact.update(size_in_bytes=len(raw), digest='sha256:' + hashlib.sha256(raw).hexdigest())
        self.manifest['producer']['artifacts'] = [{k: self.artifact[k] for k in ('id', 'name', 'digest')}]
        # Forge both the claimed approved core and matching packet bytes. The
        # successful real run is unchanged; its actual ZIP disproves the claim.
        fake = b'forged product'
        digest = hashlib.sha256(fake).hexdigest()
        (self.root / 'release-finite/image.iso').write_bytes(fake)
        self.document['payload']['channels']['finite']['assets']['image.iso'] = digest
        (self.root / 'release-set.json').write_text(json.dumps(self.document))
        self.archive_check.stop()
        def download(*args, **kwargs):
            kwargs['stdout'].write(raw)
        try:
            with patch.object(module.archive_read.subprocess, 'run', side_effect=download):
                with self.assertRaisesRegex(ValueError, 'authenticated original Actions archive'):
                    module.check_product(self.root, self.proposal, self.manifest, github=lambda _: self.run)
        finally:
            self.archive_check.start()

    def dispatch(self, identity, **inputs):
        event_dir = tempfile.TemporaryDirectory()
        self.addCleanup(event_dir.cleanup)
        event = Path(event_dir.name) / 'event.json'
        event.write_text(json.dumps({'inputs': {'target': 'finite-vintage-pair', 'proposal_hash': identity, **inputs}}))
        return patch.dict(os.environ, GITHUB_ACTIONS='true', GITHUB_REPOSITORY='closure-labs/finite',
                          GITHUB_REF='refs/heads/main', GITHUB_EVENT_NAME='workflow_dispatch', GITHUB_EVENT_PATH=str(event))

    def test_executor_rejects_all_non_dispatch_phases_before_authority_or_signing(self):
        identity = module.canonical_hash(self.proposal)
        with (self.dispatch(identity), patch.object(module, 'approved') as approved,
              patch.object(module, 'sign') as sign, patch.object(module.controller, 'api') as api):
            for phase in ('identity', 'stage', 'prepare', 'signing-request', 'download', 'check', 'sign',
                          'persist-signed', 'stage-publication', 'commit-publication', 'publish'):
                for event in ('push', 'schedule', 'pull_request', 'merge_group'):
                    with (self.subTest(phase=phase, event=event), patch.dict(os.environ, GITHUB_EVENT_NAME=event),
                          patch.object(sys, 'argv', ['execute', phase, '--proposal-hash', identity]),
                          self.assertRaisesRegex(ValueError, 'requires workflow_dispatch')):
                        module.main()
            approved.assert_not_called()
            sign.assert_not_called()
            api.assert_not_called()

    def test_executor_requires_an_explicit_canonical_hash_for_the_dispatched_pair(self):
        identity = module.canonical_hash(self.proposal)
        with (self.dispatch(identity), patch.object(sys, 'argv', ['execute', 'identity']),
              patch.object(sys, 'stderr', io.StringIO()), self.assertRaises(SystemExit) as error):
            module.main()
        self.assertEqual(error.exception.code, 2)
        for invalid in ('', '../' + identity, identity.upper(), identity[:-1], identity + '\n'):
            with (self.subTest(identity=invalid), self.dispatch(invalid),
                  patch.object(sys, 'argv', ['execute', 'sign', '--proposal-hash', invalid]),
                  self.assertRaisesRegex(ValueError, 'Invalid release proposal identity')):
                module.main()
        for inputs in ({'target': 'finite-vintage'}, {'target': 'checks-only'}, {'proposal_hash': 'f' * 64},
                       {'proposal_hash': ''}, {'prepare_run': '42'}):
            with (self.subTest(inputs=inputs), self.dispatch(identity, **inputs),
                  patch.object(sys, 'argv', ['execute', 'sign', '--proposal-hash', identity]),
                  self.assertRaisesRegex(ValueError, 'dispatch does not match')):
                module.main()
        for untrusted in ({'GITHUB_ACTIONS': 'false'}, {'GITHUB_REPOSITORY': 'fork/finite'},
                          {'GITHUB_REF': 'refs/heads/other'}):
            with (self.subTest(context=untrusted), self.dispatch(identity), patch.dict(os.environ, **untrusted),
                  self.assertRaisesRegex(ValueError, 'protected default branch')):
                module.require_dispatch(identity)

    def test_signed_checksums_cover_every_core_and_derived_byte_and_require_cosign(self):
        directory = self.root / 'release-finite'
        core = self.document['payload']['channels']['finite']['assets']
        (directory / 'report.json').write_text('{}')
        report_hash = module.sha256(directory / 'report.json')
        (directory / 'release-set.json').write_text(json.dumps(self.document))
        manifest_hash = module.sha256(directory / 'release-set.json')
        (directory / 'SHA256SUMS').write_text(core['image.iso'] + '  image.iso\n' + report_hash + '  report.json\n' + manifest_hash + '  release-set.json\n')
        (directory / 'SHA256SUMS.bundle.json').write_text('{}')
        def inventory():
            return {p.name: module.sha256(p) for p in directory.iterdir() if p.name not in core}
        with patch.object(module.subprocess, 'run') as cosign:
            module.validate_signed('finite', directory, core, inventory(), self.document)
            self.assertEqual(cosign.call_args.args[0][:2], ['cosign', 'verify-blob'])
            (directory / 'SHA256SUMS').write_text(report_hash + '  report.json\n')
            with self.assertRaisesRegex(ValueError, 'exact approved products'):
                module.validate_signed('finite', directory, core, inventory(), self.document)
        with patch.object(module.subprocess, 'run', side_effect=RuntimeError('invalid cryptographic signature')):
            with self.assertRaises(RuntimeError):
                module.validate_signed('finite', directory, core, inventory(), self.document)

    def test_valid_old_signature_cannot_authorize_rewritten_unsigned_outer_release_payload(self):
        directory = self.root / 'release-finite'
        core = self.document['payload']['channels']['finite']['assets']
        # Reuse old signed release metadata while an attacker claims a different
        # image digest in the unsigned outer recovery document.
        (directory / 'release-set.json').write_text(json.dumps(self.document))
        (directory / 'SHA256SUMS').write_text('not reached')
        (directory / 'SHA256SUMS.bundle.json').write_text('{}')
        derived = {p.name: module.sha256(p) for p in directory.iterdir() if p.name not in core}
        forged = json.loads(json.dumps(self.document))
        forged['payload']['channels']['finite']['imageDigest'] = 'sha256:' + 'f' * 64
        with patch.object(module.subprocess, 'run') as cosign:
            with self.assertRaisesRegex(ValueError, 'different approved payload'):
                module.validate_signed('finite', directory, core, derived, forged)
            cosign.assert_not_called()

    def test_initial_packet_reference_is_advisory_not_authority(self):
        identity = module.canonical_hash(self.proposal)
        record = self.root / 'automation/decisions/releases'
        record.mkdir(parents=True)
        (record / (identity + '.json')).write_text(json.dumps(self.proposal))
        body = 'Initial durable product packet: `ghcr.io/closure-labs/finite-decisions@sha256:' + 'b' * 64 + '`'
        with patch.object(module, 'ROOT', self.root), patch.dict(os.environ, FINITE_REVIEW_BOT_LOGIN='review[bot]'), \
                patch.object(module.controller.authority, 'find_origin_pr', return_value=9), \
                patch.object(module.controller.authority, 'verify_proposal', return_value={'status': 'authorized'}) as authority:
            self.assertTrue(module.approved(identity, github=lambda _: {'body': body})[2].endswith('b' * 64))
            self.assertTrue(authority.call_args.kwargs['require_merged'])
            with self.assertRaisesRegex(ValueError, 'one unambiguous'):
                module.approved(identity, github=lambda _: {'body': body + '\n' + body})
            authority.side_effect = ValueError('Maintainer dismissed approval')
            with self.assertRaisesRegex(ValueError, 'dismissed'):
                module.approved(identity, github=lambda _: {'body': body})

    def test_retry_download_uses_authenticated_prior_signing_attempt_and_rejects_zip_traversal(self):
        for bad_path in (False, True):
            with self.subTest(bad_path=bad_path):
                archive = io.BytesIO()
                with zipfile.ZipFile(archive, 'w') as zipped:
                    zipped.writestr('../escape' if bad_path else 'signed/finite/image.iso', b'product')
                raw = archive.getvalue()
                artifact = {'id': 12, 'name': 'signed-release-execution-5-1', 'expired': False,
                            'workflow_run': {'id': 5, 'head_sha': 'a' * 40}, 'size_in_bytes': len(raw),
                            'digest': 'sha256:' + hashlib.sha256(raw).hexdigest()}
                run = {**self.run, 'path': '.github/workflows/publish-release-set.yml'}
                def download(*args, **kwargs):
                    kwargs['stdout'].write(raw)
                destination = self.root / ('download-bad' if bad_path else 'download-good')
                with patch.dict(os.environ, GITHUB_RUN_ID='5', GITHUB_RUN_ATTEMPT='2', GITHUB_SHA='a' * 40), \
                        patch.object(module.controller, 'collection', return_value=[artifact]), \
                        patch.object(module.subprocess, 'run', side_effect=download):
                    if bad_path:
                        with self.assertRaisesRegex(ValueError, 'Unsafe packet'):
                            module.download_execution(destination, github=lambda _: run)
                    else:
                        selected = module.download_execution(destination, github=lambda _: run)
                        self.assertEqual(selected['name'], 'signed-release-execution-5-1')
                        self.assertEqual((destination / 'signed/finite/image.iso').read_bytes(), b'product')

    def test_staging_credentials_may_expire_and_commit_requires_fresh_authority(self):
        remote_spec = importlib.util.spec_from_file_location('release_fixture', ROOT / 'tests/ci/release-set.py')
        fixture = importlib.util.module_from_spec(remote_spec)
        remote_spec.loader.exec_module(fixture)
        remote = fixture.Remote()
        derived = {}
        roots = {}
        for channel in module.CHANNELS:
            roots[channel] = self.root / ('release-' + channel)
            derived[channel] = {}
            for name in ('SHA256SUMS', 'SHA256SUMS.bundle.json'):
                (roots[channel] / name).write_text(name)
                derived[channel][name] = module.sha256(roots[channel] / name)
        expired = [False]
        revoked = [False]
        upload = remote.upload
        def slow_upload(*args):
            upload(*args)
            expired[0] = True
        remote.upload = slow_upload
        def authority(_):
            if os.environ['GH_TOKEN'] == 'old-app' and expired[0]:
                raise ValueError('expired staging credentials')
            if revoked[0]:
                raise ValueError('approval revoked')
            return self.proposal, {}, 'initial-packet'
        identity = module.canonical_hash(self.proposal)
        def run(phase, token):
            with patch.dict(os.environ, GH_TOKEN=token, RELEASE_PUBLISH_TOKEN='publish-token',
                            GITHUB_RUN_ID='5', GITHUB_RUN_ATTEMPT='1'), \
                    patch.object(sys, 'argv', ['execute', phase, '--proposal-hash', identity, '--directory', str(self.root)]):
                module.main()
        with self.dispatch(identity), \
                patch.object(module, 'approved', side_effect=authority), \
                patch.object(module, 'verify_scans') as scans, patch.object(module, 'validate_signed') as signed, \
                patch.object(module, 'signed_inventory', return_value=(roots, derived)) as inventory, \
                patch.object(module, 'GitHubClient', return_value=remote):
            run('stage-publication', 'old-app')
            self.assertEqual(remote.journal['state'], 'staged')
            self.assertFalse(any(e[0] == 'publish' for e in remote.events))
            self.assertEqual(scans.call_count, 1)
            self.assertTrue(inventory.call_args.kwargs['metadata_only'])
            signed.assert_not_called()
            writes = list(remote.events)
            with self.assertRaisesRegex(ValueError, 'expired'):
                run('commit-publication', 'old-app')
            revoked[0] = True
            with self.assertRaisesRegex(ValueError, 'revoked'):
                run('commit-publication', 'fresh-app')
            self.assertEqual(remote.events, writes)
            revoked[0] = False
            scans.reset_mock()
            run('commit-publication', 'fresh-app')
            self.assertEqual(remote.journal['state'], 'complete')
            self.assertEqual(sum(e[0] == 'upload' for e in remote.events), 6)
            self.assertEqual(scans.call_count, 3)
            self.assertEqual([call.args[0] for call in signed.call_args_list], ['finite', 'finite-dev'])
            self.assertTrue(all(call.kwargs['metadata_only'] for call in signed.call_args_list))

    def test_compact_handoff_keeps_evidence_and_one_copy_of_each_product(self):
        output = self.root / 'execution'
        output.mkdir()
        import shutil
        shutil.copytree(self.root / 'release-finite', output / 'packet/release-finite')
        shutil.copytree(self.root / 'release-finite-dev', output / 'packet/release-finite-dev')
        (output / 'packet/decision-packet.json').write_text('producer binding')
        for channel in module.CHANNELS:
            scan = output / ('security-' + channel)
            scan.mkdir()
            for name in ('security-result.json', 'sbom.spdx.json'):
                (scan / name).write_text('{}')
        module.stage_signing(output, self.document, {c: {} for c in module.CHANNELS})
        module.compact_handoff(output, self.document)
        self.assertEqual(len(list(output.rglob('image.iso'))), 2)
        self.assertTrue((output / 'packet/decision-packet.json').exists())
        for channel in module.CHANNELS:
            self.assertTrue((output / 'signed' / channel / 'release-set.json').is_file())
            self.assertTrue((output / ('security-' + channel) / 'security-result.json').is_file())
        # Older full execution trees remain consumable through signed_inventory.
        with patch.object(module, 'validate_signed') as verify:
            module.signed_inventory(output, self.document)
            self.assertEqual(verify.call_count, 2)

    def test_execution_archive_retries_partial_timeout_with_same_binding(self):
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, 'w') as zipped:
            zipped.writestr('signed/finite/image.iso', b'product')
            zipped.writestr('packet/release-finite/image.iso', b'product')
        raw = archive.getvalue()
        artifact = {'id': 12, 'name': 'signed-release-execution-5-1', 'expired': False,
                    'workflow_run': {'id': 5, 'head_sha': 'a' * 40}, 'size_in_bytes': len(raw),
                    'digest': 'sha256:' + hashlib.sha256(raw).hexdigest()}
        calls = []
        def download(command, **kwargs):
            self.assertEqual(kwargs['stdout'].tell(), 0)
            calls.append(command)
            if len(calls) == 1:
                kwargs['stdout'].write(b'partial')
                raise subprocess.TimeoutExpired(command, 1800)
            kwargs['stdout'].write(raw)
        with patch.dict(os.environ, GITHUB_RUN_ID='5', GITHUB_RUN_ATTEMPT='2', GITHUB_SHA='a' * 40), \
                patch.object(module.controller, 'collection', return_value=[artifact]), \
                patch.object(module.archive_read.time, 'sleep'), \
                patch.object(module.subprocess, 'run', side_effect=download):
            output = self.root / 'retried'
            module.download_execution(output, github=lambda _: {**self.run, 'path': '.github/workflows/publish-release-set.yml'})
        self.assertEqual(len(calls), 2)
        self.assertEqual((output / 'signed/finite/image.iso').read_bytes(), b'product')
        self.assertTrue((output / 'packet/release-finite/image.iso').exists())

    def test_recovery_packet_requires_completed_signer_and_crypto_validation(self):
        manifest = {'producer': {**self.manifest['producer'], 'workflow': 'publish-release-set.yml'}}
        run = {**self.run, 'path': '.github/workflows/publish-release-set.yml', 'conclusion': 'failure'}
        with patch.object(module.controller, 'collection', return_value=[{'name': 'sign', 'conclusion': 'success'}]), \
                patch.object(module, 'signed_inventory') as signatures:
            self.assertEqual(module.check_signed_packet(self.root, self.proposal, manifest, github=lambda _: run), self.document)
            signatures.assert_called_once()
            self.assertEqual(module.check_signed_packet(self.root, self.proposal, manifest,
                             github=lambda _: {**run, 'event': 'push'}), self.document)
            with self.assertRaisesRegex(ValueError, 'trusted publisher'):
                module.check_signed_packet(self.root, self.proposal, manifest,
                                           github=lambda _: {**run, 'event': 'pull_request'})
            with patch.object(module.controller, 'collection', return_value=[]):
                with self.assertRaisesRegex(ValueError, 'isolated signing'):
                    module.check_signed_packet(self.root, self.proposal, manifest, github=lambda _: run)


if __name__ == '__main__':
    unittest.main()
