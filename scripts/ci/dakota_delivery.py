"""Coordinate protected Finite releases. Each writer independently checks its inputs."""
import argparse
from datetime import datetime, timezone
import os
from pathlib import Path
import tempfile

import dakota_native_origin as origin
import dakota_published_audit as audit
import dakota_release_attestation as attestation
import dakota_release_candidate as candidate
import dakota_release_transport as transport
import dakota_security as security
from dakota_release_candidate import REPOSITORY, require, matches
from release_set import GitHubClient


def merged_pull(client, sha):
    rows = client.api(f'commits/{sha}/pulls?per_page=100')
    require(isinstance(rows, list) and len(rows) < 100, 'Incomplete merged pull inventory')
    found = [row for row in rows if row['merge_commit_sha'] == sha and row['merged_at']
             and matches(candidate.BRANCH, row['head']['ref']) and candidate.repository(row['head']['repo'])]
    if not found:
        return None
    require(len(found) == 1, 'Ambiguous merged qualification')
    pull = client.api(f"pulls/{found[0]['number']}")
    require(pull['merge_commit_sha'] == sha and pull['number'] == found[0]['number'],
            'Merged candidate changed during discovery')
    return pull


def producer(publication):
    return publication['producerRun'], publication['producerAttempt'], publication['qualificationPr']


def next_tag(client, pull, ids):
    stable = audit.latest_pilot(client, 'stable', allow_missing=True)
    rc = audit.latest_pilot(client, 'rc', allow_missing=True)
    # A retry of an already-public candidate must reuse the exact same version.
    day = candidate.stamp(pull['merged_at']).date()
    number = 1
    for release in (stable, rc):
        if release is None:
            continue
        _, tag, _ = release
        previous = attestation.previous_release(client, release)
        if producer(previous) == ids:
            require(previous['qualificationMerge'] == pull['merge_commit_sha'], 'Wrong qualification for retry')
            return tag
        date, sequence = transport.version(tag)
        require(date <= day, 'Cannot deliver a candidate from an earlier day')
        if date == day:
            number = max(number, sequence + 1)
    return f'v{day:%Y.%m.%d}.{number}' + ('' if stable else '-rc.1')


def plan(client, sha, pr=None):
    import dakota_preflight as preflight

    pin = candidate.object_json((candidate.ROOT / 'sources/dakota.json').read_bytes())
    if pin['nativeImage'] != transport.FINITE_IMAGE:
        require(pr is None, 'Only canonical Finite qualifications can be delivered')
        return None
    pull = client.api(f'pulls/{pr}') if pr else merged_pull(client, sha)
    if pull is None:
        return None
    require(pull['merged'] is True and matches(candidate.BRANCH, pull['head']['ref'])
            and candidate.repository(pull['head']['repo']) and pull['base']['ref'] == 'main'
            and candidate.repository(pull['base']['repo']), 'Expected an exact merged Finite candidate')
    run, attempt = preflight.push(client, pull['head']['sha'], pull['head']['ref'])
    ids = run, attempt, pull['number']
    selected, pins, *_ = candidate.verify_producer(client, *ids, sha)
    require(pins['dakota.json'] == pin and selected.merge == pull['merge_commit_sha'],
            'Reviewed and protected candidate pins differ')
    return ids, next_tag(client, pull, ids)


def inputs(ids, tag):
    require(all(type(n) is int and n > 0 for n in ids) and ids[1] <= 999
            and transport.release_channel(tag) in ('rc', 'stable'), 'Invalid Finite dispatch')
    return dict(qualification_run=str(ids[0]), qualification_attempt=str(ids[1]),
                qualification_pr=str(ids[2]), release_tag=tag)


def dispatch(client, workflow, ids, tag):
    payload = inputs(ids, tag)
    if workflow == 'dakota-iso-reconciliation.yml':
        payload['operation'] = 'publish'
    else:
        require(workflow == 'dakota-native-origin.yml', 'Unknown delivery target')
    client.api('actions/workflows/' + workflow + '/dispatches', 'POST', {'ref': 'main', 'inputs': payload})


def checked_publication(client, tag, release_id):
    channel = transport.release_channel(tag)
    require(channel in ('rc', 'stable') and type(release_id) is int and release_id > 0,
            'Expected a canonical, public Finite release')
    current = audit.latest_pilot(client, channel)
    require(current[1:] == (tag, release_id), 'Superseded Finite release')
    receipt = attestation.previous_release(client, current)
    require(receipt['schema'] == 3 and receipt['channel'] == channel, 'Unexpected publication schema or channel')
    return receipt


