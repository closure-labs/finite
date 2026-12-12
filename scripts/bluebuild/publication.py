#!/usr/bin/env python3
"""Prepare isolated candidate tags and promote only a verified image digest."""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'ci'))

spec = importlib.util.spec_from_file_location('bluefin_upstream', Path(__file__).resolve().parents[1] / 'ci/bluefin-upstream.py')
upstream = importlib.util.module_from_spec(spec)
spec.loader.exec_module(upstream)
from archive_read import single_archive_reader
security_spec = importlib.util.spec_from_file_location('security_policy', Path(__file__).with_name('security-policy.py'))
security = importlib.util.module_from_spec(security_spec)
security_spec.loader.exec_module(security)
desktop_spec = importlib.util.spec_from_file_location('desktop_qualification', Path(__file__).with_name('desktop-qualification.py'))
desktop = importlib.util.module_from_spec(desktop_spec)
desktop_spec.loader.exec_module(desktop)
REPOSITORY = 'closure-labs/finite'
SHA = re.compile(r'[0-9a-f]{40}')
DIGEST = re.compile(r'sha256:[0-9a-f]{64}')


def github(path, paginated=False):
    command = ['gh', 'api']
    if paginated:
        command.extend(['--paginate', '--slurp'])
    return json.loads(subprocess.check_output(
        [*command, 'repos/' + REPOSITORY + '/' + path], text=True, timeout=120))


def native_job_layout(jobs, profile):
    names = {f'Publish ({profile}) / build / root / build', f'Publish ({profile}) / build / seal / seal'}
    return any(job.get('name') in names for job in jobs)


def origin_metadata(run, jobs, artifacts, profile, run_id, native=None):
    """Later failure/cancellation cannot erase a fully evidenced trusted build."""
    if native is None:
        native = native_job_layout(jobs, profile)
    if native and any(job.get('name') == f'Publish ({profile}) / build / build' for job in jobs):
        raise ValueError('Resume origin mixes legacy and native build job layouts')
    if (run.get('id') != int(run_id) or run.get('status') != 'completed'
            or run.get('conclusion') not in ('success', 'failure', 'cancelled')
            or run.get('event') not in ('push', 'schedule', 'workflow_dispatch')
            or run.get('head_branch') != 'main' or run.get('path') != '.github/workflows/build.yml'
            or run.get('repository', {}).get('full_name') != REPOSITORY
            or run.get('head_repository', {}).get('full_name') != REPOSITORY
            or not isinstance(run.get('head_sha'), str) or not SHA.fullmatch(run['head_sha'])
            or type(run.get('run_attempt')) is not int or run['run_attempt'] < 1):
        raise ValueError('Resume origin must be a completed trusted main Build Finite push/manual run')
    # A cancelled parent is reusable only after every required source/build job
    # and named build step below succeeded at this exact revision and attempt.
    # This authorizes fresh qualification, never release or promotion by itself.
    image_job = f'Publish ({profile}) / build / root / build' if native else f'Publish ({profile}) / build / build'
    seal_job = f'Publish ({profile}) / build / seal / seal'
    required = ('Select checks', 'Documentation checks', 'Nix and runtime contracts', image_job)
    if native:
        required += (seal_job,)
    selected = {}
    for name in required:
        matches = [job for job in jobs if job.get('name') == name]
        if len(matches) != 1:
            raise ValueError('Resume origin is missing a unique required job: ' + name)
        job = matches[0]
        if (job.get('status') != 'completed' or job.get('conclusion') != 'success'
                or job.get('head_sha') != run['head_sha'] or job.get('run_id') != run['id']
                or job.get('run_attempt') != run['run_attempt']):
            raise ValueError('Resume origin required job did not succeed at the selected attempt: ' + name)
        selected[name] = job
    for name in ('Prepare candidate publication', 'Build with BlueBuild', 'Verify assembled image', 'Save build evidence'):
        steps = [step for step in selected[image_job].get('steps', []) if step.get('name') == name]
        if len(steps) != 1 or steps[0].get('conclusion') != 'success':
            raise ValueError('Resume requires an original completed image build: ' + name)
    if native:
        for name in ('Bind unsigned native root', 'Seal native archive with scoped production key',
                     'Verify assembled native image', 'Bind sealed image evidence', 'Save sealed build evidence'):
            steps = [step for step in selected[seal_job].get('steps', []) if step.get('name') == name]
            if len(steps) != 1 or steps[0].get('conclusion') != 'success':
                raise ValueError('Resume requires an original completed native seal: ' + name)
    artifact_name = f'image-{profile}-{run_id}-{run["run_attempt"]}'
    matches = [entry for entry in artifacts if entry.get('name') == artifact_name]
    if len(matches) != 1:
        raise ValueError('Resume requires one exact origin artifact')
    artifact = matches[0]
    binding = artifact.get('workflow_run', {})
    if (artifact.get('expired') is not False or type(artifact.get('id')) is not int
            or not isinstance(artifact.get('digest'), str)
            or not DIGEST.fullmatch(artifact['digest'])
            or type(artifact.get('size_in_bytes')) is not int
            or not 0 < artifact['size_in_bytes'] <= 64 * 1024 * 1024
            or binding.get('id') != run['id'] or binding.get('head_sha') != run['head_sha']):
        raise ValueError('Resume origin artifact lacks its immutable run/digest binding')
    return artifact, selected[seal_job if native else image_job]['id']


