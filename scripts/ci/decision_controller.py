"""Protected default-branch decision proposals; no scan result grants human approval."""
import importlib.util
import html
from datetime import datetime, timedelta, timezone
import resource
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from github_api import GitHubReadError, read_decider_json
import decision_packets
from security_decisions import canonical_hash, load_json, normalize_findings, compare_findings, validate_normalized

ROOT = Path(__file__).resolve().parents[2]
REPOSITORY = 'closure-labs/finite'
PROFILES = ('finite', 'finite-dev')
NATIVE_PROFILES = ('finite-native', 'finite-native-dev')
NATIVE_PRODUCTION = 'native-production-validation.yml'
PUBLISHED_AUDIT = 'image-security.yml'
AUDIT_PROFILES = PROFILES + NATIVE_PROFILES
AUDIT_REVIEW_SCOPES = (PROFILES, *((profile,) for profile in NATIVE_PROFILES))
AUDIT_REPLAY_LIMIT = 10
SCAN_PRODUCERS = {'build.yml': {'push', 'schedule', 'workflow_dispatch'},
                  PUBLISHED_AUDIT: {'schedule', 'workflow_dispatch'},
                  NATIVE_PRODUCTION: {'schedule', 'workflow_dispatch'}}
PRODUCERS = {**SCAN_PRODUCERS, 'release-set.yml': {'workflow_dispatch'}}


def scan_profiles(origin):
    if origin['workflow'] == NATIVE_PRODUCTION:
        return ('finite-native-dev',)
    artifacts = origin.get('artifacts', [])
    if origin['workflow'] in ('build.yml', PUBLISHED_AUDIT) and len(artifacts) == 1:
        prefix = 'published-security' if origin['workflow'] == PUBLISHED_AUDIT else 'security'
        for profile in NATIVE_PROFILES:
            if artifacts[0].get('name') == f'{prefix}-{profile}-{origin["runId"]}-{origin["runAttempt"]}':
                return (profile,)
    return PROFILES


def audit_jobs(origin, jobs, *, include_previous=False):
    """Return real jobs grouped by audited channel in the authenticated run."""
    names = {f'audit ({profile})': profile for profile in AUDIT_PROFILES}
    selected, seen = {}, set()
    for job in jobs:
        profile = names.get(job.get('name'))
        if profile is None:
            continue
        attempt = job.get('run_attempt')
        if (type(attempt) is not int or not 1 <= attempt <= origin['runAttempt']
                or type(job.get('id')) is not int or job['id'] < 1
                or job.get('run_id') != origin['runId'] or job.get('head_sha') != origin['headSha']
                or job.get('status') != 'completed'
                or not isinstance(job.get('conclusion'), str) or not re.fullmatch(r'[a-z_]+', job['conclusion'])
                or (profile, attempt) in seen):
            raise ValueError('Invalid or ambiguous published audit job for ' + profile)
        seen.add((profile, attempt))
        if include_previous or attempt == origin['runAttempt']:
            selected.setdefault(profile, []).append(job)
    return selected


def exact_audit_jobs(origin):
    endpoint = f'repos/{REPOSITORY}/actions/runs/{origin["runId"]}/attempts/{origin["runAttempt"]}/jobs'
    return {profile: jobs[0] for profile, jobs in audit_jobs(origin, collection(endpoint, 'jobs')).items()}


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


authority = module('controller_authority', ROOT / 'scripts/ci/decision-authority.py')


def api(path, method='GET', payload=None):
    if method == 'GET':
        try:
            return read_decider_json(path)
        except GitHubReadError as error:
            raise ValueError(str(error)) from error
    args = ['gh', 'api', '--method', method, path]
    if payload is not None:
        args += ['--input', '-']
    result = subprocess.run(args, input=json.dumps(payload) if payload is not None else None,
                            text=True, capture_output=True, timeout=90, check=False)
    if result.returncode:
        raise ValueError('GitHub decision API failed: ' + path.split('?')[0])
    return json.loads(result.stdout) if result.stdout else None


def collection(path, key=None):
    values = []
    for page in range(1, 11):
        result = api(path + ('&' if '?' in path else '?') + f'per_page=100&page={page}')
        items = result[key] if key else result
        if not isinstance(items, list) or len(items) > 100:
            raise ValueError('Invalid bounded API collection')
        values.extend(items)
        if len(items) < 100:
            return values
    raise ValueError('Decision collection exceeds bounded pagination')


def callback_work(event_name, event):
    """Skip only failed build callbacks with a complete, empty scan inventory.

    This is a workload hint, never evidence of security health or approval.
    Unknown metadata retains the existing controller and its strict validation.
    """
    needed = {'schema': 1, 'needed': True, 'reason': 'controller-required'}
    if event_name != 'workflow_run':
        return needed
    try:
        expected = event['workflow_run']
        run_id = expected['id']
        if (type(run_id) is not int or run_id <= 0
                or event['repository']['full_name'] != REPOSITORY
                or event['repository']['id'] != 1293375784):
            return needed
        fields = ('id', 'path', 'event', 'head_branch', 'status', 'conclusion',
                  'head_sha', 'run_attempt')
        def matches(run):
            return (isinstance(run, dict)
                    and all(run.get(key) == expected.get(key) for key in fields)
                    and run.get('path') == '.github/workflows/build.yml'
                    and run.get('event') in PRODUCERS['build.yml']
                    and run.get('head_branch') == 'main'
                    and run.get('status') == 'completed'
                    and run.get('conclusion') in ('failure', 'cancelled', 'timed_out')
                    and type(run.get('run_attempt')) is int and run['run_attempt'] > 0
                    and re.fullmatch(r'[0-9a-f]{40}', run.get('head_sha', ''))
                    and run.get('head_repository', {}).get('full_name') == REPOSITORY
                    and run.get('head_repository', {}).get('id') == 1293375784
                    and expected.get('head_repository', {}).get('full_name') == REPOSITORY
                    and expected.get('head_repository', {}).get('id') == 1293375784)
        # Ordinary successful builds and audits need no additional API reads.
        if not matches(expected):
            return needed
        endpoint = f'repos/{REPOSITORY}/actions/runs/{run_id}'
        if not matches(api(endpoint)):
            return needed
        seen, count = set(), None
        for page in range(1, 11):
            result = api(endpoint + f'/artifacts?per_page=100&page={page}')
            total, items = result['total_count'], result['artifacts']
            if (type(total) is not int or not 0 <= total <= 999
                    or (count is not None and total != count)
                    or not isinstance(items, list) or len(items) > 100):
                return needed
            count = total
            for artifact in items:
                if (not isinstance(artifact, dict) or type(artifact.get('id')) is not int
                        or artifact['id'] <= 0 or artifact['id'] in seen
                        or not isinstance(artifact.get('name'), str)):
                    return needed
                seen.add(artifact['id'])
                # Include expired, partial and older-attempt scans: only the
                # existing collector can validate or reject their provenance.
                if artifact['name'].startswith('security-'):
                    return needed
            if len(items) < 100:
                if len(seen) != count or not matches(api(endpoint)):
                    return needed
                return {'schema': 1, 'needed': False, 'reason': 'failed-build-without-scans',
                        'sourceRun': run_id, 'sourceAttempt': expected['run_attempt'],
                        'sourceConclusion': expected['conclusion'],
                        'authorizesPublication': False}
    except (ValueError, KeyError, TypeError, AttributeError):
        pass
    return needed


