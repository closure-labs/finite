#!/usr/bin/env python3
"""Apply reviewed Fedora RPM security floors during the image build."""
import fnmatch
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

PROTECTED = ('kernel*', 'bootc*', 'rpm-ostree*', 'ostree*')
EVR = re.compile(r'[0-9]+:[A-Za-z0-9._+~^]+-[A-Za-z0-9._+~^]+')


def run(args):
    result = subprocess.run(args, text=True, stdout=subprocess.PIPE)
    if result.returncode:
        print(result.stdout, file=sys.stderr)
        result.check_returncode()
    return result.stdout.strip()


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def download(url, destination, runner):
    runner(['curl', '--fail', '--silent', '--show-error', '--location',
            '--proto', '=https', '--proto-redir', '=https', '--connect-timeout', '15',
            '--max-time', '120', '--retry', '2', '--retry-max-time', '300',
            '--max-filesize', '134217728', '--output', str(destination), url])


def authenticate(package, key, database, fingerprint, runner):
    runner(['rpm', '--dbpath', str(database), '--initdb'])
    runner(['rpmkeys', '--dbpath', str(database), '--import', str(key)])
    output = runner(['rpmkeys', '--dbpath', str(database), '--checksig', '--verbose', str(package)])
    signatures = [line.strip() for line in output.splitlines() if 'signature' in line.lower()]
    if (not signatures or any(not line.endswith(': OK')
                                  or f'key fingerprint: {fingerprint.lower()}: OK' not in line
                                  for line in signatures)
            or re.search(r'\b(?:NOKEY|NOT OK|BAD|FAILED|UNTRUSTED)\b', output, re.IGNORECASE)):
        raise ValueError('RPM signature was not authenticated with the reviewed key')


def protected(name):
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in PROTECTED)


def load_policy(path):
    policy = json.loads(Path(path).read_text())
    if (set(policy) != {'schema', 'fedora', 'sourceImage', 'sourceRun', 'packages'}
            or type(policy['schema']) is not int or policy['schema'] != 1
            or type(policy['fedora']) is not int or not 1 <= policy['fedora'] <= 999
            or type(policy['sourceRun']) is not int or policy['sourceRun'] <= 0
            or not re.fullmatch(r'ghcr\.io/closure-labs/finite@sha256:[a-f0-9]{64}', policy['sourceImage'])
            or not isinstance(policy['packages'], dict) or not policy['packages']):
        raise ValueError('Invalid security remediation policy')
    for name, entry in policy['packages'].items():
        if (not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9+_.-]*', name) or protected(name)
                or not isinstance(entry, dict)
                or set(entry) - {'pinnedRpm'} != {'minimumEVR', 'advisories', 'source'}
                or not isinstance(entry['minimumEVR'], str) or not EVR.fullmatch(entry['minimumEVR'])
                or not entry['minimumEVR'].endswith(f".fc{policy['fedora']}")
                or not isinstance(entry['advisories'], list) or not entry['advisories']
                or any(not isinstance(a, str) or not re.fullmatch(r'(?:CVE-\d{4}-\d+|FEDORA-\d{4}-[a-f0-9]+)', a) for a in entry['advisories'])
                or not isinstance(entry['source'], str)
                or not re.fullmatch(r'https://bodhi\.fedoraproject\.org/updates/FEDORA-\d{4}-[a-f0-9]+', entry['source'])):
            raise ValueError(f'Invalid security floor: {name}')
        if 'pinnedRpm' in entry:
            pin = entry['pinnedRpm']
            if (not isinstance(pin, dict) or set(pin) != {'arch', 'sha256', 'openPgpFingerprint'}
                    or pin['arch'] != 'x86_64' or not re.fullmatch(r'[a-f0-9]{64}', pin['sha256'])
                    or not re.fullmatch(r'[A-F0-9]{40}', pin['openPgpFingerprint'])):
                raise ValueError(f'Invalid pinned Fedora RPM: {name}')
    return policy


def inventory(runner=None):
    runner = runner or run
    result = {}
    output = runner(['rpm', '-qa', '--qf', '%{NAME}\t%{EPOCHNUM}:%{VERSION}-%{RELEASE}\t%{ARCH}\n'])
    for line in output.splitlines():
        fields = line.split('\t')
        if len(fields) != 3:
            raise ValueError('Malformed RPM inventory record: ' + repr(line[:200]))
        name, evr, arch = fields
        # RPM's signing-key pseudo-package has no architecture. Preserve its
        # inventory record; it is not an installable remediation target.
        key_record = name == 'gpg-pubkey' and arch == '(none)'
        if not EVR.fullmatch(evr) or not (key_record or re.fullmatch(r'[A-Za-z0-9_]+', arch)):
            raise ValueError('Malformed RPM inventory record: ' + repr(line[:200]))
        result.setdefault(name, []).append((evr, arch))
    if not result:
        raise ValueError('Empty RPM inventory')
    return {name: sorted(values) for name, values in result.items()}