def inspect(client, tag, release_id, temp):
    # audit verifies this exact release ID and rechecks the immutable assets,
    # latest selection and signed manifest after the public ISO download.
    inventory = temp / 'finite-inventory'
    note, pin, foundation = audit.audit(client, verify_iso=True, vendor_output=temp / 'finite-vendor',
                                       output=inventory, tag=tag, release_id=release_id)
    sbom, _ = audit.read_inventory_file(inventory / security.CATALOG)
    scan, _ = audit.read_inventory_file(inventory / security.SCAN)
    result = security.assess(sbom, scan, pin, foundation['rev'], security.local_policy(), datetime.now(timezone.utc))
    security.check(result)
    return note, result['expiresAt']


def hardware_event(client, event):
    import dakota_hardware as hardware

    issue, comment = event['issue'], event['comment']
    require(event['action'] == 'created' and candidate.repository(event['repository'])
            and 'pull_request' not in issue and comment['user']['type'] == 'User'
            and issue['user']['id'] == hardware.BOT['id'], 'Unexpected hardware issue event')
    fields = comment['body'].split()
    require(len(fields) == 5 and fields[:2] == ['/decider', 'hardware-pass'], 'Invalid hardware command')
    tag = fields[2]
    publication, published = hardware.candidate(client, tag)
    hardware.validate_issue(issue, hardware.ticket(publication), published)
    require(comment['body'] == hardware.command(publication, 'pass')
            and comment['issue_url'] == issue['url'], 'Wrong hardware comment or issue identity')
    return tag


def signoff(client, tag):
    import dakota_hardware as hardware

    require(transport.release_channel(tag) == 'rc' and not audit.latest_pilot(client, 'stable', allow_missing=True),
            'Only a first cutover can use physical signoff')
    receipt = hardware.verify_pass(client, tag)
    require(checked_publication(client, tag, receipt['releaseId']) == receipt, 'Superseded hardware decision')
    return producer(receipt), tag.removesuffix('-rc.1')


def make_latest(client, receipt):
    tag, release_id = receipt['tag'], receipt['releaseId']
    require(receipt['channel'] == 'stable' and checked_publication(client, tag, release_id) == receipt,
            'Release changed before Latest update')
    current = client.api('releases/latest', missing=True)
    if not current or current['id'] != release_id:
        security.require_fresh_decision(os.environ['INSPECTION_EXPIRES_AT'])
        client.api(f'releases/{release_id}', 'PATCH', {'make_latest': 'true'})
    current = client.api('releases/latest')
    require(current['id'] == release_id and current['tag_name'] == tag and current['immutable'] is True,
            'GitHub Latest did not converge on the exact immutable release')


