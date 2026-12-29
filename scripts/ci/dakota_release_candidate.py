"""Verify and stage the reviewed Finite installer without granting publication authority."""
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import shutil
import ssl
import subprocess
import tempfile
from time import monotonic
from urllib.parse import quote
import zipfile

import archive_read
import dakota_provider_evidence as providers
from decision_packets import decode_json

REPOSITORY = 'closure-labs/finite'
REPOSITORY_ID = 1293375784
ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = '.github/workflows/dakota-pilot.yml'
WORKFLOW_ID = 447967996
BRANCH = r'fix/dakota-qualification/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*'
ISO = 'finite.iso'
FINITE_IMAGE = 'ghcr.io/closure-labs/finite'
PART_SIZE = 1900 * 1024**2
MAX_PILOT = providers.MAX_PILOT
MAX_KIT = providers.MAX_KIT
MAX_EVIDENCE = providers.MAX_EVIDENCE
SHA = r'[0-9a-f]{64}'
COMMIT = r'[0-9a-f]{40}'
DIGEST = 'sha256:' + SHA
VERITY = r'[0-9a-f]{128}'
UUID = providers.UUID
PHASES = providers.PHASES
INPUT_ROOTS = ('.github/actions/setup-nix/', '.github/actions/setup-cosign/', '.github/actions/setup-vm-tools/',
               '.tack/', 'experiments/dakota-foundation/', 'files/dakota/', 'lib/', 'patches/nix/',
               'scripts/dakota/', 'scripts/native-installer/', 'sources/', 'tests/dakota/')
INPUTS = {WORKFLOW, 'scripts/ci/dakota_provider_evidence.py',
          'scripts/ci/dakota_security.py', 'scripts/ci/dakota_triage.py',
          'tests/integration/gnome-flatpak.sh', 'tests/integration/gnome-flatpak-frame.py',
          'tests/integration/gnome-homebrew.sh',
          'tests/nix/completed-resume-416.py', 'tests/nix/community-resume-416.py',
          'files/system/usr/share/finite/secure-boot/finite-boot.pem', 'files/system/usr/share/finite/finite-logo.png',
          'flake.nix', 'flake.lock', 'devenv.lock', 'secretspec.toml',
          *('scripts/bluebuild/' + name for name in ('seal-native.py', 'dakota_uki.py', 'native_oci.py',
                                                     'verify-native-oci.py', 'check-native-nix-nars.py')),
          *('scripts/ci/' + name for name in ('cache-sqlite.py', 'github_retry.py',
                                              'nix-cache.py', 'nix-resources.py', 'nix_observation.py', 'vm_tools.py'))}
NON_PRODUCER_LIB = {'lib/bluebuild-checks.nix', 'lib/check-sources.nix'}
PILOT_METADATA = {'inputs.json', 'integrity.json', 'iso/dakota-live.json', 'iso/dakota-live.repart.json',
                  'iso/iso-integrity.json', 'pilot.cer', 'pilot.pem'}
