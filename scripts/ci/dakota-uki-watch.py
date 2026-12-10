#!/usr/bin/env python3
"""Observe Dakota's stable installer boot-entry source without qualifying it."""
import ast
import base64
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import zipfile

import github_api

UPSTREAM = 'projectbluefin/dakota'
REPO = f'repos/{UPSTREAM}'
WEB = f'https://github.com/{UPSTREAM}'
ISSUE = 2017
WORKFLOW = '.github/workflows/daily-iso.yml'
INSTALLER = 'files/live-iso/installer/daemon.py'
IMAGE = 'ghcr.io/projectbluefin/dakota-nvidia:stable'
ISO = 'https://projectbluefin.dev/bluefin-stable-x86_64.iso'
ISO_METADATA = 'bluefin-stable-x86_64.iso.json'
RELEASE = re.compile(r'stable-[0-9]{8}')
REVISION = re.compile(r'[0-9a-f]{40}')
DIGEST = re.compile(r'sha256:[0-9a-f]{64}')
ARCHIVE_LIMIT = 256 * 1024


def matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value)


def installer_evidence(source):
    """Inspect the installed entry writer. Removed or unfamiliar code is unknown."""
    if source is None:
        return {'format': 'unknown', 'lines': {}}
    lines = source.splitlines()
    installer = next((node for node in ast.parse(source).body
                      if isinstance(node, ast.ClassDef) and node.name == 'Installer'), None)
    method = next((node for node in installer.body
                   if isinstance(node, ast.FunctionDef) and node.name == '_move'), None) if installer else None
    observed = {}
    if method:
        checks = {
            'entry': r'^\s*entry\s*=.*loader/entries/.*\.conf',
            'linux': r'''(?:^|[( \t])f?['"]linux /EFI/Linux/''',
            'initrd': r'''(?:^|[( \t])f?['"]initrd /EFI/Linux/''',
            'options': r'''(?:^|[( \t])f?['"]options ''',
            'efiUnderLinux': r'EFI/Linux/.*\.efi\b',
            'ukify': r'''['"](?:/usr/(?:lib/systemd|bin)/)?ukify['"]''',
        }
        for label, pattern in checks.items():
            found = next((number for number in range(method.lineno, method.end_lineno + 1)
                          if not lines[number - 1].lstrip().startswith('#')
                          and re.search(pattern, lines[number - 1])), None)
            if found:
                observed[label] = found
    type1 = {'entry', 'linux', 'initrd', 'options'} <= observed.keys()
    uki_hint = {'efiUnderLinux', 'ukify'} <= observed.keys()
    entry_format = 'unknown'
    if type1:
        entry_format = 'mixed-source-markers' if uki_hint else 'type-1-entry-in-source'
    elif uki_hint:
        entry_format = 'possible-type-2-in-source'
    return {'format': entry_format, 'lines': observed}


def download_archive(artifact_id):
    # Only the fixed public endpoint may redirect, with no GitHub credential.
    result = subprocess.run([
        'curl', '--disable', '--silent', '--fail', '--location', '--max-redirs', '2',
        '--proto', '=https', '--proto-redir', '=https', '--max-time', '15',
        '--max-filesize', str(ARCHIVE_LIMIT), f'https://api.github.com/{REPO}/actions/artifacts/{artifact_id}/zip',
    ], capture_output=True, check=False, timeout=16)
    if result.returncode:
        raise OSError('Public Dakota build archive download unavailable')
    return result.stdout


def artifact_image(artifact, download):
    artifact_id, expected = artifact.get('id'), artifact.get('digest')
    if type(artifact_id) is not int or artifact_id <= 0 or not matches(DIGEST, expected):
        raise ValueError('Invalid Dakota build archive identity')
    data = download(artifact_id)
    if len(data) > ARCHIVE_LIMIT or 'sha256:' + hashlib.sha256(data).hexdigest() != expected:
        raise ValueError('Dakota build archive does not match upstream metadata')
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        files = [item for item in archive.infolist() if item.filename == ISO_METADATA]
        if not files:
            return None
        if len(files) != 1 or files[0].file_size > 4096:
            raise ValueError('Ambiguous or oversized Dakota stable build metadata')
        evidence = json.loads(archive.read(files[0]))
    if (not isinstance(evidence, dict) or evidence.get('image_reference') != IMAGE
            or not matches(DIGEST, evidence.get('manifest_digest'))):
        raise ValueError('Dakota stable build metadata names the wrong image or invalid digest')
    return {'artifactId': artifact_id, 'artifactDigest': expected, 'imageDigest': evidence['manifest_digest']}