def producer(run_id, allowed=None):
    if type(run_id) is not int or run_id <= 0:
        raise ValueError('Invalid producer run ID')
    run = api(f'repos/{REPOSITORY}/actions/runs/{run_id}')
    return producer_record(run_id, run, allowed)


def producer_record(run_id, run, allowed):
    workflow = run.get('path', '').removeprefix('.github/workflows/')
    if (workflow not in (allowed or PRODUCERS) or run.get('event') not in PRODUCERS[workflow]
            or run.get('head_branch') != 'main' or run.get('status') != 'completed'
            or run.get('head_repository', {}).get('full_name') != REPOSITORY
            or not re.fullmatch(r'[0-9a-f]{40}', run.get('head_sha', ''))
            or type(run.get('run_attempt')) is not int or run['run_attempt'] < 1
            or run.get('id') != run_id):
        raise ValueError('Evidence producer is not a completed trusted main workflow')
    return {'repository': REPOSITORY, 'workflow': workflow, 'runId': run_id,
            'runAttempt': run['run_attempt'], 'headSha': run['head_sha'], 'artifacts': []}


def recent_published_audits(now=None):
    """Use a short discovery window; reauthenticate each producer before replay."""
    now = now or datetime.now(timezone.utc)
    hours = load_json(ROOT / 'automation/security/image-policy.json')['maxEvidenceAgeHours']
    if type(hours) is not int or hours < 1:
        raise ValueError('Invalid published audit replay age')
    cutoff = now - timedelta(hours=hours)
    lower = cutoff.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    endpoint = (f'repos/{REPOSITORY}/actions/workflows/{PUBLISHED_AUDIT}/runs'
                f'?branch=main&status=completed&created=%3E%3D{lower}&per_page={AUDIT_REPLAY_LIMIT}')
    response = api(endpoint)
    records = response.get('workflow_runs') if isinstance(response, dict) else None
    if not isinstance(records, list) or len(records) > AUDIT_REPLAY_LIMIT:
        raise ValueError('Invalid bounded published audit run inventory')
    candidates = {}
    for run in records:
        if not isinstance(run, dict):
            raise ValueError('Malformed published audit run')
        if (run.get('head_branch') != 'main' or run.get('event') not in SCAN_PRODUCERS[PUBLISHED_AUDIT]
                or run.get('head_repository', {}).get('full_name') != REPOSITORY):
            continue
        run_id = run.get('id')
        if type(run_id) is not int or run_id < 1 or run_id in candidates:
            raise ValueError('Invalid or duplicate published audit run identity')
        origin = producer_record(run_id, run, {PUBLISHED_AUDIT})
        value = run.get('created_at')
        if not isinstance(value, str):
            raise ValueError('Published audit run creation time is required')
        created = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if created.tzinfo is None or created > now:
            raise ValueError('Untrusted published audit run creation time')
        if created >= cutoff:
            candidates[run_id] = (created, origin)
    return [origin for _, origin in sorted(candidates.values(), key=lambda item: (item[0], item[1]['runId']), reverse=True)]


def producer_window(origin, *, now=None):
    run = api(f'repos/{REPOSITORY}/actions/runs/{origin["runId"]}')
    if (run.get('id') != origin['runId'] or run.get('run_attempt') != origin['runAttempt']
            or run.get('head_sha') != origin['headSha'] or run.get('status') != 'completed'):
        raise ValueError('Producer changed while authenticating scan time')
    def timestamp(value):
        if not isinstance(value, str):
            raise ValueError('Producer timestamps are required')
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if parsed.tzinfo is None:
            raise ValueError('Producer timestamp requires timezone')
        return parsed.astimezone(timezone.utc)
    start, end = timestamp(run.get('created_at')), timestamp(run.get('updated_at'))
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError('Producer observation time requires timezone')
    now = now.astimezone(timezone.utc)
    if start > end or end > now:
        reason = 'reversed-window' if start > end else 'future-update'
        raise ValueError('Invalid authoritative producer time window: '
                         + f'reason={reason}; source=github-run; createdAt={start.isoformat()}; '
                         + f'updatedAt={end.isoformat()}; observedAt={now.isoformat()}; '
                         + f'futureSeconds={(end - now).total_seconds():.6f}')
    return start, end


def artifact_clock(artifact, window):
    value = artifact.get('created_at')
    if not isinstance(value, str):
        raise ValueError('Authenticated artifact upload timestamp is required')
    produced = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if produced.tzinfo is None or not window[0] <= produced <= window[1]:
        raise ValueError('Artifact upload is outside authenticated producer window')
    return produced


def native_observation_policy(policy, path):
    """Use cutover-identical observations without enabling admission or legacy AI waivers.

    Only native-health settings survive the projection. Legacy risk decisions may
    be stale or malformed and cannot classify, suppress or approve fresh findings.
    """
    source = load_json(path)
    legacy_fields = {'maxExceptionDays', 'blockedFixableSeverities', 'blockKnownExploited',
                     'exceptions', 'seriousAdvisories', 'reviewedDispositions', 'releaseBlockers',
                     'blockingBasis', 'confirmedDesktopRisks'}
    if (not isinstance(source, dict) or type(source.get('schema')) is not int or source['schema'] != 1
            or not isinstance(source.get('mode', 'fixable-severity'), str)
            or source.get('mode', 'fixable-severity') not in {'fixable-severity', *policy.RISK_MODES}
            or set(source) - (policy.DECISION_FIELDS | legacy_fields)):
        raise ValueError('Decision observations require a supported checked native-health policy')
    if source.get('mode') == policy.DECISION_MODE and set(source) != policy.DECISION_FIELDS:
        raise ValueError('Active maintainer policy must contain only native-health fields')
    required = policy.DECISION_FIELDS - {'mode'}
    if not required <= set(source):
        raise ValueError('Decision observations require every explicit native-health field')
    config = {key: source[key] for key in required}
    config['mode'] = policy.DECISION_MODE
    policy.validate_policy(config)
    return config


