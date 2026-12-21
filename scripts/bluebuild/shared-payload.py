#!/usr/bin/env python3
"""Stage validated Nix payloads and reuse immutable protected-main build inputs."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import importlib
import json
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
import resource
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import zipfile

MAX_BYTES = 2 * 1024**3
MAX_MEMBERS = 65536
CONTEXT = 'context.json'
REPOSITORY = 'closure-labs/finite'
WORKFLOW = '.github/workflows/build.yml'
PRODUCER_JOB = 'Stage shared image payload'
CACHE_WORKFLOWS = {WORKFLOW, '.github/workflows/native-production-validation.yml'}
CACHE_JOBS = {PRODUCER_JOB, 'Build shared native payload once'}
# The repository variable that selects cross-run reuse. Unset means off.
REUSE_OPTION = 'FINITE_PAYLOAD_REUSE'
MODES = ('off', 'shadow', 'on')
TRUSTED_EVENTS = ('push', 'schedule', 'workflow_dispatch')
DERIVATION = re.compile(r'/nix/store/[a-z0-9]{32}-finite-image-payload-[A-Za-z0-9._+-]{1,64}\.drv')
QUEUE = re.compile(r'gh-readonly-queue/main/pr-[1-9][0-9]*-[a-f0-9]{7,40}')
CORE = ('repository', 'revision', 'runId', 'runAttempt')
REASONS = {'disabled', 'invalid-mode', 'not-trusted-main', 'lookup-auth-unavailable',
           'lookup-unavailable', 'no-exact-queue-payload', 'derivation-unrecorded',
           'derivation-mismatch', 'verified-exact-queue-payload'}


def positive(value):
    return isinstance(value, str) and re.fullmatch(r'[1-9][0-9]{0,19}', value)


def context(env, attempt=None, drv=None):
    """This run's own producer context. Schema 2 also records the derivation."""
    value = {'schema': 1, 'repository': env['GITHUB_REPOSITORY'], 'revision': env['GITHUB_SHA'],
             'runId': env['GITHUB_RUN_ID'],
             'runAttempt': env['GITHUB_RUN_ATTEMPT'] if attempt is None else attempt}
    if drv is not None:
        if not isinstance(drv, str) or not DERIVATION.fullmatch(drv):
            raise ValueError('Invalid payload derivation path')
        value.update(schema=2, drvPath=drv)
    if (value['repository'] != REPOSITORY
            or not re.fullmatch(r'[0-9a-f]{40}', value['revision'])
            or not positive(value['runId']) or not positive(value['runAttempt'])
            or not positive(env['GITHUB_RUN_ATTEMPT'])
            or int(value['runAttempt']) > int(env['GITHUB_RUN_ATTEMPT'])):
        raise ValueError('Invalid same-run payload context')
    return value


