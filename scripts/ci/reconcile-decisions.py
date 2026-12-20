#!/usr/bin/env python3
"""Resume eligible retained candidates after a merged human decision, without waiting runners."""
import json
import argparse
from contextlib import ExitStack
from datetime import datetime, timezone
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import zipfile

import decision_controller as controller
import decision_packets
from recovery_completion import completion, current_build_identity
from release_set import GitHubClient
from security_admission import CANDIDATE, active_paths, authority, validate_proposal, validate_scopes, verify
from security_decisions import canonical_hash, load_json


LEASE_SECONDS = 900


class Observation:
    """Bounded local timings; neither arguments nor authority results are retained."""
    def __init__(self, env=os.environ, output=Path('.bluebuild/reconciliation-costs.json'), clock=None):
        self.enabled = (env.get('GITHUB_ACTIONS') == 'true'
                        and env.get('GITHUB_REPOSITORY') == controller.REPOSITORY
                        and env.get('GITHUB_REF') == 'refs/heads/main'
                        and env.get('GITHUB_JOB') == 'reconcile'
                        and re.fullmatch(r'[1-9][0-9]*', env.get('GITHUB_RUN_ID', '')) is not None
                        and re.fullmatch(r'[1-9][0-9]*', env.get('GITHUB_RUN_ATTEMPT', '')) is not None
                        and re.fullmatch(r'[0-9a-f]{40}', env.get('GITHUB_SHA', '')) is not None
                        and env.get('GITHUB_WORKFLOW_REF') == controller.REPOSITORY + '/.github/workflows/decision-proposals.yml@refs/heads/main')
        self.output, self.clock, self.profile = output, clock or time.monotonic, None
        self.warned = False
        self.document = {'schema': 1, 'kind': 'finite-reconciliation-costs', 'authorizesPublication': False,
                         'repository': env.get('GITHUB_REPOSITORY'), 'runId': env.get('GITHUB_RUN_ID'),
                         'runAttempt': env.get('GITHUB_RUN_ATTEMPT'), 'revision': env.get('GITHUB_SHA'),
                         'workflowRef': env.get('GITHUB_WORKFLOW_REF'), 'jobName': env.get('GITHUB_JOB'),
                         'checkoutRevision': None, 'stages': [], 'truncated': False}
        if self.enabled:
            try:
                checkout = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True,
                                                   stderr=subprocess.DEVNULL, timeout=5).strip()
                if re.fullmatch(r'[0-9a-f]{40}', checkout):
                    self.document['checkoutRevision'] = checkout
            except (OSError, subprocess.SubprocessError):
                pass

    def timestamp(self):
        try:
            value = self.clock()
            return value if type(value) in (int, float) and math.isfinite(value) else None
        except (OSError, ValueError, TypeError):
            return None

    def save(self):
        try:
            raw = json.dumps(self.document) + '\n'
            if len(raw.encode()) > 65536:
                raise ValueError('Observation exceeds bound')
            self.output.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.output.with_suffix('.tmp')
            temporary.write_text(raw)
            temporary.replace(self.output)
        except (OSError, ValueError, TypeError):
            if not self.warned:
                print('Reconciliation timing unavailable; operation results remain authoritative.', file=sys.stderr)
                self.warned = True

    def call(self, stage, function, *args, **kwargs):
        if not self.enabled:
            return function(*args, **kwargs)
        if len(self.document['stages']) >= 64:
            self.document['truncated'] = True
            self.save()
            return function(*args, **kwargs)
        row = {'stage': stage, 'profile': self.profile, 'startedAt': datetime.now(timezone.utc).isoformat(),
               'seconds': None, 'outcome': 'running'}
        self.document['stages'].append(row)
        self.save()
        started = self.timestamp()
        try:
            result = function(*args, **kwargs)
            row['outcome'] = 'success'
            return result
        except BaseException:
            row['outcome'] = 'error'
            raise
        finally:
            finished = self.timestamp()
            row['seconds'] = round(finished - started, 6) if (
                started is not None and finished is not None and 0 <= finished - started <= 86400) else None
            self.save()