def native_result(directory, produced_at=None, not_before=None, profile=None):
    """Reevaluate original native bytes; a stored status is never a health receipt."""
    policy = module('controller_security_policy', ROOT / 'scripts/bluebuild/security-policy.py')
    original = load_json(directory / 'security-result.json')
    if original.get('status') not in ('pass', 'blocked', 'complete') or (original.get('status') == 'complete' and original.get('scannerHealth') != 'healthy'):
        raise ValueError('Producer did not complete a technically healthy native scan')
    image = original['image']
    config = native_observation_policy(policy, ROOT / 'automation/security/image-policy.json')
    manifests = policy.read_manifests(directory)
    baseline = policy.production_baseline(directory, image, config, manifests, policy.read_baseline(directory))
    if profile is not None and (not isinstance(baseline, dict) or baseline.get('profile') != profile):
        raise ValueError('Native image profile differs from the authenticated artifact channel')
    scan = load_json(directory / 'vulnerabilities.json')
    if produced_at is not None:
        scanned = policy.timestamp(scan['descriptor']['timestamp'])
        if not_before is None or not not_before <= scanned <= produced_at:
            raise ValueError('Scan timestamp is outside authenticated run/upload window')
    return policy.evaluate(load_json(directory / 'sbom.syft.json'),
                           scan, image, config, now=produced_at,
                           database_coverage=load_json(directory / 'database-coverage.json'),
                           manifests=manifests, approved_baseline=baseline)


class ConsolidationRequired(ValueError):
    def __init__(self, origin):
        super().__init__('A single-profile producer needs a complete two-profile scan')
        self.origin = origin


class NoImageWork(ValueError):
    def __init__(self, origin):
        super().__init__('Trusted build intentionally skipped image production')
        self.origin = origin


def skipped_image_work(origin):
    """Prove this exact build attempt selected no images; absent archives alone cannot."""
    jobs = collection(f'repos/{REPOSITORY}/actions/runs/{origin["runId"]}/attempts/{origin["runAttempt"]}/jobs', 'jobs')
    by_name = {}
    for job in jobs:
        if (not isinstance(job, dict) or not isinstance(job.get('name'), str)
                or job['name'] in by_name or job.get('run_id') != origin['runId']
                or job.get('run_attempt') != origin['runAttempt'] or job.get('head_sha') != origin['headSha']
                or job.get('status') != 'completed'):
            raise ValueError('Cannot authenticate completed no-image build job inventory')
        by_name[job['name']] = job
    # A sibling native signing job can legitimately await a decision. Only
    # the paired selectors, gate, and matrix jobs establish the paired scope.
    skipped = {'Validate (${{ matrix.profile }})', 'Publish (${{ matrix.profile }})'}
    if any(name.startswith(('Publish (', 'Validate (')) and name not in skipped for name in by_name):
        return False
    return (all(by_name.get(name, {}).get('conclusion') == 'skipped' for name in skipped)
            and all(by_name.get(name, {}).get('conclusion') == 'success'
                    for name in ('Select checks', 'Documentation checks', 'CI gate')))


def artifacts_for(origin, artifacts, profiles=None):
    """Require the release scope's exact profile archives from one trusted run attempt."""
    profiles = scan_profiles(origin) if profiles is None else profiles
    result = {}
    seen = set()
    for profile in profiles:
        prefix = 'published-security' if origin['workflow'] == PUBLISHED_AUDIT else 'security'
        name = f'{prefix}-{profile}-{origin["runId"]}-{origin["runAttempt"]}'
        selected = [a for a in artifacts if isinstance(a, dict) and a.get('name') == name]
        if len(selected) != 1:
            raise ValueError('The exact profile scan artifacts are required')
        artifact = selected[0]
        if (artifact.get('expired') is not False or type(artifact.get('id')) is not int
                or artifact['id'] < 1 or artifact['id'] in seen
                or artifact.get('workflow_run', {}).get('id') != origin['runId']
                or artifact.get('workflow_run', {}).get('head_sha') != origin['headSha']
                or type(artifact.get('size_in_bytes')) is not int
                or not 0 < artifact['size_in_bytes'] <= 512 * 1024**2
                or not isinstance(artifact.get('digest'), str)
                or not re.fullmatch(r'sha256:[0-9a-f]{64}', artifact['digest'])):
            raise ValueError('Scan artifact lacks exact immutable producer binding')
        seen.add(artifact['id'])
        result[profile] = artifact
    return result


def extract_artifact(artifact, target):
    reuse = module('controller_reuse_security', ROOT / 'scripts/ci/reuse-candidate-security.py')
    target.mkdir(parents=True, exist_ok=False)
    with tempfile.TemporaryFile() as archive:
        def restrict_archive():
            resource.setrlimit(resource.RLIMIT_FSIZE, (artifact['size_in_bytes'], artifact['size_in_bytes']))
        subprocess.run(['gh', 'api', f'repos/{REPOSITORY}/actions/artifacts/{artifact["id"]}/zip'],
                       stdout=archive, check=True, timeout=300, preexec_fn=restrict_archive)
        archive.seek(0)
        # This checks the downloaded ZIP size and SHA256 against GitHub, then
        # extracts only fixed regular native filenames with expansion bounds.
        reuse.extract(archive, artifact, target)


def collect(run_id, directory, *, native=False, origin=None):
    """Authenticate the same-attempt scan archives before proposing a scoped decision."""
    origin = producer(run_id, SCAN_PRODUCERS) if origin is None else origin
    if native and origin['workflow'] != 'build.yml':
        raise NoImageWork(origin)
    if origin['workflow'] == PUBLISHED_AUDIT:
        raise ValueError('Published audits require collection by authenticated scope')
    artifacts = collection(f'repos/{REPOSITORY}/actions/runs/{run_id}/artifacts', 'artifacts')
    native_names = {f'security-{profile}-{run_id}-{origin["runAttempt"]}': profile for profile in NATIVE_PROFILES}
    native_artifacts = [a for a in artifacts if isinstance(a, dict) and a.get('name') in native_names]
    if native:
        if not native_artifacts:
            raise NoImageWork(origin)
        if len(native_artifacts) != 1:
            raise ValueError('Build Finite must produce one native scan profile per run')
    native_prefixes = tuple(f'security-{profile}-' for profile in NATIVE_PROFILES)
    if not native and (origin['workflow'] == 'build.yml'
            and not any(isinstance(a, dict) and isinstance(a.get('name'), str)
                        and a['name'].startswith('security-') and not a['name'].startswith(native_prefixes) for a in artifacts)
            and skipped_image_work(origin)):
        raise NoImageWork(origin)
    profiles = (native_names[native_artifacts[0]['name']],) if native else scan_profiles(origin)
    expected = {profile: f'security-{profile}-{run_id}-{origin["runAttempt"]}' for profile in profiles}
    present = [profile for profile, name in expected.items()
               if sum(isinstance(a, dict) and a.get('name') == name for a in artifacts) == 1]
    missing = [profile for profile, name in expected.items()
               if not any(isinstance(a, dict) and a.get('name') == name for a in artifacts)]
    if origin['workflow'] == 'build.yml' and len(present) == 1 and len(missing) == 1:
        raise ConsolidationRequired(origin)
    if origin['workflow'] == NATIVE_PRODUCTION and len(missing) == len(profiles):
        raise NoImageWork(origin)
    return collect_scope(origin, artifacts, directory, profiles, producer_window(origin))


