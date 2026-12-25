#!/usr/bin/env python3
"""Report whether the upstream completed-download 416 fix has been released.

The native Nix backport (docs/native-nix-resume-backport.md) may be retired
only when all four conditions hold, in this order:

1. DeterminateSystems/nix-src#750 is closed and NixOS/nix#16722 is closed
   or the competing NixOS/nix#17084 is merged;
2. a stable nix-src release was published after #750 closed;
3. content proof: src/libstore/filetransfer.cc at that release tag handles
   HTTP 416 with a Content-Range total equal to the bytes already written;
4. behaviour proof: tests/nix/completed-resume-416.py passes against the
   released binary.

Conditions 1-3 are cheap reads and gate whether condition 4 runs. Issue state
alone is never trusted, and only condition 4 authorises the proposal. The
script changes nothing; it prints JSON evidence for every condition.
"""
import argparse
from datetime import datetime
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import github_api  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
ISSUE = ('DeterminateSystems/nix-src', 750)
UPSTREAM = ('NixOS/nix', 16722)
SOURCE = 'src/libstore/filetransfer.cc'
TAG = re.compile(r'v(\d+)\.(\d+)\.(\d+)')
# Distinguishing properties of the fix, not of one spelling of it: the status,
# the header, the unsatisfied-range form that carries the complete length, and
# a comparison of that length with the bytes already delivered to the sink.
TOKENS = (
    ('status416', re.compile(r'\b416\b')),
    ('contentRangeHeader', re.compile(r'content-range', re.IGNORECASE)),
    ('unsatisfiedRangeForm', re.compile(r'bytes \*/')),
    ('equalsBytesWritten', re.compile(r'==\s*writtenToSink\b|\bwrittenToSink\s*==')),
)


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def timestamp(value):
    if type(value) is not str or not re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ', value):
        raise ValueError('Invalid GitHub timestamp')
    return datetime.fromisoformat(value.replace('Z', '+00:00'))


def upstream_closed(get_json):
    issue = get_json(f'repos/{ISSUE[0]}/issues/{ISSUE[1]}')
    number = UPSTREAM[1]
    pull = get_json(f'repos/{UPSTREAM[0]}/pulls/{number}')
    if issue.get('state') == 'closed' and pull.get('state') == 'open':
        alternative = get_json(f'repos/{UPSTREAM[0]}/pulls/17084')
        if alternative.get('state') not in ('open', 'closed'):
            raise ValueError('Unexpected #17084 state')
        if alternative['state'] == 'closed' and alternative.get('merged') is True:
            number, pull = 17084, alternative
    if issue.get('state') not in ('open', 'closed') or pull.get('state') not in ('open', 'closed'):
        raise ValueError('Unexpected upstream issue state')
    closed = issue['state'] == 'closed'
    if closed:
        timestamp(issue.get('closed_at'))
    return {
        'met': closed and pull['state'] == 'closed',
        'issue': {'reference': f'{ISSUE[0]}#{ISSUE[1]}', 'state': issue['state'],
                  'stateReason': issue.get('state_reason'), 'closedAt': issue.get('closed_at')},
        'pullRequest': {'reference': f'{UPSTREAM[0]}#{number}', 'state': pull['state'],
                        'merged': pull.get('merged') is True, 'mergedAt': pull.get('merged_at'),
                        'closedAt': pull.get('closed_at')},
    }


def later_release(get_json, closed_at):
    """Newest stable release published strictly after the issue closed."""
    releases = get_json(f'repos/{ISSUE[0]}/releases?per_page=30')
    if type(releases) is not list:
        raise ValueError('Unexpected release listing')
    closed, stable = timestamp(closed_at), []
    for release in releases:
        tag = release.get('tag_name')
        match = TAG.fullmatch(tag) if type(tag) is str else None
        if not match or release.get('draft') is not False or release.get('prerelease') is not False:
            continue
        stable.append((tuple(int(part) for part in match.groups()), tag, release.get('published_at')))
    stable.sort(reverse=True)
    newest = stable[0] if stable else None
    met = newest is not None and timestamp(newest[2]) > closed
    return {'met': met, 'issueClosedAt': closed_at,
            'tag': newest[1] if newest else None, 'publishedAt': newest[2] if newest else None,
            'version': '.'.join(map(str, newest[0])) if newest else None}


