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
DETERMINATE = 'sources/dakota-determinate-successor.json'
DETERMINATE_REPO = 'DeterminateSystems/nix-src'
SEMVER = re.compile(r'[0-9]+\.[0-9]+\.[0-9]+')


def digest(data):
    return hashlib.sha256(data).hexdigest()


def version_key(version):
    if not SEMVER.fullmatch(version):
        raise ValueError('Expected a stable Nix release')
    return tuple(map(int, version.split('.')))


def stock_proof(runtime, version, *, community=False, legacy=False):
    # Run the strict malformed, missing, duplicate and mismatched length
    # controls for BOTH providers, then the isolated signed NAR fixture.
    report = json.loads(run(sys.executable, '-I', 'tests/nix/community-resume-416.py', runtime / 'bin'))
    expected = r'\(Nix\) ' + re.escape(version) if community else r'\(Determinate Nix ' + re.escape(version) + r'\)'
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


def upstream_release(community):
    # A competing PR may land first. A closed, unmerged PR is not a
    # community release signal. Determinate may also ship an independent fix.
    pulls = [read(f'repos/NixOS/nix/pulls/{number}') for number in (16722, 17084)]
    if any(pr['state'] not in ('open', 'closed') or type(pr['merged']) is not bool for pr in pulls):
        raise ValueError('Invalid upstream PR metadata')
    if community:
        if not any(pr['state'] == 'closed' and pr['merged'] for pr in pulls):
            return
        tags = read('repos/NixOS/nix/tags?per_page=100')
        return max((tag['name'] for tag in tags if SEMVER.fullmatch(tag['name'])), key=version_key)
    issue = read(f'repos/{DETERMINATE_REPO}/issues/750')
    if issue['state'] == 'open':
        return
    if issue['state'] != 'closed':
        raise ValueError('Invalid Determinate issue state')
    release = WATCH['later_release'](read, issue['closed_at'])
    return release['version'] if release['met'] else None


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


def determinate_runtime(pin, version):
    installer = 'DeterminateSystems/nix-installer'
    release = read(f'repos/{installer}/releases/tags/v{version}')
    if release['draft'] is not False or release['prerelease'] is not False or release['tag_name'] != 'v' + version:
        raise ValueError('Expected matching stable Determinate installer')
    url = f'https://github.com/{installer}/releases/download/v{version}/nix-installer-x86_64-linux'
    asset, = [a for a in release['assets'] if a['browser_download_url'] == url]
    if not re.fullmatch('sha256:[0-9a-f]{64}', asset['digest']):
        raise ValueError('Missing Determinate installer digest')
    pin['installer'] = dict(url=url, sha256=asset['digest'].split(':')[1])
    companion = f'https://install.determinate.systems/determinate-nixd/tag/v{version}/x86_64-linux'
    pin['determinateNixd'] = dict(url=companion, version=version, sha256=digest(fetch(companion)))
    return Path(WATCH['resolve_binary']('v' + version)).parent