def origin_files(artifact, profile, native=False, *, optional=False):
    """Read only bounded named evidence files; never extract artifact paths."""
    names = (f'{profile}-publication.json', f'{profile}-image-ref.txt', f'{profile}.Containerfile')
    if native:
        names += (f'{profile}-native-seal.json',)
    with single_archive_reader(artifact, REPOSITORY, max_bytes=64 * 1024**2, timeout=180, optional=optional) as archive:
        with zipfile.ZipFile(archive) as zipped:
            entries = zipped.infolist()
            result = {}
            for name in names:
                matching = [entry for entry in entries if entry.filename == name]
                if len(matching) != 1 or not 0 < matching[0].file_size <= 4 * 1024 * 1024:
                    raise ValueError('Missing, duplicate or oversized origin evidence: ' + name)
                with zipped.open(matching[0]) as source:
                    result[name] = source.read(4 * 1024 * 1024 + 1)
                if len(result[name]) != matching[0].file_size:
                    raise ValueError('Origin evidence size mismatch')
            return result


def validate_candidate(profile, digest, source_revision, record, image_ref, info, recipe, identity):
    image = upstream.REPOSITORY + '@' + digest
    if image_ref.strip() != image:
        raise ValueError('Requested digest differs from the selected origin run. '
                         'Use the digest recorded in that run’s image evidence.')
    if (record.get('publish') is not True
            or record.get('profile') != profile or record.get('revision') != source_revision
            or record.get('sourceRevision', source_revision) != source_revision
            or 'resumeOrigin' in record or record.get('qualificationMode') != 'enforce'):
        raise ValueError('Selected run lacks original, publication-eligible evidence for this profile and revision. '
                         'Choose an original protected main build for this profile.')
    current = {'buildIdentity': identity, 'base': recipe['base'], 'digest': recipe['digest'], 'tags': recipe['tags']}
    labels = {'buildIdentity': 'build identity', 'base': 'base image', 'digest': 'base image digest', 'tags': 'publication tags'}
    changed = [labels[key] for key, value in current.items() if record.get(key) != value]
    if changed:
        raise ValueError('Origin runtime inputs differ from current main (' + ', '.join(changed)
                         + '). Run a full build on main or select an origin with matching inputs.')
    if info.get('Digest') != digest or info.get('Os') != 'linux' or info.get('Architecture') != 'amd64':
        raise ValueError('Registry evidence must identify the requested digest for linux/amd64.')
    expected = {'io.finite.profile': profile, 'io.finite.build-inputs': identity,
                'org.opencontainers.image.revision': source_revision,
                'org.opencontainers.image.base.digest': recipe['digest'],
                'org.opencontainers.image.source': 'https://github.com/' + REPOSITORY}
    mismatched = [key for key, value in expected.items() if (info.get('Labels') or {}).get(key) != value]
    if mismatched:
        raise ValueError('Registry labels differ from trusted origin and current inputs (' + ', '.join(mismatched) + ').')