def unique(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError('Duplicate payload context field')
    return value


def bound(actual, expected):
    """Schema 1 is the four native fields; schema 2 adds only drvPath.

    A caller that knows the derivation binds it too; the image jobs do not, and
    rely on the digest the payload job exported.
    """
    if not isinstance(actual, dict) or type(actual.get('schema')) is not int:
        return False
    core = {key: expected[key] for key in CORE}
    if actual['schema'] == 1:
        return actual == {'schema': 1, **core} and 'drvPath' not in expected
    return (actual['schema'] == 2 and actual == {'schema': 2, **core, 'drvPath': actual.get('drvPath')}
            and isinstance(actual['drvPath'], str) and DERIVATION.fullmatch(actual['drvPath']) is not None
            and expected.get('drvPath', actual['drvPath']) == actual['drvPath'])


def tree_digest(archive, entries):
    """Digest of the payload tree alone.

    The archive digest also covers context.json (run and attempt), tar member
    order and timestamps, so two runs never produce equal archive digests. This
    covers names, kinds, modes, link targets and file bytes under payload/.
    """
    digest = hashlib.sha256()
    for name in sorted(entries):
        if name != 'payload' and not name.startswith('payload/'):
            continue
        entry = entries[name]
        content = hashlib.file_digest(archive.extractfile(entry), 'sha256').hexdigest() if entry.isreg() else ''
        kind = 'directory' if entry.isdir() else 'link' if entry.issym() else 'file'
        digest.update(json.dumps([name, kind, entry.mode, entry.size,
                                  entry.linkname if entry.issym() else '', content]).encode() + b'\n')
    return digest.hexdigest()


def members(archive, expected):
    entries = {}
    total = 0
    for entry in archive:
        name = entry.name.removeprefix('./').rstrip('/')
        if (len(entries) >= MAX_MEMBERS or not name or name.startswith('/') or '\\' in name
                or '..' in PurePosixPath(name).parts or str(PurePosixPath(name)) != name
                or name in entries or not (entry.isdir() or entry.isreg() or entry.issym())
                or entry.mode & ~0o777 or entry.size < 0 or entry.pax_headers or entry.sparse is not None
                or (not entry.isreg() and entry.size != 0)):
            raise ValueError('Invalid, duplicate or excessive payload archive member')
        if name not in ('.', CONTEXT, 'payload') and not name.startswith('payload/'):
            raise ValueError('Payload member escapes its root')
        # A locked Nix tree is never group- or other-writable. Reject
        # such modes before extraction could change the recorded tree hash.
        if name not in ('.', CONTEXT) and not entry.issym() and entry.mode & 0o022:
            raise ValueError('Writable group or other mode in image payload')
        total += entry.size
        if total > MAX_BYTES:
            raise ValueError('Payload expanded size exceeds limit')
        entries[name] = entry
    if (('.' in entries and not entries['.'].isdir())
            or not entries.get('payload') or not entries['payload'].isdir()
            or not entries.get(CONTEXT) or not entries[CONTEXT].isreg()
            or entries[CONTEXT].size > 16384):
        raise ValueError('Missing payload or bounded context')
    actual = json.loads(archive.extractfile(entries[CONTEXT]).read(), object_pairs_hook=unique)
    if not bound(actual, expected):
        raise ValueError('Payload source/run/producer attempt differs from native job outputs')
    for name, entry in entries.items():
        for parent in PurePosixPath(name).parents:
            if str(parent) != '.' and (str(parent) not in entries or not entries[str(parent)].isdir()):
                raise ValueError('Payload member has a missing or linked parent')
        if entry.issym():
            target = entry.linkname
            if target.startswith('/nix/store/'):
                # Keep native runtime links byte-for-byte, but only to paths
                # actually present in the exported closure. No host-store copy.
                # A retired payload has no closure, so any such link dangles.
                target = 'payload/nix-runtime/store/' + target[len('/nix/store/'):]
            elif target.startswith('/'):
                raise ValueError('Unexpected absolute payload link')
            else:
                target = posixpath.normpath(posixpath.join(posixpath.dirname(name), target))
            if target not in entries or not (target == 'payload' or target.startswith('payload/')):
                raise ValueError('Payload link escapes the exported tree or is dangling')
    return len(entries), total, entries, actual


def inspect(path, expected, sha=None, tree=False):
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= MAX_BYTES:
        raise ValueError('Missing, linked or oversized payload archive')
    with path.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        if sha is not None and (not re.fullmatch(r'[0-9a-f]{64}', sha) or digest != sha):
            raise ValueError('Payload archive digest mismatch')
        stream.seek(0)
        with tarfile.open(fileobj=stream, mode='r:') as archive:
            count, expanded, entries, actual = members(archive, expected)
            summary = {'sha256': digest, 'archiveBytes': path.stat().st_size,
                       'expandedBytes': expanded, 'members': count}
            if tree:
                summary['treeSha256'] = tree_digest(archive, entries)
    return summary, actual


def check(path, expected, sha=None, tree=False):
    return inspect(path, expected, sha, tree)[0]


def ci(name):
    """Reuse the reviewed bounded GitHub readers instead of a second client."""
    directory = str(Path(__file__).resolve().parents[1] / 'ci')
    if directory not in sys.path:
        sys.path.insert(0, directory)
    return importlib.import_module(name)


def token(env):
    return any((env.get(name) or '').strip() for name in ('GH_TOKEN', 'GITHUB_TOKEN'))


def timestamp(value):
    result = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if result.tzinfo is None:
        raise ValueError('Payload producer timestamp lacks timezone')
    return result


def native(run, head, repository_id, event):
    return (isinstance(run, dict) and run.get('path') == WORKFLOW and run.get('event') == event
            and run.get('head_sha') == head
            and run.get('repository', {}).get('full_name') == REPOSITORY
            and run.get('repository', {}).get('id') == repository_id
            and run.get('head_repository', {}).get('full_name') == REPOSITORY
            and run.get('head_repository', {}).get('id') == repository_id)


def producer(env, api, now=None):
    """Native metadata of the one queue payload this trusted main run may reuse.

    Returns None when no successful queue run exists for the commit. Every other
    doubt raises. Nothing here reads artifact contents: run, job and artifact
    identity, origin and ZIP digest all come from the GitHub API. `now` adds the
    24-hour limit at lookup; later jobs of the same consumer recheck the rest.
    """
    head, run_id = env['GITHUB_SHA'], int(env['GITHUB_RUN_ID'])
    repository_id = int(env['GITHUB_REPOSITORY_ID'])
    event = env.get('GITHUB_EVENT_NAME')
    if (env.get('GITHUB_REPOSITORY') != REPOSITORY or env.get('GITHUB_REF') != 'refs/heads/main'
            or event not in TRUSTED_EVENTS or not re.fullmatch(r'[0-9a-f]{40}', head)):
        raise ValueError('Only trusted main publication may reuse a queue payload')
    consumer = api(f'repos/{REPOSITORY}/actions/runs/{run_id}')
    if (not native(consumer, head, repository_id, event) or consumer.get('id') != run_id
            or consumer.get('head_branch') != 'main'
            or consumer.get('run_attempt') != int(env['GITHUB_RUN_ATTEMPT'])):
        raise ValueError('Consumer is not the current native main run')
    created = timestamp(consumer['created_at'])
    response = api(f'repos/{REPOSITORY}/actions/workflows/build.yml/runs'
                   f'?event=merge_group&status=success&head_sha={head}&per_page=5')
    runs = response.get('workflow_runs')
    if (not isinstance(runs, list) or len(runs) > 5 or type(response.get('total_count')) is not int
            or response['total_count'] != len(runs)):
        raise ValueError('Incomplete bounded payload producer inventory')
    if not runs:
        return None
    run = max(runs, key=lambda row: timestamp(row['updated_at']))
    if (not native(run, head, repository_id, 'merge_group') or run.get('status') != 'completed'
            or run.get('conclusion') != 'success' or not QUEUE.fullmatch(run.get('head_branch') or '')
            or type(run.get('id')) is not int or run['id'] < 1 or run['id'] == run_id
            or type(run.get('run_attempt')) is not int or run['run_attempt'] < 1
            or timestamp(run['created_at']) >= created
            or timestamp(run['updated_at']) > created + timedelta(seconds=1)):
        raise ValueError('Invalid or unfinished native payload producer')
    finished = timestamp(run['updated_at'])
    if now is not None and (finished > now or now - finished > timedelta(hours=24)):
        raise ValueError('Payload producer is future-dated or older than 24 hours')
    rid, attempt = run['id'], run['run_attempt']
    response = api(f'repos/{REPOSITORY}/actions/runs/{rid}/attempts/{attempt}/jobs?per_page=100')
    jobs = response.get('jobs')
    if (not isinstance(jobs, list) or type(response.get('total_count')) is not int
            or response['total_count'] != len(jobs) or len(jobs) > 100):
        raise ValueError('Incomplete native payload job inventory')
    candidates = [job for job in jobs if job.get('name') == PRODUCER_JOB]
    if len(candidates) != 1:
        raise ValueError('Missing or ambiguous payload job')
    job = candidates[0]
    if (job.get('status') != 'completed' or job.get('conclusion') != 'success'
            or job.get('run_id') != rid or job.get('run_attempt') != attempt or job.get('head_sha') != head
            or type(job.get('id')) is not int or job['id'] < 1 or 'ubuntu-24.04' not in job.get('labels', [])
            or timestamp(job['completed_at']) > created + timedelta(seconds=1)):
        raise ValueError('Payload job is failed, carried from another attempt or mismatched')
    response = api(f'repos/{REPOSITORY}/actions/runs/{rid}/artifacts?per_page=100')
    artifacts = response.get('artifacts')
    if (not isinstance(artifacts, list) or type(response.get('total_count')) is not int
            or response['total_count'] != len(artifacts) or len(artifacts) > 100):
        raise ValueError('Incomplete payload artifact inventory')
    found = [item for item in artifacts if item.get('name') == f'image-payload-{rid}-{attempt}']
    if len(found) != 1:
        raise ValueError('Payload archive unavailable or ambiguous')
    artifact = found[0]
    origin = artifact.get('workflow_run') or {}
    if (artifact.get('expired') is not False or type(artifact.get('size_in_bytes')) is not int
            or not 0 < artifact['size_in_bytes'] <= MAX_BYTES + 1024**2
            or type(artifact.get('id')) is not int or artifact['id'] < 1
            or not isinstance(artifact.get('digest'), str)
            or not re.fullmatch(r'sha256:[0-9a-f]{64}', artifact['digest'])
            or origin.get('id') != rid or origin.get('head_sha') != head
            or origin.get('repository_id') != repository_id or origin.get('head_repository_id') != repository_id):
        raise ValueError('Payload archive differs from native origin')
    return {'run': run, 'job': job, 'artifact': artifact}


@contextmanager
def transport(artifact):
    """One bounded uncached transfer. The caller authenticates size and digest."""
    limit = artifact['size_in_bytes']
    with tempfile.TemporaryFile() as output:
        subprocess.run(['gh', 'api', f'repos/{REPOSITORY}/actions/artifacts/{artifact["id"]}/zip'],
                       stdout=output, stderr=subprocess.DEVNULL, check=True, timeout=600,
                       preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit)))
        yield output


