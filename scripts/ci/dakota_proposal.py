"""Open a single draft per Dakota manifest, without updating any existing branch."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
from urllib.parse import urlencode

from github_api import get_json
from dakota_upstream import IMAGE, RELEASE, REVISION, WEB

PROJECT = 'closure-labs/finite'
API = 'repos/' + PROJECT
PREFIX = 'fix/dakota-qualification/'
PATHS = ('sources/dakota.json', 'sources/dakota-uki-verifier.json',
         'experiments/dakota-foundation/native/Containerfile')


def git(*args):
    return subprocess.check_output(['git', *args], text=True, timeout=90).strip()


def branch_for(candidate):
    if not RELEASE.fullmatch(candidate['release']) or not re.fullmatch('sha256:[0-9a-f]{64}', candidate['digest']):
        raise ValueError('Invalid Dakota observation')
    return PREFIX + 'stable-' + candidate['digest'][7:]


def should_create(branch, revision):
    # Include closed proposals so an explicitly declined update stays closed.
    query = urlencode({'state': 'all', 'head': 'closure-labs:' + branch, 'base': 'main', 'per_page': 2})
    pulls = get_json(f'{API}/pulls?{query}')
    if not isinstance(pulls, list) or len(pulls) > 1:
        raise ValueError('Ambiguous Dakota proposal history')
    if pulls:
        pull = pulls[0]
        if (pull['head']['ref'] != branch or pull['base']['ref'] != 'main'
                or any(pull[key]['repo']['full_name'] != PROJECT for key in ('base', 'head'))):
            raise ValueError('Unexpected Dakota proposal scope')
        print(f"Dakota proposal #{int(pull['number'])} already exists. Preserving its state and commits.")
        return False
    if get_json(API + '/git/ref/heads/main')['object']['sha'] != revision:
        print('Main advanced during Dakota observation. The next poll will retry.')
        return False
    return True


def review_name(candidate):
    # New image or trust inputs get a new observation even before an old
    # review expires. Unrelated merges must not restart large downloads.
    key = hashlib.sha256(json.dumps(candidate, sort_keys=True).encode())
    for path in PATHS:
        key.update(hashlib.sha256(Path(path).read_bytes()).digest())
    return 'dakota-pin-review-' + key.hexdigest()


def blocked_run(name):
    """A diagnostic can defer a scheduled download. It never authorizes a change."""
    history = get_json(f'{API}/actions/artifacts?name={name}&per_page=100')
    for entry in history['artifacts']:
        origin = entry.get('workflow_run') or {}
        run_id = origin.get('id')
        if (entry.get('name') != name or entry.get('expired') is not False
                or type(entry.get('size_in_bytes')) is not int or entry['size_in_bytes'] <= 0
                or origin.get('head_branch') != 'main' or not REVISION.fullmatch(origin.get('head_sha', ''))
                or type(run_id) is not int or run_id <= 0
                or origin.get('repository_id') != 1293375784 or origin.get('head_repository_id') != 1293375784):
            continue
        run = get_json(f'{API}/actions/runs/{run_id}')
        if (run.get('id') == run_id and run.get('path') == '.github/workflows/update-bluefin.yml'
                and run.get('head_branch') == 'main' and run.get('head_sha') == origin['head_sha']
                and run.get('event') in ('schedule', 'workflow_dispatch')
                and run.get('status') == 'completed' and run.get('conclusion') == 'failure'):
            return run_id
    return None


def same_proposal(existing, ref, revision):
    """Resume a lone push even if unrelated main changes landed in the meantime."""
    head = existing['object']['sha']
    if existing['ref'] != ref or not REVISION.fullmatch(head):
        return False
    commit = get_json(f'{API}/git/commits/{head}')
    if commit['sha'] != head or len(commit['parents']) != 1:
        return False
    parent = commit['parents'][0]['sha']
    if parent == revision:
        return commit['tree']['sha'] == git('write-tree')
    # The comparison must contain just one commit based on a main ancestor,
    # changing only the three files to the exact blobs we just reproduced.
    diff = get_json(f'{API}/compare/{revision}...{head}')
    files = diff.get('files', [])
    return (diff['ahead_by'] == 1 and diff['merge_base_commit']['sha'] == parent
            and len(files) == len(PATHS) and {f['filename'] for f in files} == set(PATHS)
            and all(f['status'] == 'modified' and f['sha'] == git('rev-parse', ':' + f['filename']) for f in files))


def publish(candidate, branch, revision):
    # Use only the three deterministic pin files. No credential ever goes to a
    # candidate checkout, an external action, or a merge queue.
    if set(git('diff', '--name-only', 'HEAD').splitlines()) != set(PATHS):
        raise ValueError('Unexpected Dakota proposal diff')
    pin = json.loads(Path(PATHS[0]).read_text())
    if any(pin.get(key) != value for key, value in candidate.items()):
        raise ValueError('Generated pins differ from the authenticated observation')
    review = ''
    if measured := os.environ.get('DAKOTA_REVIEWED_BOOTC'):
        lock = json.loads(Path(PATHS[1]).read_text())
        if (lock['bootcSha256'] != measured or not re.fullmatch(r'[0-9a-f]{64}', measured)
                or lock['sourceDigest'] != candidate['digest']):
            raise ValueError('Generated importer differs from the requested review')
        review = (f"**Importer changed** to `{lock['bootcVersion']}` with SHA-256 `{measured}`. "
                  "Review the exact binary change and isolated version check before approval.\n\n")
    identity = runpy.run_path(str(Path(__file__).with_name('bluefin-pr-identity.py')))
    bot = identity['bot_identity'](os.environ['APP_SLUG'], os.environ['EXPECTED_BOT'])
    git('add', '--', *PATHS)
    title = f"sources: qualify Dakota {candidate['release']} for Finite GNOME"
    ref = 'refs/heads/' + branch
    existing = get_json(f'{API}/git/ref/heads/{branch}', missing=True)
    if existing is None:
        email = f"{bot['id']}+{bot['login']}@users.noreply.github.com"
        git('-c', 'user.name=' + bot['login'], '-c', 'user.email=' + email, 'commit', '-m', title)
        # Empty expected value is a create-only lease. A competing push wins.
        git('-c', 'credential.helper=', '-c', 'credential.helper=!gh auth git-credential',
            'push', f'--force-with-lease={ref}:', 'https://github.com/' + PROJECT + '.git', 'HEAD:' + ref)
    elif not same_proposal(existing, ref, revision):
        raise ValueError('Refusing to adopt a different Dakota branch')
    body = (f"Update Finite GNOME to [Dakota {candidate['release']}]({WEB}/releases/tag/{candidate['release']}) "
            f"with kernel `{pin['kernelRelease']}`. The offline switch test uses `{pin['update']['release']}`.\n\n"
            f"Verified upstream image `{IMAGE}@{candidate['digest']}`\n\n"
            f"{review}Keep this draft out of the merge queue until **Qualify Finite GNOME** passes on the exact head. "
            "Review the boot and driver pins and obtain human approval before merging.")
    response = subprocess.check_output(['gh', 'api', API + '/pulls', '--method', 'POST', '--input', '-'],
                                       input=json.dumps(dict(head=branch, base='main', draft=True,
                                                             title=title, body=body)), text=True, timeout=60)
    print(json.loads(response)['html_url'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['plan', 'publish'])
    args = parser.parse_args()
    revision = os.environ['GITHUB_SHA']
    if (os.environ.get('GITHUB_REPOSITORY') != PROJECT or os.environ.get('GITHUB_REF') != 'refs/heads/main'
            or os.environ.get('GITHUB_EVENT_NAME') not in ('schedule', 'workflow_dispatch')
            or os.environ.get('GITHUB_ACTIONS') != 'true' or not REVISION.fullmatch(revision)
            or git('rev-parse', 'HEAD') != revision):
        raise ValueError('Dakota proposals require the observed main checkout')
    candidate = json.loads(os.environ['DAKOTA_CANDIDATE'])
    branch = branch_for(candidate)
    if not should_create(branch, revision):
        return
    if args.command == 'plan':
        name = review_name(candidate)
        blocked = blocked_run(name) if os.environ['GITHUB_EVENT_NAME'] == 'schedule' else None
        with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
            if blocked:
                print(f'blocked_run={blocked}', file=output)
            else:
                print(f'review_name={name}', file=output)
                print('create=true', file=output)
    else:
        publish(candidate, branch, revision)


if __name__ == '__main__':
    main()