def validate_boot_seal(record, receipt_bytes, digest, source_revision, root):
    proof = record.get('bootSeal', {})
    signer = json.loads((root / 'sources/boot-signing.json').read_text())
    importer = json.loads((root / 'sources/native-composefs-verifier.json').read_text())
    receipt = json.loads(receipt_bytes)
    integrity = receipt.get('integrity', {})
    if (proof.get('schema') != 1 or proof.get('validationOnly') is not False
            or proof.get('imageDigest') != digest or proof.get('sourceRevision') != source_revision
            or proof.get('buildIdentity') != record.get('buildIdentity')
            or not isinstance(proof.get('sourceDigest'), str) or not DIGEST.fullmatch(proof['sourceDigest'])
            or not isinstance(proof.get('bootableRootDigest'), str)
            or not re.fullmatch('[0-9a-f]{128}', proof['bootableRootDigest'])
            or proof.get('certificateDerSha256') != signer['certificateDerSha256']
            or proof.get('receiptSha256') != hashlib.sha256(receipt_bytes).hexdigest()
            or receipt.get('validationOnly') is not False or receipt.get('sourceRevision') != source_revision
            or receipt.get('profile') != record.get('profile') or receipt.get('profile') != proof.get('profile')
            or receipt.get('sourceArchiveSha256') != proof.get('sourceArchiveSha256')
            or receipt.get('archiveSha256') != proof.get('archiveSha256')
            or receipt.get('certificateDerSha256') != signer['certificateDerSha256']
            or receipt.get('importerSha256') not in {importer['bootcSha256'], *importer.get('additionalBootcSha256', [])}
            or integrity.get('importerBinarySha256') != receipt.get('importerSha256')
            or integrity.get('validationOnly') is True
            or integrity.get('strictVerity') is not True or not integrity.get('ukis')
            or integrity.get('archiveSha256') != receipt.get('archiveSha256')
            or integrity.get('certificateDerSha256') != signer['certificateDerSha256']
            or integrity.get('bootableRootDigest') != proof.get('bootableRootDigest')
            or receipt.get('bootableRootDigest') != proof.get('bootableRootDigest')):
        raise ValueError('Native resume requires the original production sealing proof')