def download_payload(artifact, path, reader):
    reading = ci('archive_read')
    with reader(artifact) as raw:
        reading.authenticate(raw, artifact)
        with zipfile.ZipFile(raw) as zipped:
            entries = list(reading.members(zipped, max_files=1, max_bytes=MAX_BYTES))
            if [name for name, _ in entries] != ['payload.tar']:
                raise ValueError('Unexpected payload archive member')
            with path.open('xb') as output:
                for chunk in reading.chunks(zipped, entries[0][1]):
                    output.write(chunk)


def cache_name(drv):
    if not DERIVATION.fullmatch(drv):
        raise ValueError('Invalid payload derivation path')
    return 'finite-shared-payload-v1-' + Path(drv).name.split('-', 1)[0]


def cache_producer(artifact, name, env, api):
    origin = artifact.get('workflow_run') or {}
    repo_id = int(env['GITHUB_REPOSITORY_ID'])
    rid, head = origin.get('id'), origin.get('head_sha')
    if (artifact.get('name') != name or artifact.get('expired') is not False
            or origin.get('head_branch') != 'main' or origin.get('repository_id') != repo_id
            or origin.get('head_repository_id') != repo_id or type(rid) is not int or rid < 1
            or rid == int(env['GITHUB_RUN_ID']) or not re.fullmatch('[0-9a-f]{40}', head or '')
            or type(artifact.get('id')) is not int or artifact['id'] < 1
            or type(artifact.get('size_in_bytes')) is not int
            or not 0 < artifact['size_in_bytes'] <= MAX_BYTES + 1024**2
            or not re.fullmatch('sha256:[0-9a-f]{64}', artifact.get('digest') or '')):
        return None
    prefix = f'repos/{REPOSITORY}/actions/runs/{rid}'
    run = api(prefix)
    if (run.get('id') != rid or run.get('head_sha') != head or run.get('head_branch') != 'main'
            or run.get('path') not in CACHE_WORKFLOWS or run.get('event') not in TRUSTED_EVENTS
            or any(run.get(key, {}).get('id') != repo_id or run.get(key, {}).get('full_name') != REPOSITORY
                   for key in ('head_repository', 'repository'))):
        return None
    # The archive belongs to a specific successful producer attempt. A partial
    # workflow rerun must never silently rebind it to the latest attempt.
    latest = run.get('run_attempt')
    if type(latest) is not int or latest < 1:
        return None
    jobs = []
    for page in range(1, 11):
        result = api(f'{prefix}/jobs?filter=all&per_page=100&page={page}')
        entries = result['jobs']
        if not isinstance(entries, list) or len(entries) > 100:
            return None
        jobs.extend(entries)
        if len(jobs) == result['total_count']:
            break
        if len(entries) != 100:
            return None
    else:
        return None
    created = timestamp(artifact['created_at'])
    producers = [job for job in jobs if job.get('name', '').split(' / ')[-1] in CACHE_JOBS
                 and job.get('run_id') == rid and type(job.get('run_attempt')) is int
                 and 1 <= job['run_attempt'] <= latest
                 and job.get('head_sha') == head and job.get('status') == 'completed'
                 and job.get('conclusion') == 'success' and 'ubuntu-24.04' in job.get('labels', [])
                 and any(step.get('name') == 'Materialize the shared image payload'
                         and step.get('conclusion') == 'success'
                         and timestamp(step['started_at']) <= created <= timestamp(step['completed_at']) + timedelta(seconds=1)
                         for step in job.get('steps', []))]
    if len(producers) != 1:
        return None
    return {'repository': REPOSITORY, 'revision': head, 'runId': str(rid),
            'runAttempt': str(producers[0]['run_attempt'])}