def collect_scope(origin, artifacts, directory, profiles, window):
    selected = artifacts_for(origin, artifacts, profiles)
    origin = {**origin, 'artifacts': []}
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=False)
    findings = []
    for profile, artifact in selected.items():
        target = directory / profile
        extract_artifact(artifact, target)
        if has_reused_evidence(target):
            if origin['workflow'] == PUBLISHED_AUDIT:
                raise ValueError('Published audits require fresh vulnerability evidence')
            # Current health and live authority may cover reused bytes. They
            # cannot establish a new historical producer-time approval packet.
            result = native_result(target, profile=profile)
        else:
            result = native_result(target, artifact_clock(artifact, window), window[0], profile=profile)
        findings.extend(normalize_findings(result, profile))
        origin['artifacts'].append({k: artifact[k] for k in ('id', 'name', 'digest')})
    return origin, findings


def published_audit_scopes(origin):
    jobs = exact_audit_jobs(origin)
    states = {profile: jobs.get(profile, {}).get('conclusion', 'unavailable') for profile in AUDIT_PROFILES}
    # Keep the established two-profile legacy decision. Native decisions are
    # independently scoped, so an unhealthy channel cannot supply findings or
    # prevent a healthy Native sibling from reaching review.
    scopes = [scope for scope in AUDIT_REVIEW_SCOPES if all(states[profile] == 'success' for profile in scope)]
    return scopes, states


def audit_collection_receipt(origin, profiles):
    document = {'schema': 1, 'kind': 'published-audit-collection', 'authorizesPublication': False,
                'repository': origin['repository'], 'workflow': origin['workflow'], 'runId': origin['runId'],
                'runAttempt': origin['runAttempt'], 'headSha': origin['headSha'], 'profiles': list(profiles)}
    return canonical_hash(document), document


def has_reused_evidence(directory):
    # Presence is only a conservative refresh signal, never authority.
    return any((Path(directory) / name).exists() for name in
               ('original-security-result.json', 'reuse-provenance.json'))


def request_fresh_scans(origin):
    """Uncovered reused bytes need a fresh two-profile snapshot, not an inferred chain."""
    trusted_context()
    require_live_authority_rule()
    live = producer(origin['runId'], {'build.yml'})
    if any(live[key] != origin[key] for key in ('repository', 'workflow', 'runId', 'runAttempt', 'headSha')):
        raise ValueError('Producer changed before fresh consolidated scan request')
    # Omitting resume inputs runs the native scanners for both channels. This
    # new run produces no security-reuse metadata, so it cannot recurse here.
    api(f'repos/{REPOSITORY}/actions/workflows/build.yml/dispatches', 'POST',
        {'ref': 'main', 'inputs': {'target': 'automatic', 'reconcile': 'false'}})
    return {'schema': 1, 'status': 'fresh-scans-required', 'sourceRun': live['runId'],
            'requestedProfiles': list(PROFILES), 'authorizesPublication': False}


def decision_ids(profiles=PROFILES):
    import security_admission
    directory = ROOT / 'automation/decisions/security'
    if directory.is_symlink():
        raise ValueError('Decision ledger cannot be a symlink')
    paths = sorted(directory.glob('*.json')) if directory.exists() else []
    if len(paths) > 10000:
        raise ValueError('Decision ledger exceeds record bound')
    result = []
    for path in paths:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 8 * 1024**2:
            raise ValueError('Decision record must be a bounded regular file')
        proposal = load_json(path)
        payload = security_admission.validate_proposal(proposal, REPOSITORY)
        identity = canonical_hash(proposal)
        if path.name != identity + '.json':
            raise ValueError('Decision record filename differs from canonical identity')
        if set(payload['profiles']).intersection(profiles):
            result.append(identity)
    return result


def current_admission(directory, profiles=PROFILES):
    """Never create another approval request when live authority covers the scans."""
    import security_admission
    bot = os.environ.get('FINITE_REVIEW_BOT_LOGIN')
    authority.validate_context(REPOSITORY, bot)
    result = {}
    # Share only retired provenance at one immutable main revision. Each
    # profile still authenticates the complete live ledger and active review.
    historical = {}
    for profile in profiles:
        # This is a newly collected scan; publication-style current freshness
        # applies here. The PR check separately supports historical snapshots.
        native = native_result(Path(directory) / profile, profile=profile)
        try:
            result[profile] = security_admission.verify(native, profile, REPOSITORY, bot, historical=historical)
        except security_admission.authority.HumanDecisionRequired as error:
            # Lost/dismissed authorization needs a new human decision. API,
            # integrity and configuration errors must continue to fail closed.
            result[profile] = {'status': 'review-required', 'reason': str(error)}
    return result


def pending_acceptances(supersedes, profiles=PROFILES):
    """Discover open App proposals at immutable PR heads. These grant no authority."""
    bot = os.environ.get('FINITE_REVIEW_BOT_LOGIN')
    authority.validate_context(REPOSITORY, bot)
    pulls = collection(f'repos/{REPOSITORY}/pulls?state=open&base=main')
    for pull in pulls:
        if (not isinstance(pull, dict) or pull.get('user', {}).get('type') != 'Bot'
                or pull['user'].get('login') != bot or pull.get('state') != 'open'
                or pull.get('base', {}).get('ref') != 'main'
                or pull.get('head', {}).get('repo', {}).get('full_name') != REPOSITORY):
            continue
        number, head = pull.get('number'), pull.get('head', {}).get('sha')
        if type(number) is not int or not isinstance(head, str) or not re.fullmatch(r'[0-9a-f]{40}', head):
            raise ValueError('Invalid pending proposal PR identity')
        files = collection(f'repos/{REPOSITORY}/pulls/{number}/files')
        if len(files) != 1 or files[0].get('status') != 'added':
            continue
        path = files[0].get('filename', '')
        if not re.fullmatch(r'automation/decisions/security/[0-9a-f]{64}\.json', path):
            continue
        proposal = authority.document_at(api, REPOSITORY, path, head)
        if authority.proposal_path(proposal) != path or proposal['kind'] != 'security-findings':
            continue
        payload = proposal['payload']
        if (payload.get('profiles') != list(profiles) or payload.get('disposition') != 'accepted'
                or not isinstance(payload.get('supersedes'), list)
                or not set(supersedes).issubset(payload['supersedes'])):
            continue
        yield pull, proposal


def pending_proposal(findings, supersedes, profiles=PROFILES):
    """Deduplicate requests only; an unmerged PR never authorizes publication."""
    validate_normalized(findings)
    for pull, proposal in pending_acceptances(supersedes, profiles):
        comparison = compare_findings(findings, proposal['payload'].get('findings'))
        if not comparison['new'] and not comparison['worsened']:
            return {'status': 'pending-review', 'pullRequest': pull.get('html_url'),
                    'proposalHash': canonical_hash(proposal), 'authorizesPublication': False}
    return None