def resume(profile, run_id, digest, root=upstream.ROOT):
    if (os.environ.get('GITHUB_REPOSITORY') != REPOSITORY or os.environ.get('GITHUB_REF') != 'refs/heads/main'
            or os.environ.get('GITHUB_EVENT_NAME') != 'workflow_dispatch'
            or not re.fullmatch(r'[1-9][0-9]*', run_id or '')
            or not DIGEST.fullmatch(digest or '')
            or not SHA.fullmatch(os.environ.get('GITHUB_SHA', ''))):
        raise ValueError('Resume requires a trusted main manual run and exact origin run/digest')
    run = github('actions/runs/' + run_id)
    attempt = run.get('run_attempt')
    if type(attempt) is not int or attempt < 1:
        raise ValueError('Invalid origin run attempt')
    jobs = [job for page in github(f'actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100', True)
            for job in page['jobs']]
    artifacts = [entry for page in github(f'actions/runs/{run_id}/artifacts?per_page=100', True)
                 for entry in page['artifacts']]
    native = upstream.yaml.safe_load((root / 'recipes' / (profile + '.yml')).read_text()).get('labels', {}).get('io.finite.boot-architecture') == 'native-composefs'
    artifact, job_id = origin_metadata(run, jobs, artifacts, profile, run_id, native=native)
    source_revision = run['head_sha']
    head = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=root, text=True, timeout=30).strip()
    if head != os.environ['GITHUB_SHA']:
        raise ValueError('Resume checkout differs from the current qualification revision')
    subprocess.run(['git', 'merge-base', '--is-ancestor', source_revision, head], cwd=root, check=True, timeout=30)
    recipe = upstream.recipe(profile, root)
    identity = upstream.image_identity(profile, root)
    # Repeat publisher authentication here, independently of workflow ordering.
    upstream.verify(root)
    files = origin_files(artifact, profile, native=native)
    origin_record = json.loads(files[f'{profile}-publication.json'])
    image_ref = files[f'{profile}-image-ref.txt'].decode('utf-8')
    info = upstream.inspect(upstream.REPOSITORY + '@' + digest)
    validate_candidate(profile, digest, source_revision, origin_record, image_ref, info, recipe, identity)
    if native:
        if (info.get('Labels') or {}).get('io.finite.boot-architecture') != 'native-composefs':
            raise ValueError('Native resume image has a different boot architecture')
        validate_boot_seal(origin_record, files[f'{profile}-native-seal.json'], digest, source_revision, root)
    origin = {'runId': run['id'], 'runAttempt': attempt, 'jobId': job_id,
              'artifactId': artifact['id'], 'artifactDigest': artifact['digest'],
              'sourceRevision': source_revision, 'digest': digest}
    prepare(profile, True, root, source_revision=source_revision, resume_origin=origin)
    evidence = root / '.bluebuild'
    if native:
        current_record = json.loads((evidence / f'{profile}-publication.json').read_text())
        current_record['bootSeal'] = origin_record['bootSeal']
        (evidence / f'{profile}-publication.json').write_text(json.dumps(current_record, indent=2) + '\n')
        (evidence / f'{profile}-native-seal.json').write_bytes(files[f'{profile}-native-seal.json'])
    (evidence / f'{profile}.Containerfile').write_bytes(files[f'{profile}.Containerfile'])
    (evidence / f'{profile}-image-ref.txt').write_text(upstream.REPOSITORY + '@' + digest + '\n')
    (evidence / f'{profile}-resume-origin.json').write_text(json.dumps(origin, indent=2) + '\n')
    if output := os.environ.get('GITHUB_OUTPUT'):
        with open(output, 'a') as stream:
            print('digest=' + digest, file=stream)


def recovery_baseline(profile, published_digest, root):
    """Use a reviewed baseline only while its exact broken digest is published."""
    path = root / 'automation/qualification-recovery.json'
    if not path.exists():
        return published_digest, ''
    policy = json.loads(path.read_text())
    if (not isinstance(policy, dict) or set(policy) != {'schema', 'profiles'} or
            type(policy['schema']) is not int or policy['schema'] != 1 or not isinstance(policy['profiles'], dict)):
        raise ValueError('Invalid qualification recovery policy')
    for name, entry in policy['profiles'].items():
        if name not in upstream.PROFILES or not isinstance(entry, dict) or set(entry) != {'publishedDigest', 'baselineDigest', 'reason'}:
            raise ValueError('Invalid qualification recovery entry')
        replaced = upstream.digest(entry['publishedDigest'])
        baseline = upstream.digest(entry['baselineDigest'])
        if replaced == baseline or not isinstance(entry['reason'], str) or not entry['reason'].strip():
            raise ValueError('Recovery requires a distinct baseline and a reason')
    entry = policy['profiles'].get(profile)
    if entry and published_digest == entry['publishedDigest']:
        return entry['baselineDigest'], entry['reason']
    return published_digest, ''