def build_inputs(profile, origin, baseline):
    """Resume only a retained candidate with inputs that still match main."""
    inputs = {'target': profile}
    if origin['workflow'].removeprefix('.github/workflows/') != 'build.yml':
        return inputs
    run_id = origin['runId']
    run = controller.api(f'repos/{controller.REPOSITORY}/actions/runs/{run_id}')
    if (run.get('path', '').removeprefix('.github/workflows/') != 'build.yml'
            or run.get('head_repository', {}).get('full_name') != controller.REPOSITORY
            or run.get('head_branch') != 'main' or run.get('event') not in controller.PRODUCERS['build.yml']):
        raise ValueError('Resume origin is not a trusted main build')
    if (run.get('id') != run_id or run.get('head_sha') != origin['headSha']
            or run.get('run_attempt') != origin['runAttempt'] or run.get('status') != 'completed'):
        return inputs
    artifacts = controller.collection(f'repos/{controller.REPOSITORY}/actions/runs/{run_id}/artifacts', 'artifacts')
    expected = {f'{kind}-{profile}-{run_id}-{origin["runAttempt"]}' for kind in ('image', 'security')}
    selected = [artifact for artifact in artifacts if artifact.get('name') in expected]
    if (len(selected) != len(expected) or {artifact.get('name') for artifact in selected} != expected
            or any(artifact.get('expired') is not False for artifact in selected)):
        return inputs
    identity = baseline.get('buildIdentity') if isinstance(baseline, dict) else None
    if (not isinstance(identity, str) or not re.fullmatch(r'v1:[0-9a-f]{64}', identity)
            or baseline.get('profile') != profile or baseline.get('sourceRevision') != origin['headSha']):
        print(f'{profile} recovery requires a fresh build because the origin has no matching build identity.', file=sys.stderr)
        return inputs
    if identity != current_build_identity(profile):
        print(f'{profile} recovery requires a fresh build because the origin build identity differs from main.', file=sys.stderr)
        return inputs
    inputs['resume_run'] = str(run_id)
    return inputs


def observed_dispatch(binding):
    title = 'Build Finite [decision:' + binding + ']'
    runs = controller.collection(f'repos/{controller.REPOSITORY}/actions/workflows/build.yml/runs?branch=main&event=workflow_dispatch', 'workflow_runs')
    matching = [run for run in runs if run.get('display_title') == title
                and run.get('event') == 'workflow_dispatch' and run.get('head_branch') == 'main'
                and run.get('head_repository', {}).get('full_name') == controller.REPOSITORY
                and run.get('path', '').removeprefix('.github/workflows/') == 'build.yml']
    if any(type(run.get('id')) is not int or run['id'] < 1 for run in matching):
        raise ValueError('Invalid observed decision dispatch')
    return max(matching, key=lambda run: run['id']) if matching else None


def publication_busy():
    """Do not replace another publisher in GitHub's single pending concurrency slot."""
    # Query every incomplete status separately: completed history must neither
    # hide an older waiting publisher nor consume the pagination budget. Keep
    # both live checks around the journal claim and dispatch; do not cache them.
    for status in ('in_progress', 'queued', 'requested', 'waiting', 'pending'):
        runs = controller.collection(
            f'repos/{controller.REPOSITORY}/actions/workflows/build.yml/runs?branch=main&status={status}',
            'workflow_runs')
        for run in runs:
            if (run.get('event') in controller.PRODUCERS['build.yml'] and run.get('head_branch') == 'main'
                    and run.get('head_repository', {}).get('full_name') == controller.REPOSITORY
                    and run.get('path', '').removeprefix('.github/workflows/') == 'build.yml'
                    and run.get('status') != 'completed'):
                return True
    return False


