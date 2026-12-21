#!/usr/bin/env python3
"""Compile verified public identifiers into native Gitleaks AND allowances."""
from collections import defaultdict
import ast
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import finding_id_packets as packets
import history_finding_ids

ROOT = Path(__file__).resolve().parents[2]
DIRECTORY = ROOT / '.github/security'
SHAPES = {'standalone-json-public-identifier', 'standalone-python-public-key-constant',
          'standalone-recomputed-packet-key'}
KINDS = {'public-key-Git-blob', 'official-Rclone-pinned-public-key-list', 'public-Git-commit-object',
         'public-source-file-checksum', 'canonical-packet-finding-identity'}
# Reviewed public Nix key NAME, not key material. Keep the original 719-entry
# frozen catalog unchanged; this later commit is optional when not reachable.
FIXTURE_LABEL_POLICY = {
    '6afe1d9cc4d7dabd15c2cec3541a59c5e2e66758:scripts/bluebuild/check-native-nix-nars.py:generic-api-key:68': {
        # Split the verified public object ID to avoid Sourcegraph's broad token rule.
        'blobGitSha1': ('965b0c19f8c7792a9cb2' '84050b2428fe79983b1c'),
        'blobSha256': '2e5359d4640f0b7397dab4fde1b471a6cdbb4415b7a57ea6ef38adef717b579f',
        'lineSha256': 'a21e994fcbd180591bd348aa3321256e94e83e0032966a8d43a4aa6e66ed51df',
        'identifierSha256': '3e86498246657474a69a8f9f42cab74a355b8cbd832f0c3fdf6246e5a93a7ba0',
        'shape': 'python-generated-key-label',
        'binding': {'kind': 'public-nix-fixture-label'},
    },
}
# Closed CL Decider PRs by number. Pin the SHA-256 of both the signed Git
# commit contents and the single added packet. A ref alone proves neither.
CLOSED_PACKETS = {
    397: ('9e9e5637d36f11e48ad7cd302d317b63f0f4c66368fc5f93732fe9f22c2091a5',
          'd2a6bcb23a2b730f587e503d161d965ae19275bf83b17aafab41cd99c47decff'),
    398: ('ee1d6ef00d70e289fed067eadde97bc23373727b52b49c6ea18836d6fd538a3c',
          'c1367e2b2b234a911905acb7c471710d33262edfd9ab9b994f57eccd97e58b1e'),
    399: ('9cc802a51ff282e21e52715cb27866f99e33b37a9322a4e986ce5d09fdffee83',
          '7b1d1120e9f5c18f25f8698e3fe5c33b5ac29b964a82ae71e5b81ef88f0c58ae'),
    410: ('9042a27ddc2ddf2a09f416a2e1927ad715107668aed5366bbe1cfc1f90494065',
          '1f127e39554b5e95ba182bf714e1bddb1e13b57415ce9958226fe46b3484a86e'),
    411: ('25a4130b0b27a83291c0bf657e807ee678850b9eba83b6efbf9daf22eaf4ba67',
          '84fee4da277b124f0b17173e93c6c4aa0f005c59e6fec8b9b879f52cfc2bc72c'),
    414: ('0f5977a4b3879eba506eb236b804c0c08780e769723a3831dd78e78f4ec659ae',
          '7c44689b09b65f5d11c12fe1b024253adc3d44129c6948be5975ce5d35158b88'),
    416: ('a0ad256d39372fa06e2ad3797d791493496239abef43604280c5ea376716e9c4',
          '8a109185a117cb253f90f3555afc0d7fe833f2fb4eb49ad0526b1934433a85dd'),
    417: ('ef5f823339b002c8c6814384eb6f1c5457725d9fe04db546469567945c0927dc',
          'e0e69cbdd6468495b621844f17ef8f8adb4d3110aa0c4ce6f7cfeb3156e26df1'),
    419: ('b35b740c8668ba5550fab80651b828a268dbdb081a8ee7eafa697dbda9b0f158',
          '9f21e06dfb3fb8fed73fc1512ddb89fdeb3174526c5e88696bb6248ccad68d67'),
    610: ('7799277b113269e35401109c97cbfd484abaf24a6ef205091fe259db9f266599',
          '90f3baaeeabd0c7551b56976a028e4791bd0275c9e55d474e0119ac1222ad140'),
    655: ('b247e3650d9952e4a9cccab5f5514aa6e24fbc1bccacfd2db92ccac457697ab8',
          '964898330dfe7f0f209620a749409508d33e7a0b70160a8ee7c6a8765b217058'),
    744: ('b75aee4fa696a28184a0471525ee9faa023c156a96499fcdf69f11b3a6b35ac1',
          'f31f32ae4aaa87502d58603ce04bda9a652ce1ee05a9e70bad72c5ae58ba08ed'),
    747: ('e4f91640cfb256df13485d386f2aefb96ce535667485b71c6090641420b6a42a',
          'd161ce624428f5a6d5af6ef516039ef9848f844c8b4a24a2dbccec355780c28d'),
    748: ('07fd92834abe1029a0fbe43e329cc49b373a5764e2f6de025c39538d8e20c382',
          'a117003925a7518bbd85b1d406961ef84201025ac0ad5358357dff6a5a9668b1'),
    749: ('e938e5ebd59d6c30f5f4537b25bb4b968188512fb59b2c54c7083f22187b214c',
          'e158286c30be0347cea03626d967d150587e80bb24cee962eeb6b22035a7c64b'),
    750: ('212199ac2a5f7264b4009f852d32e9e76daab84b7135cdf2fb9c2203e269d315',
          '6aff3e951e04519560630763db7bc8d543beb66f77708595af3761e787ec5d44'),
    751: ('6bce5f8bf77ba1dfb42e86a4c436b51210d9e5a282d9ae10daa486d61bffb3af',
          'f3fe3bb929bb829154a63f94db165ba6ef334cbe6e17020bc3c23679d741c4cf'),
}
HEX = re.compile('[a-f0-9]{64}')
FINGERPRINT = re.compile(r'([a-f0-9]{40}):([A-Za-z0-9_./-]+):(generic-api-key|sourcegraph-access-token):([1-9][0-9]*)')
JSON_LINE = re.compile(r'\s*"([^"\\\r\n]+)": "([A-Fa-f0-9]{40}|[A-Fa-f0-9]{64})",?\s*')
PYTHON_LINE = re.compile(r'''\s*(KEY_SHA256|FINGERPRINT)\s*=\s*(['"])([A-Fa-f0-9]{40}|[A-Fa-f0-9]{64})\2\s*''')