def authenticate_predecessor(profile, digest, root):
    """Bounded historical read authority; future candidates always use cosign.pub."""
    policy_path = root / 'sources/legacy-registry-signatures.json'
    command = ['cosign', 'verify', '--new-bundle-format=false', '--key', str(root / 'cosign.pub')]
    if policy_path.exists():
        policy = json.loads(policy_path.read_text())
        identity = 'https://github.com/closure-labs/finite/.github/workflows/attest-image.yml@refs/heads/main'
        issuer = 'https://token.actions.githubusercontent.com'
        if (set(policy) != {'schema', 'scope', 'certificateIdentity', 'certificateOidcIssuer', 'profiles'}
                or type(policy['schema']) is not int or policy['schema'] != 1
                or policy['certificateIdentity'] != identity or policy['certificateOidcIssuer'] != issuer
                or not isinstance(policy['scope'], str) or not policy['scope']
                or not isinstance(policy['profiles'], dict)
                or any(name not in upstream.PROFILES or not isinstance(value, str) or not DIGEST.fullmatch(value)
                       for name, value in policy['profiles'].items())):
            raise ValueError('Invalid exact historical registry signature policy')
        if policy['profiles'].get(profile) == digest:
            command = ['cosign', 'verify', '--certificate-identity', identity,
                       '--certificate-oidc-issuer', issuer]
    subprocess.run([*command, upstream.REPOSITORY + '@' + upstream.digest(digest)],
                   check=True, stdout=subprocess.DEVNULL, timeout=150)


def prepare(profile, publish, root=upstream.ROOT, source_revision=None, resume_origin=None):
    recipe = upstream.recipe(profile, root)
    build_identity = upstream.image_identity(profile, root)
    mode = os.environ.get('FINITE_QUALIFICATION_MODE', 'enforce')
    if mode != 'enforce':
        raise ValueError('Boot qualification must be enforced')
    primary = upstream.inspect(upstream.REPOSITORY + ':' + recipe['tags'][0], allow_missing=True) if publish else None
    published_digest = upstream.digest(primary['Digest']) if primary else ''
    # Qualify the first Vintage publication as an upgrade from its old tag.
    # Keep the new primary's empty state so promotion can detect a racing write.
    legacy_tag = profile if publish and not primary and profile in upstream.PROFILES else None
    previous = upstream.inspect(upstream.REPOSITORY + ':' + legacy_tag, allow_missing=True) if legacy_tag else primary
    predecessor_digest = upstream.digest(previous['Digest']) if previous else ''
    if predecessor_digest:
        if (previous.get('Labels') or {}).get('io.finite.profile') != profile:
            raise ValueError('Published predecessor belongs to a different profile')
        authenticate_predecessor(profile, predecessor_digest, root)
    previous_digest, recovery_reason = recovery_baseline(profile, predecessor_digest, root)
    if recovery_reason:
        baseline = upstream.REPOSITORY + '@' + previous_digest
        subprocess.run(['cosign', 'verify', '--new-bundle-format=false', '--key', str(root / 'cosign.pub'), baseline],
                       check=True, stdout=subprocess.DEVNULL, timeout=150)
        if (upstream.inspect(baseline).get('Labels') or {}).get('io.finite.profile') != profile:
            raise ValueError('Recovery baseline belongs to a different profile')
    # Declared inputs cannot identify floating RPM/module contents. Every
    # published candidate must boot successfully, regardless of day or labels.
    qualify = publish
    evidence = root / '.bluebuild'
    evidence.mkdir(exist_ok=True)
    (evidence / f'{profile}-image-ref.txt').unlink(missing_ok=True)
    (evidence / f'{profile}-acceptance.json').unlink(missing_ok=True)
    # A stable candidate tag per profile preserves BlueBuild's layer cache.
    # The build job holds the candidate lock until it captures the digest.
    candidate = f'candidate-{profile}'
    record = {**recipe, 'profile': profile, 'candidate': candidate,
              'revision': os.environ.get('GITHUB_SHA', 'local'), 'publish': publish,
              'sourceRevision': source_revision or os.environ.get('GITHUB_SHA', 'local'),
              'buildIdentity': build_identity, 'previousDigest': previous_digest,
              'publishedDigest': published_digest, 'recoveryReason': recovery_reason,
              'qualify': qualify, 'qualificationMode': mode}
    if publish and profile in upstream.PROFILES:
        record['publishedAliases'] = {
            tag: predecessor_digest if tag == legacy_tag else public_digest(tag)
            for tag in recipe['tags'][1:]
        }
    if resume_origin is not None:
        record['resumeOrigin'] = resume_origin
    (evidence / f'{profile}-publication.json').write_text(json.dumps(record, indent=2) + '\n')
    if publish and resume_origin is None:
        path = root / 'recipes' / f'{profile}.yml'
        content, count = re.subn(r'^alt-tags: \[[^\n]+\]$', 'alt-tags: [' + candidate + ']', path.read_text(), flags=re.M)
        if count != 1:
            raise ValueError('Expected one inline alt-tags field')
        path.write_text(content)
    if resume_origin is None:
        path = root / 'recipes' / f'{profile}.yml'
        content = path.read_text().replace('labels:\n', 'labels:\n  io.finite.build-inputs: "' + build_identity + '"\n', 1)
        path.write_text(content)
    if output := os.environ.get('GITHUB_OUTPUT'):
        with open(output, 'a') as stream:
            for name, value in {'qualify': str(qualify).lower(), 'previous': previous_digest,
                                'identity': build_identity, 'source_revision': record['sourceRevision']}.items():
                print(f'{name}={value}', file=stream)


