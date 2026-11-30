#!/usr/bin/env python3
"""Read Fedora repository availability; never install packages or claim scan clearance."""
import argparse
from datetime import datetime, timezone
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import subprocess

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location('remediation', ROOT / 'files/scripts/security-remediate.py')
remediation = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(remediation)
SECURITY_SPEC = importlib.util.spec_from_file_location('preflight_security', ROOT / 'scripts/bluebuild/security-policy.py')
security = importlib.util.module_from_spec(SECURITY_SPEC)
SECURITY_SPEC.loader.exec_module(security)
OBSERVE = ('python3-anyio', 'python3-msgpack', 'rclone', 'yq', 'podman', 'buildah', 'skopeo',
           'cosign', 'tailscale', 'gum', 'glow', 'toolbox', 'restic', 'containerd', 'runc', 'ipp-usb', 'uupd', 'curl', 'libcurl', 'libcurl-minimal',
           'httpd', 'httpd-core', 'httpd-tools', 'mod_lua')
FORMAT = '%{name}\t%{evr}\t%{arch}\t%{repoid}\t%{full_nevra}\n'


def upstream_image(profile='finite', root=ROOT):
    base = {'finite': 'bluefin', 'finite-dev': 'bluefin-dx'}[profile]
    recipe = (root / 'recipes' / (profile + '.yml')).read_text()
    repositories = re.findall(r'^base-image: (\S+)$', recipe, re.M)
    versions = re.findall(r'^image-version: (?:stable|latest)@(sha256:[0-9a-f]{64})$', recipe, re.M)
    if repositories != ['ghcr.io/ublue-os/' + base] or len(versions) != 1:
        raise ValueError('Preflight requires the exact Bluefin recipe digest')
    return repositories[0] + '@' + versions[0]


def run(args):
    return subprocess.check_output(args, text=True, timeout=600).strip()


def command(names):
    return ['dnf5', '--refresh', '--disable-repo=*', '--enable-repo=fedora', '--enable-repo=updates',
            '--setopt=gpgcheck=1', '--setopt=*.gpgcheck=1', '--setopt=*.skip_if_unavailable=False',
            'repoquery', '--available', '--arch=x86_64,noarch', '--queryformat', FORMAT, *sorted(names)]


def parse(output, names):
    packages = {name: [] for name in names}
    for line in output.splitlines():
        name, evr, arch, repository, nevra = line.split('\t')
        if ':' not in evr:
            evr = '0:' + evr
        if (name not in packages or not remediation.EVR.fullmatch(evr) or
                arch not in ('x86_64', 'noarch') or repository not in ('fedora', 'updates') or
                nevra != f'{name}-{evr}.{arch}'):
            raise ValueError('Unexpected Fedora repository query record')
        record = {'evr': evr, 'arch': arch, 'repository': repository, 'nevra': nevra}
        if record not in packages[name]:
            packages[name].append(record)
    return packages


def compare(actual, floor, runner):
    if not remediation.EVR.fullmatch(actual) or not remediation.EVR.fullmatch(floor):
        raise ValueError('Invalid RPM version')
    value = runner(['rpm', '--eval', '%{lua:print(rpm.vercmp("' + actual + '", "' + floor + '"))}'])
    if value not in ('-1', '0', '1'):
        raise ValueError('RPM comparison failed')
    return int(value)


def load_prerequisites(path):
    policy = json.loads(path.read_text())
    if (set(policy) != {'schema', 'fedora', 'sourceImage', 'packages'} or
            type(policy['schema']) is not int or policy['schema'] != 1 or
            type(policy['fedora']) is not int or not 1 <= policy['fedora'] <= 999 or
            not re.fullmatch(r'ghcr\.io/closure-labs/finite@sha256:[a-f0-9]{64}', policy['sourceImage']) or
            not isinstance(policy['packages'], dict) or not policy['packages']):
        raise ValueError('Invalid scan-readiness prerequisites')
    for name, entry in policy['packages'].items():
        if (not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9+_.-]*', name) or
                set(entry) != {'component', 'minimumUpstreamVersion', 'advisories'} or
                not isinstance(entry['component'], str) or not entry['component'].startswith('pkg:') or
                not re.fullmatch(r'[0-9]+(?:\.[0-9]+)+', entry['minimumUpstreamVersion']) or
                not isinstance(entry['advisories'], list) or not entry['advisories'] or
                any(not re.fullmatch(r'GHSA-[a-z0-9]{4}-[a-z0-9]{4}-[a-z0-9]{4}', item)
                    for item in entry['advisories'])):
            raise ValueError('Invalid scan prerequisite for ' + name)
    return policy


def upstream_meets(evr, minimum, runner):
    if not remediation.EVR.fullmatch(evr) or not re.fullmatch(r'[0-9]+(?:\.[0-9]+)+', minimum):
        raise ValueError('Invalid upstream comparison')
    # Fedora epochs and release rebuilds cannot satisfy an upstream version fix.
    # RPM's comparator still handles version segments and prerelease markers.
    version = evr.split(':', 1)[1].rsplit('-', 1)[0]
    return compare('0:' + version + '-0', '0:' + minimum + '-0', runner) >= 0