def completed_publication_build(jobs, profile):
    prefix = f'Publish ({profile}) / build / '
    legacy = [job for job in jobs if job.get('name') == prefix + 'build']
    root = [job for job in jobs if job.get('name') == prefix + 'root / build']
    seal = [job for job in jobs if job.get('name') == prefix + 'seal / seal']
    groups = [root, seal] if root or seal else [legacy]
    if (root or seal) and legacy:
        return False
    return all(len(group) == 1 and group[0].get('status') == 'completed'
               and group[0].get('conclusion') == 'success' for group in groups)


def request_consolidation(origin, *, check_pending=True):
    """One full build after a proven single-profile run; never retry a failed full build."""
    trusted_context()
    require_live_authority_rule()
    live = producer(origin['runId'], {'build.yml'})
    if any(live[key] != origin[key] for key in ('repository', 'workflow', 'runId', 'runAttempt', 'headSha')):
        raise ValueError('Single-profile producer changed before consolidation')
    jobs = collection(f'repos/{REPOSITORY}/actions/runs/{live["runId"]}/attempts/{live["runAttempt"]}/jobs', 'jobs')
    intended = set()
    for job in jobs:
        if not isinstance(job, dict) or not isinstance(job.get('name'), str):
            raise ValueError('Invalid intended-profile job inventory')
        match = re.match(r'^Publish \(([^)]+)\) / ', job['name'])
        if match:
            if (match[1] not in PROFILES or job.get('run_id') != live['runId']
                    or job.get('run_attempt') != live['runAttempt'] or job.get('head_sha') != live['headSha']):
                raise ValueError('Publication job has ambiguous source/attempt identity')
            intended.add(match[1])
    if len(intended) != 1:
        raise ValueError('Missing profile evidence is a technical failure of a full build, not a consolidation request')
    profile = next(iter(intended))
    scans = [j for j in jobs if j['name'] == f'Publish ({profile}) / security']
    if (not completed_publication_build(jobs, profile)
            or len(scans) != 1 or scans[0].get('status') != 'completed'):
        raise ValueError('Single-profile build/scan did not complete and cannot request consolidation')
    artifacts = collection(f'repos/{REPOSITORY}/actions/runs/{live["runId"]}/artifacts', 'artifacts')
    selected = artifacts_for(live, artifacts, (profile,))
    window = producer_window(live)
    with tempfile.TemporaryDirectory() as temporary:
        directory = Path(temporary) / profile
        artifact = selected[profile]
        extract_artifact(artifact, directory)
        native = (native_result(directory, profile=profile) if has_reused_evidence(directory) else
                  native_result(directory, artifact_clock(artifact, window), window[0], profile=profile))
        findings = normalize_findings(native, profile)
        import security_admission
        try:
            admission = security_admission.verify(native, profile, REPOSITORY,
                                                  os.environ.get('FINITE_REVIEW_BOT_LOGIN'))
        except security_admission.authority.HumanDecisionRequired:
            admission = {'status': 'review-required'}
        if admission.get('status') == 'covered':
            return {'schema': 1, 'status': 'covered', 'profiles': [profile], 'proposalRequired': False}
    # A paired review may already include this single-profile scan. This
    # suppresses only another consolidation dispatch, never the signer's gate.
    if check_pending:
        pending = pending_proposal(findings, decision_ids(PROFILES), PROFILES)
        if pending:
            return pending
    # Manual automatic selection has no revision comparison, and therefore
    # selects both profiles. Any subsequent missing scan has both intended
    # jobs and fails the single-profile predicate above, stopping recursion.
    api(f'repos/{REPOSITORY}/actions/workflows/build.yml/dispatches', 'POST',
        {'ref': 'main', 'inputs': {'target': 'automatic', 'reconcile': 'false'}})
    return {'schema': 1, 'status': 'consolidation-required', 'sourceRun': live['runId'],
            'requestedProfiles': list(PROFILES)}


def validate_proposal_packet(proposal):
    """Validate a proposal's payload independently of its human authority."""
    if proposal.get('kind') == 'release-set':
        # Release core identity is independently validated; evidence refresh is separate.
        import release_set
        release_set.validate_payload(proposal['payload'])
        return
    if proposal.get('kind') == authority.NATIVE_ISO_REVOCATION:
        from native_iso_reconciliation import validate_publication
        authority.proposal_path(proposal)
        validate_publication(proposal['payload'])
        return
    if proposal.get('kind') == authority.DAKOTA_ISO_REVOCATION:
        from dakota_release_transport import validate_publication
        authority.proposal_path(proposal)
        validate_publication(proposal['payload'])
        return
    import security_admission
    security_admission.validate_proposal(proposal, REPOSITORY)
    if proposal.get('kind') == 'security-revocation':
        import decision_revocation
        decision_revocation.validate(proposal, REPOSITORY, os.environ.get('FINITE_REVIEW_BOT_LOGIN'),
                                     ROOT / 'automation/decisions/security', github=api)
        return
    payload = proposal['payload']
    if (set(payload) != {'profiles', 'findings', 'disposition', 'supersedes', 'packet', 'rationale'}
            or payload['disposition'] not in ('accepted', 'rejected', 'revoked')
            or not isinstance(payload['rationale'], str) or not payload['rationale'].strip()
            or not isinstance(payload['supersedes'], list)
            or any(not re.fullmatch(r'[0-9a-f]{64}', p) for p in payload['supersedes'])):
        raise ValueError('Unsupported complete security decision proposal')
    packet = payload['packet']
    live = producer(packet['producer']['runId'], SCAN_PRODUCERS)
    # Build Finite can produce both disjoint scopes. The exact run artifact
    # inventory below authenticates the scope claimed by the proposed packet.
    profiles = scan_profiles({**live, 'artifacts': packet['producer']['artifacts']})
    if payload['profiles'] != list(profiles):
        raise ValueError('Proposal profiles differ from the authenticated scan producer scope')
    for key in ('repository', 'workflow', 'runId', 'runAttempt', 'headSha'):
        if live[key] != packet['producer'][key]:
            raise ValueError('Proposal producer identity changed')
    if live['workflow'] == PUBLISHED_AUDIT:
        scopes, _ = published_audit_scopes(live)
        if profiles not in scopes:
            raise ValueError('Published audit proposal requires successful same-attempt jobs for its scope')
    artifacts = collection(f'repos/{REPOSITORY}/actions/runs/{live["runId"]}/artifacts', 'artifacts')
    selected = artifacts_for(live, artifacts, profiles)
    window = producer_window(live)
    exact = [{key: artifact[key] for key in ('id', 'name', 'digest')}
             for artifact in selected.values()]
    if packet['producer']['artifacts'] != exact:
        raise ValueError('Proposal must bind the exact unexpired profile artifacts')
    with tempfile.TemporaryDirectory() as temporary:
        directory = Path(temporary) / 'packet'
        manifest = decision_packets.fetch(packet['reference'], directory, packet['sha256'])
        if manifest['producer'] != packet['producer']:
            raise ValueError('Packet producer differs from proposal')
        current = []
        for profile, artifact in selected.items():
            original = Path(temporary) / ('authenticated-' + profile)
            extract_artifact(artifact, original)
            if live['workflow'] == PUBLISHED_AUDIT and has_reused_evidence(original):
                raise ValueError('Published audits require fresh vulnerability evidence')
            native = directory / profile
            if decision_packets.inventory(native) != decision_packets.inventory(original):
                raise ValueError('Packet native bytes differ from authenticated Actions archive')
            current.extend(normalize_findings(native_result(original, artifact_clock(artifact, window), window[0], profile=profile), profile))
        # Extra root/member files cannot smuggle alternative evidence or profiles.
        expected_files = {f'{profile}/{name}': item for profile in profiles
                          for name, item in decision_packets.inventory(directory / profile).items()}
        if manifest['files'] != expected_files:
            raise ValueError('Security packet contains unexpected profile or root evidence')
        if canonical_hash(current) != canonical_hash(payload['findings']):
            raise ValueError('Proposed risk ceilings differ from authenticated native evidence')


