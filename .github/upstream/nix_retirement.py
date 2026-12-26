"""Finite 416 candidates. Keep the UKI, import-lock and KVM controls independent."""
import hashlib
import io
import json
import os
from pathlib import Path
import re
import runpy
import sys
import tarfile
import tempfile

from prepare import TOKEN, load, read, replace, run, section

WATCH = runpy.run_path('scripts/ci/native-backport-watch.py')
fetch = runpy.run_path('scripts/ci/http-get.py')['fetch']
LEGACY = 'sources/determinate-nix.json'
COMMUNITY = 'sources/dakota-community-nix.json'
SEMVER = re.compile(r'[0-9]+\.[0-9]+\.[0-9]+')


def digest(data):
    return hashlib.sha256(data).hexdigest()


def version_key(version):
    if not SEMVER.fullmatch(version):
        raise ValueError('Expected a stable Nix release')
    return tuple(map(int, version.split('.')))


def stock_proof(runtime, version, *, legacy=False):
    # Run the strict malformed, missing, duplicate and mismatched length
    # controls for BOTH providers, then the isolated signed NAR fixture.
    report = json.loads(run(sys.executable, '-I', 'tests/nix/community-resume-416.py', runtime / 'bin'))
    expected = r'\(Nix\) ' + re.escape(version) if not legacy else r'\(Determinate Nix ' + re.escape(version) + r'\)'
    if report['status'] != 'pass' or not re.search(expected + r'(?:\s|$)', report['version']):
        raise ValueError('Stock binary version or 416 controls did not match')
    print(json.dumps(report))
    with tempfile.TemporaryDirectory() as store:
        print(run(sys.executable, '-I', 'scripts/bluebuild/check-native-nix-nars.py', '--runtime', runtime,
                  '--isolated-selftest', store, *(['--check-rejection'] if legacy else [])))


def legacy_candidate():
    report = WATCH['watch'](load(LEGACY), get_json=read)
    print(json.dumps(report))
    if report['status'] != 'released':
        if report['conditions'].get('behaviourProof', {}).get('ran'):
            raise RuntimeError('Unable to reproduce the fix with the stock release')
        return
    version = report['version']
    if version_key(version) <= version_key(load(LEGACY)['version']):
        return
    stock_proof(Path(WATCH['resolve_binary'](report['tag'])).parent, version, legacy=True)
    tool = run('nix', 'build', '--file', 'lib/ci-tools.nix', 'ci-source-update', '--no-link', '--print-out-paths')
    if not re.fullmatch('/nix/store/[a-z0-9]{32}-finite-source-update', tool):
        raise ValueError('Unexpected source updater')
    print(run(tool + '/bin/finite-source-update', 'determinate-nix',
              env={**os.environ, 'GH_TOKEN': TOKEN, 'FINITE_RETIRE_NATIVE_BACKPORT': version}))
    pin = load(LEGACY)
    if pin['nativeBackport'] is not None or pin['version'] != version:
        raise ValueError('Retirement updater did not select the verified stock version')
    return [LEGACY]


def community_release():
    # A competing PR may land first. A closed, unmerged PR is not a
    # community release signal.
    pulls = [read(f'repos/NixOS/nix/pulls/{number}') for number in (16722, 17084)]
    if any(pr['state'] not in ('open', 'closed') or type(pr['merged']) is not bool for pr in pulls):
        raise ValueError('Invalid upstream PR metadata')
    if not any(pr['state'] == 'closed' and pr['merged'] for pr in pulls):
        return
    tags = read('repos/NixOS/nix/tags?per_page=100')
    return max((tag['name'] for tag in tags if SEMVER.fullmatch(tag['name'])), key=version_key)