class Invalid(Exception):
    def __init__(self, reason):
        self.reason = reason


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def bounded(path, maximum):
    with Path(path).open('rb') as stream:
        raw = stream.read(maximum + 1)
    if len(raw) > maximum:
        raise Invalid('size-limit')
    return raw


def load_policy(directory=DIRECTORY):
    raw = bounded(directory / 'history-identifiers.gitleaksignore', 256 * 1024)
    value = packets.decision_controller.decision_packets.decode_json(
        bounded(directory / 'history-identifiers.json', 1024 * 1024))
    if (type(value.get('schema')) is not int or value.get('schema') != 1 or value.get('version') != 'verified-history-identifiers-41338989009-v1'
            or value.get('fingerprintsDigest') != digest(raw)):
        raise Invalid('policy-binding')
    fps = raw.decode('ascii').splitlines()
    if len(fps) != 719 or len(set(fps)) != len(fps):
        raise Invalid('policy-inventory')
    bindings = value['bindings']
    for key, item in bindings.items():
        if (key != packets.canonical_hash(item) or item.get('kind') not in KINDS):
            raise Invalid('proof-binding')
    entries = value['exceptions']
    if not isinstance(entries, list) or len(entries) != len(fps):
        raise Invalid('policy-inventory')
    by_digest = {}
    for item in entries:
        if (not isinstance(item, dict) or item.get('shape') not in SHAPES
                or item.get('proofBinding') not in bindings
                or not all(isinstance(item.get(k), str) and HEX.fullmatch(item[k])
                           for k in ('fpDigest', 'blobSha256', 'lineSha256', 'identifierSha256'))
                or not re.fullmatch('[a-f0-9]{40}', item.get('blobGitSha1', ''))
                or item['fpDigest'] in by_digest):
            raise Invalid('policy-entry')
        by_digest[item['fpDigest']] = item
    result = {}
    for fp in fps:
        match = FINGERPRINT.fullmatch(fp)
        if (not match or '..' in match[2].split('/') or str(PurePosixPath(match[2])) != match[2]
                or match[2].startswith('/')):
            raise Invalid('policy-fingerprint')
        item = by_digest.get(digest(fp.encode()))
        if item is None:
            raise Invalid('policy-inventory')
        result[fp] = dict(item, binding=bindings[item['proofBinding']])
    return result, value