def trusted_context():
    if (os.environ.get('GITHUB_ACTIONS') != 'true' or os.environ.get('GITHUB_REPOSITORY') != REPOSITORY
            or os.environ.get('GITHUB_REF') != 'refs/heads/main'):
        raise ValueError('Decision mutation requires the protected default branch')


MAX_QUEUE_ENTRIES_TO_BUILD = 3


def require_live_authority_rule():
    """Never autoqueue a decision until the required check is bound to our App."""
    configured = os.environ.get('FINITE_REVIEW_APP_ID', '')
    if not re.fullmatch(r'[1-9][0-9]*', configured):
        raise ValueError('Configured numeric review App ID is required before proposing')
    app_id = int(configured)
    rules = api(f'repos/{REPOSITORY}/rules/branches/main')
    if not isinstance(rules, list):
        raise ValueError('Cannot inspect effective main rules')
    required = [rule for rule in rules if isinstance(rule, dict) and rule.get('type') == 'required_status_checks']
    bound = any(any(check.get('context') == 'Maintainer decision authority'
                    and check.get('integration_id') == app_id
                    for check in rule.get('parameters', {}).get('required_status_checks', []))
                for rule in required)
    queues = [rule.get('parameters', {}) for rule in rules if isinstance(rule, dict) and rule.get('type') == 'merge_queue']
    # Preflight and the authority check validate only the governed paths of the
    # pull request named in each queue ref. That is sound only while every
    # entry must pass on its own (ALLGREEN) and entries merge one at a time, so
    # those two are mandatory. Building a few entries speculatively is safe.
    def single_merge(queue):
        build = queue.get('max_entries_to_build')
        return (type(build) is int and 1 <= build <= MAX_QUEUE_ENTRIES_TO_BUILD
                and queue.get('max_entries_to_merge') == 1 and queue.get('grouping_strategy') == 'ALLGREEN')
    if not bound or not queues or not all(single_merge(queue) for queue in queues):
        raise ValueError('Main requires the configured App authority check and a one-at-a-time, all-green merge queue before proposing')
    return app_id


def safe_markdown(value):
    # Render untrusted scan/rationale text inertly; prevent HTML, tables,
    # new commands on their own line, mentions, links and code delimiters.
    value = html.escape(str(value), quote=True).replace('\r', ' ').replace('\n', ' ')
    return value.replace('|', '&#124;').replace('`', '&#96;').replace('@', '&#64;').replace('[', '&#91;').replace(']', '&#93;')


def summary(proposal, admission=None):
    payload = proposal['payload']
    lines = ['Super Admin team decision required. Approve this exact PR head to authorize the proposed scope.',
             '', 'Proposal SHA256: `' + canonical_hash(proposal) + '`', '']
    if proposal['kind'] == 'release-set':
        lines += ['Official version: ' + payload['version'], '',
                  '| Channel | Immutable image | Qualified ISO SHA256 |', '| --- | --- | --- |']
        for profile in PROFILES:
            entry = payload['channels'][profile]
            lines.append(f'| {profile} | `{entry["imageDigest"]}` | `{entry["isoSha256"]}` |')
    else:
        priorities = {'Critical': 0, 'High': 1, 'Unknown': 2, 'Medium': 3, 'Low': 4, 'Negligible': 5}
        producer = payload['packet']['producer']
        source = ('Published image audit' if producer['workflow'].removeprefix('.github/workflows/') == PUBLISHED_AUDIT
                  else 'Candidate scan')
        run = f"https://github.com/{REPOSITORY}/actions/runs/{producer['runId']}/attempts/{producer['runAttempt']}"
        lines += [f"[{source} · run {producer['runId']}, attempt {producer['runAttempt']}]({run})", '']
        changes = {}
        if admission:
            lines += ['Changes since the active acceptance at collection time', '']
            for profile in payload['profiles']:
                result = admission[profile]
                decision = result.get('decision')
                if not decision or decision['disposition'] != 'accepted':
                    lines.append(f'- {profile} has no active acceptance. Review the complete snapshot.')
                    continue
                new, worsened = result['new'], result['worsened']
                changes.update({item['key']: 'New' for item in new})
                for item in worsened:
                    changes[item['finding']['key']] = 'Worsened'
                expanded = sum('exposure-expanded' in item['reasons'] for item in worsened)
                lines.append(f"- {profile} compared with `{decision['proposalHash'][:12]}` has "
                             f"{len(new)} new and {len(worsened)} worsened findings "
                             f"({expanded} with expanded exposure).")
            lines.append('')
        lines += ['Proposed disposition: **' + payload['disposition'] + '**', '', safe_markdown(payload['rationale'][:4000]), '',
                  f'Total normalized findings: {len(payload["findings"])}. All severities require review.', '',
                  '| Profile | Findings by severity |', '| --- | --- |']
        for profile in payload['profiles']:
            counts = {}
            for finding in payload['findings']:
                if finding['profile'] == profile:
                    counts[finding['severity']] = counts.get(finding['severity'], 0) + 1
            description = ', '.join(f'{severity}: {counts[severity]}' for severity in sorted(counts, key=priorities.get))
            lines.append('| ' + profile + ' | ' + (description or '0') + ' |')
        lines += ['', '| Profile | Vulnerability | Severity | CVSS | Known exploited | Component | Change |',
                  '| --- | --- | --- | --- | --- | --- | --- |']
        prioritized = sorted(payload['findings'], key=lambda f: (
            not f['knownExploited'], f['key'] not in changes, priorities[f['severity']], f['profile'], f['advisory'], f['component']))
        displayed = 0
        for finding in prioritized[:150]:
            advisory = finding['advisory']
            link = f'[{advisory}](https://nvd.nist.gov/vuln/detail/{advisory})' if re.fullmatch(r'CVE-[0-9]{4}-[0-9]+', advisory) else safe_markdown(advisory)
            if re.fullmatch(r'GHSA-[a-z0-9-]+', advisory):
                link = f'[{advisory}](https://github.com/advisories/{advisory})'
            component = safe_markdown(finding['component'][:240])
            score = str(finding['cvss']) if finding['cvss'] is not None else 'Unknown'
            exploited = 'Yes' if finding['knownExploited'] else 'No'
            change = changes.get(finding["key"], "—")
            row = f'| {safe_markdown(finding["profile"])} | {link} | {safe_markdown(finding["severity"])} | {score} | {exploited} | {component} | {change} |'
            if sum(len(line) + 1 for line in lines) + len(row) > 50000:
                break
            lines.append(row)
            displayed += 1
        lines += ['', f'Showing {displayed} of {len(payload["findings"])} findings, prioritizing known exploitation, changes and severity.',
                  'The Files changed tab and immutable scan packet contain the complete findings.',
                  '', 'Full hash-bound scan packet: `' + payload['packet']['reference'] + '`']
    lines += ['', 'Approval is persistent until changed or revoked. Scanner errors and missing coverage cannot be accepted.',
              'A new PR head invalidates previous approval. Only current closure-labs/super-admins members with maintain/admin access count; bots and AI review labels cannot approve this decision.']
    return '\n'.join(lines)