MAX_METADATA = len(PILOT_METADATA) * MAX_EVIDENCE
EVIDENCE_FILES = {'dakota-iso-qualification.json', 'inputs.json', 'iso-update-integrity.json', 'prepared-inputs.json'}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def matches(pattern, value):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def stamp(value):
    require(matches(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ', value), 'Invalid GitHub evidence timestamp')
    return datetime.fromisoformat(value)


def repository(value):
    return isinstance(value, dict) and value.get('id') == REPOSITORY_ID and value.get('full_name') == REPOSITORY


def inventory(client, path, field):
    response = client.api(path + ('&' if '?' in path else '?') + 'per_page=100')
    items = response.get(field)
    require(isinstance(items, list) and len(items) == response.get('total_count') and len(items) <= 100
            and all(isinstance(item, dict) for item in items), 'Incomplete Dakota GitHub ' + field + ' inventory')
    return items


def selected(items, predicate, label):
    matches_ = [item for item in items if predicate(item)]
    require(len(matches_) == 1, 'Missing or ambiguous Dakota ' + label)
    return matches_[0]


def verify_native_run(run, run_id, attempt, workflow, event, revision, branch):
    require(run.get('id') == run_id and run.get('run_attempt') == attempt
            and run.get('path') == workflow and run.get('event') == event
            and run.get('head_sha') == revision and run.get('head_branch') == branch
            and repository(run.get('repository')) and repository(run.get('head_repository'))
            and run.get('status') == 'completed' and run.get('conclusion') == 'success',
            'Dakota evidence did not come from the exact successful same-repository workflow attempt')


def native_job(jobs, name, run, attempt, revision):
    job = selected(jobs, lambda item: item.get('name') == name, 'job ' + name)
    require(type(job.get('id')) is int and job['id'] > 0 and job.get('head_sha') == revision and job.get('run_id') == run
            and job.get('run_attempt') == attempt and job.get('status') == 'completed'
            and job.get('conclusion') == 'success' and any(label in job.get('labels', []) for label in
                                                          ('ubuntu-24.04', 'ubuntu-latest')),
            'Dakota job did not succeed in the required native attempt: ' + name)
    require(stamp(job.get('started_at')) <= stamp(job.get('completed_at')), 'Dakota job time order differs')
    return job


def step_window(job, name):
    step = selected(job.get('steps', []), lambda item: item.get('name') == name, 'step ' + name)
    start, finish = stamp(step.get('started_at')), stamp(step.get('completed_at'))
    require(step.get('conclusion') == 'success' and step.get('status') == 'completed'
            and stamp(job.get('started_at')) <= start <= finish <= stamp(job.get('completed_at')),
            'Dakota native step did not complete successfully: ' + name)
    return start, finish


def native_artifact(artifacts, origin, name, window, limit):
    artifact = selected(artifacts, lambda item: item.get('name') == name, 'artifact ' + name)
    native = artifact.get('workflow_run') or {}
    created = stamp(artifact.get('created_at'))
    require(type(artifact.get('id')) is int and artifact['id'] > 0 and artifact.get('expired') is False
            and type(artifact.get('size_in_bytes')) is int and 0 < artifact['size_in_bytes'] <= limit
            and matches(DIGEST, artifact.get('digest')) and window[0] <= created <= window[1]
            and stamp(artifact.get('expires_at')) > datetime.now(timezone.utc)
            and native.get('id') == origin.run and native.get('head_sha') == origin.revision
            and native.get('head_branch') == origin.branch and native.get('repository_id') == REPOSITORY_ID
            and native.get('head_repository_id') == REPOSITORY_ID,
            'Dakota artifact differs from the exact successful native upload: ' + name)
    return artifact


def checkout_tree(client, commit):
    tree = commit.get('tree', {}).get('sha')
    require(matches(COMMIT, tree), 'Dakota commit lacks an exact Git tree')
    response = client.api('git/trees/' + tree + '?recursive=1')
    entries = response.get('tree')
    require(response.get('sha') == tree and response.get('truncated') is False and isinstance(entries, list)
            and len(entries) <= 10000, 'Incomplete Git tree prevents checking Dakota input equality')
    paths = {}
    for entry in entries:
        name = entry.get('path')
        require(isinstance(name, str), 'Invalid path in Dakota Git tree')
        if name in INPUTS or (name.startswith(INPUT_ROOTS) and name not in NON_PRODUCER_LIB):
            if entry.get('type') == 'tree':
                continue
            require(name not in paths and entry.get('type') == 'blob' and matches(COMMIT, entry.get('sha')),
                    'Invalid or duplicate Dakota input Git entry')
            paths[name] = entry['mode'], entry['sha']
    return paths


@dataclass(frozen=True)
class Origin:
    run: int
    attempt: int
    pull_request: int
    revision: str
    branch: str
    merge: str


def require_ancestor(client, ancestor, descendant, message):
    comparison = client.api(f'compare/{ancestor}...{descendant}')
    require(comparison.get('merge_base_commit', {}).get('sha') == ancestor
            and comparison.get('status') == 'ahead', message)


def verify_merge_authority(client, merge, merged):
    # Unrelated workflows can push a merge commit past GitHub's 100-check
    # page limit. Require the complete inventory for the exact app and name.
    name, app_id = 'Maintainer decision authority', 5384448
    path = f'commits/{merge}/check-runs?check_name={quote(name)}&app_id={app_id}&filter=latest'
    checks = inventory(client, path, 'check_runs')
    selected(checks, lambda check: check.get('name') == name
             and check.get('head_sha') == merge and check.get('conclusion') == 'success'
             and check.get('status') == 'completed' and check.get('app', {}).get('slug') == 'cl-decider'
             and check.get('app', {}).get('id') == app_id
             and check.get('output', {}).get('summary') == 'Eligible human approval verified for governed changes.'
             and stamp(check.get('completed_at')) <= merged,
             'successful maintainer authority check for the exact merged commit')


def protected_tip(client):
    protected = client.api('branches/main')
    current_sha = protected.get('commit', {}).get('sha')
    require(protected.get('name') == 'main' and protected.get('protected') is True
            and matches(COMMIT, current_sha), 'Dakota publication requires a protected main revision')
    return current_sha


def verify_merge(client, origin, pull, main_sha):
    merged = stamp(pull.get('merged_at'))
    reviews = client.api(f'pulls/{origin.pull_request}/reviews?per_page=100')
    require(isinstance(reviews, list) and len(reviews) < 100 and any(
        review.get('state') in ('COMMENTED', 'APPROVED') and review.get('commit_id') == origin.revision
        and review.get('body', '').strip() == '/decider approve ' + origin.revision
        and stamp(review.get('submitted_at')) <= merged for review in reviews),
        'Exact Dakota qualification review is missing')
    verify_merge_authority(client, origin.merge, merged)
    landing = client.api('git/commits/' + origin.merge)
    parents = [item.get('sha') for item in landing.get('parents', [])]
    require(landing.get('sha') == origin.merge and len(parents) == 2 and matches(COMMIT, parents[0])
            and parents[1] == origin.revision,
            'Dakota landed commit does not contain the exact reviewed branch as a merge parent')
    queue_branch = f'gh-readonly-queue/main/pr-{origin.pull_request}-{parents[0]}'
    runs = inventory(client, f'actions/workflows/build.yml/runs?event=merge_group&head_sha={origin.merge}', 'workflow_runs')
    row = selected(runs, lambda item: item.get('head_branch') == queue_branch and item.get('conclusion') == 'success',
                   'successful native merge queue run')
    merge_run, merge_attempt = row.get('id'), row.get('run_attempt')
    require(type(merge_run) is int and merge_run > 0 and type(merge_attempt) is int and merge_attempt > 0,
            'Dakota merge queue run identity is invalid')
    path = f'actions/runs/{merge_run}/attempts/{merge_attempt}'
    run = client.api(path)
    verify_native_run(run, merge_run, merge_attempt, '.github/workflows/build.yml', 'merge_group', origin.merge, queue_branch)
    require(run.get('workflow_id') == 309269603 and stamp(run.get('updated_at')) <= merged,
            'Dakota merge-group workflow identity or completion time differs')
    jobs = inventory(client, path + '/jobs', 'jobs')
    for name in ('CI gate', 'Nix and runtime contracts'):
        job = native_job(jobs, name, merge_run, merge_attempt, origin.merge)
        require(stamp(job['completed_at']) <= merged, 'Dakota merge-group gate completed after the merge')

    current_sha = protected_tip(client)
    if main_sha != current_sha:
        # A failed job can resume on its original workflow SHA even after an
        # unrelated merge. Require that SHA and the same inputs on live main.
        require_ancestor(client, main_sha, current_sha,
                         'Dakota publisher checkout is not an ancestor of protected main')
    main = landing
    if main_sha != origin.merge:
        require_ancestor(client, origin.merge, main_sha,
                         'The qualified Dakota merge is not an ancestor of the publisher checkout')
        main = client.api('git/commits/' + main_sha)
    reviewed = client.api('git/commits/' + origin.revision)
    current = checkout_tree(client, main)
    require(main.get('sha') == main_sha and reviewed.get('sha') == origin.revision and current
            and current == checkout_tree(client, reviewed), 'Dakota qualification inputs changed on protected main')
    if main_sha != current_sha:
        live = client.api('git/commits/' + current_sha)
        require(live.get('sha') == current_sha and current == checkout_tree(client, live),
                'Dakota qualification inputs changed since the original publisher checkout')
    pins = {}
    for name in ('dakota.json', 'native-composefs-verifier.json', 'foundation.json'):
        path = 'sources/' + name
        raw = (ROOT / path).read_bytes()
        blob = hashlib.sha1(f'blob {len(raw)}\0'.encode() + raw, usedforsecurity=False).hexdigest()
        require(current.get(path) == ('100644', blob), 'Checked-in Dakota pin differs from protected main: ' + name)
        pins[name] = object_json(raw)
    if pins['dakota.json'].get('nativeImage') == 'ghcr.io/closure-labs/finite':
        import dakota_security as security
        path = ROOT / security.POLICY
        expected = None
        if path.exists():
            raw = path.read_bytes()
            expected = '100644', hashlib.sha1(f'blob {len(raw)}\0'.encode() + raw, usedforsecurity=False).hexdigest()
        require(current.get(security.POLICY) == expected, 'Security policy differs from protected main')
    return pins, merged


def verify_producer(client, run_id, attempt, pull_request, main_sha):
    path = f'actions/runs/{run_id}/attempts/{attempt}'
    run = client.api(path)
    revision, branch = run.get('head_sha'), run.get('head_branch')
    require(matches(COMMIT, revision) and matches(BRANCH, branch), 'Dakota qualification must come from a reviewed fix branch')
    verify_native_run(run, run_id, attempt, WORKFLOW, 'push', revision, branch)
    pull = client.api(f'pulls/{pull_request}')
    head, base = pull.get('head', {}), pull.get('base', {})
    merge = pull.get('merge_commit_sha')
    require(run.get('workflow_id') == WORKFLOW_ID and pull.get('number') == pull_request
            and pull.get('state') == 'closed' and pull.get('merged') is True and matches(COMMIT, merge)
            and head.get('ref') == branch and head.get('sha') == revision and repository(head.get('repo'))
            and base.get('ref') == 'main' and repository(base.get('repo')),
            'Dakota qualification is not the exact merged same-repository PR head')
    origin = Origin(run_id, attempt, pull_request, revision, branch, merge)
    pins, merged = verify_merge(client, origin, pull, main_sha)
    require(stamp(run.get('updated_at')) <= merged, 'Dakota qualification completed after the reviewed merge')
    return (origin, pins, *verify_package(client, origin, run))


def prepared_image(client, origin, jobs, artifacts, window):
    # A package retry can reuse an earlier preparation. Stop at the most
    # recent one, even if it failed or its original ISO has expired.
    name = 'Prepare shared Nix validation inputs'
    for attempt in range(origin.attempt, 0, -1):
        if attempt != origin.attempt:
            jobs = inventory(client, f'actions/runs/{origin.run}/attempts/{attempt}/jobs', 'jobs')
        if any(row.get('name') == name for row in jobs):
            prep = native_job(jobs, name, origin.run, attempt, origin.revision)
            metadata = step_window(prep, 'Retain prepared Dakota validation inputs')
            image = step_window(prep, 'Retain the prepared Dakota ISO')
            checked = step_window(prep, 'Check the raw upload against the sealed image')
            require(window[0] <= stamp(prep['started_at']) and metadata[1] <= image[0] and image[1] <= checked[0]
                    and stamp(prep['completed_at']) <= window[1], 'Dakota prepared ISO upload timing differs')
            return native_artifact(artifacts, origin, f'finite-{origin.run}-{attempt}.iso', image, MAX_PILOT)
    raise ValueError('Missing Dakota preparation for the packaged ISO')


def verify_package(client, origin, run):
    """Check successful packaging and all required uploads without downloading the ISO."""
    run_id, attempt, revision = origin.run, origin.attempt, origin.revision
    path = f'actions/runs/{run_id}/attempts/{attempt}'
    jobs = inventory(client, path + '/jobs', 'jobs')
    package = native_job(jobs, 'Package the qualified Nix providers', run_id, attempt, revision)
    restored = step_window(package, "Download the current workflow run's prepared inputs")
    receipts = step_window(package, 'Download provider receipts from this run')
    qualified = step_window(package, 'Bind the four provider receipts to the prepared kit')
    evidence = step_window(package, 'Retain qualification evidence')
    pilot = step_window(package, 'Retain the installer metadata')
    verified = step_window(package, 'Verify and link the complete qualified ISO')
    window = stamp(run.get('created_at')), stamp(package['started_at'])
    require(window[0] <= window[1] <= restored[0] <= restored[1] <= receipts[0] <= receipts[1]
            <= qualified[0] <= qualified[1] <= evidence[0] <= evidence[1] <= pilot[0] <= pilot[1]
            <= verified[0] <= verified[1] <= stamp(run.get('updated_at')),
            'Dakota upload and successful qualification order differs')
    artifacts = inventory(client, f'actions/runs/{run_id}/artifacts', 'artifacts')
    return ((window, artifacts),
            native_artifact(artifacts, origin, f'finite-physical-pilot-{run_id}-{attempt}', pilot, MAX_METADATA),
            native_artifact(artifacts, origin, f'finite-qualification-{run_id}-{attempt}', evidence, MAX_EVIDENCE),
            prepared_image(client, origin, jobs, artifacts, window))


def verify_qualifiers(client, origin, context, prep_attempt, qualification, *, security_inputs=None):
    """Recheck every successful producer independently of the packaging job."""
    window, artifacts = context
    attempts = {}

    def jobs(attempt):
        if attempt not in attempts:
            path = f'actions/runs/{origin.run}/attempts/{attempt}/jobs'
            attempts[attempt] = inventory(client, path, 'jobs')
        return attempts[attempt]

    def job(name, attempt):
        return native_job(jobs(attempt), name, origin.run, attempt, origin.revision)

    prep = job('Prepare shared Nix validation inputs', prep_attempt)
    prepared = step_window(prep, 'Retain prepared Dakota validation inputs')
    require(window[0] <= stamp(prep['started_at']) <= prepared[0], 'Dakota preparation timing differs')
    ready = stamp(prep['completed_at'])
    if security_inputs is not None:
        import dakota_security as security
        pin, foundation, policy = security_inputs
        if policy is None:
            # Reproduce eligibility at merge. A fresh signed rescan is required
            # separately at activation after public verification.
            now = stamp(client.api(f'pulls/{origin.pull_request}')['merged_at'])
            policy = security.local_policy()
        else:
            now = datetime.now(timezone.utc)
        security.verify_upload(prep, artifacts, origin, prep_attempt, pin, foundation, policy, now)

    # The clean trial emits no provider receipt. A partial retry may reuse it,
    # but never skip a newer failure or reach behind the current preparation.
    name = 'Qualify the upstream installer on a clean Dakota UKI'
    for attempt in range(origin.attempt, prep_attempt - 1, -1):
        if any(row.get('name') == name for row in jobs(attempt)):
            installer = job(name, attempt)
            break
    else:
        raise ValueError('Missing upstream installer trial for the current Dakota preparation')
    restored = step_window(installer, "Download the current workflow run's prepared inputs")
    checked = step_window(installer, 'Verify the embedded Nix kit')
    trial = step_window(installer, 'Exercise the upstream installer on a clean Dakota UKI')
    require(ready <= stamp(installer['started_at']) <= restored[0] <= restored[1] <= checked[0] <= checked[1]
            <= trial[0] <= trial[1] <= stamp(installer['completed_at']) <= window[1],
            'Upstream installer trial timing differs')

    for provider, targets in qualification['providers'].items():
        for target, receipt in targets.items():
            attempt = int(receipt['runAttempt'])
            if target == 'stock':
                vm = job(f'Qualify stock Dakota with {provider} Nix', attempt)
                qualified = step_window(vm, 'Qualify stock Dakota and post-install Nix')
                upload = step_window(vm, 'Retain stock qualification evidence')
            else:
                vm = job(f'Qualify the Foundation UKI with {provider} Nix', attempt)
                qualified = step_window(vm, 'Boot and qualify the selected UKI provider')
                upload = step_window(vm, 'Retain UKI qualification evidence')
            restored = step_window(vm, "Download the current workflow run's prepared inputs")
            require(ready <= stamp(vm['started_at']) <= restored[0] <= restored[1] <= qualified[0]
                    <= qualified[1] <= upload[0] <= upload[1] <= window[1], 'Dakota provider evidence timing differs')
            name = f'finite-{target}-{provider}-{origin.run}-{attempt}'
            artifact = native_artifact(artifacts, origin, name, upload, MAX_EVIDENCE)
            filename = f'{target}-qualification.json'
            with archive(artifact, MAX_EVIDENCE, 120, {filename}) as bundle:
                original = object_json(small(bundle, filename))
            require(json.dumps(original, sort_keys=True, allow_nan=False) == json.dumps(receipt, sort_keys=True, allow_nan=False),
                    'Dakota provider receipt differs from the successful native upload')


def object_json(raw):
    value = decode_json(raw)
    require(isinstance(value, dict), 'Dakota receipt must be a JSON object')
    return value


@contextmanager
def archive(artifact, limit, seconds, expected, *, environment=None):
    try:
        with (archive_read.single_archive_reader(artifact, REPOSITORY, max_bytes=limit, timeout=seconds,
                                                 environment=environment) as raw,
              zipfile.ZipFile(raw) as zipped):
            files = dict(archive_read.members(zipped, max_files=len(expected), max_bytes=limit))
            require(files.keys() == expected and all(entry.file_size for entry in files.values()),
                    'Dakota Actions archive member list differs from its native contract')
            yield zipped, files
    except (OSError, subprocess.SubprocessError, zipfile.BadZipFile):
        raise ValueError(f'Could not authenticate or stage Dakota Actions artifact {artifact["id"]}') from None


def small(archive_, name):
    zipped, files = archive_
    entry = files[name]
    require(entry.file_size <= MAX_EVIDENCE, 'Dakota metadata is too large: ' + name)
    return b''.join(archive_read.chunks(zipped, entry))


def descriptor(raw):
    return {'bytes': len(raw), 'sha256': hashlib.sha256(raw).hexdigest()}


def exact_checkpoint(evidence, pin, origin):
    inputs = object_json(evidence['inputs.json'])
    checkpoint = object_json(evidence['prepared-inputs.json'])
    preparation = inputs.get('runAttempt')
    require(matches(r'[1-9][0-9]{0,2}', preparation) and int(preparation) <= origin.attempt,
            'Dakota evidence identifies an invalid preparation attempt')
    want = {'schema': 1, 'sourceRevision': origin.revision, 'runId': str(origin.run), 'runAttempt': preparation,
            'baseManifest': pin['nativeDigest'], 'updateManifest': pin['update']['nativeDigest']}
    facts = {'kind': 'finite-dakota-prepared-inputs', 'repository': REPOSITORY, 'validationOnly': True, **want}
    files = checkpoint.pop('files', None)
    expected = {'pilot/' + name for name in PILOT_METADATA | {'iso/dakota-live.iso'}}
    expected |= {'update.oci.tar', 'iso-update-integrity.json', 'nix-provisioning.tar.gz'}
    if pin['nativeImage'] == FINITE_IMAGE:
        expected.add('base.oci.tar')
    require(inputs == want and checkpoint == facts and checkpoint['validationOnly'] is True
            and isinstance(files, dict) and files.keys() == expected
            and all(isinstance(item, dict) and item.keys() == {'bytes', 'sha256'}
                    and type(item['bytes']) is int and 0 < item['bytes'] <= MAX_PILOT
                    and matches(SHA, item['sha256']) for item in files.values())
            and files['nix-provisioning.tar.gz']['bytes'] <= MAX_KIT
            and files['iso-update-integrity.json'] == descriptor(evidence['iso-update-integrity.json']),
            'Dakota preparation evidence does not bind the exact verified inputs')
    return files, int(preparation)


def exact_type1(receipt, pin, importer, variant):
    source = pin if variant == 'base' else pin['update']
    hashes = receipt.get('bootFiles')
    require(isinstance(hashes, dict) and len(hashes) == 3 and all(matches(SHA, v) for v in hashes.values()),
            'Dakota Type #1 boot file inventory differs')
    kernel = selected(hashes, lambda path: matches(r'usr/lib/modules/[A-Za-z0-9_.+-]+/vmlinuz', path),
                      variant + ' boot kernel')
    require(set(hashes) == {kernel, kernel.removesuffix('vmlinuz') + 'initramfs.img',
                            'usr/lib/systemd/boot/efi/systemd-bootx64.efi.signed'}
            and receipt.get('schema') == 1 and receipt.get('variant') == variant
            and ('kernelRelease' not in source or kernel == f"usr/lib/modules/{source['kernelRelease']}/vmlinuz")
            and hashes[kernel.removesuffix('vmlinuz') + 'initramfs.img'] == source['nativeInitrdSha256']
            and source['nativeInitrdSha256'] != source['vendorInitrdSha256']
            and receipt.get('bootType') == 'Bls' and receipt.get('image') == pin['nativeImage']
            and pin['nativeImage'] in ('ghcr.io/closure-labs/finite-gnome', FINITE_IMAGE)
            and receipt.get('vendorManifestDigest') == source['digest']
            and receipt.get('manifestDigest') == source['nativeDigest'] != source['digest'] and receipt.get('release') == source['release']
            and receipt.get('sourceRevision') == source['revision']
            and receipt.get('workflowRevision') == source.get('workflowRevision', source['revision'])
            and receipt.get('certificateDerSha256') == pin['bootCertificateDerSha256']
            and matches(VERITY, receipt.get('bootableRootDigest')) and matches(SHA, receipt.get('archiveSha256'))
            and receipt.get('importerBinarySha256') == importer['bootcSha256']
            and receipt.get('importerVersion') == importer['bootcVersion'],
            'Dakota Type #1 integrity receipt differs from the checked-in source or boot importer')
    return {'kernelSha256': hashes[kernel], 'initrdSha256': hashes[kernel.removesuffix('vmlinuz') + 'initramfs.img'],
            'loaderSha256': hashes['usr/lib/systemd/boot/efi/systemd-bootx64.efi.signed'],
            'certificateDerSha256': pin['bootCertificateDerSha256']}


def exact_boots(qualification, iso_sha, base, update, expected_file_hashes, provider, payload_sha, revision):
    finite = base.get('image') == FINITE_IMAGE
    schema = providers.FORWARD_SCHEMA if finite else providers.STOCK_SCHEMA
    providers.validate_stock(qualification, provider, iso_sha, payload_sha, revision, schema=schema)
    tests = qualification['bootTests']
    disk = None
    witness = None
    for phase in PHASES + (providers.FORWARD_PHASES if finite else ()):
        boot = tests[phase]
        source = update if phase in providers.PRIOR_PHASES else base
        identity = boot.get('espPartUUID'), boot.get('luksUUID')
        tpm = phase != 'recovery'
        nix = boot.get('nix')
        files = boot.get('bootFiles')
        require(set(boot) == {'schema', 'phase', 'bootID', 'secureBoot', 'shimValidated', 'mokEnrolled',
                              'espPartUUID', 'luksUUID', 'tpmPresent', 'tpmTokenVerified', 'bootFiles', 'bootType',
                              'bootloader', 'missingVerityAllowed', 'rootVerity', 'manifestDigest', 'tpmToken',
                              'tpmKeyslot', 'tpmPCRs', 'recoveryKeyslot', 'stagedManifestDigest',
                              'stagedRootVerity', 'rollbackRootVerity', 'rollbackQueued', 'nix'}
                and boot['schema'] == 1 and boot['phase'] == phase
                and all(matches(UUID, value) for value in identity) and (disk is None or identity == disk)
                and boot['bootType'] == 'Bls' and boot['bootloader'] == 'systemd'
                and boot['missingVerityAllowed'] is False and all(boot[field] is True for field in
                                                                 ('secureBoot', 'shimValidated', 'mokEnrolled'))
                and boot['manifestDigest'] == source['manifestDigest'] and boot['rootVerity'] == source['bootableRootDigest']
                and boot['tpmPresent'] is tpm and boot['tpmTokenVerified'] is tpm and boot['tpmPCRs'] == [7]
                and all(matches(r'[0-9]+', boot[field]) for field in ('tpmToken', 'tpmKeyslot', 'recoveryKeyslot'))
                and boot['tpmKeyslot'] != boot['recoveryKeyslot'], 'Dakota boot integrity or disk identity differs: ' + phase)
        want = expected_file_hashes[phase in providers.PRIOR_PHASES]
        require(isinstance(files, dict) and files.keys() == want.keys() | {'shimPath', 'loaderPath', 'shimSha256', 'entry'}
                and all(files[key] == value for key, value in want.items()) and matches(SHA, files['shimSha256'])
                and (files['shimPath'], files['loaderPath']) in
                    {('/EFI/BOOT/BOOTX64.EFI', '/EFI/BOOT/grubx64.efi'),
                     ('/EFI/dakota/shimx64.efi', '/EFI/dakota/grubx64.efi')}
                and matches(r'bootc_[A-Za-z0-9_.+-]+\.conf', files['entry']), 'Dakota boot file identity differs: ' + phase)
        require(isinstance(nix, dict) and nix.keys() == {'ordinaryUsers', 'witness', 'daemonActive', 'nativeNixMount',
                                                        'rootReadOnly', 'privateNixMount', 'provider', 'payloadSha256',
                                                        'foundation'}
                and type(nix['ordinaryUsers']) is int and nix['ordinaryUsers'] == 2
                and all(nix[key] is True for key in ('daemonActive', 'nativeNixMount', 'rootReadOnly', 'privateNixMount'))
                and matches(r'/nix/store/[0-9a-z]{32}-witness', nix['witness'])
                and (witness is None or nix['witness'] == witness), 'Dakota native Nix witness differs: ' + phase)
        providers.validate_transition(boot, phase, base, update)
        disk, witness = identity, nix['witness']


def exact_media(metadata, evidence, checkpoint, pins):
    require(all(checkpoint['pilot/' + name] == descriptor(raw) for name, raw in metadata.items())
            and metadata['inputs.json'] == evidence['inputs.json'],
            'Dakota physical pilot metadata changed after qualification')
    pin, importer = pins['dakota.json'], pins['native-composefs-verifier.json']
    base = object_json(metadata['integrity.json'])
    update = object_json(evidence['iso-update-integrity.json'])
    want = [exact_type1(receipt, pin, importer, variant) for receipt, variant in ((base, 'base'), (update, 'update'))]
    iso = object_json(metadata['iso/iso-integrity.json'])
    revision = pins['foundation.json'].get('rev')
    require(matches(COMMIT, revision), 'Invalid reviewed Foundation revision')
    providers.validate_foundation_media(iso, revision)
    data = object_json(metadata['iso/dakota-live.json'])
    iso_file = checkpoint['pilot/iso/dakota-live.iso']
    payload_sha = checkpoint['nix-provisioning.tar.gz']['sha256']
    require(base['manifestDigest'] != update['manifestDigest'] and base['bootableRootDigest'] != update['bootableRootDigest']
            and checkpoint['update.oci.tar']['sha256'] == update['archiveSha256']
            and (pin['nativeImage'] != FINITE_IMAGE or checkpoint['base.oci.tar']['sha256'] == base['archiveSha256'])
            and descriptor(metadata['pilot.cer'])['sha256'] == pin['bootCertificateDerSha256']
            and ssl.PEM_cert_to_DER_cert(metadata['pilot.pem'].decode('ascii')) == metadata['pilot.cer'],
            'Dakota verified update or boot certificate differs')
    upstream = iso.get('upstream', {})
    require(iso.get('schema') == 1 and iso.get('kind') == 'dakota-type1-live' and iso.get('bootType') == 'Bls'
            and iso.get('validationOnly') is True and iso.get('imageOrigin') == pin['nativeImage'] + '@' + pin['nativeDigest']
            and iso.get('manifestDigest') == pin['nativeDigest'] and iso.get('sourceRevision') == pin['revision']
            and iso.get('bootableRootDigest') == base['bootableRootDigest'] and iso.get('archiveSha256') == base['archiveSha256']
            and iso.get('certificateDerSha256') == pin['bootCertificateDerSha256']
            and iso.get('type1IntegritySha256') == descriptor(metadata['integrity.json'])['sha256']
            and iso.get('metadataSha256') == descriptor(metadata['iso/dakota-live.json'])['sha256']
            and iso.get('repartSha256') == descriptor(metadata['iso/dakota-live.repart.json'])['sha256']
            and iso.get('nixPayloadSha256') == payload_sha
            and iso.get('isoSha256') == iso_file['sha256'] and iso.get('isoBytes') == iso_file['bytes']
            and all(upstream.get(field) == value for field, value in
                    {'image': pin['image'], 'repository': pin['repository'], 'release': pin['release'],
                     'revision': pin['revision'], 'workflowRevision': base['workflowRevision'], 'baseDigest': pin['digest'],
                     'installerRevision': pin['installerRevision']}.items())
            and matches(r'registry\.gitlab\.com/freedesktop-sdk/infrastructure/freedesktop-sdk-docker-images/bst2@' + DIGEST,
                        upstream.get('buildStreamImage'))
            and data.get('manifest_digest') == pin['nativeDigest'] and data.get('image_reference') == iso['imageOrigin']
            and data.get('image_id') == base['bootableRootDigest'], 'Stock Dakota ISO differs from the prepared byte and pin receipts')
    qualification = object_json(evidence['dakota-iso-qualification.json'])
    for provider in providers.PROVIDERS:
        exact_boots(qualification['providers'][provider]['stock']['result'], iso_file['sha256'],
                    base, update, want, provider, payload_sha, revision)
    return iso_file


def store_iso(image, output):
    """Split the one raw Actions upload after authenticating its exact size and digest."""
    digests = {}
    # The Actions download API calls its format "zip" even for archive: false.
    # single_archive_reader checks the raw response before yielding the stream.
    with archive_read.single_archive_reader(image, REPOSITORY, max_bytes=MAX_PILOT, timeout=1800) as raw:
        remaining = image['size_in_bytes']
        while remaining:
            name = f'{ISO}.part{len(digests):02d}'
            size = min(PART_SIZE, remaining)
            remaining -= size
            digest = hashlib.sha256()
            with (output / name).open('xb') as part:
                while size:
                    data = raw.read(min(1024 * 1024, size))
                    require(data, 'Truncated qualified ISO')
                    digest.update(data)
                    part.write(data)
                    size -= len(data)
            digests[name] = digest.hexdigest()
    return digests


def verify_evidence(client, origin, context, qualification, image, pin, foundation, *, policy=None):
    """Authenticate the small receipts and their providers at queue time and publication."""
    with archive(qualification, MAX_EVIDENCE, 120, EVIDENCE_FILES) as bundle:
        evidence = {name: small(bundle, name) for name in EVIDENCE_FILES}
    checkpoint, prep_attempt = exact_checkpoint(evidence, pin, origin)
    # The single-file Actions download uses archive: false. GitHub's digest
    # must cover the same raw bytes the publisher independently streams below.
    expected = checkpoint['pilot/iso/dakota-live.iso']
    require(image.get('name') == f'finite-{origin.run}-{prep_attempt}.iso'
            and image['digest'] == 'sha256:' + expected['sha256'] and image['size_in_bytes'] == expected['bytes'],
            'Complete Dakota ISO download differs from the prepared ISO')
    combined = object_json(evidence['dakota-iso-qualification.json'])
    providers.validate(combined, object_json(evidence['prepared-inputs.json']), origin.attempt,
                       expected_revision=foundation)
    canonical = pin.get('nativeImage') == 'ghcr.io/closure-labs/finite'
    verify_qualifiers(client, origin, context, prep_attempt, combined,
                      security_inputs=(pin, foundation, policy) if canonical else None)
    return checkpoint, evidence


def current_proof(reader, publication):
    """Re-read the small Actions receipt bound by staging and recheck_draft."""
    key = publication['evidenceArtifactId']
    artifact = reader.api(f'actions/artifacts/{key}')
    require(artifact.get('id') == key and artifact.get('expired') is False
            and artifact.get('digest') == publication['evidenceArtifactDigest']
            and artifact.get('name') == f"finite-qualification-{publication['producerRun']}-{publication['producerAttempt']}",
            'Finite qualification artifact changed at promotion')
    with archive(artifact, MAX_EVIDENCE, 120, EVIDENCE_FILES, environment=reader.env) as bundle:
        return small(bundle, 'dakota-iso-qualification.json')


def published_evidence(publication, name):
    """Read a small, attested installer asset after Actions artifacts expire."""
    import dakota_installer_audit as installer
    import dakota_native_origin as origin

    require(name in ('dakota-iso-qualification.json', 'iso-integrity.json'), 'Unexpected installer evidence')
    asset = selected(publication['assets'], lambda item: item['name'] == name, name)
    require(0 < asset['size'] <= MAX_EVIDENCE, 'Invalid Finite evidence size')
    with tempfile.TemporaryDirectory() as root:
        directory = Path(root)
        public = origin.isolated_environment(directory / 'public')
        installer.download(asset, directory, public, monotonic() + 120)
        raw = (directory / name).read_bytes()
        require(descriptor(raw) == {'bytes': asset['size'], 'sha256': asset['sha256']},
                'Installer evidence differs from the signed inventory')
        return raw


def previous_proof(previous):
    raw = published_evidence(previous, 'dakota-iso-qualification.json')
    require(descriptor(raw)['sha256'] == previous['qualificationSha256'], 'Invalid prior Finite qualification asset')
    return raw


def qualified_boots(publication, raw, revision):
    require(descriptor(raw)['sha256'] == publication['qualificationSha256'],
            'Stable upgrade evidence differs from the attested qualification')
    evidence = object_json(raw)
    kit, iso = evidence.get('kitSha256'), publication['isoSha256']
    require(matches(SHA, kit) and evidence.get('isoSha256') == iso and evidence.get('schema') == 2
            and set(evidence['providers']) == set(providers.PROVIDERS), 'Missing Finite provider qualification')
    results = {}
    for provider, targets in evidence['providers'].items():
        stock = targets['stock']
        require(stock['sourceRevision'] == publication['sourceRevision']
                and stock['runId'] == str(publication['producerRun'])
                and matches(r'[1-9][0-9]{0,2}', stock['runAttempt'])
                and int(stock['runAttempt']) <= publication['producerAttempt']
                and stock['provider'] == provider and stock['kitSha256'] == kit,
                'Different producer or installation kit in stable upgrade evidence')
        providers.validate_stock(stock['result'], provider, iso, kit, revision, schema=providers.FORWARD_SCHEMA)
        boots = stock['result']['bootTests']
        require(boots['begin']['manifestDigest'] == publication['baseManifest']
                and boots['updated']['manifestDigest'] == publication['updateManifest'],
                'Forward trial used another deployment pair')
        results[provider] = boots
    return results


def verify_stable_update(reader, publication, previous):
    """Publishers must re-read the exact originating Actions evidence."""
    stable_transition(reader, publication, previous, current_proof)
    return True


def stable_transition(reader, publication, previous, read_current):
    """Require a direct hop from the authenticated live stable, or an installer-only refresh.

    The caller verifies both registry signatures and the live predecessor.
    Read both immutable source trees and bind the measured prior deployment
    in each provider's VM to what the previous release actually installed.
    """
    import dakota_published_audit as audit
    import dakota_release_transport as transport

    require(all(item['schema'] == 3 and item['nativeImage'] == FINITE_IMAGE
                and item['channel'] == 'stable' and item['compatibility'] == transport.COMPATIBILITY
                for item in (previous, publication)), 'Expected comparable Finite stable receipts')
    require_ancestor(reader, previous['qualificationMerge'], publication['qualificationMerge'],
                     'Stable predecessor is not an ancestor of this qualification')
    old, new = (audit.qualified_pin(reader, item) for item in (previous, publication))
    for path in ('sources/native-composefs-verifier.json', 'sources/dakota-uki-verifier.json'):
        before, after = (audit.qualified_source(reader, item, path) for item in (previous, publication))
        require(matches(SHA, before.get('bootcSha256')) and before.get('bootcVersion')
                and all(before[k] == after.get(k) for k in ('bootcSha256', 'bootcVersion', 'architecture')),
                'A change to bootc or its importer requires a new compatibility review')
    require(old['bootCertificateDerSha256'] == new['bootCertificateDerSha256'],
            'A change to boot trust requires a new compatibility review')
    refresh = old['nativeDigest'] == new['nativeDigest']
    if refresh:
        require({**old, 'installerRevision': new['installerRevision']} == new,
                'Installer-only refresh changed the qualified image identity')
    else:
        fields = ('release', 'digest', 'revision', 'workflowRevision', 'osVersion', 'nativeDigest',
                  'vendorInitrdSha256', 'nativeInitrdSha256', 'kernelRelease')
        require(new['update'] == {key: old[key] for key in fields if key in old}
                and new['release'] > old['release'],
                'Upgrade requires the previous stable deployment as its direct input')

    def boots(item, raw):
        foundation = audit.qualified_source(reader, item, 'sources/foundation.json')
        return qualified_boots(item, raw, foundation['rev'])

    tested = boots(publication, read_current(reader, publication))
    installed = boots(previous, previous_proof(previous))
    for provider in providers.PROVIDERS:
        prior = installed[provider]['begin']
        phases = ('begin', 'forward-boot') if refresh else ('forward-stage', 'forward-rollback')
        for phase in phases:
            observed = tested[provider][phase]
            require(observed['rootVerity'] == prior['rootVerity'] and all(
                observed['bootFiles'][key] == prior['bootFiles'][key] for key in
                ('kernelSha256', 'initrdSha256', 'loaderSha256', 'shimSha256', 'certificateDerSha256')),
                'Measured deployment differs from the previous stable for ' + provider)
    return (old, installed), (new, tested)


def verify_candidate(client, run_id, attempt, pull_request, main_sha):
    """Authenticate the producer, every receipt and the raw ISO identity without fetching the ISO."""
    require(all(type(item) is int and item > 0 for item in (run_id, attempt, pull_request))
            and attempt <= 999 and matches(COMMIT, main_sha), 'Dakota staging requires exact numeric and Git producer inputs')
    origin, pins, context, pilot, qualification, image = verify_producer(client, run_id, attempt, pull_request, main_sha)
    pin = pins['dakota.json']
    require(pin['nativeImage'] == FINITE_IMAGE, 'Only canonical Finite candidates can be published')
    checkpoint, evidence = verify_evidence(client, origin, context, qualification, image, pin, pins['foundation.json']['rev'])
    with archive(pilot, MAX_METADATA, 120, PILOT_METADATA) as bundle:
        metadata = {name: small(bundle, name) for name in PILOT_METADATA}
    qualified = evidence['dakota-iso-qualification.json']
    iso = exact_media(metadata, evidence, checkpoint, pins)
    candidate = {'nativeImage': FINITE_IMAGE,
                 'producerRun': run_id, 'producerAttempt': attempt, 'qualificationPr': pull_request,
                 'sourceRevision': origin.revision, 'qualificationMerge': origin.merge,
                 'isoSha256': iso['sha256'], 'isoSize': iso['bytes'],
                 'baseManifest': pin['nativeDigest'], 'updateManifest': pin['update']['nativeDigest'],
                 'baseRelease': pin['release'], 'pilotArtifactId': pilot['id'], 'pilotArtifactDigest': pilot['digest'],
                 'evidenceArtifactId': qualification['id'], 'evidenceArtifactDigest': qualification['digest'],
                 'qualificationSha256': descriptor(qualified)['sha256']}
    return candidate, image, {'dakota-iso-qualification.json': qualified, 'iso-integrity.json': metadata['iso/iso-integrity.json']}


def stage(client, run_id, attempt, pull_request, main_sha, output: Path) -> dict:
    """Download and split the authenticated ISO only when preparing public assets."""
    started = monotonic()
    output = output.absolute()
    require(not output.exists() and not any(path.is_symlink() for path in (output, *output.parents))
            and output.parent.is_dir(), 'Dakota staging requires a new directory below an existing regular parent')
    candidate, image, receipts = verify_candidate(client, run_id, attempt, pull_request, main_sha)
    output.mkdir(mode=0o700)
    try:
        digests = store_iso(image, output)
        for name, public in receipts.items():
            with (output / name).open('xb') as stream:
                stream.write(public)
            digests[name] = descriptor(public)['sha256']
        with (output / 'SHA256SUMS').open('x', encoding='ascii', newline='\n') as stream:
            stream.write(f'{candidate["isoSha256"]}  {ISO}\n')
            for name, sha in sorted(digests.items()):
                stream.write(f'{sha}  {name}\n')
    except BaseException:
        shutil.rmtree(output)
        raise
    print(f'Qualified media verified and staged in {monotonic() - started:.1f}s', flush=True)
    return candidate