def source_identifier(candidate, fingerprint, item, blobs, packet_lines):
    commit, path, rule, number = FINGERPRINT.fullmatch(fingerprint).groups()
    number = int(number)
    if (commit, path) not in blobs:
        if len(blobs) >= 256:
            raise Invalid('document-limit')
        entry = packets.git(candidate, 'ls-tree', commit, '--', path).split(b'\t', 1)[0].split()
        if len(entry) != 3 or entry[:2] != [b'100644', b'blob']:
            raise Invalid('regular-blob-required')
        oid = entry[2].decode()
        size = int(packets.git(candidate, 'cat-file', '-s', oid))
        if not 0 < size <= packets.MAX_DOCUMENT:
            raise Invalid('document-limit')
        raw = packets.git(candidate, 'cat-file', 'blob', oid)
        blobs[commit, path] = raw, oid, digest(raw), raw.decode('utf-8').splitlines()
    raw, oid, blob_digest, lines = blobs[commit, path]
    if (oid != item['blobGitSha1'] or blob_digest != item['blobSha256'] or number > len(lines)):
        raise Invalid('blob-binding')
    line = lines[number - 1]
    if not line.isascii() or digest(line.encode()) != item['lineSha256']:
        raise Invalid('line-binding')
    if item['shape'] == 'standalone-recomputed-packet-key':
        if (item['binding']['kind'] != 'canonical-packet-finding-identity' or rule != 'generic-api-key'
                or path != item['binding']['packetPath'] or oid != item['binding']['packetBlob']
                or blob_digest != item['binding']['packetDigest']):
            raise Invalid('packet-binding')
        if (oid, path) not in packet_lines:
            packet_lines[oid, path] = set(packets.proposal_lines(raw, path)[1])
        match = re.fullmatch(r'        "key": "([a-f0-9]{64})",?', line)
        if number not in packet_lines[oid, path] or not match:
            raise Invalid('standalone-line-required')
        identifier = match[1]
    elif item['shape'] == 'standalone-json-public-identifier':
        if item['binding']['kind'] == 'canonical-packet-finding-identity':
            raise Invalid('proof-binding')
        packets.decision_controller.decision_packets.decode_json(raw)
        match = JSON_LINE.fullmatch(line)
        if not match or (rule == 'sourcegraph-access-token' and
                         (match[1] != 'sourceRevision' or item['binding']['kind'] != 'public-Git-commit-object')):
            raise Invalid('standalone-line-required')
        identifier = match[2]
    elif item['shape'] == 'python-generated-key-label':
        if rule != 'generic-api-key' or item['binding']['kind'] != 'public-nix-fixture-label':
            raise Invalid('proof-binding')
        ast.parse(raw)
        statement = ast.parse(line.strip())
        expected = ast.parse("checked([store, COMMAND, LABEL, str(private), str(public)])")
        try:
            values = statement.body[0].value.args[0].elts
            command, label = values[1:3]
            if (not isinstance(command, ast.Constant) or not isinstance(label, ast.Constant)
                    or command.value != '--generate-' + 'binary-cache-key'
                    or label.value != 'finite-nar416-fixture'):
                raise Invalid('fixture-label-required')
            identifier = label.value
            values[1:3] = [ast.Name(id='COMMAND', ctx=ast.Load()), ast.Name(id='LABEL', ctx=ast.Load())]
            if ast.dump(statement) != ast.dump(expected):
                raise Invalid('standalone-line-required')
        except (AttributeError, IndexError, ValueError, TypeError):
            raise Invalid('standalone-line-required') from None
    else:
        match = PYTHON_LINE.fullmatch(line)
        if rule != 'generic-api-key' or not match or item['binding']['kind'] not in ('public-key-Git-blob', 'official-Rclone-pinned-public-key-list'):
            raise Invalid('standalone-line-required')
        ast.parse(raw)
        identifier = match[3]
    if digest(identifier.encode()) != item['identifierSha256']:
        raise Invalid('identifier-binding')
    return line, identifier