def release_inputs_unchanged(revision, current):
    """Allow a proven descendant with only documentation or Bluefin proposal helper edits."""
    comparison = github(f'compare/{revision}...{current}')
    if not isinstance(comparison, dict):
        return False
    files = comparison.get('files')
    base = comparison.get('base_commit')
    merge_base = comparison.get('merge_base_commit')
    # GitHub returns at most 300 files, even with commit pagination. At the
    # boundary completeness cannot be proved, so require fresh qualification.
    if (comparison.get('status') != 'ahead'
            or not isinstance(base, dict) or base.get('sha') != revision
            or not isinstance(merge_base, dict) or merge_base.get('sha') != revision
            or not isinstance(files, list) or len(files) >= 300):
        return False
    # The helper authenticates PR authorship in the dedicated updater job.
    # Keep workflow, resolver, recovery and trust-policy edits outside this exception.
    non_release_paths = {'README.md', 'CHANGELOG.md', '.great_cto/tasks.md',
                         'scripts/ci/bluefin-pr-identity.py', 'tests/automation/bluefin-upstream.py'}

    def allowed(path):
        if not isinstance(path, str) or any(part in ('', '.', '..') for part in path.split('/')):
            return False
        return path in non_release_paths or path.startswith('docs/')
    for entry in files:
        if not isinstance(entry, dict) or not allowed(entry.get('filename')):
            return False
        if entry.get('status') not in {'added', 'removed', 'modified', 'renamed'}:
            return False
        if entry.get('status') == 'renamed' and not allowed(entry.get('previous_filename')):
            return False
    return True


def public_digest(tag):
    image = upstream.inspect(upstream.REPOSITORY + ':' + tag, allow_missing=True)
    return upstream.digest(image['Digest']) if image is not None else ''


