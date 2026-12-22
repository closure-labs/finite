"""Shared governed-path and exact Git-tree validation; grants no review authority."""
import re

SHA = re.compile(r'[0-9a-f]{40}')

GOVERNED_PREFIXES = ('scripts/ci/', 'scripts/bluebuild/', '.github/workflows/', '.github/actions/', 'automation/security/',
                     'automation/github/', 'automation/decisions/', 'lib/ci-applications/', '.tack/',
                     'scripts/dakota/', 'scripts/native-installer/', 'files/dakota/', 'tests/dakota/',
                     'experiments/dakota-foundation/')
GOVERNED_FILES = {'flake.nix', 'flake.lock', 'cosign.pub', '.github/CODEOWNERS',
                  'lib/vm-tools.nix', 'lib/mk-pkgs.nix', 'lib/project-policy.nix', 'lib/secretspec.nix',
                  'sources/bluefin.pub', 'sources/bluefin-trust.json', 'sources/cosign-runtime.json',
                  'sources/foundation.json', 'sources/foundation-release-line',
                  'sources/dakota.json', 'sources/dakota-uki-verifier.json',
                  'tests/integration/gnome-flatpak.sh', 'tests/integration/gnome-flatpak-frame.py',
                  'tests/integration/gnome-homebrew.sh',
                  'scripts/ci/verify-security-admission.py',
                  'scripts/ci/verify-attestation-subject.py', 'scripts/ci/inventory-evidence.py',
                  'secretspec.toml', 'sources/secretspec.json', 'lib/ci-tools.nix',
                  'scripts/ci/security_decisions.py', 'scripts/ci/security_admission.py',
                  'scripts/ci/security-admission.py', 'scripts/ci/decision_packets.py',
                  'scripts/ci/decision_controller.py', 'lib/bluebuild-checks.nix',
                  '.github/zizmor.yml', 'zizmor.yml', '.zizmor.yml', 'scripts/ci/decision-authority.py',
                  'scripts/ci/decision-check.py', 'scripts/ci/decision-controller.py',
                  'scripts/ci/approved-baseline.py', 'scripts/ci/reuse-candidate-security.py',
                  'scripts/ci/repository-security-audit.py'}


def governed(path):
    return (path in GOVERNED_FILES or path.startswith(GOVERNED_PREFIXES)
            or path.startswith('scripts/bluebuild/security')
            or path.startswith('scripts/bluebuild/publication')
            or path.startswith('scripts/bluebuild/release')
            or path.startswith('scripts/ci/release')
            or path.startswith('scripts/ci/prepare-release')
            or path.startswith('scripts/ci/decision-')
            or path.startswith('scripts/ci/decision_')
            or path.startswith('scripts/ci/execute-release')
            or path.startswith('lib/ci-'))


def valid_path(path):
    return (isinstance(path, str) and '\0' not in path
            and all(part not in ('', '.', '..') for part in path.split('/')))


def tree(api, repository, sha):
    if not isinstance(sha, str) or not SHA.fullmatch(sha):
        raise ValueError('Tree lookup requires immutable commit SHA')
    value = api(f'repos/{repository}/git/trees/{sha}?recursive=1')
    if not isinstance(value, dict) or value.get('truncated') is not False or not isinstance(value.get('tree'), list):
        raise ValueError('Cannot prove complete merge-group tree identity')
    entries = {}
    for item in value['tree']:
        if not isinstance(item, dict) or not valid_path(item.get('path')):
            raise ValueError('Invalid tree response')
        if ((item.get('type'), item.get('mode')) not in {
                ('tree', '040000'), ('blob', '100644'), ('blob', '100755'), ('blob', '120000'), ('commit', '160000')}
                or not isinstance(item.get('sha'), str) or not SHA.fullmatch(item['sha'])):
            raise ValueError('Invalid tree entry identity')
        if item['path'] in entries:
            raise ValueError('Duplicate merge-group tree path')
        entries[item['path']] = (item.get('type'), item.get('mode'), item.get('sha'))
    return entries


def inventory_snapshot(pull, repository, number):
    """Bind a paginated file list to one open PR and an unchanged comparison."""
    if (not isinstance(pull, dict) or pull.get('state') != 'open'
            or type(pull.get('number')) is not int or pull['number'] != number
            or type(pull.get('changed_files')) is not int or pull['changed_files'] < 1):
        return None
    head, base = pull.get('head'), pull.get('base')
    if (not isinstance(base, dict) or base.get('ref') != 'main'
            or not isinstance(base.get('repo'), dict) or base['repo'].get('full_name') != repository
            or not isinstance(head, dict) or not isinstance(head.get('sha'), str) or not SHA.fullmatch(head['sha'])
            or not isinstance(base.get('sha'), str) or not SHA.fullmatch(base['sha'])):
        return None
    return head['sha'], base['sha'], pull['changed_files']


def file_inventory(api, endpoint, count):
    """List PR files up to GitHub's 3,000-file limit. Never use a partial page."""
    if type(count) is not int or not 1 <= count <= 3000:
        raise ValueError('Incomplete PR file inventory')
    files = []
    for page in range(1, (count + 99) // 100 + 1):
        items = api(endpoint + f'/files?per_page=100&page={page}')
        if not isinstance(items, list) or len(items) != min(100, count - len(files)):
            raise ValueError('Incomplete PR file inventory')
        files.extend(items)
    return files, changed_paths(files, count)


def changed_paths(files, count):
    if type(count) is not int or not isinstance(files, list) or len(files) != count or not files:
        raise ValueError('Incomplete PR file inventory')
    # Count each destination once across pages. A swap can legitimately put a
    # previous filename in another row's filename field.
    filenames, previous, renamed = set(), set(), set()
    for item in files:
        if (not isinstance(item, dict) or not valid_path(item.get('filename'))
                or item.get('status') not in ('added', 'removed', 'modified', 'renamed', 'copied', 'changed', 'unchanged')):
            raise ValueError('Invalid changed-file inventory')
        if item['filename'] in filenames:
            raise ValueError('Duplicate PR filename')
        filenames.add(item['filename'])
        if item['status'] == 'renamed' or 'previous_filename' in item:
            old = item.get('previous_filename')
            if not valid_path(old) or old == item['filename']:
                raise ValueError('Invalid renamed path')
            if item['status'] == 'renamed':
                if old in renamed:
                    raise ValueError('Duplicate PR rename source')
                renamed.add(old)
            previous.add(old)
    return filenames | previous


def compare(api, repository, target, head, paths, *, queued=None):
    if not all(isinstance(sha, str) and SHA.fullmatch(sha) for sha in (target, head)):
        raise ValueError('Governed comparison requires immutable commit SHAs')
    sensitive = sorted(path for path in paths if governed(path))
    if target != head and sensitive:
        if queued is None:
            queued = tree(api, repository, target)
        reviewed = tree(api, repository, head)
        mismatches = [path for path in sensitive if queued.get(path) != reviewed.get(path)]
        if mismatches:
            raise ValueError('Merge-group governed content differs from approved PR head: '
                             + ', '.join(mismatches) + '. Rebase onto current main and obtain review of the new head.')
    return sensitive