def pending_rebuild(profile, records, accepted):
    """Defer a full rebuild only while this main candidate still awaits review.

    Unlike proposal deduplication, a pending audit or matching risk on another
    revision says nothing about whether we already built the current inputs.
    Missing proof retains the normal recovery path. Never write a journal claim.
    """
    revision = os.environ.get('GITHUB_SHA', '')
    prior = {key for key, record in records.items()
             if set(controller.PROFILES).intersection(record['payload']['profiles'])}
    try:
        for pull, proposal in controller.pending_acceptances(prior):
            payload = validate_proposal(proposal, controller.REPOSITORY)
            origin = payload['packet']['producer']
            if (origin['workflow'] != 'build.yml' or origin['headSha'] != revision
                    or set(payload['supersedes']) != prior or pull.get('draft') is not False):
                continue
            findings = [item for item in payload['findings'] if item['profile'] == profile]
            changes = controller.compare_findings(findings, accepted)
            if not changes['new'] and not changes['worsened']:
                continue
            # Bound the extra transfer to one profile archive. Match both
            # artifact identities, then check this profile's current freshness.
            run = controller.producer(origin['runId'], {'build.yml'})
            base = f'repos/{controller.REPOSITORY}'
            artifacts = controller.collection(f'{base}/actions/runs/{run["runId"]}/artifacts', 'artifacts')
            pair = controller.artifacts_for(run, artifacts, controller.PROFILES)
            exact = [{key: item[key] for key in ('id', 'name', 'digest')} for item in pair.values()]
            if origin != {**run, 'artifacts': exact}:
                return None
            with tempfile.TemporaryDirectory() as temp:
                directory = Path(temp) / 'candidate'
                _, observed = controller.collect_scope(run, artifacts, directory, (profile,), controller.producer_window(run))
                if canonical_hash(observed) != canonical_hash(findings) or controller.has_reused_evidence(directory / profile):
                    return None
                fresh = controller.native_result(directory / profile, profile=profile)
                baseline = fresh['approvedBaseline']
                if (baseline['sourceRevision'] != revision or baseline['buildIdentity'] != current_build_identity(profile)):
                    return None
            live = controller.api(f'{base}/pulls/{pull["number"]}')
            if (live.get('number') == pull['number'] and live.get('state') == 'open' and live.get('draft') is False
                    and live['head']['sha'] == pull['head']['sha'] and live['base']['ref'] == 'main'
                    and live['head']['repo']['full_name'] == controller.REPOSITORY
                    and controller.api(f'{base}/git/ref/heads/main')['object']['sha'] == revision):
                return {'profile': profile, 'status': 'pending-review', 'proposalHash': canonical_hash(proposal),
                        'run': run['runId'], 'authorizesPublication': False}
            return None
    except (ValueError, KeyError, TypeError, AttributeError, OSError, RuntimeError,
            subprocess.SubprocessError, zipfile.BadZipFile):
        print(f'{profile} pending candidate unverified; retaining normal recovery.', file=sys.stderr)
    return None


def reconcile(now=time.time, observer=None, historical_workers=1):
    if type(historical_workers) is not int or historical_workers not in (1, 4):
        raise ValueError('Historical provenance requires one or four read workers')
    observer = observer or Observation()
    observer.document['historicalReadWorkers'] = historical_workers
    return observer.call('reconciliation', _reconcile, now, observer, historical_workers)


def _reconcile(now, observer, historical_workers=1):
    controller.trusted_context()
    if os.environ.get('GITHUB_EVENT_NAME') != 'workflow_dispatch' or os.environ.get('DECISION_OPERATION') != 'resume-candidates':
        raise ValueError('Candidate recovery requires an explicit manual dispatch')
    mode = load_json(controller.ROOT / 'automation/security/image-policy.json').get('mode', 'fixable-severity')
    if mode not in ('fixable-severity', 'upstream-maintained-risk', 'desktop-critical-only', 'maintainer-decision'):
        raise ValueError('Unknown checked-in image security policy mode')
    if mode != 'maintainer-decision':
        return [{'status': 'awaiting-policy-cutover', 'mode': mode}]
    bot = os.environ['FINITE_REVIEW_BOT_LOGIN']
    ledger = controller.ROOT / 'automation/decisions/security'
    if ledger.is_symlink():
        raise ValueError('Decision ledger must not be a symlink')
    records = {}
    for path in active_paths(ledger):
        if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= 8 * 1024**2:
            raise ValueError('Decision reconciliation requires bounded regular proposal files')
        proposal = load_json(path)
        identity = canonical_hash(proposal)
        if path.is_symlink() or path.name != identity + '.json' or identity in records:
            raise ValueError('Invalid immutable decision ledger identity')
        records[identity] = proposal
    validate_scopes(records)
    # Only a candidate review can be a source of publication work. Filter
    # before considering leaves, pending proposals or downloading evidence.
    records = {key: item for key, item in records.items() if item['payload']['reviewScope'] == CANDIDATE}
    journal = GitHubClient(controller.REPOSITORY, 'automation/decision-journal')
    with ExitStack() as staging, authority.immutable_documents():
        try:
            return _reconcile_profiles(records, bot, journal, now, staging, observer, historical_workers)
        finally:
            observer.profile = None
            observer.call('staging-cleanup', staging.close)


def historical_native_result(native, profile):
    # This clock reconstructs historical scan health, never publication freshness.
    scanned = load_json(native / 'vulnerabilities.json')['descriptor']['timestamp']
    if not isinstance(scanned, str):
        raise ValueError('Decision snapshot requires a native scan timestamp')
    snapshot_time = datetime.fromisoformat(scanned.replace('Z', '+00:00'))
    if snapshot_time.tzinfo is None or snapshot_time > datetime.now(timezone.utc):
        raise ValueError('Decision snapshot requires an authenticated historical scan time')
    return controller.native_result(native, snapshot_time, snapshot_time, profile=profile)


