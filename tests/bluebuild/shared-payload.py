#!/usr/bin/env python3
"""Native archive equivalence, adversarial transport, and workflow contracts."""
from contextlib import contextmanager
import copy
from datetime import datetime, timezone
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import yaml

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('shared_payload', ROOT / 'scripts/bluebuild/shared-payload.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


DRV = '/nix/store/' + 'b' * 32 + '-finite-image-payload-0.8.3-dev.drv'
MAIN = {'GITHUB_REPOSITORY_ID': '77', 'GITHUB_REF': 'refs/heads/main', 'GITHUB_EVENT_NAME': 'push'}


class Fixture(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / 'source'
        self.source.mkdir()
        self.runtime = 'a' * 32 + '-runtime'
        files = {'home-manager-template/config.nix': b'{ ... }: {}\n',
                 'nix-runtime/runtime.json': b'{"schema":1}\n',
                 'nix-runtime/registration': b'registration\x00\xff',
                 'nix-runtime/store/' + self.runtime + '/bin/nix': b'native binary\x00\xff'}
        for name, data in files.items():
            path = self.source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            path.chmod(0o555 if path.name == 'nix' else 0o444)
        # Keep fixture permissions independent of the test runner's mask.
        for directory in [self.source, *self.source.rglob('*')]:
            if directory.is_dir():
                directory.chmod(0o755)
        (self.source / ('nix-runtime/store/' + self.runtime + '/bin/nix-store')).symlink_to('nix')
        (self.source / 'native-link').symlink_to('/nix/store/' + self.runtime + '/bin/nix')
        self.env = {'GITHUB_REPOSITORY': 'closure-labs/finite', 'GITHUB_SHA': 'a' * 40,
                    'GITHUB_RUN_ID': '1234', 'GITHUB_RUN_ATTEMPT': '2'}
        self.archive = self.root / 'payload.tar'
        self.result = m.create(self.source, self.archive, self.env)
        self.destination = self.root / 'files/payload'

    def stage(self, **values):
        args = {'archive': self.archive, 'sha': self.result['sha256'], 'revision': self.env['GITHUB_SHA'],
                'run': self.env['GITHUB_RUN_ID'], 'attempt': self.env['GITHUB_RUN_ATTEMPT'],
                'artifact_id': '5678', 'destination': self.destination, 'env': self.env}
        return m.stage(**{**args, **values})

    def rewrite(self, changes=None, extra=(), context=None):
        path = self.root / 'mutated.tar'
        with tarfile.open(self.archive) as original, tarfile.open(path, 'w') as changed:
            for member in original:
                data = original.extractfile(member).read() if member.isreg() else b''
                if member.name == './context.json' and context is not None:
                    data = context
                    member.size = len(data)
                if changes:
                    changes(member)
                changed.addfile(member, io.BytesIO(data) if member.isreg() else None)
            for member, data in extra:
                changed.addfile(member, io.BytesIO(data) if member.isreg() else None)
        return path

    def blocked_before_extract(self, path=None, **values):
        path = path or self.archive
        with path.open('rb') as stream:
            sha = hashlib.file_digest(stream, 'sha256').hexdigest()
        self.destination.mkdir(parents=True, exist_ok=True)
        sentinel = self.destination / 'existing'
        sentinel.write_bytes(b'preserve existing staging on failure')
        before = set(self.destination.rglob('*'))
        with patch.object(m.subprocess, 'run', side_effect=AssertionError('No extraction may start')):
            with self.assertRaises((ValueError, tarfile.TarError, OSError)):
                self.stage(archive=path, **{'sha': sha, **values})
        self.assertEqual(set(self.destination.rglob('*')), before)
        self.assertEqual(sentinel.read_bytes(), b'preserve existing staging on failure')


class NativeBackportSwitch(Fixture):
    """determinate-nix.json nativeBackport: object ships nix-runtime/, null ships none."""

    PINNED = {'version': '3.24.2', 'nativeBackport': {'revision': 'f' * 40, 'patchSha256': 'a' * 64}}

    def pin(self, value, runtime=True):
        self.archive.unlink(missing_ok=True)
        pin = self.source / 'determinate-nix.json'
        pin.unlink(missing_ok=True)
        if value is not None:
            pin.write_text(value if isinstance(value, str) else json.dumps(value))
            pin.chmod(0o444)
        if not runtime and (self.source / 'nix-runtime').exists():
            subprocess.run(['chmod', '-R', 'u+w', str(self.source / 'nix-runtime')], check=True)
            subprocess.run(['rm', '-rf', str(self.source / 'nix-runtime')], check=True)
            (self.source / 'native-link').unlink()

    def packed(self):
        self.result = m.create(self.source, self.archive, self.env)
        return self.stage()

    def refused(self):
        with self.assertRaisesRegex(ValueError, 'Expected the materialized image payload'):
            m.create(self.source, self.archive, self.env)
        self.assertFalse(self.archive.exists())

    def test_declared_backport_packs_and_stages_the_runtime(self):
        self.pin(self.PINNED)
        self.packed()
        self.assertTrue((self.destination / 'nix-runtime/runtime.json').is_file())
        self.assertEqual(json.loads((self.destination / 'determinate-nix.json').read_text()), self.PINNED)

    def test_retired_backport_packs_and_stages_without_a_runtime(self):
        self.pin({'version': '3.25.0', 'nativeBackport': None}, runtime=False)
        result = self.packed()
        self.assertEqual(result['artifactId'], '5678')
        self.assertFalse((self.destination / 'nix-runtime').exists())
        self.assertTrue((self.destination / 'home-manager-template/config.nix').is_file())
        with tarfile.open(self.archive) as archive:
            self.assertFalse([name for name in archive.getnames() if 'nix-runtime' in name])

    def test_pin_and_tree_must_agree_in_both_directions(self):
        # Declared (or predating the switch) without the runtime.
        for value in (self.PINNED, {'version': '3.24.2'}, None):
            with self.subTest(pin=value):
                self.pin(value, runtime=False)
                self.refused()

    def test_retired_pin_with_a_leftover_runtime_is_refused(self):
        self.pin({'version': '3.25.0', 'nativeBackport': None})
        self.refused()

    def test_malformed_pin_or_switch_is_refused(self):
        for value in ('not json', '[]', {'nativeBackport': 'yes'}, {'nativeBackport': False},
                      {'nativeBackport': 0}, {'nativeBackport': []}):
            with self.subTest(pin=value):
                self.pin(value)
                self.refused()
        self.pin(None)
        (self.source / 'determinate-nix.json').symlink_to('home-manager-template/config.nix')
        self.refused()

    def test_retired_payload_cannot_link_into_a_missing_closure(self):
        self.pin({'version': '3.25.0', 'nativeBackport': None}, runtime=False)
        (self.source / 'native-link').symlink_to('/nix/store/' + self.runtime + '/bin/nix')
        with self.assertRaisesRegex(ValueError, 'dangling'):
            m.create(self.source, self.archive, self.env)

    def test_staging_rechecks_the_extracted_tree_against_its_pin(self):
        # An archive whose pin says retired while the tree still has a runtime
        # passes every member check and must still not be staged.
        self.pin(self.PINNED)
        self.result = m.create(self.source, self.archive, self.env)
        retired = json.dumps({'version': '3.25.0', 'nativeBackport': None}).encode()
        path = self.root / 'disagreeing.tar'
        with tarfile.open(self.archive) as original, tarfile.open(path, 'w') as changed:
            for member in original:
                data = original.extractfile(member).read() if member.isreg() else b''
                if member.name == './payload/determinate-nix.json':
                    data = retired
                    member.size = len(data)
                changed.addfile(member, io.BytesIO(data) if member.isreg() else None)
        with path.open('rb') as stream:
            sha = hashlib.file_digest(stream, 'sha256').hexdigest()
        self.destination.mkdir(parents=True)
        (self.destination / 'existing').write_bytes(b'keep')
        with self.assertRaisesRegex(ValueError, 'Incomplete staged image payload'):
            self.stage(archive=path, sha=sha)
        self.assertEqual((self.destination / 'existing').read_bytes(), b'keep')
        self.assertEqual([p.name for p in self.destination.iterdir()], ['existing'])


class Archive(Fixture):
    def test_matches_direct_cp_staging_files_modes_and_symlinks(self):
        direct = self.root / 'direct'
        subprocess.run(['cp', '-a', str(self.source), str(direct)], check=True)
        subprocess.run(['chmod', '-R', 'u+w', str(direct)], check=True)
        result = self.stage()
        self.assertEqual(result['artifactId'], '5678')
        self.assertEqual(result['consumerAttempt'], '2')
        self.assertEqual(result['consumerRun'], '1234')
        self.assertEqual({p.relative_to(direct) for p in direct.rglob('*')},
                         {p.relative_to(self.destination) for p in self.destination.rglob('*')})
        for original in direct.rglob('*'):
            restored = self.destination / original.relative_to(direct)
            if original.is_symlink():
                self.assertTrue(restored.is_symlink())
                self.assertEqual(os.readlink(original), os.readlink(restored))
            elif original.is_file():
                self.assertEqual(original.read_bytes(), restored.read_bytes())
            self.assertEqual(stat.S_IMODE(original.lstat().st_mode), stat.S_IMODE(restored.lstat().st_mode))

    def test_extraction_keeps_temporary_root_private_and_caller_mask_intact(self):
        def change(entry):
            if entry.name == '.':
                entry.mode = 0o777

        archive = self.rewrite(change)
        m.check(archive, m.context(self.env))
        with tempfile.TemporaryDirectory(dir=self.root) as temporary:
            original = os.umask(0o077)
            try:
                m.extract_checked(archive, temporary)
            finally:
                observed = os.umask(original)
            self.assertEqual(observed, 0o077)
            self.assertEqual(stat.S_IMODE(Path(temporary).stat().st_mode), 0o700)
            config = Path(temporary) / 'payload/home-manager-template/config.nix'
            self.assertEqual(stat.S_IMODE(config.stat().st_mode), 0o444)

    def test_group_or_other_writable_payload_rejected_before_extraction(self):
        for path, bit in (('./payload', 0o020), ('./payload/nix-runtime/registration', 0o002)):
            def change(entry):
                if entry.name == path:
                    entry.mode |= bit
            with self.subTest(path=path):
                self.blocked_before_extract(self.rewrite(change))

    def test_same_artifact_stages_both_profiles_without_nix(self):
        first = self.stage()
        second = self.stage(destination=self.root / 'dev/payload')
        self.assertEqual(first, second)

    def test_carried_successful_producer_attempt_is_explicit_not_relabelled(self):
        older = {**self.env, 'GITHUB_RUN_ATTEMPT': '1'}
        self.result = m.create(self.source, self.archive, older)
        result = self.stage(attempt='1')
        self.assertEqual(result['runAttempt'], '1')
        self.assertEqual(result['consumerAttempt'], '2')
        self.blocked_before_extract(attempt='2')

    def test_missing_malformed_stale_and_future_native_outputs_fail_before_extract(self):
        for field, values in {'sha': ['', 'x'*64, '0'*64], 'artifact_id': ['', '0', '1,2', '../1'],
                              'attempt': ['', '0', '3', '02', '٢'], 'run': ['', '1235'],
                              'revision': ['', 'b'*40]}.items():
            for value in values:
                with self.subTest(field=field, value=value):
                    self.blocked_before_extract(**{field: value})

    def test_missing_linked_and_corrupt_archive_fail_before_extract(self):
        self.blocked_before_extract(sha='0'*64)
        missing = self.root/'absent.tar'
        with self.assertRaises(ValueError): self.stage(archive=missing)
        linked = self.root/'linked.tar'; linked.symlink_to(self.archive)
        self.blocked_before_extract(linked)
        malformed = self.root/'bad.tar'; malformed.write_bytes(b'not a tar archive')
        self.blocked_before_extract(malformed)

    def test_context_binds_every_field_and_rejects_duplicates_or_wrong_schema(self):
        original = m.context(self.env)
        for field, value in [('revision', 'b'*40), ('repository', 'elsewhere/repo'),
                             ('runId', '1235'), ('runAttempt', '1'), ('schema', True)]:
            with self.subTest(field=field):
                data = json.dumps({**original, field: value}).encode()
                self.blocked_before_extract(self.rewrite(context=data))
        raw = json.dumps(original).replace('"schema": 1', '"schema": 1, "schema": 1').encode()
        self.blocked_before_extract(self.rewrite(context=raw))

    def test_absent_and_oversized_context_fail_before_extract(self):
        self.blocked_before_extract(self.rewrite(lambda member: setattr(member, 'name', './payload/context-hidden')
                                                if member.name == './context.json' else None))
        self.blocked_before_extract(self.rewrite(context=b'x'*16385))

    def test_archive_expanded_size_and_member_limits(self):
        with patch.object(m, 'MAX_BYTES', 1): self.blocked_before_extract()
        with patch.object(m, 'MAX_MEMBERS', 2): self.blocked_before_extract()
        with tarfile.open(self.archive) as archive, patch.object(m, 'MAX_BYTES', 1):
            with self.assertRaisesRegex(ValueError, 'expanded size'): m.members(archive, m.context(self.env))

    def test_duplicate_path_traversal_absolute_and_foreign_root_fail(self):
        for name in ('./context.json', '../escape', '/tmp/escape', 'payload/../escape',
                     'payload//escape', 'payload/./escape', 'other/escape', 'payload\\escape'):
            with self.subTest(name=name):
                extra = tarfile.TarInfo(name); extra.size = 1
                self.blocked_before_extract(self.rewrite(extra=[(extra, b'x')]))

    def test_symlink_escape_dangling_and_missing_closure_target_fail(self):
        for target in ('../../escape', '/etc/passwd', 'missing', '/nix/store/missing/bin/nix'):
            with self.subTest(target=target):
                extra = tarfile.TarInfo('payload/link'); extra.type = tarfile.SYMTYPE; extra.linkname = target
                self.blocked_before_extract(self.rewrite(extra=[(extra, b'')]))

    def test_linked_parent_hardlink_special_node_and_privileged_mode_fail(self):
        link = tarfile.TarInfo('payload/linked'); link.type = tarfile.SYMTYPE; link.linkname = 'home-manager-template'
        child = tarfile.TarInfo('payload/linked/child'); child.size = 1
        self.blocked_before_extract(self.rewrite(extra=[(link,b''), (child,b'x')]))
        for kind in (tarfile.LNKTYPE, tarfile.FIFOTYPE, tarfile.CHRTYPE, tarfile.BLKTYPE):
            extra = tarfile.TarInfo('payload/special'); extra.type = kind
            extra.linkname = 'payload/nix-runtime/registration'
            self.blocked_before_extract(self.rewrite(extra=[(extra,b'')]))
        extra = tarfile.TarInfo('payload/privileged'); extra.mode = 0o4755
        self.blocked_before_extract(self.rewrite(extra=[(extra,b'')]))

    def test_root_and_payload_must_be_directories(self):
        for name in ('.', './payload'):
            def change(member):
                if member.name == name:
                    member.type = tarfile.SYMTYPE; member.linkname = 'payload/home-manager-template'
            self.blocked_before_extract(self.rewrite(change))

    def test_linked_staging_destination_or_parent_fails(self):
        outside = self.root/'outside'; outside.mkdir()
        self.destination.parent.mkdir(); self.destination.symlink_to(outside)
        with self.assertRaises(ValueError): self.stage()
        self.destination.unlink(); self.destination.parent.rmdir()
        self.destination.parent.symlink_to(outside)
        with self.assertRaises(ValueError): self.stage()
        self.assertEqual(list(outside.iterdir()), [])

    def test_invalid_repository_or_env_never_stages(self):
        for field in self.env:
            with self.subTest(field=field):
                env = {**self.env, field: ''}
                self.blocked_before_extract(env=env)

    def test_cli_preflight_rejects_missing_outputs_without_reading_archive(self):
        command = ['python3', str(ROOT/'scripts/bluebuild/shared-payload.py'), 'validate',
                   '--sha256', self.result['sha256'], '--revision', self.env['GITHUB_SHA'],
                   '--run', self.env['GITHUB_RUN_ID'], '--attempt', '2', '--artifact-id']
        good = subprocess.run([*command, '5678'], env={**os.environ, **self.env}, capture_output=True)
        self.assertEqual(good.returncode, 0, good.stderr)
        self.assertEqual(json.loads(good.stdout), {key: m.context(self.env)[key] for key in m.CORE})
        bad = subprocess.run([*command, ''], env={**os.environ, **self.env}, capture_output=True)
        self.assertNotEqual(bad.returncode, 0)
        self.assertFalse(self.destination.exists())

    def test_pax_metadata_is_not_a_second_extraction_dialect(self):
        path = self.root/'pax.tar'
        with tarfile.open(self.archive) as original, tarfile.open(path, 'w', format=tarfile.PAX_FORMAT) as changed:
            for member in original:
                if member.name == './payload/nix-runtime/registration':
                    member.pax_headers = {'mtime': '1234.5'}
                data = original.extractfile(member).read() if member.isreg() else b''
                changed.addfile(member, io.BytesIO(data) if member.isreg() else None)
        self.blocked_before_extract(path)


class Reuse(Fixture):
    """A trusted main run (1234) and the queue run (1000) of the same commit."""
    NOW = datetime(2026, 11, 29, 12, 10, tzinfo=timezone.utc)

    def setUp(self):
        super().setUp()
        self.consumer = {**self.env, **MAIN}
        self.queue = {**self.env, 'GITHUB_RUN_ID': '1000', 'GITHUB_RUN_ATTEMPT': '1'}
        self.produced = self.root / 'produced.tar'
        self.summary = m.create(self.source, self.produced, self.queue, DRV)
        head = self.env['GITHUB_SHA']
        repository = {'full_name': 'closure-labs/finite', 'id': 77}
        base = {'path': '.github/workflows/build.yml', 'head_sha': head,
                'repository': repository, 'head_repository': repository}
        self.world = {
            'consumer': {**base, 'id': 1234, 'event': 'push', 'head_branch': 'main', 'run_attempt': 2,
                         'created_at': '2026-11-29T12:00:00Z'},
            'runs': [{**base, 'id': 1000, 'event': 'merge_group', 'run_attempt': 1,
                      'head_branch': 'gh-readonly-queue/main/pr-12-' + 'c' * 40,
                      'status': 'completed', 'conclusion': 'success',
                      'created_at': '2026-11-29T11:00:00Z', 'updated_at': '2026-11-29T11:50:00Z'}],
            'jobs': [{'id': 5, 'name': 'Stage shared image payload', 'status': 'completed',
                      'conclusion': 'success', 'run_id': 1000, 'run_attempt': 1, 'head_sha': head,
                      'labels': ['ubuntu-24.04'], 'completed_at': '2026-11-29T11:40:00Z'}],
            'artifacts': [{'id': 4321, 'name': 'image-payload-1000-1', 'expired': False,
                           'workflow_run': {'id': 1000, 'head_sha': head, 'repository_id': 77,
                                            'head_repository_id': 77}}]}
        self.pack(self.produced)
        self.calls = []

    def pack(self, path, name='payload.tar', extra=None):
        raw = io.BytesIO()
        with zipfile.ZipFile(raw, 'w') as zipped:
            zipped.writestr(name, Path(path).read_bytes())
            if extra:
                zipped.writestr(extra, b'x')
        self.zip = raw.getvalue()
        self.world['artifacts'][0].update(size_in_bytes=len(self.zip),
                                          digest='sha256:' + hashlib.sha256(self.zip).hexdigest())

    def api(self, endpoint):
        self.calls.append(endpoint)
        world = copy.deepcopy(self.world)
        if endpoint.endswith('/actions/runs/1234'):
            return world['consumer']
        if '/workflows/build.yml/runs?' in endpoint:
            self.assertIn('event=merge_group&status=success&head_sha=' + 'a' * 40, endpoint)
            return {'total_count': world.get('run_count', len(world['runs'])), 'workflow_runs': world['runs']}
        if endpoint.endswith('/actions/runs/1000/attempts/1/jobs?per_page=100'):
            return {'total_count': len(world['jobs']), 'jobs': world['jobs']}
        if endpoint.endswith('/actions/runs/1000/artifacts?per_page=100'):
            return {'total_count': len(world['artifacts']), 'artifacts': world['artifacts']}
        raise AssertionError('Unexpected endpoint ' + endpoint)

    @contextmanager
    def reader(self, artifact):
        self.assertEqual(artifact['id'], 4321)
        yield io.BytesIO(self.zip)

    def lookup(self, env=None, drv=DRV, now=None):
        return m.lookup(env or self.consumer, drv, self.api, self.reader, now or self.NOW)

    def refused(self, **values):
        with self.assertRaises((ValueError, KeyError, TypeError, AttributeError, zipfile.BadZipFile, tarfile.TarError)):
            self.lookup(**values)
        # The public entry point turns every such doubt into a normal build.
        record = m.decide({**(values.get('env') or self.consumer), 'FINITE_PAYLOAD_REUSE': 'on'},
                          values.get('drv', DRV), self.api, self.reader, values.get('now') or self.NOW)
        self.assertEqual((record['hit'], record['eligible'], record['reason'], record['producer']),
                         (False, None, 'lookup-unavailable', None))

    def test_verified_queue_payload_exports_the_producers_own_identity(self):
        result = self.lookup()
        self.assertEqual((result['eligible'], result['reason']), (True, 'verified-exact-queue-payload'))
        with self.produced.open('rb') as stream:
            sha = hashlib.file_digest(stream, 'sha256').hexdigest()
        self.assertEqual(result['producer'], {
            'runId': 1000, 'runAttempt': 1, 'jobId': 5, 'artifactId': 4321,
            'artifactDigest': self.world['artifacts'][0]['digest'], 'revision': 'a' * 40, 'drvPath': DRV,
            **self.summary})
        self.assertEqual(result['producer']['sha256'], sha)

    def test_every_trusted_main_event_may_consume_and_nothing_else(self):
        for event in ('push', 'schedule', 'workflow_dispatch'):
            self.world['consumer']['event'] = event
            self.assertTrue(self.lookup(env={**self.consumer, 'GITHUB_EVENT_NAME': event})['eligible'])
        self.world['consumer']['event'] = 'push'
        for change in ({'GITHUB_EVENT_NAME': 'merge_group'}, {'GITHUB_EVENT_NAME': 'pull_request'},
                       {'GITHUB_REF': 'refs/heads/feature'}, {'GITHUB_REPOSITORY': 'fork/finite'},
                       {'GITHUB_REPOSITORY_ID': '78'}, {'GITHUB_RUN_ATTEMPT': '3'}, {'GITHUB_SHA': 'b' * 40}):
            with self.subTest(change=change):
                self.calls.clear()
                with self.assertRaises((ValueError, AssertionError)):
                    self.lookup(env={**self.consumer, **change})
        for field, value in (('event', 'pull_request'), ('head_branch', 'feature'), ('head_sha', 'b' * 40),
                             ('path', '.github/workflows/other.yml'), ('id', 1235)):
            with self.subTest(consumer=field):
                original = self.world['consumer'][field]
                self.world['consumer'][field] = value
                self.refused()
                self.world['consumer'][field] = original

    def test_no_queue_run_is_a_known_miss(self):
        self.world['runs'] = []
        self.assertEqual(self.lookup(), {'eligible': False, 'reason': 'no-exact-queue-payload'})

    def test_producer_run_must_be_the_finished_successful_native_queue_run(self):
        foreign = {'full_name': 'fork/finite', 'id': 78}
        for field, value in (('event', 'push'), ('event', 'workflow_dispatch'), ('conclusion', 'failure'),
                             ('conclusion', 'cancelled'), ('status', 'in_progress'),
                             ('path', '.github/workflows/image.yml'), ('head_sha', 'b' * 40),
                             ('head_branch', 'main'), ('head_branch', None), ('repository', foreign),
                             ('head_repository', foreign), ('id', 1234), ('id', '1000'), ('run_attempt', 0),
                             ('created_at', '2026-11-29T12:00:00Z'), ('created_at', '2026-11-29T12:05:00Z'),
                             ('updated_at', '2026-11-29T12:00:02Z'), ('updated_at', '2026-11-28T12:09:59Z'),
                             ('updated_at', 'yesterday'), ('updated_at', '2026-11-29T11:50:00')):
            with self.subTest(field=field, value=value):
                original = self.world['runs'][0][field]
                self.world['runs'][0][field] = value
                self.refused()
                self.world['runs'][0][field] = original
        self.assertTrue(self.lookup()['eligible'])

    def test_age_limit_is_24_hours_and_never_future_dated(self):
        self.world['runs'][0].update(created_at='2026-11-28T11:00:00Z', updated_at='2026-11-28T12:10:00Z')
        self.world['jobs'][0]['completed_at'] = '2026-11-28T12:00:00Z'
        self.assertTrue(self.lookup()['eligible'])
        self.refused(now=datetime(2026, 11, 29, 12, 10, 1, tzinfo=timezone.utc))
        self.refused(now=datetime(2026, 11, 28, 12, 9, tzinfo=timezone.utc))

    def test_incomplete_or_ambiguous_inventories_are_refused(self):
        self.world['run_count'] = 2
        self.refused()
        del self.world['run_count']
        self.world['runs'] = self.world['runs'] * 6
        self.refused()
        self.world['runs'] = self.world['runs'][:1]
        for key in ('jobs', 'artifacts'):
            with self.subTest(key=key):
                original = self.world[key]
                self.world[key] = []
                self.refused()
                self.world[key] = original * 2
                self.refused()
                self.world[key] = original

    def test_producer_job_must_have_succeeded_in_that_exact_attempt(self):
        for field, value in (('conclusion', 'failure'), ('status', 'in_progress'), ('run_id', 999),
                             ('run_attempt', 2), ('head_sha', 'b' * 40), ('labels', ['self-hosted']),
                             ('name', 'Nix and runtime contracts'), ('id', 0),
                             ('completed_at', '2026-11-29T12:00:02Z')):
            with self.subTest(field=field, value=value):
                original = self.world['jobs'][0][field]
                self.world['jobs'][0][field] = value
                self.refused()
                self.world['jobs'][0][field] = original

    def test_artifact_identity_origin_and_digest_come_from_the_api(self):
        good = self.world['artifacts'][0]
        for field, value in (('expired', True), ('expired', None), ('name', 'image-payload-1000-2'),
                             ('name', 'payload-observations-1000-1'), ('id', 0), ('id', '4321'),
                             ('digest', None), ('digest', 'sha256:' + '0' * 64), ('digest', 'sha512:' + '0' * 64),
                             ('size_in_bytes', 0), ('size_in_bytes', good['size_in_bytes'] + 1),
                             ('size_in_bytes', m.MAX_BYTES + 1024**2 + 1), ('workflow_run', None),
                             ('workflow_run', {**good['workflow_run'], 'id': 999}),
                             ('workflow_run', {**good['workflow_run'], 'head_sha': 'b' * 40}),
                             ('workflow_run', {**good['workflow_run'], 'repository_id': 78}),
                             ('workflow_run', {**good['workflow_run'], 'head_repository_id': 78})):
            with self.subTest(field=field, value=value):
                original = good[field]
                good[field] = value
                self.refused()
                good[field] = original
        self.assertTrue(self.lookup()['eligible'])

    def test_transferred_bytes_must_match_the_api_digest_and_hold_one_archive(self):
        api_digest = dict(self.world['artifacts'][0])
        self.zip = self.zip[:-1] + bytes([self.zip[-1] ^ 1])
        self.refused()
        self.pack(self.produced, extra='second')
        self.refused()
        self.pack(self.produced, name='other.tar')
        self.refused()
        self.zip = b'not a zip'
        self.world['artifacts'][0].update(size_in_bytes=len(self.zip),
                                          digest='sha256:' + hashlib.sha256(self.zip).hexdigest())
        self.refused()
        # A valid archive of other bytes cannot be passed off under the API digest.
        self.pack(self.archive)
        self.world['artifacts'][0].update(api_digest)
        self.refused()

    def test_archive_context_must_name_that_producer_run_and_attempt(self):
        for change in ({'GITHUB_RUN_ID': '999'}, {'GITHUB_RUN_ATTEMPT': '2'}, {'GITHUB_SHA': 'b' * 40}):
            with self.subTest(change=change):
                other = self.root / 'other.tar'
                m.create(self.source, other, {**self.queue, **change}, DRV)
                self.pack(other)
                self.refused()

    def test_derivation_must_be_recorded_and_equal_the_fresh_evaluation(self):
        other = DRV.replace('b' * 32, 'c' * 32)
        self.assertEqual(self.lookup(drv=other), {'eligible': False, 'reason': 'derivation-mismatch'})
        for invalid in (None, '', '/nix/store/x.drv', DRV + '\n', '/nix/store/' + 'b' * 32 + '-other.drv'):
            with self.subTest(drv=invalid):
                self.refused(drv=invalid)
        legacy = self.root / 'legacy.tar'
        m.create(self.source, legacy, self.queue)
        self.pack(legacy)
        self.assertEqual(self.lookup(), {'eligible': False, 'reason': 'derivation-unrecorded'})
        record = m.decide({**self.consumer, 'FINITE_PAYLOAD_REUSE': 'on'}, DRV, self.api, self.reader, self.NOW)
        self.assertEqual((record['hit'], record['eligible'], record['producer']), (False, False, None))

    def test_modes_off_shadow_on_and_invalid(self):
        for mode in ('', 'off'):
            record = m.decide({**self.consumer, 'FINITE_PAYLOAD_REUSE': mode}, DRV, self.api, self.reader, self.NOW)
            self.assertEqual((record['mode'], record['hit'], record['reason']), ('off', False, 'disabled'))
        for mode in ('enabled', 'true', 'ON', 'shadow '):
            record = m.decide({**self.consumer, 'FINITE_PAYLOAD_REUSE': mode}, DRV, self.api, self.reader, self.NOW)
            self.assertEqual((record['mode'], record['hit'], record['reason']), ('off', False, 'invalid-mode'))
        self.assertEqual(self.calls, [])
        shadow = m.decide({**self.consumer, 'FINITE_PAYLOAD_REUSE': 'shadow'}, DRV, self.api, self.reader, self.NOW)
        self.assertEqual((shadow['mode'], shadow['hit'], shadow['eligible']), ('shadow', False, True))
        on = m.decide({**self.consumer, 'FINITE_PAYLOAD_REUSE': 'on'}, DRV, self.api, self.reader, self.NOW)
        self.assertEqual((on['mode'], on['hit'], on['eligible']), ('on', True, True))
        self.assertEqual((on['runId'], on['runAttempt']), ('1234', '2'))
        self.assertEqual((on['producer']['runId'], on['producer']['runAttempt']), (1000, 1))
        self.assertIs(on['authorizesPublication'], False)
        self.assertLessEqual({shadow['reason'], on['reason']}, m.REASONS)

    def test_untrusted_events_and_missing_token_never_look_up(self):
        for change in ({'GITHUB_EVENT_NAME': 'merge_group'}, {'GITHUB_REF': 'refs/heads/x'},
                       {'GITHUB_REPOSITORY': 'fork/finite'}):
            record = m.decide({**self.consumer, **change, 'FINITE_PAYLOAD_REUSE': 'on'}, DRV, self.api, self.reader)
            self.assertEqual((record['hit'], record['reason']), (False, 'not-trusted-main'))
        with patch.object(m.subprocess, 'run', side_effect=AssertionError('No transport without a token')):
            record = m.decide({**self.consumer, 'FINITE_PAYLOAD_REUSE': 'on'}, DRV)
        self.assertEqual((record['hit'], record['reason']), (False, 'lookup-auth-unavailable'))
        self.assertEqual(self.calls, [])

    def test_api_failure_falls_back_without_raising(self):
        def broken(endpoint):
            raise RuntimeError('GitHub GET unavailable')
        record = m.decide({**self.consumer, 'FINITE_PAYLOAD_REUSE': 'on'}, DRV, broken, self.reader, self.NOW)
        self.assertEqual((record['hit'], record['eligible'], record['reason']), (False, None, 'lookup-unavailable'))
        self.assertIn('RuntimeError', record['detail'])

    def test_shadow_compares_payload_trees_not_run_bound_archive_digests(self):
        shadow = m.decide({**self.consumer, 'FINITE_PAYLOAD_REUSE': 'shadow'}, DRV, self.api, self.reader, self.NOW)
        built = m.create(self.source, self.root / 'built.tar', self.consumer, DRV)
        # context.json names the run, so equal payloads never give equal archives.
        self.assertNotEqual(built['sha256'], shadow['producer']['sha256'])
        record = m.compare(copy.deepcopy(shadow), built)
        self.assertIs(record['shadowMatch'], True)
        self.assertEqual(record['built']['sha256'], built['sha256'])
        for change in ('content', 'mode', 'link', 'extra'):
            with self.subTest(change=change):
                source = self.root / ('changed-' + change)
                subprocess.run(['cp', '-a', str(self.source), str(source)], check=True)
                subprocess.run(['chmod', '-R', 'u+w', str(source)], check=True)
                if change == 'content':
                    (source / 'nix-runtime/registration').write_bytes(b'different')
                elif change == 'mode':
                    (source / 'nix-runtime/registration').chmod(0o555)
                elif change == 'link':
                    (source / 'native-link').unlink()
                    (source / 'native-link').symlink_to('home-manager-template')
                else:
                    (source / 'extra').write_bytes(b'')
                    (source / 'extra').chmod(0o444)
                other = m.create(source, self.root / (change + '.tar'), self.consumer, DRV)
                self.assertIs(m.compare(copy.deepcopy(shadow), other)['shadowMatch'], False)
        miss = m.decide({**self.consumer, 'FINITE_PAYLOAD_REUSE': 'shadow'}, DRV.replace('b' * 32, 'c' * 32),
                        self.api, self.reader, self.NOW)
        self.assertIsNone(m.compare(miss, built)['shadowMatch'])
        self.assertIsNone(m.compare(copy.deepcopy(shadow), {'sha256': 'x'})['shadowMatch'])

    def stage_reused(self, **values):
        args = {'archive': self.produced, 'sha': self.summary['sha256'], 'revision': 'a' * 40, 'run': '1000',
                'attempt': '1', 'artifact_id': '4321', 'destination': self.destination, 'env': self.consumer,
                'api': self.api}
        return m.stage(**{**args, **values})

    def test_image_job_stages_the_verified_producer_without_relabelling_it(self):
        result = self.stage_reused()
        self.assertEqual((result['runId'], result['runAttempt'], result['artifactId']), ('1000', '1', '4321'))
        self.assertEqual((result['consumerRun'], result['consumerAttempt']), ('1234', '2'))
        self.assertEqual((result['schema'], result['drvPath']), (2, DRV))
        self.assertTrue((self.destination / 'nix-runtime/runtime.json').is_file())
        # A later attempt of the consumer still accepts the carried result.
        self.world['consumer']['run_attempt'] = 3
        later = self.stage_reused(env={**self.consumer, 'GITHUB_RUN_ATTEMPT': '3'})
        self.assertEqual((later['runAttempt'], later['consumerAttempt']), ('1', '3'))

    def test_image_job_refuses_cross_run_outputs_the_api_does_not_confirm(self):
        def blocked(**values):
            with patch.object(m.subprocess, 'run', side_effect=AssertionError('No extraction may start')):
                with self.assertRaises(ValueError):
                    self.stage_reused(**values)
            self.assertFalse(self.destination.exists())
        for values in ({'run': '999'}, {'attempt': '2'}, {'artifact_id': '4322'}, {'revision': 'b' * 40},
                       {'sha': '0' * 64}, {'api': None},
                       {'env': {**self.consumer, 'GITHUB_EVENT_NAME': 'merge_group'}},
                       {'env': {**self.consumer, 'GITHUB_EVENT_NAME': 'pull_request'}},
                       {'env': {**self.consumer, 'GITHUB_REF': 'refs/heads/feature'}},
                       {'env': {key: value for key, value in self.consumer.items() if key != 'GITHUB_REPOSITORY_ID'}},
                       {'api': lambda endpoint: (_ for _ in ()).throw(RuntimeError('unavailable'))}):
            with self.subTest(values=sorted(values)):
                blocked(**values)
        for key, field, value in (('runs', 'conclusion', 'failure'), ('runs', 'event', 'push'),
                                  ('runs', 'head_sha', 'b' * 40), ('runs', 'updated_at', '2026-11-29T12:05:00Z'),
                                  ('jobs', 'conclusion', 'failure'), ('artifacts', 'expired', True)):
            with self.subTest(key=key, field=field):
                original = self.world[key][0][field]
                self.world[key][0][field] = value
                blocked()
                self.world[key][0][field] = original
        self.world['runs'] = []
        blocked()

    def test_same_run_schema_two_archive_stages_and_binds_its_derivation(self):
        archive = self.root / 'own.tar'
        summary = m.create(self.source, archive, self.env, DRV)
        result = m.stage(archive, summary['sha256'], 'a' * 40, '1234', '2', '5678', self.destination, self.env)
        self.assertEqual((result['schema'], result['drvPath'], result['runId']), (2, DRV, '1234'))
        context = {**m.context(self.env, drv=DRV)}
        for change in ({'drvPath': 'relative.drv'}, {'drvPath': None}, {'extra': 1}, {'schema': 3}):
            with self.subTest(change=change):
                self.archive = archive
                self.blocked_before_extract(self.rewrite(context=json.dumps({**context, **change}).encode()))
        with self.assertRaises(ValueError):
            m.create(self.source, self.root / 'bad.tar', self.env, '/nix/store/not-a-payload.drv')

    def run_cli(self, command, env, *arguments):
        output = self.root / 'github-output'
        output.write_text('')
        result = subprocess.run(
            ['python3', str(ROOT / 'scripts/bluebuild/shared-payload.py'), command, *arguments],
            env={**os.environ, **env, 'GITHUB_OUTPUT': str(output), 'GITHUB_STEP_SUMMARY': str(self.root / 'summary'),
                 'GH_TOKEN': '', 'GITHUB_TOKEN': ''}, cwd=self.root, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return dict(line.split('=', 1) for line in output.read_text().splitlines())

    def test_cli_lookup_never_fails_the_job_and_only_a_hit_exports_outputs(self):
        (self.root / '.bluebuild').mkdir()
        (self.root / '.bluebuild/payload-drv').write_text(DRV)
        record = self.root / '.bluebuild/payload-reuse.json'
        self.assertEqual(self.run_cli('reuse', self.consumer), {'mode': 'off', 'shadow': 'false', 'hit': 'false'})
        self.assertEqual(json.loads(record.read_text())['reason'], 'disabled')
        for mode, shadow in (('shadow', 'true'), ('on', 'false')):
            outputs = self.run_cli('reuse', {**self.consumer, 'FINITE_PAYLOAD_REUSE': mode})
            self.assertEqual(outputs, {'mode': mode, 'shadow': shadow, 'hit': 'false'})
            self.assertEqual(json.loads(record.read_text())['reason'], 'lookup-auth-unavailable')
        self.assertIn('lookup-auth-unavailable', (self.root / 'summary').read_text())
        (self.root / '.bluebuild/payload-drv').unlink()
        self.assertEqual(self.run_cli('reuse', {**self.consumer, 'FINITE_PAYLOAD_REUSE': 'bogus'})['hit'], 'false')
        self.assertEqual(self.run_cli('reuse', {'FINITE_PAYLOAD_REUSE': 'on'})['hit'], 'false')
        # Unwritable record: still exit 0, and no output that could skip the build.
        self.assertEqual(self.run_cli('reuse', self.consumer, '--record', '/proc/finite/none.json'), {})
        self.assertEqual(self.run_cli('compare', self.consumer), {})
        record.write_text('{')
        self.assertEqual(self.run_cli('compare', self.consumer), {})

    def test_cli_hit_exports_exactly_the_five_producer_outputs(self):
        record = m.decide({**self.consumer, 'FINITE_PAYLOAD_REUSE': 'on'}, DRV, self.api, self.reader, self.NOW)
        output = self.root / 'github-output'
        args = type('Args', (), {'drv_file': self.root / 'drv', 'record': self.root / 'record.json'})
        args.drv_file.write_text(DRV + '\n')
        with patch.object(m, 'decide', return_value=record) as decide:
            m.reuse_command(args, {**self.consumer, 'GITHUB_OUTPUT': str(output)})
        self.assertEqual(decide.call_args.args[1], DRV)
        self.assertEqual(dict(line.split('=', 1) for line in output.read_text().splitlines()), {
            'mode': 'on', 'shadow': 'false', 'hit': 'true', 'artifact_id': '4321',
            'sha256': self.summary['sha256'], 'revision': 'a' * 40, 'run': '1000', 'attempt': '1'})
        self.assertEqual(json.loads(args.record.read_text()), json.loads(json.dumps(record)))


def workflow(name):
    return yaml.safe_load((ROOT / '.github/workflows' / (name + '.yml')).read_text())


class DerivationCache(Fixture):
    def setUp(self):
        super().setUp()
        self.consumer = {**self.env, **MAIN, 'GITHUB_SHA': 'c' * 40}
        self.producer = {**self.env, 'GITHUB_RUN_ATTEMPT': '1', 'GITHUB_RUN_ID': '987'}
        self.payload = self.root / 'protected.tar'
        self.source.chmod(0o555)
        self.built = m.create(self.source, self.payload, self.producer, DRV)
        self.cache = self.root / 'restored'
        packed = io.BytesIO()
        with zipfile.ZipFile(packed, 'w') as zipped:
            zipped.writestr('payload.tar', self.payload.read_bytes())
        self.raw = packed.getvalue()
        repo = {'id': 77, 'full_name': m.REPOSITORY}
        head = self.producer['GITHUB_SHA']
        start = '2026-12-04T16:00:00Z'
        end = '2026-12-04T16:01:00Z'
        self.artifact = {'name': m.cache_name(DRV), 'id': 12, 'expired': False,
                         'size_in_bytes': len(self.raw), 'digest': 'sha256:' + hashlib.sha256(self.raw).hexdigest(),
                         'created_at': start, 'workflow_run': {'head_sha': head, 'id': 987,
                         'head_branch': 'main', 'repository_id': 77, 'head_repository_id': 77}}
        self.run = {'id': 987, 'run_attempt': 1, 'path': m.WORKFLOW, 'event': 'push',
                    'head_sha': head, 'head_branch': 'main', 'repository': repo, 'head_repository': repo}
        self.job = {'status': 'completed', 'conclusion': 'success', 'name': m.PRODUCER_JOB, 'run_id': 987,
                    'run_attempt': 1, 'head_sha': head, 'labels': ['ubuntu-24.04'], 'steps': [
                        {'name': 'Materialize the shared image payload', 'conclusion': 'success',
                         'started_at': start, 'completed_at': end}]}

    def api(self, endpoint):
        if '/actions/artifacts?' in endpoint:
            self.assertIn('name=' + m.cache_name(DRV), endpoint)
            return {'artifacts': [self.artifact]}
        if endpoint.endswith('/runs/987'):
            return self.run
        if endpoint.endswith('/runs/987/jobs?filter=all&per_page=100&page=1'):
            return {'jobs': [self.job], 'total_count': 1}
        raise AssertionError(endpoint)

    def restore(self):
        return m.restore_cache(DRV, self.cache, self.consumer, self.api, lambda _: io.BytesIO(self.raw))

    def test_native_and_ostree_share_payload_across_git_revisions(self):
        for workflow, job in ((m.WORKFLOW, m.PRODUCER_JOB), ('.github/workflows/native-production-validation.yml',
                              'inputs / Build shared native payload once')):
            with self.subTest(workflow=workflow):
                self.run['path'] = workflow
                self.job['name'] = job
                self.cache = self.root / Path(workflow).stem
                origin = self.restore()
                self.assertEqual(origin['revision'], self.producer['GITHUB_SHA'])
                self.assertNotEqual(origin['revision'], self.consumer['GITHUB_SHA'])
                self.assertEqual(stat.S_IMODE(self.cache.stat().st_mode), 0o555)
                rebound = m.create(self.cache, self.root / (self.cache.name + '.tar'), self.consumer, DRV)
                self.assertEqual(rebound['treeSha256'], self.built['treeSha256'])
                self.assertNotEqual(rebound['sha256'], self.built['sha256'])

    def test_restrictive_caller_mask_preserves_cached_and_staged_permissions(self):
        original = os.umask(0o077)
        try:
            self.restore()
            rebound = m.create(self.cache, self.root / 'repacked.tar', self.consumer, DRV)
            self.stage()
        finally:
            observed = os.umask(original)
        self.assertEqual(observed, 0o077)
        self.assertEqual(rebound['treeSha256'], self.built['treeSha256'])
        binary = 'nix-runtime/store/' + self.runtime + '/bin/nix'
        for path, mode in (('home-manager-template/config.nix', 0o444), (binary, 0o555)):
            self.assertEqual(stat.S_IMODE((self.cache / path).stat().st_mode), mode)
            self.assertEqual(stat.S_IMODE((self.destination / path).stat().st_mode), mode | stat.S_IWUSR)

    def test_mode_restore_failure_leaves_no_cache_destination(self):
        chmod = Path.chmod

        def fail_final_chmod(path, mode):
            if path == self.cache:
                raise PermissionError('cannot restore archived mode')
            chmod(path, mode)

        with patch.object(Path, 'chmod', fail_final_chmod):
            with self.assertRaisesRegex(PermissionError, 'cannot restore archived mode'):
                self.restore()
        self.assertFalse(self.cache.exists())

    def test_untrusted_or_incomplete_cache_producers_are_misses(self):
        for row, field, bad in ((self.run, 'event', 'pull_request_target'), (self.run, 'head_branch', 'topic'),
                                (self.run, 'path', '.github/workflows/other.yml'),
                                (self.run, 'head_repository', {'id': 88, 'full_name': 'attacker/finite'}),
                                (self.artifact, 'expired', True), (self.artifact, 'name', 'finite-shared-payload-v0'),
                                (self.artifact['workflow_run'], 'head_repository_id', 88),
                                (self.job, 'run_attempt', 2), (self.job, 'conclusion', 'failure'),
                                (self.job, 'steps', []),
                                (self.artifact, 'created_at', '2026-12-04T17:00:00Z')):
            with self.subTest(field=field, bad=bad), patch.dict(row, {field: bad}):
                self.assertIsNone(self.restore())
                self.assertFalse(self.cache.exists())

    def test_partial_workflow_rerun_keeps_the_successful_source_attempt_on_a_later_page(self):
        self.run['run_attempt'] = 2
        def api(endpoint):
            if '/jobs?' in endpoint:
                return {'jobs': [self.job] if endpoint.endswith('page=2') else [{'name': 'Other job'}] * 100,
                        'total_count': 101}
            return self.api(endpoint)
        origin = m.restore_cache(DRV, self.cache, self.consumer, api, lambda _: io.BytesIO(self.raw))
        self.assertEqual(origin['runAttempt'], '1')

    def test_tampered_archive_or_mismatched_derivation_never_enters_checkout(self):
        self.raw += b'x'
        with self.assertRaises(ValueError):
            self.restore()
        self.assertFalse(self.cache.exists())
        self.raw = self.raw[:-1]
        mismatched = DRV.replace('0.8.3-dev', '0.9.0')
        # A store hash token in an artifact name cannot replace the complete
        # in-archive derivation comparison.
        with self.assertRaises(ValueError):
            m.restore_cache(mismatched, self.cache, self.consumer, self.api, lambda _: io.BytesIO(self.raw))
        self.assertFalse(self.cache.exists())


class Wiring(unittest.TestCase):
    def test_only_branch_images_consume_exact_payload_outputs(self):
        jobs = workflow('build')['jobs']
        producer = jobs['payload']
        self.assertEqual(producer['needs'], ['impact', 'docs', 'checks'])
        self.assertEqual(producer['permissions'], {'contents': 'read', 'actions': 'read'})
        self.assertNotIn('secrets', producer)
        for name in ('images', 'publish'):
            self.assertIn('payload', jobs[name]['needs'])
        for key in ('artifact_id', 'sha256', 'revision', 'run', 'attempt'):
            self.assertEqual(jobs['images']['with']['payload_'+key], '${{ needs.payload.outputs.'+key+' }}')
            self.assertNotIn('payload_'+key, jobs['publish']['with'])
        self.assertIn('payload', jobs['gate']['needs'])
        for name in ('images', 'publish'):
            self.assertFalse(jobs[name]['strategy']['fail-fast'])
            self.assertEqual(jobs[name]['permissions']['actions'], 'read')
        self.assertIn("github.event_name == 'workflow_dispatch'", jobs['images']['if'])

    def test_pr_no_images_and_resume_skip_new_compilation(self):
        producer = workflow('build')['jobs']['payload']
        for condition in ("needs.checks.outputs.images == 'true'", "github.event_name == 'workflow_dispatch'",
                          "startsWith(github.ref, 'refs/heads/')", "github.ref != 'refs/heads/main'",
                          "(inputs.resume_run || '') == ''", "(inputs.resume_digest || '') == ''"):
            self.assertIn(condition, producer['if'])
        publish = workflow('build')['jobs']['publish']
        self.assertNotIn("needs.payload.result == 'success'", publish['if'])
        for condition in ("!cancelled()", "inputs.resume_run != ''", "inputs.resume_digest != ''", "needs.payload.result == 'skipped'",
                          "needs.checks.result == 'success'", "needs.impact.result == 'success'", "needs.docs.result == 'success'"):
            self.assertIn(condition, publish['if'])

    def test_publication_only_resumes_and_validation_precedes_download(self):
        publication = workflow('publication')
        inputs = publication.get('on', publication.get(True))['workflow_call']['inputs']
        build = publication['jobs']['build']
        self.assertIn("github.ref == 'refs/heads/main'", build['if'])
        self.assertIn('inputs.profile == inputs.channel', build['if'])
        for suffix in ('', '-dev'):
            self.assertIn(f"inputs.profile == 'finite{suffix}' && github.event.inputs.target == 'finite-vintage{suffix}'",
                          build['if'])
        for key in ('artifact_id', 'sha256', 'revision', 'run', 'attempt'):
            self.assertNotIn('payload_'+key, inputs)
            self.assertNotIn('payload_'+key, build['with'])
        for name in ('resume_run', 'resume_digest'):
            self.assertIs(inputs[name]['required'], True)
            self.assertIn(f"inputs.{name} != ''", build['if'])
            self.assertIn(f'inputs.{name} == github.event.inputs.{name}', build['if'])
            self.assertEqual(build['with'][name], '${{ inputs.' + name + ' }}')
        steps = workflow('image')['jobs']['build']['steps']
        validate = next(s for s in steps if s.get('name') == 'Validate payload outputs before setup or download')
        download = next(s for s in steps if s.get('name') == 'Download the validated shared payload')
        stage = next(s for s in steps if s.get('name') == 'Stage pinned payload')
        setup = next(s for s in steps if s.get('uses') == '$/.github/actions/setup-nix')
        self.assertLess(steps.index(validate), steps.index(setup))
        self.assertLess(steps.index(validate), steps.index(download))
        self.assertLess(steps.index(download), steps.index(stage))
        self.assertEqual(download['with']['artifact-ids'], '${{ inputs.payload_artifact_id }}')
        # The producer run is taken only from the outputs validated above.
        self.assertEqual(download['with']['run-id'], '${{ inputs.payload_run }}')
        self.assertNotIn('github.run_id', json.dumps(download))
        cross_run_only = "${{ inputs.payload_run != format('{0}', github.run_id) && github.token || '' }}"
        for step in (validate, stage):
            self.assertEqual(step['env'], {'GH_TOKEN': cross_run_only})
            self.assertIn('--run "$PAYLOAD_RUN" --attempt "$PAYLOAD_ATTEMPT"', step['run'])
        self.assertEqual(download['with']['github-token'], '${{ github.token }}')
        for step in (validate, download, stage):
            self.assertEqual(step['if'], "inputs.resume_run == '' && inputs.resume_digest == ''")
            self.assertNotIn('continue-on-error', step)
        self.assertNotIn('nix build', stage['run'])
        self.assertIn('nix build', (ROOT/'scripts/bluebuild/stage.sh').read_text())
        retain = next(s for s in steps if s.get('name') == 'Save build evidence')
        self.assertIn('!.bluebuild/shared-payload/**', retain['with']['path'])
        self.assertIn('.bluebuild/shared-payload.json', stage['run'])

    def test_shared_materializer_restricts_cache_writes_and_has_a_cold_path(self):
        action = '$/.github/actions/materialize-image-payload'
        producer = workflow('build')['jobs']['payload']
        self.assertEqual(producer['permissions'], {'contents': 'read', 'actions': 'read'})
        materialize = next(step for step in producer['steps'] if step.get('uses') == action)
        self.assertEqual(materialize['with']['reuse'], "${{ vars.FINITE_PAYLOAD_REUSE || 'on' }}")
        metadata = (ROOT/'.github/actions/materialize-image-payload/action.yml').read_text()
        self.assertNotIn('vars.', metadata)
        composite = yaml.safe_load(metadata)
        self.assertEqual(composite['inputs']['reuse']['default'], 'on')
        steps = composite['runs']['steps']
        ids = {step.get('id'): step for step in steps}
        self.assertEqual(ids['cache']['env']['GH_TOKEN'], '${{ github.token }}')
        self.assertIs(ids['cache']['continue-on-error'], True)
        self.assertIn('create --drv-file .bluebuild/payload-drv', ids['pack']['run'])
        self.assertIn('steps.cache.outputs.hit', next(step for step in steps if
                      step['name'] == 'Build the common locked payload once')['if'])
        self.assertEqual(ids['cache']['env']['FINITE_PAYLOAD_REUSE'], '${{ inputs.reuse }}')
        for scope in [m.REPOSITORY, "github.ref == 'refs/heads/main'", *m.TRUSTED_EVENTS, m.WORKFLOW,
                      "inputs.reuse == 'on'"]:
            self.assertIn(scope, ids['cache-upload']['if'])
        self.assertIs(ids['cache-upload']['continue-on-error'], True)
        self.assertIn("steps.cache-upload.outputs.artifact-id == ''", ids['upload']['if'])
        self.assertFalse(any('GH_TOKEN' in step.get('env', {}) for step in steps if step.get('id') != 'cache'))


if __name__ == '__main__':
    unittest.main()