def probe(policy, prerequisites, runner=None, risk_policy=None):
    runner = runner or run
    mode = security.validate_policy(risk_policy) if risk_policy is not None else 'fixable-severity'
    serious_aliases = {alias for entry in (risk_policy or {}).get('seriousAdvisories', [])
                      for alias in entry['advisories']}
    names = set(policy['packages']) | set(OBSERVE) | set(prerequisites['packages'])
    packages = parse(runner(command(names)), names)
    findings = []
    for name in sorted(names):
        floor = policy['packages'].get(name, {}).get('minimumEVR')
        records = packages[name]
        for record in records:
            record['meetsFloor'] = compare(record['evr'], floor, runner) >= 0 if floor else None
        status = ('missing' if not records else 'outdated' if floor and not any(
                  record['meetsFloor'] for record in records) else 'available')
        findings.append({'name': name, 'minimumEVR': floor, 'status': status,
                         'scannerResolution': 'unknown', 'available': records})
    floors_available = all(row['status'] == 'available' for row in findings if row['minimumEVR'])
    prerequisite_rows = []
    for name, entry in sorted(prerequisites['packages'].items()):
        records = [{**record, 'meetsUpstreamMinimum': upstream_meets(record['evr'], entry['minimumUpstreamVersion'], runner)}
                   for record in packages[name]]
        status = 'missing' if not records else 'available' if any(row['meetsUpstreamMinimum'] for row in records) else 'outdated'
        # Repository metadata has no candidate severity or applicability evidence.
        # Critical-only decisions belong to the authenticated candidate scanner.
        blocking = (mode != 'desktop-critical-only' and
                    (mode != 'upstream-maintained-risk' or bool(serious_aliases.intersection(entry['advisories']))))
        prerequisite_rows.append({'name': name, **entry, 'status': status, 'available': records,
                                  'blockingUnderCurrentPolicy': blocking, 'scannerResolution': 'unknown'})
    prerequisite_ready = all(row['status'] == 'available' for row in prerequisite_rows
                             if row['blockingUnderCurrentPolicy'])
    all_requested_available = all(row['status'] == 'available' for row in prerequisite_rows)
    ready = floors_available and prerequisite_ready
    return {'schema': 1, 'status': 'available' if ready else 'blocked',
            'queriedAt': datetime.now(timezone.utc).isoformat(), 'fedora': policy['fedora'],
            'sourceImage': policy['sourceImage'], 'architectures': ['x86_64', 'noarch'],
            'scannerResolution': 'unknown', 'findings': findings,
            'packageFloorsAvailable': floors_available, 'prerequisiteReady': prerequisite_ready,
            'policyMode': mode, 'allRequestedFixesAvailable': all_requested_available,
            'prerequisites': prerequisite_rows,
            'limits': 'Metadata availability only; no RPM payload signature or transaction verification, '
                      'no installation, no multilib solver proof, and no new image vulnerability scan. '
                      'Even available prerequisites are not a passing security scan or proof of embedded fixes. '
                      'Advisory-only metadata rows are retained but do not block readiness; the selected candidate severity/exploitation policy, '
                      'artifact applicability and source holds remain enforced by the candidate security policy.'}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--policy', type=Path, default=ROOT / 'files/scripts/security-remediation.json')
    parser.add_argument('--prerequisites', type=Path, default=ROOT / 'scripts/ci/remediation-prerequisites.json')
    parser.add_argument('--container', help='Already-running pinned Bluefin container ID or name')
    parser.add_argument('--profile', choices=('finite', 'finite-dev'), default='finite')
    parser.add_argument('--print-base-image', action='store_true')
    args = parser.parse_args(argv)
    if args.print_base_image:
        print(upstream_image(args.profile))
        return 0
    if args.output is None or args.container is None:
        parser.error('--container and --output are required for a repository probe')
    report = {'schema': 1, 'status': 'error', 'scannerResolution': 'unknown'}
    code = 2
    try:
        if os.environ.get('GITHUB_ACTIONS') != 'true':
            raise ValueError('Repository preflight is hosted-only')
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}', args.container):
            raise ValueError('Invalid Fedora container identifier')
        details = json.loads(run(['docker', 'inspect', args.container]))
        image = upstream_image(args.profile)
        if (len(details) != 1 or details[0]['Config']['Image'] != image or
                details[0]['State']['Running'] is not True):
            raise ValueError('Preflight requires the exact pinned running Bluefin base')
        runner = lambda command: run(['docker', 'exec', args.container, *command])
        release = dict(line.split('=', 1) for line in runner(['cat', '/etc/os-release']).splitlines()
                       if '=' in line and not line.startswith('#'))
        fedora = remediation.base_fedora(runner)
        if (shlex.split(release.get('ID', '')) != ['fedora'] or
                shlex.split(release.get('VERSION_ID', '')) != [fedora]):
            raise ValueError('Preflight requires a consistent upstream Fedora base')
        installed = remediation.inventory(runner)
        policy = remediation.load_policy(args.policy)
        prerequisites = load_prerequisites(args.prerequisites)
        if prerequisites['sourceImage'] != policy['sourceImage'] or prerequisites['fedora'] != policy['fedora']:
            raise ValueError('Prerequisites do not match the reviewed remediation baseline')
        risk_policy = security.load_policy(ROOT / 'automation/security/image-policy.json')
        report = probe(policy, prerequisites, runner, risk_policy)
        report['sourceFedora'] = policy['fedora']
        report['fedora'] = int(fedora)
        report['containerImage'] = image
        report['inventoryPackages'] = sum(len(records) for records in installed.values())
        report['inventoryParser'] = 'passed'
        report['rpmVersion'] = runner(['rpm', '--version'])
        report['dnfVersion'] = runner(['dnf5', '--version'])
        code = 0 if report['status'] == 'available' else 1
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as error:
        report.update(status='error', error=str(error))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps(report, indent=2))
    return code


if __name__ == '__main__':
    raise SystemExit(main())