def activate(client, reader, tag, release_id, revision, work):
    require(transport.release_channel(tag) == 'stable', 'An RC cannot move stable')
    receipt = checked_publication(client, tag, release_id)
    ids = producer(receipt)
    public = origin.isolated_environment(work / 'public')
    private = origin.isolated_environment(work / 'private')
    pin = audit.qualified_pin(client, receipt)
    require(pin['nativeImage'] == transport.FINITE_IMAGE and pin['nativeDigest'] == receipt['baseManifest'],
            'Authenticated release does not name the exact Finite digest')
    origin.verify_candidate(pin, ids, public)
    reference, _ = origin.signed_reference(pin, ids)
    stable = 'docker://' + transport.FINITE_IMAGE + ':stable'
    origin.command(['skopeo', 'login', '--authfile', private['REGISTRY_AUTH_FILE'],
                    '--username', os.environ['GITHUB_ACTOR'], '--password-stdin', 'ghcr.io'],
                   private, data=os.environ['GH_TOKEN'].encode())

    def recheck():
        attestation.require_immutable_releases(reader)
        selected, pins, *_ = candidate.verify_producer(reader, *ids, revision)
        require(selected.merge == receipt['qualificationMerge'] and pins['dakota.json'] == pin,
                'Candidate superseded on main')
        policy = GitHubClient(REPOSITORY)
        policy.environment = reader.env.copy()
        attestation.promotion_authority(policy, reader, receipt, activating=True)

    recheck()
    if audit.latest_pilot(client, 'stable', allow_missing=True, preceding=(tag, release_id)) is None:
        listing = origin.command(['skopeo', 'list-tags', '--no-creds', 'docker://' + pin['nativeImage']], public)
        tags = candidate.object_json(listing.stdout)['Tags']
        require(isinstance(tags, list) and all(isinstance(item, str) for item in tags),
                'Incomplete initial registry tag inventory')
        if 'stable' in tags:
            origin.verify_origin(pin, ids, public)
    require(checked_publication(client, tag, release_id) == receipt, 'Release changed during activation')
    security.require_fresh_decision(os.environ['INSPECTION_EXPIRES_AT'])
    origin.command(['skopeo', 'copy', '--preserve-digests', '--retry-times', '2',
                    'docker://' + reference, stable], private, timeout=600)
    origin.verify_origin(pin, ids, public)
    recheck()
    make_latest(client, receipt)
    origin.verify_origin(pin, ids, public)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('start', 'publish', 'signoff', 'inspect', 'activate'))
    cmd = parser.parse_args().command
    token = os.environ.pop('FINITE_DAKOTA_SETTINGS_TOKEN', '')
    client = GitHubClient(REPOSITORY)
    tag = os.environ.get('RELEASE_TAG', '')
    if cmd in ('start', 'signoff'):
        revision = os.environ['GITHUB_SHA']
        require(os.environ['GITHUB_WORKFLOW_REF'] == f'{REPOSITORY}/.github/workflows/finite-delivery.yml@refs/heads/main'
                and os.environ['GITHUB_REF_PROTECTED'] == 'true' and os.environ['GITHUB_REF'] == 'refs/heads/main'
                and os.environ['GITHUB_EVENT_NAME'] in ('push', 'workflow_dispatch', 'issue_comment')
                and matches(candidate.COMMIT, revision), 'Delivery requires protected main')
        if cmd == 'start':
            require(os.environ['GITHUB_EVENT_NAME'] in ('push', 'workflow_dispatch'), 'Unexpected delivery event')
            pr = None
            if os.environ['GITHUB_EVENT_NAME'] == 'workflow_dispatch':
                raw = os.environ.get('QUALIFICATION_PR', '')
                require(not tag and matches(r'[1-9][0-9]{0,19}', raw),
                        'Retry requires exactly one merged qualification PR number or accepted RC tag')
                pr = int(raw)
            planned = plan(client, revision, pr)
            if planned:
                dispatch(client, 'dakota-native-origin.yml', *planned)
        else:
            require(os.environ['GITHUB_EVENT_NAME'] in ('workflow_dispatch', 'issue_comment'), 'Hardware event required')
            with tempfile.TemporaryDirectory() as home:
                policy = GitHubClient(REPOSITORY)
                policy.environment = attestation.PolicyReader(token, home).env
                if os.environ['GITHUB_EVENT_NAME'] == 'issue_comment':
                    event = candidate.object_json(Path(os.environ['GITHUB_EVENT_PATH']).read_bytes())
                    tag = hardware_event(policy, event)
                dispatch(client, 'dakota-iso-reconciliation.yml', *signoff(policy, tag))
    elif cmd == 'publish':
        origin.protected_revision()
        ids = tuple(int(os.environ['QUALIFICATION_' + key]) for key in ('RUN', 'ATTEMPT', 'PR'))
        dispatch(client, 'dakota-iso-reconciliation.yml', ids, tag)
    else:
        revision = attestation.protected_dispatch()
        if cmd == 'inspect':
            if os.environ['RELEASE_ID']:
                release_id = int(os.environ['RELEASE_ID'])
            else:
                require(transport.release_channel(tag) == 'rc', 'Expected recovery of a test RC')
                release_id = audit.latest_pilot(client, 'rc')[2]
            note, expires = inspect(client, tag, release_id, Path(os.environ['RUNNER_TEMP']))
            with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as output:
                print(note, file=output)
            with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
                print(f'tag={tag}', file=output)
                print(f'release_id={release_id}', file=output)
                print(f'expires_at={expires}', file=output)
        else:
            with tempfile.TemporaryDirectory() as directory:
                reader = attestation.PolicyReader(token, directory)
                activate(client, reader, tag, int(os.environ['RELEASE_ID']), revision, Path(directory))


if __name__ == '__main__':
    main()
