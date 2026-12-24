"""Create one immutable qualification draft from the validated Finite inputs."""
import argparse
import base64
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


FOUNDATION = ('.tack/pins.toml', '.tack/pins.lock.json', 'sources/foundation.json')
LOCKS = ('flake.lock', 'devenv.lock')
ALLOWED = set((*PATHS, *FOUNDATION, *LOCKS))
LIMIT = 96 * 1024  # Below the runner's per-environment-variable limit.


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


def same_proposal(existing, ref, revision, paths):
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
    # changing only the selected files to the exact blobs we just reproduced.
    diff = get_json(f'{API}/compare/{revision}...{head}')
    files = diff.get('files', [])
    return (diff['ahead_by'] == 1 and diff['merge_base_commit']['sha'] == parent
            and len(files) == len(paths) and {f['filename'] for f in files} == paths
            and all(f['status'] == 'modified' and f['sha'] == git('rev-parse', ':' + f['filename']) for f in files))


def enabled():
    pin = json.loads(Path(PATHS[0]).read_text())
    return (pin.get('nativeImage') == 'ghcr.io/closure-labs/finite'
            and Path('scripts/ci/dakota_preflight.py').is_file()
            and Path('.github/workflows/dakota-ready.yml').is_file()
            and 'from dakota_preflight import route' in Path('scripts/ci/validation-preflight.py').read_text())


def available(revision):
    """One open same-repository qualification, including manually maintained drafts."""
    pulls = get_json(f'{API}/pulls?state=open&base=main&per_page=100')
    if not isinstance(pulls, list) or len(pulls) >= 100:
        raise ValueError('Incomplete open PR inventory')
    for pull in pulls:
        head = pull['head']
        if head['ref'].startswith(PREFIX) and (head.get('repo') or {}).get('full_name') == PROJECT:
            print(f"Qualification #{int(pull['number'])} is active. Leaving its head unchanged.")
            return False
    if get_json(API + '/git/ref/heads/main')['object']['sha'] != revision:
        print('Main advanced. Recompute the batch from the next poll.')
        return False
    return True


def output(**values):
    with open(os.environ['GITHUB_OUTPUT'], 'a') as out:
        for key, value in values.items():
            print(key + '=' + str(value), file=out)


def plan(candidate, revision):
    scope = os.environ['SCOPE']
    if scope not in ('daily', 'all', 'dakota', 'locks', 'foundation'):
        raise ValueError('Unknown Finite candidate scope')
    foundation = scope in ('daily', 'all', 'foundation')
    locks = scope in ('locks', 'all')
    dakota = scope in ('daily', 'all', 'dakota') and os.environ['DAKOTA_CHANGED'] == 'true'
    if (os.environ.get('FOUNDATION_VERSION') and not foundation
            or os.environ.get('REVIEW_REQUESTED') == 'true' and not dakota):
        raise ValueError('Explicit review inputs do not match the selected updates')
    if not enabled():
        # Allow a pre-cutover measurement, never an automated legacy draft.
        if os.environ['GITHUB_EVENT_NAME'] != 'workflow_dispatch' or not dakota:
            print('Waiting for the Finite registry and qualification gate cutover.')
            return
        foundation = locks = False
    if not available(revision):
        return
    if dakota:
        # Honor previous digest-only proposals through cutover.
        dakota = should_create(branch_for(candidate), revision)
    if not (dakota or foundation or locks):
        print('No selected update.')
        return
    name = review_name(candidate) if dakota else ''
    if dakota and os.environ['GITHUB_EVENT_NAME'] == 'schedule':
        blocked = blocked_run(name)
        if blocked:
            output(blocked_run=blocked)
            return
    output(create='true', review_name=name, dakota=str(dakota).lower(),
           foundation=str(foundation).lower(), locks=str(locks).lower())


def validate_paths(paths):
    if not paths <= ALLOWED or (paths.intersection(PATHS) and not set(PATHS) <= paths):
        raise ValueError('Unexpected Dakota proposal diff')
    if paths.intersection(FOUNDATION) and not {'sources/foundation.json', '.tack/pins.lock.json'} <= paths:
        raise ValueError('Incomplete Foundation proposal')


def batch():
    if not enabled():
        print('Pre-cutover measurement only. No draft will be opened.')
        return
    paths = set(git('diff', '--name-only', 'HEAD').splitlines())
    validate_paths(paths)
    for key, group in [('DAKOTA', PATHS), ('FOUNDATION', FOUNDATION), ('LOCKS', LOCKS)]:
        if (os.environ.get('INCLUDE_' + key) == 'true') != bool(paths.intersection(group)):
            raise ValueError('Proposal differs from selected updates: ' + key)
    if not paths:
        print('All selected Finite inputs are current.')
        return
    git('diff', '--check', 'HEAD')
    data = {}
    for path in sorted(paths):
        file = Path(path)
        if file.resolve() != file.absolute() or not file.is_file() or file.stat().st_size > LIMIT:
            raise ValueError('Unexpected generated file')
        data[path] = file.read_bytes().decode('utf-8')
    bundle = base64.b64encode(json.dumps(data).encode()).decode()
    if len(bundle) > LIMIT:
        raise ValueError('Finite inputs exceed the bounded job handoff')
    output(changed='true', bundle=bundle)