def promotion_state(record, *, expected_main=None, candidate_digest=None, recheck_main=False):
    """Reject stale qualification before the first public tag mutation."""
    revision = record['revision']
    if not isinstance(revision, str) or not SHA.fullmatch(revision):
        raise ValueError('Promotion requires an exact qualification revision')
    current = github('git/ref/heads/main')
    reference = current.get('object', {}) if isinstance(current, dict) else {}
    if (not isinstance(current, dict) or not isinstance(reference, dict)
            or current.get('ref') != 'refs/heads/main'
            or reference.get('type') != 'commit' or not isinstance(reference.get('sha'), str)
            or not SHA.fullmatch(reference['sha'])):
        raise ValueError('Main reference is missing or malformed')
    if expected_main is not None and reference['sha'] != expected_main:
        raise ValueError('Main changed after hardware acceptance was authenticated')
    if reference['sha'] != revision:
        if not release_inputs_unchanged(revision, reference['sha']):
            raise ValueError('Main changed release inputs after qualification was prepared; requalify at the current revision')
        # Do not approve a comparison against a ref that moved during the API call.
        if github('git/ref/heads/main') != current:
            raise ValueError('Main changed while promotion was being checked; retry promotion')
        print(f'Preserving qualification at {revision}: main {reference["sha"]} retains the qualified release inputs')
    published = record['publishedDigest']
    if published != '':
        upstream.digest(published)
    allowed = {published}
    if candidate_digest is not None:
        allowed.add(upstream.digest(candidate_digest))
    observed = public_digest(record['tags'][0])
    if observed not in allowed:
        raise ValueError('Public channel changed after qualification was prepared')
    if (expected_main is not None or recheck_main) and github('git/ref/heads/main') != current:
        raise ValueError('Main changed during stable promotion preflight')
    return observed, current


def promote_tags(record, image, candidate_digest, prior_aliases, predecessor_digest):
    """Reconcile one exact candidate under the channel's publication lock."""
    primary, *aliases = record['tags']
    published, eligible_main = promotion_state(record, candidate_digest=candidate_digest)
    before = {primary: published}
    for tag in aliases:
        before[tag] = public_digest(tag)
        # The predecessor's publisher may have finished its aliases after
        # the build observed its already-updated primary tag.
        if before[tag] not in (prior_aliases[tag], candidate_digest) and not (
                predecessor_digest and before[tag] == predecessor_digest):
            raise ValueError(f'{tag}: public alias changed after qualification was prepared')

    for tag, prior in before.items():
        if prior == candidate_digest:
            continue
        if public_digest(tag) != prior or (tag != primary and public_digest(primary) != candidate_digest):
            raise ValueError(f'{tag}: public channel changed during promotion')
        if github('git/ref/heads/main') != eligible_main:
            raise ValueError('Main changed during the public tag transaction')
        target = upstream.REPOSITORY + ':' + tag
        subprocess.run(['skopeo', '--command-timeout', '90s', 'copy', '--retry-times', '3',
                        '--all', '--preserve-digests', 'docker://' + image, 'docker://' + target],
                       check=True, timeout=150)
        if public_digest(tag) != candidate_digest:
            raise RuntimeError(f'{target}: promoted digest does not match verified candidate')
    if any(public_digest(tag) != candidate_digest for tag in before):
        raise RuntimeError('Public tags do not all resolve to the qualified digest')


