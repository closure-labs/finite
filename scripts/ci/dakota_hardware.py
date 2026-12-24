"""Record a physical cutover test independently of publication and ISO withdrawal."""
import argparse
from datetime import datetime
import os
import re
import subprocess
import sys

from dakota_release_attestation import protected_dispatch, read_attested_publication
from dakota_release_transport import REPOSITORY, live_publication
from decision_controller import authority
from github_api import get_json
from release_set import GitHubClient


RC = re.compile(r'v[0-9]{4}\.[0-9]{2}\.[0-9]{2}\.[1-9][0-9]*-rc\.1')
BOT = {'type': 'Bot', 'login': 'github-actions[bot]', 'id': 41898282}
URL = f'https://github.com/{REPOSITORY}'
ISSUES = 'issues?state=all&creator=github-actions%5Bbot%5D'


def timestamp(value):
    if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ', value):
        raise ValueError('Invalid hardware evidence timestamp')
    return datetime.fromisoformat(value)


def candidate(client, tag):
    if client.repository != REPOSITORY or not isinstance(tag, str) or not RC.fullmatch(tag):
        raise ValueError('Expected the exact Finite cutover RC tag')
    publication = read_attested_publication(client, tag)
    if (not publication or publication['schema'] != 3 or publication['tag'] != tag
            or publication['channel'] != 'rc' or publication['nativeImage'] != 'ghcr.io/closure-labs/finite'):
        raise ValueError('An authenticated Finite cutover RC is required')
    release = live_publication(client, publication)
    if release.get('prerelease') is not True:
        raise ValueError('Cutover hardware evidence requires an immutable prerelease')
    return publication, timestamp(release['published_at'])


def command(publication, result):
    return (f'/decider hardware-{result} {publication["tag"]} {publication["isoSha256"]} '
            f'{publication["baseManifest"]}')


def ticket(publication):
    tag = publication['tag']
    receipt = f'{URL}/releases/tag/{tag}'
    guide = f'{URL}/blob/main/docs/dakota-physical-pilot.md'
    run = f'{URL}/actions/runs/{publication["producerRun"]}/attempts/{publication["producerAttempt"]}'
    body = '\n'.join([
        f'<!-- finite-cutover-hardware {tag} {publication["releaseId"]} -->',
        f'Test the [published Finite RC]({receipt}) on authorized spare hardware. '
        f'[Check the exact qualification]({run}).',
        '',
        f'- ISO SHA-256 `{publication["isoSha256"]}`',
        f'- Origin `{publication["nativeImage"]}@{publication["baseManifest"]}`',
        '',
        f'[Authenticate the complete ISO]({guide}#download-verify-and-install-dakota) before a clean installation.',
        f'Follow the [physical checklist]({guide}#record-the-result). Record hardware model, provider, '
        'Secure Boot, TPM and recovery unlock, shared Nix store, desktop and AppArmor results. '
        'Keep recovery keys, private paths and raw logs out of this issue.',
        '',
        'Only after all checks pass, a current Super Admin with maintain or admin access must post '
        'this exact line in a separate, unedited issue comment.',
        '',
        f'```text\n{command(publication, "pass")}\n```',
        '',
        'To block promotion after a failure, report the failing check and post this line separately.',
        '',
        f'```text\n{command(publication, "fail")}\n```',
        '',
        'Closing the issue grants no approval. Withdrawal requires a separate explicit proposal.',
    ])
    return {'title': f'Check Finite cutover hardware for {tag}', 'body': body}


def validate_issue(issue, expected, published):
    user = issue.get('user') or {}
    if (issue.get('pull_request') is not None or issue.get('state') not in ('open', 'closed')
            or any(user.get(k) != v for k, v in BOT.items())
            or any(issue.get(k) != v for k, v in expected.items())
            or type(issue.get('id')) is not int or issue['id'] < 1
            or type(issue.get('number')) is not int or issue['number'] < 1
            or issue.get('html_url') != f'{URL}/issues/{issue["number"]}'
            or timestamp(issue.get('created_at')) < published):
        raise ValueError('Hardware issue differs from the exact authenticated cutover RC')
    return issue


