#!/usr/bin/env python3
"""Create reviewable, bot-authored decisions from authenticated hosted evidence."""
import argparse
import json
import os
from pathlib import Path
import sys
import subprocess

import decision_controller as controller
import decision_packets
from security_decisions import load_json


def propose_findings(args, origin, findings, directory):
    profiles = controller.scan_profiles(origin)
    if args.disposition == 'accepted':
        admission = controller.current_admission(directory, profiles)
        if all(result['status'] == 'covered' for result in admission.values()):
            return {'status': 'covered', 'profiles': list(profiles), 'proposalRequired': False}
    if any(controller.has_reused_evidence(directory / profile) for profile in profiles):
        if len(profiles) == 1 and profiles[0] in controller.NATIVE_PROFILES:
            raise ValueError('Native proposals require fresh same-run scan evidence')
        return controller.request_fresh_scans(origin)
    # Every current profile leaf must be explicitly superseded by this full snapshot.
    prior = controller.decision_ids(profiles)
    pending = controller.pending_proposal(findings, prior, profiles) if args.disposition == 'accepted' else None
    if pending:
        return pending
    packet = decision_packets.push(directory, origin)
    proposal = {'schema': 1, 'kind': 'security-findings', 'payload': {
        'profiles': list(profiles), 'findings': findings, 'disposition': args.disposition,
        'supersedes': prior, 'packet': packet,
        'rationale': args.rationale or 'Proposed acceptance of the complete native scan snapshot. A human maintainer must assess exposure and approve this PR.'}}
    return {'pullRequest': controller.propose(proposal, directory)}


def collect_published(args, origin):
    scopes, states = controller.published_audit_scopes(origin)
    if args.audit_scope != 'automatic' or args.disposition == 'rejected':
        target = ((args.audit_scope,) if args.audit_scope in controller.NATIVE_PROFILES else controller.PROFILES)
        if target not in scopes:
            raise ValueError('Requested published audit scope did not succeed in this run attempt')
        scopes = [target]
    artifacts = controller.collection(f'repos/{controller.REPOSITORY}/actions/runs/{origin["runId"]}/artifacts', 'artifacts')
    window = controller.producer_window(origin)
    results, failed = [], False
    for profiles in scopes:
        directory = args.packet_directory / profiles[0]
        try:
            identity, findings = controller.collect_scope(origin, artifacts, directory, profiles, window)
            results.append({'profiles': list(profiles), **propose_findings(args, identity, findings, directory)})
        except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError) as error:
            failed = True
            print(f'Published audit {", ".join(profiles)} could not be collected: {error}', file=sys.stderr)
            results.append({'profiles': list(profiles), 'status': 'collection-failed'})
    print(json.dumps({'status': 'published-audit', 'sourceRun': origin['runId'],
                      'profiles': states, 'results': results, 'authorizesPublication': False}))
    if failed:
        raise ValueError('One or more successful published audit jobs could not be authenticated and collected')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('collect', 'propose', 'revoke', 'propose-cutover'))
    parser.add_argument('--run', type=int)
    parser.add_argument('--native-build-scan', action='store_true', help='Collect the native scope of a unified build')
    parser.add_argument('--audit-scope', choices=('automatic', 'legacy', *controller.NATIVE_PROFILES), default='automatic')
    parser.add_argument('--kind', choices=('security-findings', 'security-revocation', 'release-set'))
    parser.add_argument('--packet-directory', type=Path, default=Path('.bluebuild/decision-packet'))
    parser.add_argument('--disposition', choices=('accepted', 'rejected'), default='accepted')
    parser.add_argument('--rationale')
    parser.add_argument('--decision-hash')
    parser.add_argument('--proposal', type=Path)
    args = parser.parse_args()
    controller.trusted_context()
    if args.audit_scope != 'automatic' and (args.command != 'collect' or args.native_build_scan):
        raise ValueError('Explicit audit scope is only valid for published audit collection')
    if args.command == 'propose-cutover':
        if (args.run is None or args.kind is not None or args.proposal is not None
                or args.decision_hash is not None or args.rationale is not None or args.disposition != 'accepted'):
            raise ValueError('Cutover accepts only a producer run and local native-evidence directory')
        print(json.dumps(controller.propose_cutover(args.run, args.packet_directory)))
        return
    if args.command == 'revoke':
        import decision_revocation
        proposal = decision_revocation.create(args.decision_hash, args.rationale, controller.REPOSITORY,
                                              os.environ.get('FINITE_REVIEW_BOT_LOGIN'),
                                              controller.ROOT / 'automation/decisions/security', github=controller.api)
        print(json.dumps({'pullRequest': controller.propose(proposal)}))
        return
    if args.command == 'collect':
        if args.disposition == 'rejected' and (not args.rationale or not args.rationale.strip()):
            raise ValueError('An explicit rejection rationale is required')
        source = controller.producer(args.run, controller.SCAN_PRODUCERS)
        if source['workflow'] == controller.PUBLISHED_AUDIT and not args.native_build_scan:
            collect_published(args, source)
            return
        if args.audit_scope != 'automatic':
            raise ValueError('Explicit audit scope requires a published audit producer')
        try:
            origin, findings = controller.collect(args.run, args.packet_directory,
                                                  native=args.native_build_scan, origin=source)
        except controller.NoImageWork as skipped:
            print(json.dumps({'schema': 1, 'status': 'no-image-work', 'sourceRun': skipped.origin['runId'],
                              'proposalRequired': False, 'authorizesPublication': False}))
            return
        except controller.ConsolidationRequired as required:
            print(json.dumps(controller.request_consolidation(required.origin)))
            return
        print(json.dumps(propose_findings(args, origin, findings, args.packet_directory)))
        return
    proposal = load_json(args.proposal)
    if proposal['kind'] != args.kind:
        raise ValueError('Proposal kind mismatch')
    print(json.dumps({'pullRequest': controller.propose(proposal, args.packet_directory)}))


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError) as error:
        print('Decision controller failed: ' + str(error), file=sys.stderr)
        sys.exit(2)