def switch_transfer(community, pin, version, revision, nar_hash, source_hash):
    # The payload receipt still records a local patch. Bind it to the
    # remaining namespace guard and mark the transfer implementation explicitly.
    provider = 'community' if community else 'determinate'
    module = 'lib/' + ('community' if community else 'native') + '-nix-backport.nix'
    backport = pin['nativeBackport']
    patch_step = 'patch -p3 --fuzz=0 < ${patch}'
    if community:
        section(module, '  patch = builtins.path {', '  userNamespacePatch =', '  patch = userNamespacePatch;\n')
        replace(module, '            ' + patch_step + '\n', '')
        replace(module, 'file transfer fix and UKI sandbox controls.', 'UKI sandbox and import controls.')
        extra = ['tests/dakota/community-payload.sh']
        replace(extra[0], 'community-completed-resume-416.patch', 'community-required-userns.patch')
    else:
        # Only Dakota switches inputs. The standard image can still be
        # using the older, locally patched release and its original lock.
        extra = ['scripts/dakota/runtime-payload.sh', 'scripts/dakota/provisioning-payload.nix']
        replace(extra[0], pin['version'], version)
        replace(extra[1], 'inputs = (builtins.getFlake (toString ../..)).inputs;',
                'inputs.native-nix = builtins.getFlake "github:DeterminateSystems/nix-src/${backport.revision}";')
        replace(module, '  # The standard image and the Dakota kit share the same patched derivation.',
                '  fromRelease = (backport.transfer or "local") == "upstream";')
        replace(module, 'patch = builtins.path {', 'patch = if fromRelease then userNamespacePatch else builtins.path {')
        replace(module, patch_step, '${if fromRelease then "" else "' + patch_step + '"}')
        replace(module, '../patches/nix/completed-resume-416.patch == backport.patchSha256',
                'patch == backport.patchSha256')
        for key in ('originalSourceSha256', 'patchedSourceSha256'):
            replace(module, '"' + backport[key] + '"',
                    f'if fromRelease then "{source_hash}" else "{backport[key]}"')
        replace(module, 'assert pin.version == "' + pin['version'] + '";',
                f'assert pin.version == (if fromRelease then "{version}" else "{pin["version"]}");')
    pin['version'] = version
    backport.update(revision=revision, sourceNarHash=nar_hash, transfer='upstream',
                    originalSourceSha256=source_hash, patchedSourceSha256=source_hash,
                    patchSha256=digest(Path(f'patches/nix/{provider}-required-userns.patch').read_bytes()))
    return module, extra


def provider_candidate(community):
    file = COMMUNITY if community else DETERMINATE
    pin = load(file)
    if not pin['nativeBackport'] or pin['nativeBackport'].get('transfer') == 'upstream':
        return
    version = upstream_release(community)
    if not version or version_key(version) <= version_key(pin['version']):
        return
    repo, tag = ('NixOS/nix', version) if community else (DETERMINATE_REPO, 'v' + version)
    revision = read(f'repos/{repo}/commits/{tag}')['sha']
    if not re.fullmatch('[0-9a-f]{40}', revision):
        raise ValueError('Invalid Nix release revision')
    tree = json.loads(run('nix', 'flake', 'prefetch', '--json', f'github:{repo}/{revision}'))
    source = (Path(tree['storePath']) / WATCH['SOURCE']).read_bytes()
    if not re.search(rb'\b416\b', source) or b'content-range' not in source.lower():
        print('No transfer fix in', repo, tag, revision)
        return
    runtime = (community_runtime if community else determinate_runtime)(pin, version)
    stock_proof(runtime, version, community=community)
    module, extra = switch_transfer(community, pin, version, revision, tree['hash'], digest(source))
    Path(file).write_text(json.dumps(pin, indent=2) + '\n')
    if community:
        # Resolve the new store path once, then re-enable the equality
        # assertion for every build and for the proposed change.
        assertion = '  assert components.nix-cli.outPath == pin.runtime;\n'
        original = Path(module).read_text()
        replace(module, assertion, '')
        pin['runtime'] = run('nix', 'eval', '--impure', '--raw', '--expr',
                             '(import ./lib/community-nix-backport.nix {system="x86_64-linux";}).runtime.outPath')
        Path(module).write_text(original)
        Path(file).write_text(json.dumps(pin, indent=2) + '\n')
        run('bash', extra[0])
    # Realize the actual staged CLI/library pair before opening any draft.
    attr = 'communityPayload' if community else 'payload'
    payload = run('nix', 'build', '--file', 'scripts/dakota/provisioning-payload.nix',
                  '--impure', '--no-link', '--print-out-paths', '--no-update-lock-file',
                  '--no-write-lock-file', attr, timeout=14400)
    print(run('bash', 'scripts/dakota/check-provider-runtime.sh', 'community' if community else 'determinate'))
    if not community:
        with tempfile.TemporaryDirectory() as stage:
            run('bash', extra[0], stage, payload)
    return [file, module, *extra]


def candidate(identifier):
    if identifier == 'finite-nix-legacy':
        return legacy_candidate()
    return provider_candidate(identifier == 'finite-nix-community')