def content_proof(text):
    """Every token must be present; the matched lines are the evidence."""
    lines, matches, missing = text.splitlines(), [], []
    for name, pattern in TOKENS:
        found = [(number, line.strip()[:200]) for number, line in enumerate(lines, 1) if pattern.search(line)]
        if not found:
            missing.append(name)
        # Prefer the line that states the comparison when several lines match.
        found.sort(key=lambda item: 'writtenToSink' not in item[1])
        matches.extend({'token': name, 'line': number, 'text': line} for number, line in found[:2])
    return {'met': not missing, 'file': SOURCE, 'missing': missing, 'matches': matches}


def fetch_source(tag):
    fetch = load('finite_http_get', Path(__file__).with_name('http-get.py')).fetch
    return fetch(f'https://raw.githubusercontent.com/{ISSUE[0]}/{tag}/{SOURCE}').decode('utf-8', 'replace')


def resolve_binary(tag):
    """Fetch the released Nix from the binary cache; never build it.

    --max-jobs 0 turns a cache miss into a failure, which reports the fix as
    not yet proven instead of starting the half-hour source build this watcher
    exists to remove.
    """
    if not TAG.fullmatch(tag):
        raise ValueError('Invalid release tag')
    result = subprocess.run(
        ['nix', 'build', '--max-jobs', '0', '--no-link', '--print-out-paths', '--no-accept-flake-config',
         '--no-write-lock-file', f'github:{ISSUE[0]}/{tag}#default'],
        capture_output=True, text=True, timeout=900, check=False)
    if result.returncode:
        raise RuntimeError('Released binary is not available from the cache: '
                           + (result.stderr.strip().splitlines() or ['no output'])[-1][:300])
    for path in result.stdout.split():
        if re.fullmatch(r'/nix/store/[a-z0-9]{32}-[^/]+', path) and (Path(path) / 'bin/nix-prefetch-url').exists():
            return str(Path(path) / 'bin')
    raise RuntimeError('Released binary has no nix-prefetch-url')


def behaviour_proof(tag, version, resolve, reproducer):
    try:
        binaries = resolve(tag)
        # The published executable has no reason to inherit the metadata token.
        env = {key: value for key, value in os.environ.items() if key not in ('GH_TOKEN', 'GITHUB_TOKEN')}
        result = subprocess.run([sys.executable, str(reproducer), binaries], env=env,
                                capture_output=True, text=True, timeout=300, check=False)
        receipt = json.loads(result.stdout)
        if type(receipt) is not dict:
            raise ValueError('Reproducer printed no receipt')
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        return {'met': False, 'ran': True, 'error': str(error)[:400]}
    # The proof is about this release, not about whichever Nix happens to run.
    released = type(receipt.get('version')) is str and f'Determinate Nix {version})' in receipt['version']
    met = result.returncode == 0 and receipt.get('status') == 'pass' and released
    return {'met': met, 'ran': True, 'releasedVersionMatched': released, 'receipt': receipt}


def watch(pin, *, get_json=github_api.get_json, source=fetch_source, resolve=resolve_binary,
          reproducer=ROOT / 'tests/nix/completed-resume-416.py'):
    if 'nativeBackport' not in pin or type(pin['nativeBackport']) not in (dict, type(None)):
        raise ValueError('The Determinate pin must declare nativeBackport')
    if pin['nativeBackport'] is None:
        return {'schema': 1, 'status': 'retired', 'tag': None, 'version': None, 'conditions': {},
                'summary': 'Native Nix backport: already retired; nothing to watch.'}
    skipped = {'met': False, 'ran': False}
    conditions = {'upstreamClosed': upstream_closed(get_json), 'laterRelease': dict(skipped),
                  'contentProof': dict(skipped), 'behaviourProof': dict(skipped)}
    release = None
    if conditions['upstreamClosed']['met']:
        release = conditions['laterRelease'] = {
            'ran': True, **later_release(get_json, conditions['upstreamClosed']['issue']['closedAt'])}
    if release and release['met']:
        conditions['contentProof'] = {'ran': True, 'tag': release['tag'],
                                      **content_proof(source(release['tag']))}
    if conditions['contentProof']['met']:
        conditions['behaviourProof'] = behaviour_proof(release['tag'], release['version'], resolve, reproducer)
    released = all(condition['met'] for condition in conditions.values())
    issue, pull = conditions['upstreamClosed']['issue'], conditions['upstreamClosed']['pullRequest']
    states = (f"{issue['reference']} {issue['state']}, {pull['reference']} "
              + ('merged' if pull['merged'] else pull['state']))
    if released:
        summary = (f"Native Nix backport: fix released in {release['tag']} and proven against the "
                   f"released binary ({states}).")
    else:
        first = next(name for name, condition in conditions.items() if not condition['met'])
        reason = {'upstreamClosed': 'upstream is still open',
                  'laterRelease': 'no stable nix-src release since the issue closed',
                  'contentProof': 'the newest release does not contain the fix in ' + SOURCE,
                  'behaviourProof': 'the reproducer did not pass against the released binary'}[first]
        summary = f'Native Nix backport: fix not released; {reason} ({states}).'
    return {'schema': 1, 'status': 'released' if released else 'not-released',
            'tag': release['tag'] if released else None,
            'version': release['version'] if released else None,
            'conditions': conditions, 'summary': summary}