def _reconcile_profiles(records, bot, journal, now, staging, observer, historical_workers=1):
    staged_key, directory = None, None
    actions = []
    # Scope retired provenance to the initial paired read. The live decision
    # and the independent post-claim recheck always use fresh authorization.
    historical = {}
    for profile in controller.PROFILES:
        observer.profile = profile
        relevant = {key for key, p in records.items() if profile in p['payload']['profiles']}
        superseded = {parent for key in relevant for parent in records[key]['payload']['supersedes']}
        leaves = relevant - superseded
        if not leaves:
            continue
        if len(leaves) != 1:
            raise ValueError('Ambiguous decision leaves cannot trigger publication')
        identity = next(iter(leaves))
        proposal = records[identity]
        packet = proposal['payload']['packet']
        key = (packet['reference'], packet['sha256'])
        if key == staged_key:
            # Reauthenticate the manifest, complete inventory and every local
            # size/hash for each profile; only the duplicate blob transfer is
            # avoided. Native scan health and live human authority stay below.
            observer.call('packet-staged-verification', decision_packets.fetch,
                          packet['reference'], directory, packet['sha256'], existing=True)
        else:
            # Keep at most one packet on disk, even for distinct profile leaves.
            observer.call('staging-cleanup', staging.close)
            directory = Path(staging.enter_context(tempfile.TemporaryDirectory())) / 'packet'
            observer.call('packet-download', decision_packets.fetch, packet['reference'], directory, packet['sha256'])
            staged_key = key
        # Packets retain the original native bytes, including summaries
        # written before maintainer mode. Reconstruct the accepted snapshot
        # so its CVSS ceilings and related severities are preserved. This
        # historical clock selects build/rescan work only: publication
        # independently enforces fresh native evidence and live authority.
        native = directory / profile
        scan = observer.call('native-evidence', historical_native_result, native, profile)
        options = {'historical_workers': 4} if historical_workers == 4 else {}
        admission = observer.call('authority-check', verify, scan, profile, controller.REPOSITORY, bot,
                                  historical=historical, **options)
        if admission['status'] != 'covered':
            actions.append({'profile': profile, 'status': admission['status']})
            continue
        if (not isinstance(admission.get('decision'), dict)
                or admission['decision'].get('proposalHash') != identity):
            raise ValueError('Reconciliation decision differs from authenticated active decision')
        origin = packet['producer']
        request_id = canonical_hash({'decision': identity, 'profile': profile, 'image': scan['image']})
        state, version = observer.call('journal-read', journal.read_journal, request_id)
        inputs = observer.call('producer-inputs', build_inputs, profile, origin, scan.get('approvedBaseline'))
        if 'resume_run' in inputs:
            # Existing trusted build/resume contracts reauthenticate ancestry,
            # image identity and native evidence; stale evidence is rescanned.
            inputs['resume_digest'] = scan['image'].split('@')[1]
        binding = canonical_hash({'request': request_id, 'inputs': inputs})
        if state and state.get('status') == 'satisfied':
            if (state.get('schema') != 2 or state.get('decision') != identity or state.get('profile') != profile
                    or not isinstance(state.get('publisherProof'), dict) or state.get('leaseUntil') != 0):
                raise ValueError('Invalid satisfied reconciliation journal')
            # Historical proof never suppresses recovery without fresh authentication.
            state = None
        if state:
            if (state.get('schema') != 1 or state.get('decision') != identity or state.get('profile') != profile
                    or state.get('status') not in ('claimed', 'dispatched') or not isinstance(state.get('inputs'), dict)
                    or state['inputs'].get('target') != profile
                    or set(state['inputs']) - {'target', 'resume_run', 'resume_digest'}
                    or ('binding' in state and state['binding'] != canonical_hash({'request': request_id, 'inputs': state['inputs']}))
                    or type(state.get('leaseUntil', 0)) not in (int, float)):
                raise ValueError('Invalid reconciliation journal')
            observed = observer.call('dispatch-discovery', observed_dispatch, state.get('binding', binding))
            if observed:
                if state.get('status') != 'dispatched' or state.get('observedRun') != observed['id'] or state.get('leaseUntil') != 0:
                    state.update(status='dispatched', observedRun=observed['id'], leaseUntil=0)
                    version = observer.call('journal-write', journal.write_journal, request_id, state, version)
                # A resume that failed after its inputs expired is retried once
                # as a new full build, with its own discoverable request marker.
                fallback = ('resume_run' in state['inputs'] and 'resume_run' not in inputs
                            and observed.get('status') == 'completed'
                            and observed.get('conclusion') in ('failure', 'cancelled'))
                if not fallback:
                    actions.append({'profile': profile, 'status': 'already-dispatched', 'run': observed['id']})
                    continue
            elif state.get('status') == 'dispatched':
                actions.append({'profile': profile, 'status': 'already-dispatched'})
                continue
            elif state.get('leaseUntil', 0) > now():
                actions.append({'profile': profile, 'status': 'dispatch-pending'})
                continue
        proof = observer.call('completion-check', completion, profile, origin, native, identity, bot)
        if proof is not None:
            satisfied = {'schema': 2, 'status': 'satisfied', 'decision': identity, 'profile': profile,
                         'publisherProof': proof, 'leaseUntil': 0}
            observer.call('journal-write', journal.write_journal, request_id, satisfied, version)
            actions.append({'profile': profile, 'status': 'satisfied', 'run': proof['runId']})
            continue
        if observer.call('publication-busy', publication_busy):
            actions.append({'profile': profile, 'status': 'publisher-busy'})
            continue
        if ('resume_run' not in inputs and origin['workflow'].removeprefix('.github/workflows/') == 'build.yml'
                and origin['headSha'] != os.environ.get('GITHUB_SHA')):
            pending = observer.call('pending-review', pending_rebuild, profile, records, proposal['payload']['findings'])
            if pending:
                actions.append(pending)
                continue
        claim = {'schema': 1, 'status': 'claimed', 'decision': identity, 'profile': profile,
                 'inputs': inputs, 'binding': binding, 'leaseUntil': now() + LEASE_SECONDS}
        # CAS establishes one dispatcher before a side effect. An ambiguous POST
        # or crash leaves a discoverable claim; a later invocation observes the
        # run marker before retrying an expired claim.
        version = observer.call('journal-write', journal.write_journal, request_id, claim, version)
        admission = observer.call('authority-recheck', verify, scan, profile, controller.REPOSITORY, bot)
        if (admission['status'] != 'covered' or not isinstance(admission.get('decision'), dict)
                or admission['decision'].get('proposalHash') != identity):
            raise ValueError('Decision authority changed before build dispatch')
        revision = os.environ.get('GITHUB_SHA', '')
        current = observer.call('source-check', controller.api, f'repos/{controller.REPOSITORY}/git/ref/heads/main')
        if not re.fullmatch(r'[0-9a-f]{40}', revision) or current.get('object', {}).get('sha') != revision:
            raise ValueError('Main changed before decision build dispatch; reconcile the current revision')
        proof = observer.call('completion-check', completion, profile, origin, native, identity, bot)
        if proof is not None:
            satisfied = {'schema': 2, 'status': 'satisfied', 'decision': identity, 'profile': profile,
                         'publisherProof': proof, 'leaseUntil': 0}
            observer.call('journal-write', journal.write_journal, request_id, satisfied, version)
            actions.append({'profile': profile, 'status': 'satisfied', 'run': proof['runId']})
            continue
        if observer.call('publication-busy', publication_busy):
            actions.append({'profile': profile, 'status': 'publisher-busy'})
            continue
        inputs = {**inputs, 'decision_request': binding, 'manual_recovery': True}
        observer.call('dispatch', controller.api, f'repos/{controller.REPOSITORY}/actions/workflows/build.yml/dispatches', 'POST',
                      {'ref': 'main', 'inputs': inputs})
        observer.call('journal-write', journal.write_journal, request_id, {**claim, 'status': 'dispatched', 'leaseUntil': 0}, version)
        actions.append({'profile': profile, 'status': 'dispatched'})
        # One operator request starts at most one publisher. A second POST
        # could replace the first queued publisher.
        break
    return actions


if __name__ == '__main__':
    try:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument('--historical-read-workers', type=int, choices=(1, 4), default=1)
        args = parser.parse_args()
        print(json.dumps({'schema': 1, 'actions': reconcile(historical_workers=args.historical_read_workers)}))
    except Exception as error:
        print('Decision reconciliation failed: ' + str(error), file=sys.stderr)
        sys.exit(2)
