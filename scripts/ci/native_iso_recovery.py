"""Authenticate a retained Native Stable ISO intent, producer attempt and archive."""
import hashlib
import zipfile

import archive_read
import native_iso_reconciliation as reconciliation
import native_iso_transport as transport


REPOSITORY = reconciliation.REPOSITORY
UPLOAD_STEP = 'Upload the official Native stable ISO'
INTENT_STEP = 'Retain Native stable ISO intent'
ISO = transport.ISO
INSTALLATION = 'installation.json'
CHECKSUMS = 'SHA256SUMS'
MAX_ATTEMPTS = 12
MAX_METADATA_FILE = 1024**2
ARCHIVE_TIMEOUT = 900
RUN_PATH = '.github/workflows/build.yml'
SOURCE_EVENTS = ('push', 'schedule', 'workflow_dispatch')
IDENTITY_FIELDS = ('profile', 'image', 'sourceRevision', 'producerRun', 'qualificationAttempt',
                   'isoSha256', 'artifactName')
ARTIFACT_FIELDS = ('id', 'name', 'digest', 'size_in_bytes', 'expired', 'created_at', 'workflow_run')


def validate_intent(intent, current_attempt):
    transport.validate_intent(intent)
    qualification = intent['qualificationAttempt']
    if (not transport.positive(current_attempt) or intent['promotionAttempt'] > current_attempt
            or current_attempt - qualification >= MAX_ATTEMPTS):
        raise ValueError('Native stable ISO intent does not match the bounded producer attempts')


def digest_member(zipped, entry):
    digest = hashlib.sha256()
    for chunk in archive_read.chunks(zipped, entry):
        digest.update(chunk)
    return digest.hexdigest()


def verify_archive(artifact, intent):
    """Recheck the already-visible archive in a bounded read without extracting it."""
    checksums = transport.checksums(intent['isoSha256'], intent['installationSha256'])
    with archive_read.single_archive_reader(artifact, REPOSITORY, max_bytes=transport.LIMIT,
                                            timeout=ARCHIVE_TIMEOUT) as archive:
        with zipfile.ZipFile(archive) as zipped:
            members = dict(archive_read.members(zipped, max_files=3, max_bytes=transport.LIMIT))
            if len(zipped.infolist()) != 3 or set(members) != {ISO, INSTALLATION, CHECKSUMS}:
                raise ValueError('Unexpected official Native stable ISO archive inventory')
            if (members[CHECKSUMS].file_size != len(checksums)
                    or b''.join(archive_read.chunks(zipped, members[CHECKSUMS])) != checksums):
                raise ValueError('Official Native stable ISO checksums differ from the publication intent')
            if (not 0 < members[INSTALLATION].file_size <= MAX_METADATA_FILE
                    or digest_member(zipped, members[INSTALLATION]) != intent['installationSha256']):
                raise ValueError('Official Native stable ISO installation metadata differs from the publication intent')
            if members[ISO].file_size <= 0 or digest_member(zipped, members[ISO]) != intent['isoSha256']:
                raise ValueError('Official Native stable ISO bytes differ from the publication intent')


def protected_publisher(base, intent, attempt):
    """Read the one protected publisher for a prior attempt."""
    decisions = reconciliation.decisions
    endpoint = f'{base}/attempts/{attempt}'
    run = decisions.api(endpoint)
    repository = run.get('repository') or {}
    head_repository = run.get('head_repository') or {}
    if (run.get('id') != intent['producerRun'] or run.get('run_attempt') != attempt
            or run.get('head_sha') != intent['sourceRevision'] or run.get('head_branch') != 'main'
            or run.get('status') != 'completed' or run.get('path') != RUN_PATH or run.get('event') not in SOURCE_EVENTS
            or repository.get('full_name') != REPOSITORY or head_repository.get('full_name') != REPOSITORY
            or repository.get('id') != transport.REPOSITORY_ID or head_repository.get('id') != repository['id']):
        raise ValueError('ISO upload requires the exact completed protected producer attempt')

    jobs = decisions.collection(endpoint + '/jobs', 'jobs')
    publishers = [job for job in jobs if job.get('name') == reconciliation.PUBLISH_JOB]
    if not publishers:
        return run, None
    if len(publishers) != 1:
        raise ValueError('Ambiguous protected Native stable ISO publisher')
    publisher = publishers[0]
    if (publisher.get('run_id') != run['id'] or publisher.get('run_attempt') != attempt
            or publisher.get('head_sha') != run['head_sha'] or publisher.get('status') != 'completed'):
        raise ValueError('Native stable ISO publisher differs from its original protected attempt')
    return run, publisher


def completed_step(publisher, name):
    steps = [step for step in (publisher or {}).get('steps', []) if step.get('name') == name]
    if len(steps) > 1:
        raise ValueError('Ambiguous protected Native stable ISO step: ' + name)
    if not steps:
        return None
    step = steps[0]
    if step.get('status') != 'completed':
        raise ValueError('Prior Native stable ISO step is incomplete: ' + name)
    return step


def in_upload_window(artifact, run, step):
    if not reconciliation.artifact_origin(artifact, run):
        return False
    timestamp = reconciliation.timestamp
    return timestamp(step['started_at']) <= timestamp(artifact['created_at']) <= timestamp(step['completed_at'])


def load_intent(artifact):
    with archive_read.single_archive_reader(artifact, REPOSITORY, max_bytes=reconciliation.RECEIPT_LIMIT,
                                            timeout=90) as archive:
        with zipfile.ZipFile(archive) as zipped:
            members = list(archive_read.members(zipped, max_files=1, max_bytes=reconciliation.RECEIPT_LIMIT))
            if len(zipped.infolist()) != 1 or len(members) != 1 or members[0][0] != transport.INTENT_FILE:
                raise ValueError('Unexpected Native stable ISO intent archive inventory')
            return reconciliation.decisions.authority.decode_document(
                b''.join(archive_read.chunks(zipped, members[0][1])))