def pull_request_body(report):
    """Evidence for the retiring pull request; every line comes from `report`."""
    conditions = report['conditions']
    issue, pull = conditions['upstreamClosed']['issue'], conditions['upstreamClosed']['pullRequest']
    release, receipt = conditions['laterRelease'], conditions['behaviourProof']['receipt']
    lines = [
        f"Updates the pinned Determinate Nix installer and SELinux policy to {report['version']} and",
        'retires the native Nix resume backport by setting `nativeBackport` to `null`',
        'in `sources/determinate-nix.json`. See `docs/native-nix-resume-backport.md`.',
        '',
        'The read-only watcher supplied the evidence below. This change is never merged',
        'automatically. It needs human approval and full image and Secure Boot VM checks,',
        'including the signed-NAR complete-body/416 control against stock Nix.',
        '',
        '## Evidence',
        '',
        f"1. Upstream closed: {issue['reference']} is {issue['state']}"
        f" ({issue['stateReason'] or 'no reason given'}, {issue['closedAt']});"
        f" {pull['reference']} is {'merged' if pull['merged'] else pull['state']}"
        f" ({pull['mergedAt'] or pull['closedAt']}).",
        f"2. Later release: `{release['tag']}` published {release['publishedAt']},"
        f" after the issue closed at {release['issueClosedAt']}.",
        f"3. Content proof in `{SOURCE}` at `{release['tag']}`:",
        '',
    ]
    lines += [f"   - `{match['token']}` line {match['line']}: `{match['text'].replace('`', chr(39))}`"
              for match in conditions['contentProof']['matches']]
    lines += [
        '',
        f"4. Behaviour proof: `tests/nix/completed-resume-416.py` passed against `{receipt['version']}`"
        f" (`{receipt['binary']}`); requests `{json.dumps(receipt['ranges'])}`,"
        f" {receipt['payloadBytes']} bytes delivered with the expected SHA-256.",
        '',
        '## After this merges',
        '',
        'Manual cleanup requires a separate reviewed change. Check the Dakota pins and',
        'rejected-import tests first. Keep `native-nix`, `lib/native-nix-backport.nix` and',
        'each patch in `patches/nix/` until its last consumer retires.',
        '',
    ]
    return '\n'.join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--pin', type=Path, default=ROOT / 'sources/determinate-nix.json')
    parser.add_argument('--body', type=Path, help='write the pull request body here when released')
    parser.add_argument('--github-output', type=Path)
    args = parser.parse_args()
    try:
        report = watch(json.loads(args.pin.read_text()))
    except (OSError, ValueError, KeyError, RuntimeError, github_api.GitHubReadError) as error:
        print(f'Native Nix backport watch failed: {error}', file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2))
    released = report['status'] == 'released'
    if released and args.body:
        args.body.write_text(pull_request_body(report))
    if args.github_output:
        with args.github_output.open('a') as output:
            output.write(f"status={report['status']}\n")
            output.write(f"released={'true' if released else 'false'}\n")
            output.write(f"version={report['version'] or ''}\n")
    summary = os.environ.get('GITHUB_STEP_SUMMARY')
    if summary:
        with open(summary, 'a') as output:
            output.write(report['summary'] + '\n')
    return 0


if __name__ == '__main__':
    sys.exit(main())