def release_scan_summary(directory):
    """Keep the release reviewer informed without granting vulnerability acceptance."""
    findings = load_json(Path(directory) / 'findings.json')
    validate_normalized(findings)
    if any(f['profile'] not in PROFILES for f in findings):
        raise ValueError('Release scan findings identify an unsupported profile')
    lines = ['', 'Native scan snapshot (risk acceptance is verified separately):', '',
             '| Profile | Findings by severity |', '| --- | --- |']
    for profile in PROFILES:
        counts = {}
        for finding in findings:
            if finding['profile'] == profile:
                counts[finding['severity']] = counts.get(finding['severity'], 0) + 1
        lines.append('| ' + profile + ' | ' + (', '.join(f'{k}: {v}' for k, v in sorted(counts.items())) or '0') + ' |')
    advisories = sorted({f['advisory'] for f in findings})
    links = []
    for advisory in advisories[:150]:
        if re.fullmatch(r'CVE-[0-9]{4}-[0-9]+', advisory):
            links.append(f'[{advisory}](https://nvd.nist.gov/vuln/detail/{advisory})')
        elif re.fullmatch(r'GHSA-[a-z0-9-]+', advisory):
            links.append(f'[{advisory}](https://github.com/advisories/{advisory})')
        else:
            links.append(safe_markdown(advisory))
    if links:
        lines += ['', ', '.join(links)]
    lines += ['', 'The immutable packet contains the complete findings, components, versions and locations.']
    return '\n'.join(lines)


def proposal_branch(proposal, path, branch):
    """Recover a branch left by an interrupted PR creation without overwriting it."""
    from release_set import GitHubClient
    existing = GitHubClient(REPOSITORY).api('git/ref/heads/' + branch, missing=True)
    if existing is not None:
        head = existing.get('object', {}).get('sha', '')
        if (not re.fullmatch(r'[0-9a-f]{40}', head)
                or canonical_hash(authority.document_at(api, REPOSITORY, path, head)) != canonical_hash(proposal)):
            raise ValueError('Existing proposal branch differs from immutable decision')
        return
    main = api(f'repos/{REPOSITORY}/git/ref/heads/main')['object']['sha']
    base = api(f'repos/{REPOSITORY}/git/commits/{main}')
    tree = api(f'repos/{REPOSITORY}/git/trees', 'POST', {'base_tree': base['tree']['sha'],
               'tree': [{'path': path, 'mode': '100644', 'type': 'blob',
                         'content': json.dumps(proposal, indent=2) + '\n'}]})
    commit = api(f'repos/{REPOSITORY}/git/commits', 'POST',
                 {'message': 'review: maintainer decision ' + canonical_hash(proposal)[:12], 'tree': tree['sha'], 'parents': [main]})
    api(f'repos/{REPOSITORY}/git/refs', 'POST', {'ref': 'refs/heads/' + branch, 'sha': commit['sha']})


def cutover_scope(config, head, main):
    """A recovered cutover branch may change only the fixed regular policy file."""
    path = 'automation/security/image-policy.json'
    if not isinstance(head, str) or not re.fullmatch(r'[0-9a-f]{40}', head):
        raise ValueError('Cutover branch lacks immutable head identity')
    comparison = api(f'repos/{REPOSITORY}/compare/{main}...{head}')
    files = comparison.get('files') if isinstance(comparison, dict) else None
    total = comparison.get('total_commits') if isinstance(comparison, dict) else None
    if (not isinstance(files, list) or len(files) != 1 or not isinstance(files[0], dict) or files[0].get('filename') != path
            or files[0].get('status') != 'modified' or files[0].get('previous_filename')
            or type(total) is not int or not 1 <= total <= 100
            or not isinstance(comparison.get('commits'), list) or len(comparison['commits']) != total):
        raise ValueError('Cutover branch must contain only the fixed policy change with complete comparison evidence')
    tree = api(f'repos/{REPOSITORY}/git/trees/{head}?recursive=1')
    if not isinstance(tree, dict) or tree.get('truncated') is not False or not isinstance(tree.get('tree'), list):
        raise ValueError('Cutover branch requires a complete Git tree')
    matching = [entry for entry in tree['tree'] if isinstance(entry, dict) and entry.get('path') == path]
    if len(matching) != 1 or matching[0].get('type') != 'blob' or matching[0].get('mode') != '100644':
        raise ValueError('Cutover policy must be one regular nonexecutable Git file')
    if canonical_hash(authority.document_at(api, REPOSITORY, path, head)) != canonical_hash(config):
        raise ValueError('Cutover branch policy differs from exact generated native-health configuration')


