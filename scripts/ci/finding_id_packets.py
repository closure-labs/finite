"""Classify deterministic finding-ID false positives; never grants decision authority."""
import argparse
import copy
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import decision_controller
import security_admission
from security_decisions import canonical_hash

ROOT = Path(__file__).resolve().parents[2]
PACKET = re.compile(r'automation/decisions/security/([0-9a-f]{64})\.json')
MAX_DOCUMENT = 2 * 1024**2


def git(candidate, *args):
    return subprocess.check_output(['git', '-c', 'core.hooksPath=/dev/null', '-C', str(candidate), *args],
                                   stderr=subprocess.DEVNULL, timeout=30)


def proposal_lines(raw, path):
    if not PACKET.fullmatch(path) or len(raw) > MAX_DOCUMENT:
        raise ValueError('Invalid bounded security packet path')
    value = decision_controller.decision_packets.decode_json(raw)
    if (decision_controller.authority.proposal_path(value) != path or value['kind'] != 'security-findings'
            or raw != (json.dumps(value, indent=2, allow_nan=False) + '\n').encode()):
        raise ValueError('Noncanonical security packet')
    # Historical secret-scan fingerprints must still parse the pre-cutover format.
    security_admission.validate_proposal(value, decision_controller.REPOSITORY, historical_format=True)
    # Scan the canonical ASCII document once for possible collisions, including
    # markers embedded in longer strings. Only a full generated marker conflicts.
    text = raw.decode('utf-8')
    prefix = '__FINITE_FINDING_ID_'
    candidates = {text[m.start():m.start() + 64] for m in re.finditer(prefix + '[0-9]', text)}
    marked = copy.deepcopy(value)
    markers = {}
    for index, finding in enumerate(value['payload']['findings']):
        # Independently recompute the identity even though normalized validation
        # already round-trips it. Neither a field label nor plausible hex suffices.
        if finding['key'] != canonical_hash({k: finding[k] for k in ('profile', 'component', 'advisory', 'exposure')}):
            raise ValueError('Finding identity mismatch')
        marker = (prefix + str(index)).ljust(64, '_')
        if len(marker) != 64 or marker in candidates:
            raise ValueError('Ambiguous finding marker')
        marked['payload']['findings'][index]['key'] = marker
        markers[json.dumps(marker)] = finding['key']

    # Replacements preserve the width of each quoted key. Index exact quoted
    # markers in a single pass and count each intervening newline only once.
    rendered = json.dumps(marked, indent=2, allow_nan=False)
    positions = {}
    line, previous = 1, 0
    for match in re.finditer('"' + prefix + '[0-9]', rendered):
        offset = match.start()
        quoted = rendered[offset:offset + 66]
        if quoted not in markers:
            continue
        if quoted in positions:
            raise ValueError('Ambiguous finding position')
        line += text.count('\n', previous, offset)
        previous = offset
        positions[quoted] = offset, line

    source_lines = text.splitlines()
    lines = []
    for quoted, key in markers.items():
        if quoted not in positions:
            raise ValueError('Ambiguous finding position')
        offset, line = positions[quoted]
        expected = json.dumps(key)
        field = '        "key": ' + expected
        if text[offset:offset + 66] != expected or source_lines[line - 1] not in (field, field + ','):
            raise ValueError('Finding ID is not a standalone canonical field')
        lines.append(line)
    return value, lines


def fingerprints(candidate, base, head, trusted):
    if (git(candidate, 'rev-parse', '--is-shallow-repository').decode().strip() != 'false'
            or git(candidate, 'rev-parse', 'HEAD').decode().strip() != head):
        raise ValueError('Candidate differs from declared head')
    changed = {}
    for commit in git(candidate, 'rev-list', '--full-history', base + '..' + head).decode().splitlines():
        parents = git(candidate, 'show', '-s', '--format=%P', commit).decode().split()
        paths = git(candidate, 'diff', '--no-ext-diff', '--no-textconv', '--no-renames',
                    '--diff-filter=AM', '--name-only', '-z', parents[0], commit, '--',
                    'automation/decisions/security') if parents else b''
        for name in paths.split(b'\0'):
            path = name.decode('utf-8')
            if not PACKET.fullmatch(path):
                continue
            # Existing protected-base packet semantics remain wholly unchanged.
            if git(candidate, 'ls-tree', trusted, '--', path):
                continue
            entry = git(candidate, 'ls-tree', commit, '--', path).split(b'\t', 1)[0].split()
            if len(entry) != 3 or entry[:2] != [b'100644', b'blob']:
                raise ValueError('New packet must be a regular Git blob')
            changed.setdefault(entry[2], {'path': path, 'commits': []})['commits'].append(commit)
    eligible = []
    for oid, item in changed.items():
        size = int(git(candidate, 'cat-file', '-s', oid.decode()))
        # Retain the existing authority parser's bound when identifying a
        # revocation. The smaller new finding-document bound is applied below.
        if not 0 < size <= decision_controller.authority.DOCUMENT_BYTES:
            raise ValueError('Proposal exceeds existing document bound')
        raw = git(candidate, 'cat-file', 'blob', oid.decode())
        decoded = decision_controller.decision_packets.decode_json(raw)
        if isinstance(decoded, dict) and decoded.get('kind') == 'security-revocation':
            continue  # No exception and no additional native authentication gate.
        value, lines = proposal_lines(raw, item['path'])
        eligible.append((item, value, lines))
    if len(eligible) > 1:
        raise ValueError('New packet authentication is bounded to one immutable packet per range')
    result = set()
    for item, value, lines in eligible:
        # Secret classification needs the canonical ID bytes, not a producer
        # download. Findings acceptance independently authenticates the packet.
        result.update(f'{commit}:{item["path"]}:generic-api-key:{line}'
                      for commit in item['commits'] for line in lines)
    return sorted(result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--candidate', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    # Clear stale/partial output before any authentication. No payload is logged.
    fd = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    os.fchmod(fd, 0o600)
    os.close(fd)
    base, head, trusted = (os.environ[name] for name in ('BASE_SHA', 'HEAD_SHA', 'TRUSTED_SHA'))
    event = os.environ['EVENT_NAME']
    expected_ref = 'main' if event == 'pull_request' else 'refs/heads/main'
    if (os.environ.get('GITHUB_REPOSITORY') != 'closure-labs/finite'
            or os.environ.get('BASE_REPOSITORY') != 'closure-labs/finite'
            or os.environ.get('BASE_REF') != expected_ref
            or event not in ('pull_request', 'merge_group')
            or not all(re.fullmatch(r'[0-9a-f]{40}', sha) for sha in (base, head, trusted))
            or (event == 'pull_request' and trusted != base)
            or git(ROOT, 'rev-parse', 'HEAD').decode().strip() != trusted):
        raise ValueError('New packet verifier requires exact protected base tooling')
    candidate = args.candidate.resolve()
    if event == 'merge_group':
        for ancestor in {base, trusted}:
            git(candidate, 'merge-base', '--is-ancestor', ancestor, head)
    values = fingerprints(candidate, base, head, trusted)
    with tempfile.NamedTemporaryFile(mode='w', dir=args.output.parent, delete=False) as output:
        output.write(''.join(value + '\n' for value in values))
    os.replace(output.name, args.output)


if __name__ == '__main__':
    try:
        main()
    except Exception:
        print('Unable to classify generated finding IDs; no new exceptions granted.', file=sys.stderr)
        raise SystemExit(1)