def extract_checked(archive, temporary):
    """Extract an inspected archive in a private directory with predictable Nix modes."""
    # Keep the temporary root private even when the archive includes ".".
    # Apply the mask to tar alone. Inheriting 077 loses read and execute
    # bits from 0444/0555 outputs and changes the tree hash on repack.
    subprocess.run(['tar', '--no-same-owner', '--no-same-permissions', '--no-overwrite-dir',
                    '-C', temporary, '-xf', str(archive.resolve())], check=True, timeout=300, umask=0o022)


def restore_cache(drv, destination, env, api=None, reader=transport):
    name = cache_name(drv)
    if api is None:
        deadline = time.monotonic() + 60
        def api(endpoint):
            return ci('github_api').get_json(endpoint, deadline=deadline)
    artifacts = api(f'repos/{REPOSITORY}/actions/artifacts?name={name}&per_page=10')['artifacts']
    # Discovery is a bounded optimization. Every candidate is authenticated
    # independently; a miss or an unverifiable entry is safe to rebuild.
    for artifact in artifacts[:10]:
        producer = cache_producer(artifact, name, env, api)
        if producer is None:
            continue
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='finite-cache-', dir=destination.parent) as temporary:
            root = Path(temporary)
            archive = root / 'payload.tar'
            download_payload(artifact, archive, reader)
            summary, _ = inspect(archive, {**producer, 'drvPath': drv}, tree=True)
            extract_checked(archive, temporary)
            payload = root / 'payload'
            if not complete(payload):
                raise ValueError('Incomplete cached image payload')
            # Linux needs write access on a directory when changing its parent.
            # Restore the archived root mode before the cached tree can be repacked.
            mode = stat.S_IMODE(payload.stat().st_mode)
            payload.chmod(mode | stat.S_IWUSR)
            payload.rename(destination)
            try:
                destination.chmod(mode)
            except OSError:
                destination.rename(payload)
                raise
            return {**producer, 'artifactId': artifact['id'], 'artifactDigest': artifact['digest'],
                    'drvPath': drv, **summary}
    return None