def find_issue(client, expected, published):
    found = None
    marker = expected['body'].splitlines()[0]
    for issue in authority.collection(client.api, ISSUES):
        if not isinstance(issue, dict):
            raise ValueError('Invalid hardware issue page')
        if issue.get('title') != expected['title'] and marker not in (issue.get('body') or ''):
            continue
        if found is not None:
            raise ValueError('Ambiguous cutover hardware issues')
        found = validate_issue(issue, expected, published)
    return found


def ensure_issue(client, tag, *, inspected_id=None):
    """A serialized protected dispatch can recover a lost POST response by rediscovery."""
    publication, published = candidate(client, tag)
    if inspected_id is not None and publication['releaseId'] != inspected_id:
        raise ValueError('Hardware release changed after public verification')
    expected = ticket(publication)
    existing = find_issue(client, expected, published)
    if existing is not None:
        return existing['number']
    return validate_issue(client.api('issues', 'POST', expected), expected, published)['number']


def verify_pass(client, tag):
    """Recheck the live RC, issue and human authority immediately before promotion. GET only."""
    publication, published = candidate(client, tag)
    expected = ticket(publication)
    issue = find_issue(client, expected, published)
    if issue is None:
        raise authority.HumanDecisionRequired('The cutover RC has no hardware issue')
    number = issue['number']
    comments = authority.collection(client.api, f'issues/{number}/comments')
    if type(issue.get('comments')) is not int or len(comments) != issue['comments']:
        raise ValueError('Incomplete cutover hardware comments')

    def api(path):
        return get_json(path, environment=client.environment)

    members = authority.approver_members(api)
    passed, failed = command(publication, 'pass'), command(publication, 'fail')
    decision, previous = None, 0
    for comment in comments:
        if (type(comment.get('id')) is not int or comment['id'] <= previous
                or comment.get('issue_url') != f'https://api.github.com/repos/{REPOSITORY}/issues/{number}'):
            raise ValueError('Invalid cutover hardware comment identity or order')
        previous = comment['id']
        if comment.get('body') not in (passed, failed):
            continue
        if not authority.eligible(api, REPOSITORY, comment.get('user'), members):
            continue
        if (comment.get('created_at') != comment.get('updated_at')
                or timestamp(comment.get('created_at')) < timestamp(issue['created_at'])):
            raise ValueError('Edited or stale cutover hardware decision')
        decision = comment
    if decision is None or decision['body'] != passed:
        raise authority.HumanDecisionRequired('Missing an exact current hardware pass on the cutover RC')
    # List and detail responses can have different optional metadata. Compare
    # the issue and decision identities, contents, chronology and live authority.
    current = client.api(f'issues/comments/{decision["id"]}')
    latest = validate_issue(client.api(f'issues/{number}'), expected, published)
    if (any(current.get(k) != decision[k] for k in ('id', 'issue_url', 'created_at', 'updated_at', 'body'))
            or any(current['user'].get(k) != decision['user'][k] for k in ('id', 'type', 'login'))
            or any(latest.get(k) != issue[k] for k in ('id', 'number', 'created_at', 'updated_at', 'comments'))
            or authority.approver_members(api) != members
            or not authority.eligible(api, REPOSITORY, decision['user'], members)):
        raise ValueError('Hardware decision or reviewer changed during verification')
    live_publication(client, publication)
    return publication


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--tag', required=True)
    args = parser.parse_args()
    protected_dispatch()
    number = ensure_issue(GitHubClient(REPOSITORY), args.tag, inspected_id=int(os.environ['RELEASE_ID']))
    with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as summary:
        print(f'[Record physical cutover results]({URL}/issues/{number})', file=summary)


if __name__ == '__main__':
    try:
        main()
    except (ValueError, TypeError, KeyError, OSError, RuntimeError, subprocess.SubprocessError) as error:
        sys.exit(f'Finite hardware issue stopped: {error}')