def stage():
    """Only Git blobs cross from the generator to the fresh trusted checkout."""
    encoded = os.environ['FINITE_INPUT_BUNDLE']
    if len(encoded) > LIMIT or git('status', '--porcelain'):
        raise ValueError('Invalid Finite input bundle or dirty author checkout')
    files = json.loads(base64.b64decode(encoded, validate=True))
    if not isinstance(files, dict) or not files:
        raise ValueError('Missing Finite input files')
    validate_paths(set(files))
    for path, value in files.items():
        if (not isinstance(value, str) or not value.endswith('\n') or '\0' in value or '\r' in value
                or not git('ls-files', '--stage', '--', path).startswith('100644 ')):
            raise ValueError('Invalid Finite input file')
        blob = subprocess.check_output(['git', 'hash-object', '-w', '--stdin'], input=value.encode(), timeout=20)
        git('update-index', '--cacheinfo', '100644,' + blob.decode().strip() + ',' + path)
    if set(git('diff', '--cached', '--name-only').splitlines()) != set(files):
        raise ValueError('Finite input handoff includes unchanged files')
    git('diff', '--cached', '--check')


def staged_proposal(candidate):
    paths = set(git('diff', '--cached', '--name-only').splitlines())
    if not paths:
        raise ValueError('No staged qualification inputs')
    validate_paths(paths)
    # The key includes every final pin and lock, independent of unrelated merges.
    inventory = git('ls-files', '--stage', '--', *sorted(ALLOWED))
    branch = PREFIX + 'inputs-' + hashlib.sha256(inventory.encode()).hexdigest()
    details = []
    if paths.intersection(PATHS):
        pin = json.loads(git('show', ':' + PATHS[0]))
        if any(pin.get(key) != value for key, value in candidate.items()):
            raise ValueError('Generated pins differ from the authenticated observation')
        details.append(f"Dakota [{candidate['release']}]({WEB}/releases/tag/{candidate['release']}) "
                       f"at `{IMAGE}@{candidate['digest']}` with kernel `{pin['kernelRelease']}`. "
                       f"Offline switch target `{pin['update']['release']}`.")
        if measured := os.environ.get('DAKOTA_REVIEWED_BOOTC'):
            lock = json.loads(git('show', ':' + PATHS[1]))
            if (lock['bootcSha256'] != measured or not re.fullmatch(r'[0-9a-f]{64}', measured)
                    or lock['sourceDigest'] != candidate['digest']):
                raise ValueError('Generated importer differs from the requested review')
            details.append(f"**Importer changed** to `{lock['bootcVersion']}` with SHA-256 `{measured}`. "
                           "Review the binary change and isolated version check.")
    if paths.intersection(FOUNDATION):
        source = json.loads(git('show', ':sources/foundation.json'))
        if not REVISION.fullmatch(source['rev']):
            raise ValueError('Invalid Foundation revision')
        details.append(f"CI-qualified Foundation revision `{source['rev']}`.")
    if paths.intersection(LOCKS):
        details.append('Validated general Nix and devenv locks.')
    body = '\n\n'.join([*details, 'Keep this draft out of the merge queue until full Finite qualification '
                         'succeeds and an eligible maintainer approves the exact head.'])
    return branch, paths, body


def publish(branch, revision, paths, body):
    identity = runpy.run_path(str(Path(__file__).with_name('bluefin-pr-identity.py')))
    bot = identity['bot_identity'](os.environ['APP_SLUG'], os.environ['EXPECTED_BOT'])
    title = 'inputs: qualify Finite ' + branch.rsplit('-', 1)[-1][:12]
    ref = 'refs/heads/' + branch
    existing = get_json(f'{API}/git/ref/heads/{branch}', missing=True)
    if existing is None:
        email = f"{bot['id']}+{bot['login']}@users.noreply.github.com"
        git('-c', 'user.name=' + bot['login'], '-c', 'user.email=' + email, 'commit', '-m', title)
        # Never update an existing candidate. A competing push wins.
        git('-c', 'credential.helper=', '-c', 'credential.helper=!gh auth git-credential',
            'push', f'--force-with-lease={ref}:', 'https://github.com/' + PROJECT + '.git', 'HEAD:' + ref)
    elif not same_proposal(existing, ref, revision, paths):
        raise ValueError('Refusing to adopt a different Dakota branch')
    response = subprocess.check_output(['gh', 'api', API + '/pulls', '--method', 'POST', '--input', '-'],
                                       input=json.dumps(dict(head=branch, base='main', draft=True,
                                                             title=title, body=body)), text=True, timeout=60)
    print(json.loads(response)['html_url'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['plan', 'batch', 'stage', 'publish'])
    args = parser.parse_args()
    revision = os.environ['GITHUB_SHA']
    if (os.environ.get('GITHUB_REPOSITORY') != PROJECT or os.environ.get('GITHUB_REF') != 'refs/heads/main'
            or os.environ.get('GITHUB_REF_PROTECTED') != 'true'
            or os.environ.get('GITHUB_EVENT_NAME') not in ('schedule', 'workflow_dispatch')
            or os.environ.get('GITHUB_ACTIONS') != 'true' or not REVISION.fullmatch(revision)
            or git('rev-parse', 'HEAD') != revision):
        raise ValueError('Finite proposals require the protected main checkout')
    candidate = json.loads(os.environ['DAKOTA_CANDIDATE'])
    branch_for(candidate)
    if args.command == 'plan':
        plan(candidate, revision)
    elif args.command == 'batch':
        batch()
    else:
        if not enabled():
            raise ValueError('Finite qualification cutover is incomplete')
        if args.command == 'stage':
            stage()
        branch, paths, body = staged_proposal(candidate)
        if args.command == 'publish' and branch != os.environ['EXPECTED_BRANCH']:
            raise ValueError('Staged Finite inputs changed before publication')
        if not available(revision) or not should_create(branch, revision):
            return
        if args.command == 'stage':
            output(branch=branch)
        else:
            publish(branch, revision, paths, body)


if __name__ == '__main__':
    main()