def cache_command(args, env):
    drv = args.drv_file.read_text().strip()
    name = cache_name(drv)
    record = None
    if env.get(REUSE_OPTION) == 'on' and token(env):
        try:
            record = restore_cache(drv, args.destination, env)
        except (KeyError, TypeError, ValueError, OSError, RuntimeError, tarfile.TarError,
                zipfile.BadZipFile, subprocess.SubprocessError) as error:
            print('::warning::Shared payload cache unavailable; building locally: ' + type(error).__name__)
    write(args.record, {'drvPath': drv, 'producer': record})
    with open(env['GITHUB_OUTPUT'], 'a') as output:
        print(f'name={name}', file=output)
        print('hit=' + str(record is not None).lower(), file=output)
    if record and env.get('GITHUB_STEP_SUMMARY'):
        with open(env['GITHUB_STEP_SUMMARY'], 'a') as output:
            print(f"Reused the locked Nix payload from run {record['runId']}, attempt {record['runAttempt']}, "
                  f"artifact {record['artifactId']}, tree `{record['treeSha256']}`.", file=output)


def lookup(env, drv, api=None, reader=transport, now=None):
    """Find and fully verify the queue payload for this commit, or say why not."""
    if not isinstance(drv, str) or not DERIVATION.fullmatch(drv):
        raise ValueError('Invalid payload derivation path')
    found = producer(env, api or ci('github_api').get_json, now or datetime.now(timezone.utc))
    if found is None:
        return {'eligible': False, 'reason': 'no-exact-queue-payload'}
    run, job, artifact = found['run'], found['job'], found['artifact']
    expected = {'repository': REPOSITORY, 'revision': run['head_sha'],
                'runId': str(run['id']), 'runAttempt': str(run['run_attempt'])}
    with tempfile.TemporaryDirectory(prefix='finite-payload-reuse-') as temporary:
        path = Path(temporary) / 'payload.tar'
        download_payload(artifact, path, reader)
        summary, actual = inspect(path, expected, tree=True)
    if actual['schema'] != 2:
        return {'eligible': False, 'reason': 'derivation-unrecorded'}
    if actual['drvPath'] != drv:
        return {'eligible': False, 'reason': 'derivation-mismatch'}
    return {'eligible': True, 'reason': 'verified-exact-queue-payload',
            'producer': {'runId': run['id'], 'runAttempt': run['run_attempt'], 'jobId': job['id'],
                         'artifactId': artifact['id'], 'artifactDigest': artifact['digest'],
                         'revision': run['head_sha'], 'drvPath': actual['drvPath'], **summary}}