def find_stable_build(read, download):
    query = 'event=workflow_dispatch&status=success&per_page=5'
    runs = read(f'{REPO}/actions/workflows/daily-iso.yml/runs?{query}')['workflow_runs']
    for run in runs:
        run_id, revision = run.get('id'), run.get('head_sha')
        if (type(run_id) is not int or run_id <= 0 or not matches(REVISION, revision)
                or run.get('event') != 'workflow_dispatch' or run.get('conclusion') != 'success'
                or run.get('path') != WORKFLOW or run.get('head_repository', {}).get('full_name') != UPSTREAM):
            raise ValueError('Unexpected Dakota installer workflow run')
        artifacts = read(f'{REPO}/actions/runs/{run_id}/artifacts?per_page=10')['artifacts']
        candidates = [item for item in artifacts
                      if item.get('name') == 'daily-iso-logs' and item.get('expired') is False]
        if not candidates:
            continue
        if len(candidates) != 1:
            raise ValueError('Ambiguous Dakota installer build artifacts')
        artifact = candidates[0]
        owner = artifact.get('workflow_run') or {}
        if owner.get('id') != run_id or owner.get('head_sha') != revision:
            raise ValueError('Dakota installer archive belongs to another build')
        image = artifact_image(artifact, download)
        if image:
            return {'runId': run_id, 'installerSourceRevision': revision, 'image': IMAGE, **image}
    return None


def observe(read, download):
    issue = read(f'{REPO}/issues/{ISSUE}')
    release = read(f'{REPO}/releases/latest')
    tag = release.get('tag_name')
    if (issue.get('number') != ISSUE or issue.get('state') not in ('open', 'closed')
            or not matches(RELEASE, tag) or release.get('draft') is not False
            or release.get('prerelease') is not False):
        raise ValueError('Unexpected Dakota issue or stable release metadata')
    revision = read(f'{REPO}/commits/{tag}').get('sha')
    if not matches(REVISION, revision):
        raise ValueError('Cannot resolve Dakota stable release tag')
    build = None
    observation = 'No recent retained stable ISO build evidence'
    try:
        build = find_stable_build(read, download)
    except (OSError, subprocess.TimeoutExpired):
        observation = 'Public ISO build archive unavailable'
    if build:
        observation = 'Recent upstream stable ISO build metadata'
        source = build['installerSourceRevision']
    else:
        source = revision
    entry = read(f'{REPO}/contents/{INSTALLER}?ref={source}', missing=True)
    source_text = None
    if entry is not None:
        if entry.get('type') != 'file' or entry.get('encoding') != 'base64' or entry.get('path') != INSTALLER:
            raise ValueError('Unexpected Dakota installer source response')
        source_text = base64.b64decode(''.join(entry['content'].splitlines()), validate=True).decode()
    evidence = installer_evidence(source_text)
    return {
        'schema': 1,
        'observedAt': datetime.now(timezone.utc).isoformat(timespec='seconds'),
        'issue': {'number': ISSUE, 'state': issue['state'], 'url': f'{WEB}/issues/{ISSUE}'},
        'release': {'tag': tag, 'revision': revision, 'url': f'{WEB}/releases/tag/{tag}'},
        'stableIso': {'url': ISO, 'observation': observation, 'build': build},
        'installerSource': {
            'scope': 'upstream-stable-build' if build else 'release-tag-only',
            'url': f'{WEB}/blob/{source}/{INSTALLER}', **evidence,
        },
        'qualification': 'not-performed',
    }


def summary(report):
    issue, release, iso, source = (report[key] for key in ('issue', 'release', 'stableIso', 'installerSource'))
    job = iso['build']
    entry = {
        'type-1-entry-in-source': 'writes a Type #1 entry with separate kernel, initrd, and options',
        'possible-type-2-in-source': 'shows possible Type #2 UKI support',
        'mixed-source-markers': 'contains both Type #1 and possible Type #2 markers',
        'unknown': 'gives no conclusive boot-entry format',
    }[source['format']]
    basis = 'from the upstream stable build' if job else 'from the release tag'
    lines = [
        '## Dakota stable installer UKI tracker', '',
        f"- [Dakota #{issue['number']}]({issue['url']}) is **{issue['state']}**.",
        f"- The latest upstream release is [{release['tag']}]({release['url']}) at `{release['revision'][:12]}`.",
        f"- The [installer source]({source['url']}) {basis} {entry}.",
    ]
    if job:
        lines.append(f"- The [upstream stable ISO build]({WEB}/actions/runs/{job['runId']}) used `{job['imageDigest']}`.")
    else:
        lines.append(f"- {iso['observation']} for the [stable ISO]({ISO}).")
    lines.extend(['', 'This report observes upstream metadata and source. '
                  'Secure Boot, the installed ESP, PCR 11, and disk unlock require separate qualification.'])
    return '\n'.join(lines) + '\n'


def main():
    deadline = time.monotonic() + 120

    def read(endpoint, **kwargs):
        return github_api.get_json(endpoint, public=True, deadline=deadline, **kwargs)

    try:
        report = observe(read, download_archive)
        print(json.dumps(report, indent=2))
        if target := os.environ.get('GITHUB_STEP_SUMMARY'):
            with Path(target).open('a') as stream:
                stream.write(summary(report))
    except (KeyError, TypeError, ValueError, OSError, RuntimeError, SyntaxError, zipfile.BadZipFile) as error:
        print(f'Dakota tracker failed: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