def promote(profile, root=upstream.ROOT):
    if profile in upstream.NATIVE_PROFILES:
        raise ValueError('Native channel promotion requires dedicated encrypted native qualification')
    evidence = root / '.bluebuild'
    record = json.loads((evidence / f'{profile}-publication.json').read_text())
    if not record['publish'] or record['profile'] != profile or record['tags'] != upstream.PROFILES[profile][1]:
        raise ValueError('Invalid publication record')
    if record['revision'] != os.environ['GITHUB_SHA']:
        raise ValueError('Publication record is from a different revision')
    # Older receipts only captured the primary. Their aliases may still be at
    # that digest or at the exact candidate after a partial promotion.
    prior_aliases = record.get('publishedAliases', dict.fromkeys(record['tags'][1:], record['publishedDigest']))
    if (not isinstance(prior_aliases, dict) or set(prior_aliases) != set(record['tags'][1:])
            or any(not isinstance(digest, str) or (digest and not DIGEST.fullmatch(digest))
                   for digest in prior_aliases.values())):
        raise ValueError('Invalid captured publication aliases')
    predecessor_digest = record['publishedDigest'] or prior_aliases[profile]
    baseline, reason = recovery_baseline(profile, predecessor_digest, root)
    if (record['previousDigest'] != baseline or record.get('recoveryReason') != reason or
            (reason and record.get('qualify') is not True)):
        raise ValueError('Publication record does not match the reviewed recovery baseline')
    # Build evidence is unsigned. Recheck scan policy and the registry signature
    # independently below; never resolve the mutable candidate tag again.
    image = (evidence / f'{profile}-image-ref.txt').read_text().strip()
    prefix = upstream.REPOSITORY + '@'
    if not image.startswith(prefix):
        raise ValueError('Verified image must belong to the Finite repository')
    expected = upstream.digest(image.removeprefix(prefix))
    source_revision = record.get('sourceRevision', record['revision'])
    native = upstream.yaml.safe_load((root / 'recipes' / (profile + '.yml')).read_text()).get('labels', {}).get('io.finite.boot-architecture') == 'native-composefs'
    if native:
        receipt_path = evidence / f'{profile}-native-seal.json'
        if receipt_path.is_symlink() or not receipt_path.is_file() or not 0 < receipt_path.stat().st_size <= 4 * 1024**2:
            raise ValueError('Native candidate lacks its original production sealing proof')
        validate_boot_seal(record, receipt_path.read_bytes(), expected, source_revision, root)
    if source_revision != record['revision']:
        origin = record.get('resumeOrigin', {})
        if origin.get('sourceRevision') != source_revision or origin.get('digest') != expected:
            raise ValueError('Publication lacks matching immutable resume provenance')
    if record['qualificationMode'] != 'enforce' or os.environ.get('FINITE_QUALIFICATION_MODE', 'enforce') != 'enforce':
        raise ValueError('Boot qualification must be enforced')
    acceptance_path = evidence / f'{profile}-acceptance.json'
    accepted = False
    if acceptance_path.exists():
        acceptance = json.loads(acceptance_path.read_text())
        accepted = all((acceptance.get('accepted') is True,
                        acceptance.get('validationOnly') is not True,
                        acceptance.get('candidate') == image,
                        acceptance.get('previousDigest') == record['previousDigest'],
                        acceptance.get('profile') == profile,
                        acceptance.get('revision') == record['revision'],
                        acceptance.get('sourceRevision', acceptance.get('revision')) == source_revision,
                        acceptance.get('buildIdentity') == record['buildIdentity'],
                        acceptance.get('secureBoot') is True,
                        acceptance.get('encryptedRoot') is True))
    if not accepted:
        raise ValueError('Candidate lacks matching successful encrypted Secure Boot qualification')
    if 'qualificationReuse' in acceptance:
        reuse_spec = importlib.util.spec_from_file_location('qualification_reuse', root / 'scripts/bluebuild/reuse-qualification.py')
        reuse = importlib.util.module_from_spec(reuse_spec)
        exec(compile(Path(reuse_spec.origin).read_bytes(), reuse_spec.origin, 'exec'), reuse.__dict__)
        reuse.verify_reused_acceptance(acceptance, root=root)
    desktop.verify(evidence, acceptance)
    security.verify(evidence / ('security-' + profile), image, root / 'automation/security/image-policy.json')
    subprocess.run(['cosign', 'verify', '--new-bundle-format=false', '--key', str(root / 'cosign.pub'), image],
                   check=True, stdout=subprocess.DEVNULL, timeout=150)
    promote_tags(record, image, expected, prior_aliases, predecessor_digest)
    (evidence / f'{profile}-promoted.json').write_text(json.dumps(
        {**record, 'image': image, 'accepted': accepted}, indent=2) + '\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['prepare', 'promote', 'resume'])
    parser.add_argument('profile', choices={**upstream.PROFILES, **upstream.NATIVE_PROFILES})
    parser.add_argument('--publish', action='store_true')
    parser.add_argument('--run')
    parser.add_argument('--digest')
    args = parser.parse_args()
    if args.command == 'prepare':
        prepare(args.profile, args.publish)
    elif args.command == 'resume':
        resume(args.profile, args.run, args.digest)
    else:
        promote(args.profile)


if __name__ == '__main__':
    main()