def binding(sha, revision, run, attempt, artifact_id, env, api=None):
    own = context(env)
    if (revision != own['revision'] or not positive(run) or not positive(attempt)
            or not positive(artifact_id) or not re.fullmatch(r'[0-9a-f]{64}', sha)):
        raise ValueError('Missing or stale native payload job outputs')
    if run == own['runId']:
        if int(attempt) > int(own['runAttempt']):
            raise ValueError('Missing or stale native payload job outputs')
    else:
        # Another run is acceptable only as the verified queue producer of this
        # exact commit. Recheck its native identity; never trust the outputs alone.
        if api is None and not token(env):
            raise ValueError('Cross-run payload outputs cannot be verified without a read token')
        try:
            found = producer(env, api or ci('github_api').get_json)
        except Exception as error:
            raise ValueError('Cross-run payload producer could not be verified') from error
        if (found is None or run != str(found['run']['id']) or attempt != str(found['run']['run_attempt'])
                or artifact_id != str(found['artifact']['id'])):
            raise ValueError('Payload outputs differ from the verified queue producer')
    return {'repository': own['repository'], 'revision': revision, 'runId': run, 'runAttempt': attempt}


def complete(payload):
    """The Home Manager template, and the native Nix runtime exactly when declared.

    The payload carries its own source pin as determinate-nix.json. Its
    nativeBackport field is an object while the patched runtime is shipped and
    null once the backport is retired (docs/native-nix-resume-backport.md).
    Pin and tree must agree in both directions; a payload without a pin or
    without the field predates the switch and must ship the runtime.
    """
    if not (payload / 'home-manager-template').is_dir():
        return False
    pin, runtime, declared = payload / 'determinate-nix.json', payload / 'nix-runtime', True
    if pin.is_symlink() or (pin.exists() and not pin.is_file()):
        return False
    if pin.is_file():
        try:
            value = json.loads(pin.read_bytes())
        except ValueError:
            return False
        if not isinstance(value, dict):
            return False
        if 'nativeBackport' in value:
            if value['nativeBackport'] is None:
                declared = False
            elif not isinstance(value['nativeBackport'], dict):
                return False
    if declared:
        return not runtime.is_symlink() and (runtime / 'runtime.json').is_file()
    # Retired: a leftover runtime means the tree and its pin disagree.
    return not runtime.is_symlink() and not runtime.exists()


def create(source, archive, env, drv=None):
    if source.is_symlink() or not source.is_dir() or not complete(source):
        raise ValueError('Expected the materialized image payload')
    archive.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='finite-payload-') as temporary:
        root = Path(temporary)
        # Native cp/tar preserve the same files, executable modes and symlinks
        # as stage.sh. Hard links are materialized; no special nodes are accepted.
        subprocess.run(['cp', '-a', str(source), str(root / 'payload')], check=True, timeout=300)
        (root / CONTEXT).write_text(json.dumps(context(env, drv=drv), sort_keys=True) + '\n')
        subprocess.run(['tar', '--format=gnu', '--hard-dereference', '-C', str(root), '-cf', str(archive.resolve()), '.'],
                       check=True, timeout=300)
    return check(archive, context(env, drv=drv), tree=True)