def propose_cutover(run_id, directory):
    """Create only a human-reviewable policy activation PR after both images are covered."""
    trusted_context()
    require_live_authority_rule()
    bot = os.environ.get('FINITE_REVIEW_BOT_LOGIN')
    authority.validate_context(REPOSITORY, bot)
    if type(run_id) is not int or run_id < 1:
        raise ValueError('Cutover requires a positive trusted producer run')
    path = 'automation/security/image-policy.json'
    source = load_json(ROOT / path)
    policy = module('cutover_native_policy', ROOT / 'scripts/bluebuild/security-policy.py')
    config = native_observation_policy(policy, ROOT / path)
    if source.get('mode') == policy.DECISION_MODE:
        return {'status': 'already-active', 'policyChanged': False}
    collect(run_id, Path(directory))
    def require_covered():
        admissions = current_admission(directory)
        if set(admissions) != set(PROFILES) or any(admissions[p].get('status') != 'covered' for p in PROFILES):
            raise ValueError('Cutover requires current healthy scans and live human-covered admission for both profiles')
    require_covered()
    main = api(f'repos/{REPOSITORY}/git/ref/heads/main')['object']['sha']
    if canonical_hash(authority.document_at(api, REPOSITORY, path, main)) != canonical_hash(source):
        raise ValueError('Current main policy changed; reassess cutover from a fresh trusted checkout')
    branch = 'automation/maintainer-policy-cutover-' + canonical_hash(config)
    pulls = collection(f'repos/{REPOSITORY}/pulls?state=all&head=closure-labs:{branch}')
    from release_set import GitHubClient
    existing = GitHubClient(REPOSITORY).api('git/ref/heads/' + branch, missing=True)
    head = existing.get('object', {}).get('sha') if existing is not None else None
    if existing is not None:
        cutover_scope(config, head, main)
    if pulls:
        if len(pulls) != 1:
            raise ValueError('Cutover branch has ambiguous pull request provenance')
        pull = api(f'repos/{REPOSITORY}/pulls/{pulls[0]["number"]}')
        files = collection(f'repos/{REPOSITORY}/pulls/{pull["number"]}/files')
        if (pull.get('state') != 'open' or pull.get('user', {}).get('type') != 'Bot'
                or pull['user'].get('login') != bot or pull.get('base', {}).get('ref') != 'main'
                or pull.get('base', {}).get('repo', {}).get('full_name') != REPOSITORY
                or pull.get('head', {}).get('repo', {}).get('full_name') != REPOSITORY
                or pull.get('head', {}).get('sha') != head or existing is None
                or pull.get('changed_files') != 1 or len(files) != 1 or not isinstance(files[0], dict) or files[0].get('filename') != path
                or files[0].get('status') != 'modified' or files[0].get('previous_filename')):
            raise ValueError('Existing cutover PR differs from the exact bot-authored single-policy proposal')
        require_covered()
    else:
        # Inventory and live human authority may change while inspecting branch/PR
        # state. Recheck immediately before the first repository mutation.
        require_covered()
        if existing is None:
            base = api(f'repos/{REPOSITORY}/git/commits/{main}')
            tree = api(f'repos/{REPOSITORY}/git/trees', 'POST', {'base_tree': base['tree']['sha'],
                       'tree': [{'path': path, 'mode': '100644', 'type': 'blob',
                                 'content': json.dumps(config, indent=2) + '\n'}]})
            commit = api(f'repos/{REPOSITORY}/git/commits', 'POST',
                         {'message': 'security: propose human decision policy activation', 'tree': tree['sha'], 'parents': [main]})
            head = commit['sha']
            api(f'repos/{REPOSITORY}/git/refs', 'POST', {'ref': 'refs/heads/' + branch, 'sha': head})
        pull = api(f'repos/{REPOSITORY}/pulls', 'POST', {
            'title': 'Activate maintainer security decisions', 'head': branch, 'base': 'main', 'draft': True,
            'body': 'Both profiles have authenticated, current native scans covered by existing human decisions. '
                    'Producer: https://github.com/' + REPOSITORY + '/actions/runs/' + str(run_id) + '\n\n'
                    'This PR changes only the image policy to native-health fields and maintainer-decision mode. '
                    'A current human member of closure-labs/super-admins with maintain/admin access must approve this exact PR head. '
                    'This proposal grants no approval and does not remove release environment reviewers.'})
        if (pull.get('user', {}).get('type') != 'Bot' or pull['user'].get('login') != bot
                or pull.get('head', {}).get('sha') != head
                or pull.get('head', {}).get('repo', {}).get('full_name') != REPOSITORY
                or pull.get('base', {}).get('ref') != 'main'
                or pull.get('base', {}).get('repo', {}).get('full_name') != REPOSITORY):
            raise ValueError('Cutover proposal was not authored by the configured App at the expected repository head')
    if pull.get('draft'):
        subprocess.run(['gh', 'pr', 'ready', str(pull['number']), '--repo', REPOSITORY], check=True, timeout=60)
    subprocess.run(['gh', 'pr', 'merge', str(pull['number']), '--auto', '--merge', '--match-head-commit', head, '--repo', REPOSITORY], check=True, timeout=60)
    return {'status': 'pending-review', 'pullRequest': pull['html_url'], 'policyChanged': False,
            'authorizesPublication': False, 'profiles': list(PROFILES)}

def propose(proposal, packet_directory=None, *, admission=None):
    trusted_context()
    require_live_authority_rule()
    bot = os.environ.get('FINITE_REVIEW_BOT_LOGIN')
    authority.validate_context(REPOSITORY, bot)
    path = authority.proposal_path(proposal)
    if proposal['kind'] != 'release-set':
        validate_proposal_packet(proposal)
    else:
        validate_proposal_packet(proposal)
        # Durable product bytes are separate from the immutable approval identity.
        if packet_directory is None:
            raise ValueError('Release proposal requires durable product evidence')
        origin = {'repository': REPOSITORY, 'workflow': 'release-set.yml',
                  'runId': int(os.environ['GITHUB_RUN_ID']),
                  'runAttempt': int(os.environ['GITHUB_RUN_ATTEMPT']), 'headSha': os.environ['GITHUB_SHA'], 'artifacts': []}
        import release_artifact
        origin['transport'] = release_artifact.MANIFEST_FORMAT
        original = release_artifact.bound_artifact(REPOSITORY, origin['runId'], origin['runAttempt'],
                                                    origin['headSha'], collection, prefix=release_artifact.MANIFEST_PREFIX)
        files = release_artifact.read_manifest(original, origin)
        origin['artifacts'] = [{key: original[key] for key in ('id', 'name', 'digest')}]
        reference = decision_packets.push(packet_directory, origin)
        if reference['sha256'] != canonical_hash({'schema': 1, 'producer': origin, 'files': files}):
            raise ValueError('Persisted release products differ from the native qualified manifest')
    identity = canonical_hash(proposal)
    branch = 'automation/decision-' + identity
    existing = collection(f'repos/{REPOSITORY}/pulls?state=all&head=closure-labs:{branch}')
    if existing:
        if len(existing) != 1 or existing[0].get('user', {}).get('login') != bot:
            raise ValueError('Decision branch has unexpected PR provenance')
        return existing[0]['html_url']
    body = summary(proposal, admission)
    if proposal['kind'] == 'release-set':
        body += release_scan_summary(packet_directory)
        body += '\n\nInitial durable product packet: `' + reference['reference'] + '`\n'
    if len(body) > 60000:
        raise ValueError('Decision review summary exceeds GitHub body bound')
    proposal_branch(proposal, path, branch)
    pull = api(f'repos/{REPOSITORY}/pulls', 'POST', {'title': 'Review ' + proposal['kind'] + ' ' + identity[:12],
               'head': branch, 'base': 'main', 'draft': True, 'body': body})
    if pull.get('user', {}).get('login') != bot or pull.get('user', {}).get('type') != 'Bot':
        raise ValueError('Decision PR was not authored by configured App')
    subprocess.run(['gh', 'pr', 'ready', str(pull['number']), '--repo', REPOSITORY], check=True, timeout=60)
    # Required App-origin check holds the queue until an eligible human approves.
    subprocess.run(['gh', 'pr', 'merge', str(pull['number']), '--auto', '--merge', '--repo', REPOSITORY], check=True, timeout=60)
    return pull['html_url']