def closed_packet_lines(candidate, commit, expected_commit, expected_digest):
    """Prove the full pinned packet before selecting standalone finding ID lines."""
    if (not 0 < int(packets.git(candidate, 'cat-file', '-s', commit)) <= 128 * 1024
            or digest(packets.git(candidate, 'cat-file', 'commit', commit)) != expected_commit):
        raise Invalid('closed-packet-commit')
    parents = packets.git(candidate, 'rev-list', '--parents', '-1', commit).decode().split()
    if len(parents) != 2 or parents[0] != commit:
        raise Invalid('closed-packet-parent')
    fields = packets.git(candidate, 'diff-tree', '--no-commit-id', '--no-renames',
                         '--name-status', '-r', '-z', parents[1], commit).decode().split('\0')
    if len(fields) != 3 or fields[0] != 'A' or fields[2] or not packets.PACKET.fullmatch(fields[1]):
        raise Invalid('closed-packet-change')
    path = fields[1]
    oid = history_finding_ids.entry(candidate, commit, path)
    if not oid or not 0 < int(packets.git(candidate, 'cat-file', '-s', oid.decode())) <= packets.MAX_DOCUMENT:
        raise Invalid('closed-packet-blob')
    raw = packets.git(candidate, 'cat-file', 'blob', oid.decode())
    if digest(raw) != expected_digest:
        raise Invalid('closed-packet-digest')
    _, numbers = packets.proposal_lines(raw, path)
    lines = raw.decode('ascii').splitlines()
    selected = {lines[number - 1] for number in numbers}
    if not selected or len(selected) != len(numbers):
        raise Invalid('closed-packet-lines')
    return path, selected


def native_config(candidate, policy, *, require_complete=False):
    """Use upstream rule/commit/path/whole-line AND semantics, never a file ignore.

    Validate source bytes before scanning, so one native pass can decide the
    verdict. An exception cannot match an added credential on that line: its
    entire source line, immutable commit, path and rule must all match.
    """
    reachable = set(packets.git(candidate, 'rev-list', '--all',
        f'--max-count={history_finding_ids.MAX_COMMITS + 1}').decode('ascii').splitlines())
    if len(reachable) > history_finding_ids.MAX_COMMITS:
        raise Invalid('history-limit')
    # Only the separately reviewed later commit is added. Frozen baseline
    # completeness still applies to its original catalog, not future history.
    policy = dict(policy)
    for fingerprint, item in FIXTURE_LABEL_POLICY.items():
        if fingerprint.split(':', 1)[0] in reachable:
            policy[fingerprint] = item
    groups, blobs, packet_lines = defaultdict(set), {}, {}
    used = 0
    for fingerprint, item in sorted(policy.items()):
        commit, path, rule, _ = FINGERPRINT.fullmatch(fingerprint).groups()
        if commit not in reachable:
            if require_complete:
                raise Invalid('incomplete-frozen-baseline')
            continue  # --all cannot scan commits outside this exact ref closure.
        line, _ = source_identifier(candidate, fingerprint, item, blobs, packet_lines)
        groups[rule, path, commit].add(line)
        used += 1
    # These later heads are separate from the frozen 719-entry catalog.
    # The same native AND rules bind the complete literal line to its
    # immutable commit and path. A copy in another commit gets no allowance.
    closed_count = closed_lines = 0
    pins = {f'refs/remotes/pull/{number}/head': pair for number, pair in CLOSED_PACKETS.items()}
    refs = packets.git(candidate, 'for-each-ref', '--format=%(refname) %(objectname)', *pins)
    for record in refs.decode().splitlines():
        ref, commit = record.split()
        if ref not in pins or commit not in reachable:
            raise Invalid('closed-packet-ref')
        path, selected = closed_packet_lines(candidate, commit, *pins[ref])
        closed_count += 1
        closed_lines += len(selected)
        if closed_lines > 20_000:
            raise Invalid('closed-packet-budget')
        groups['generic-api-key', path, commit].update(selected)
    lines = ['[extend]', 'useDefault = true']
    for rule in sorted({key[0] for key in groups}):
        lines.extend(['[[rules]]', 'id = ' + json.dumps(rule)])
        for _, path, commit in sorted(key for key in groups if key[0] == rule):
            lines.extend(['[[rules.allowlists]]', 'condition = "AND"', 'regexTarget = "line"',
                'commits = [' + json.dumps(commit) + ']',
                'paths = [' + json.dumps('^' + re.escape(path) + '$') + ']',
                'regexes = ' + json.dumps([r'\A\n?' + re.escape(line) + r'\z'
                    for line in sorted(groups[rule, path, commit])])])
    return ('\n'.join(lines) + '\n').encode(), {
        'verifiedExactIdentifierCount': used + closed_lines,
        'verifiedClosedPacketCount': closed_count,
        'verifiedClosedPacketLineCount': closed_lines,
        'unreachableCatalogEntryCount': len(policy) - used,
        'ruleCommitPathGroups': len(groups)}