def stage(archive, sha, revision, run, attempt, artifact_id, destination, env, api=None):
    expected = binding(sha, revision, run, attempt, artifact_id, env, api)
    result, actual = inspect(archive, expected, sha)
    if destination.is_symlink() or any(parent.is_symlink() for parent in destination.parents):
        raise ValueError('Linked staging destination')
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.finite-payload-', dir=destination.parent) as temporary:
        # Every member, parent, link and context was checked before extraction.
        # Extract into an empty directory; never through an existing tree/link.
        extract_checked(archive, temporary)
        payload = Path(temporary) / 'payload'
        if not complete(payload):
            raise ValueError('Incomplete staged image payload')
        subprocess.run(['chmod', '-R', 'u+w', str(payload)], check=True, timeout=60)
        if destination.exists():
            shutil.rmtree(destination)
        payload.rename(destination)
    # The producer's run and attempt stay as recorded in the archive; the
    # consumer is named separately and never substituted for them.
    return {**result, **actual, 'artifactId': artifact_id, 'consumerRun': env['GITHUB_RUN_ID'],
            'consumerAttempt': env['GITHUB_RUN_ATTEMPT']}


def decide(env, drv, api=None, reader=transport, now=None):
    """Reuse observation for the payload job. Every doubt means: build as usual."""
    selected = env.get(REUSE_OPTION) or 'off'
    record = {'schema': 1, 'kind': 'finite-payload-reuse', 'authorizesPublication': False,
              'repository': env.get('GITHUB_REPOSITORY'), 'revision': env.get('GITHUB_SHA'),
              'runId': env.get('GITHUB_RUN_ID'), 'runAttempt': env.get('GITHUB_RUN_ATTEMPT'),
              'event': env.get('GITHUB_EVENT_NAME'), 'mode': selected if selected in MODES else 'off',
              'eligible': None, 'hit': False, 'reason': 'disabled', 'detail': None, 'seconds': None,
              'startedAt': None, 'drvPath': drv, 'producer': None, 'built': None, 'shadowMatch': None}
    if selected not in MODES:
        record['reason'] = 'invalid-mode'
    elif selected != 'off':
        started = time.monotonic()
        record['startedAt'] = datetime.now(timezone.utc).isoformat()
        try:
            if (env.get('GITHUB_REPOSITORY') != REPOSITORY or env.get('GITHUB_REF') != 'refs/heads/main'
                    or env.get('GITHUB_EVENT_NAME') not in TRUSTED_EVENTS):
                record['reason'] = 'not-trusted-main'
            elif api is None and not token(env):
                record['reason'] = 'lookup-auth-unavailable'
            else:
                result = lookup(env, drv, api, reader, now)
                record.update(eligible=result['eligible'], reason=result['reason'],
                              producer=result.get('producer'))
                record['hit'] = selected == 'on' and result['eligible'] is True
        except Exception as error:
            record.update(eligible=None, hit=False, reason='lookup-unavailable', producer=None,
                          detail=(type(error).__name__ + ': ' + str(error))[:300])
        record['seconds'] = round(time.monotonic() - started, 3)
    return record


def compare(record, built):
    """Shadow mode: the fresh build against the verified producer, by tree digest."""
    record['built'] = {key: built.get(key) for key in ('sha256', 'treeSha256', 'archiveBytes',
                                                       'expandedBytes', 'members', 'drvPath')}
    theirs = record['producer']['treeSha256'] if record.get('eligible') is True else None
    ours = built.get('treeSha256')
    valid = all(isinstance(value, str) and re.fullmatch(r'[0-9a-f]{64}', value) for value in (theirs, ours))
    record['shadowMatch'] = theirs == ours if valid else None
    return record