def compare(actual, floor):
    # Both strings are validated before interpolation into RPM's Lua evaluator.
    if not EVR.fullmatch(actual) or not EVR.fullmatch(floor):
        raise ValueError('Invalid RPM version')
    value = run(['rpm', '--eval', '%{lua:print(rpm.vercmp("' + actual + '", "' + floor + '"))}'])
    if value not in ('-1', '0', '1'):
        raise ValueError('RPM comparison failed')
    return int(value)


def base_fedora(runner=None):
    # The selected, digest-pinned Bluefin base owns the target release. Policy
    # `fedora` records the source of its security floors, not an OS release pin.
    value = (runner or run)(['rpm', '--eval', '%{fedora}'])
    if not re.fullmatch(r'[1-9][0-9]{0,2}', value):
        raise ValueError('Upstream base must identify a Fedora release')
    return value


def fedora_candidate(directory, fedora, name, entry, installed):
    pin = entry['pinnedRpm']
    if {arch for _, arch in installed} != {pin['arch']}:
        raise ValueError(f'No reviewed Fedora RPM for installed architectures: {name}')
    evr = entry['minimumEVR']
    version, release = evr.split(':')[1].split('-')
    filename = f"{name}-{version}-{release}.{pin['arch']}.rpm"
    url = (f"https://kojipkgs.fedoraproject.org/packages/{name}/{version}/{release}/"
           f"data/signed/{pin['openPgpFingerprint'][-8:].lower()}/{pin['arch']}/{filename}")
    package = directory / filename
    download(url, package, run)
    if digest(package) != pin['sha256']:
        raise ValueError(f'Fedora RPM digest mismatch: {name}')
    database = directory / f'{name}-rpmdb'
    database.mkdir()
    key = Path(f'/usr/share/pki/rpm-gpg/RPM-GPG-KEY-fedora-{fedora}-primary')
    authenticate(package, key, database, pin['openPgpFingerprint'], run)
    metadata = run(['rpm', '-qp', '--qf', '%{NAME}\t%{EPOCHNUM}:%{VERSION}-%{RELEASE}\t%{ARCH}', str(package)])
    if metadata != '\t'.join((name, evr, pin['arch'])):
        raise ValueError(f'Unexpected Fedora RPM metadata: {name}')
    return str(package)


def remediate(policy, release_policy=None):
    fedora = base_fedora()
    before = inventory()
    packages = policy['packages']
    if release_policy and str(release_policy['fedora']) == fedora:
        packages = {**packages, **release_policy['packages']}
    targets = {name: entry['minimumEVR'] for name, entry in packages.items() if name in before}
    outdated = {name: floor for name, floor in targets.items() if any(compare(evr, floor) < 0 for evr, _ in before[name])}
    if not outdated:
        print('Reviewed security RPM floors already satisfied; no repository access required')
        return
    with tempfile.TemporaryDirectory(prefix='finite-fedora-security-') as directory:
        requirements = []
        for name, floor in sorted(outdated.items()):
            entry = packages[name]
            if 'pinnedRpm' in entry:
                requirements.append(fedora_candidate(Path(directory), fedora, name, entry, before[name]))
            else:
                requirements.append(f'{name} >= {floor}')
        # An authenticated Koji build may precede its arrival in stable updates.
        # Keep all dependency resolution on the selected Fedora stable repos.
        run(['dnf5', '-y', '--refresh', '--releasever=' + fedora, '--disable-repo=*', '--enable-repo=fedora',
             '--enable-repo=updates', '--setopt=gpgcheck=1', '--setopt=*.gpgcheck=1', '--setopt=localpkg_gpgcheck=1',
             '--setopt=*.skip_if_unavailable=False', '--setopt=install_weak_deps=False',
             '--exclude=' + ','.join(PROTECTED), 'upgrade', '--no-allow-downgrade', *requirements])
    after = inventory()
    if {n: v for n, v in before.items() if protected(n)} != {n: v for n, v in after.items() if protected(n)}:
        raise ValueError('Security transaction changed the protected boot stack')
    for name, floor in targets.items():
        if name not in after or any(compare(evr, floor) < 0 for evr, _ in after[name]):
            raise ValueError(f'Security floor not satisfied: {name} >= {floor}')
        if {arch for _, arch in before[name]} != {arch for _, arch in after[name]}:
            raise ValueError(f'Security transaction changed installed architectures: {name}')
    for name, entry in packages.items():
        if name in after and any(compare(evr, entry['minimumEVR']) < 0 for evr, _ in after[name]):
            raise ValueError(f'Security floor not satisfied for dependency: {name}')
    print('Reviewed security RPM floors satisfied')


if __name__ == '__main__':
    try:
        scripts = Path(os.environ['CONFIG_DIRECTORY']) / 'scripts'
        remediate(load_policy(scripts / 'security-remediation.json'),
                  load_policy(scripts / 'security-remediation-fedora45.json'))
    except (ValueError, KeyError, TypeError, OSError, subprocess.CalledProcessError) as error:
        sys.exit(f'Security RPM remediation failed: {error}')