def community_runtime(pin, version):
    base = f'https://releases.nixos.org/nix/nix-{version}'
    url = base + '/nix-installer-x86_64-linux'
    archive = fetch(f'{base}/nix-{version}-x86_64-linux.tar.xz')
    pattern = re.compile(r'[^/]+/store/([0-9a-z]{32}-nix-' + re.escape(version) + r')/bin/nix')
    # Read only the path name. Nix must independently obtain the exact
    # release from a trusted binary cache, never extract this archive.
    with tarfile.open(fileobj=io.BytesIO(archive), mode='r:xz') as tar:
        name, = [m[1] for item in tar if (m := pattern.fullmatch(item.name))]
    runtime = Path('/nix/store') / name
    run('nix-store', '--realise', '--max-jobs', '0', runtime)
    pin['installer'] = dict(url=url, sha256=digest(fetch(url)), runtime=str(runtime))
    return runtime


def switch_transfer(pin, version, revision, nar_hash, source_hash):
    # The payload receipt still records a local patch. Bind it to the
    # remaining namespace guard and mark the transfer implementation explicitly.
    module = 'lib/community-nix-backport.nix'
    fixture = 'tests/dakota/community-payload.sh'
    section(module, '  patch = builtins.path {', '  userNamespacePatch =', '  patch = userNamespacePatch;\n')
    replace(module, '            patch -p3 --fuzz=0 < ${patch}\n', '')
    replace(module, 'file transfer fix and UKI sandbox controls.', 'UKI sandbox and import controls.')
    replace(fixture, 'community-completed-resume-416.patch', 'community-required-userns.patch')
    pin['version'] = version
    pin['nativeBackport'].update(
        revision=revision, sourceNarHash=nar_hash, transfer='upstream',
        originalSourceSha256=source_hash, patchedSourceSha256=source_hash,
        patchSha256=digest(Path('patches/nix/community-required-userns.patch').read_bytes()))
    return module, fixture


def community_candidate():
    pin = load(COMMUNITY)
    if not pin['nativeBackport'] or pin['nativeBackport'].get('transfer') == 'upstream':
        return
    version = community_release()
    if not version or version_key(version) <= version_key(pin['version']):
        return
    revision = read(f'repos/NixOS/nix/commits/{version}')['sha']
    if not re.fullmatch('[0-9a-f]{40}', revision):
        raise ValueError('Invalid Nix release revision')
    tree = json.loads(run('nix', 'flake', 'prefetch', '--json', f'github:NixOS/nix/{revision}'))
    source = (Path(tree['storePath']) / WATCH['SOURCE']).read_bytes()
    if not re.search(rb'\b416\b', source) or b'content-range' not in source.lower():
        print('No transfer fix in NixOS/nix', version, revision)
        return
    stock_proof(community_runtime(pin, version), version)
    module, fixture = switch_transfer(pin, version, revision, tree['hash'], digest(source))
    Path(COMMUNITY).write_text(json.dumps(pin, indent=2) + '\n')
    # Resolve the new store path once, then re-enable the equality
    # assertion for every build and for the proposed change.
    assertion = '  assert components.nix-cli.outPath == pin.runtime;\n'
    original = Path(module).read_text()
    replace(module, assertion, '')
    pin['runtime'] = run('nix', 'eval', '--impure', '--raw', '--expr',
                         '(import ./lib/community-nix-backport.nix {system="x86_64-linux";}).runtime.outPath')
    Path(module).write_text(original)
    Path(COMMUNITY).write_text(json.dumps(pin, indent=2) + '\n')
    run('bash', fixture)
    # Realize the actual staged CLI/library pair before opening any draft.
    run('nix', 'build', '--file', 'scripts/dakota/provisioning-payload.nix',
        '--impure', '--no-link', '--print-out-paths', '--no-update-lock-file',
        '--no-write-lock-file', 'communityPayload', timeout=14400)
    print(run('bash', 'scripts/dakota/check-provider-runtime.sh', 'community'))
    return [COMMUNITY, module, fixture]


def candidate(identifier):
    if identifier == 'finite-nix-legacy':
        return legacy_candidate()
    if identifier == 'finite-nix-community':
        return community_candidate()
    if identifier == 'finite-nix-determinate':
        print('Finite GNOME resolves Determinate stable at build time. No source update is needed.')
        return
    raise ValueError('Unknown Nix retirement recipe')