def summarize(record, env):
    source = record.get('producer') or {}
    lines = ['### Shared payload reuse', '',
             f"- mode `{record['mode']}`, eligible `{record['eligible']}`, hit `{record['hit']}`, "
             f"reason `{record['reason']}`"]
    if source:
        lines.append(f"- producer run {source['runId']} attempt {source['runAttempt']}, "
                     f"artifact {source['artifactId']}, archive `{source['sha256']}`, tree `{source['treeSha256']}`")
    if record.get('built'):
        lines.append(f"- built archive `{record['built']['sha256']}`, tree `{record['built']['treeSha256']}`, "
                     f"shadow match `{record['shadowMatch']}`")
    if record.get('detail'):
        lines.append(f"- detail: {record['detail']}")
    if env.get('GITHUB_STEP_SUMMARY'):
        with open(env['GITHUB_STEP_SUMMARY'], 'a') as output:
            print('\n'.join(lines) + '\n', file=output)


def write(path, record):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, sort_keys=True) + '\n')


def reuse_command(args, env):
    drv = args.drv_file.read_text().strip() if args.drv_file.is_file() else None
    record = decide(env, drv)
    write(args.record, record)
    summarize(record, env)
    # Outputs come last and only after the record exists: a failure anywhere
    # above leaves no hit, so the build steps run.
    lines = ['mode=' + record['mode'], 'shadow=' + str(record['mode'] == 'shadow').lower(),
             'hit=' + str(record['hit'] is True).lower()]
    if record['hit'] is True:
        source = record['producer']
        lines += ['artifact_id=' + str(source['artifactId']), 'sha256=' + source['sha256'],
                  'revision=' + source['revision'], 'run=' + str(source['runId']),
                  'attempt=' + str(source['runAttempt'])]
    with open(env['GITHUB_OUTPUT'], 'a') as output:
        print('\n'.join(lines), file=output)
    return record


def compare_command(args, env):
    record = compare(json.loads(args.record.read_text()), json.loads(args.built.read_text()))
    write(args.record, record)
    summarize(record, env)
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    pack = commands.add_parser('create')
    pack.add_argument('source', type=Path)
    pack.add_argument('archive', type=Path)
    pack.add_argument('--drv-file', type=Path)
    for name in ('reuse', 'compare'):
        observe = commands.add_parser(name)
        observe.add_argument('--record', type=Path, default=Path('.bluebuild/payload-reuse.json'))
    commands.choices['reuse'].add_argument('--drv-file', type=Path, default=Path('.bluebuild/payload-drv'))
    commands.choices['compare'].add_argument('--built', type=Path, default=Path('.bluebuild/payload-archive.json'))
    cached = commands.add_parser('cache')
    cached.add_argument('--drv-file', type=Path, default=Path('.bluebuild/payload-drv'))
    cached.add_argument('--destination', type=Path, default=Path('.bluebuild/cached-payload'))
    cached.add_argument('--record', type=Path, default=Path('.bluebuild/payload-cache.json'))
    commands.add_parser('validate')
    unpack = commands.add_parser('stage')
    unpack.add_argument('archive', type=Path)
    for command in ('stage', 'validate'):
        for name in ('sha256', 'revision', 'run', 'attempt', 'artifact-id'):
            commands.choices[command].add_argument('--' + name, required=True)
    unpack.add_argument('--destination', type=Path, default=Path('files/payload'))
    args = parser.parse_args()
    if args.command == 'cache':
        cache_command(args, os.environ)
        return
    if args.command in ('reuse', 'compare'):
        # Observation and lookup only: nothing here may fail the payload job.
        try:
            result = (reuse_command if args.command == 'reuse' else compare_command)(args, os.environ)
        except Exception as error:
            print('::warning::Payload reuse ' + args.command + ' unavailable; building as usual: '
                  + type(error).__name__, file=sys.stderr)
            return
    elif args.command == 'create':
        drv = args.drv_file.read_text().strip() if args.drv_file else None
        result = create(args.source, args.archive, os.environ, drv)
        if drv:
            result['drvPath'] = drv
        with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
            print('sha256=' + result['sha256'], file=output)
            for key, value in context(os.environ).items():
                if key != 'schema':
                    print(key + '=' + value, file=output)
    elif args.command == 'stage':
        result = stage(args.archive, args.sha256, args.revision, args.run, args.attempt,
                       args.artifact_id, args.destination, os.environ)
    else:
        result = binding(args.sha256, args.revision, args.run, args.attempt, args.artifact_id, os.environ)
    print(json.dumps(result, sort_keys=True))


if __name__ == '__main__':
    main()
