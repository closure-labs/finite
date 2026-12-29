"""Extend the pinned Dakota installer tree without modifying its OS or boot files."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys


UNIT = 'finite-nix-first-boot.service'
PAYLOAD = 'nix-provisioning.tar.gz'
FOUNDATION = 'foundation.export.gz'


def directory(root, relative):
    for part in Path(relative).parts:
        root = root / part
        if root.is_symlink():
            raise ValueError(f'Unexpected installer link at {root}')
        if not root.exists():
            root.mkdir()
            root.chmod(0o755)
        if not root.is_dir():
            raise ValueError(f'Expected installer directory at {root}')
    return root


def install(source, destination, mode=0o644):
    if source.is_symlink() or not source.is_file():
        raise ValueError(f'Expected regular installer input at {source}')
    with source.open('rb') as src, destination.open('xb') as dest:
        shutil.copyfileobj(src, dest)
    destination.chmod(mode)


def embed(work, seed, name, digest):
    install(work / name, seed / name, 0o600)
    with (seed / name).open('rb') as payload:
        actual = hashlib.file_digest(payload, 'sha256').hexdigest()
    if not re.fullmatch('[0-9a-f]{64}', digest) or actual != digest:
        raise ValueError(f'The embedded {name} differs from the prepared archive')


def installer_tree(vendor, work, digest, archive_digest, revision):
    # installer.bst generated its cleanup list before this extension. The
    # installed deployment keeps the first-boot unit and its state.
    tree = work / 'finite-installer'
    shutil.copytree(vendor, tree, symlinks=True)
    assets = work / 'finite-assets'
    seed = directory(tree, 'var/lib') / 'finite-installer'
    seed.mkdir(mode=0o700)
    config = directory(tree, 'etc') / 'finite-nix'
    config.mkdir()
    config.chmod(0o755)
    embed(work, seed, PAYLOAD, digest)
    embed(work, seed, FOUNDATION, archive_digest)
    tools = (work / 'foundation.root').read_text().strip()
    if (not re.fullmatch('[0-9a-f]{40}', revision)
            or not re.fullmatch('/nix/store/[0-9a-z]{32}-finite-dakota-home-tools', tools)):
        raise ValueError('Invalid pinned Foundation closure')
    (config / 'foundation.json').write_text(json.dumps({
        'revision': revision, 'archiveSha256': archive_digest, 'tools': tools,
    }) + '\n')
    (config / 'foundation.json').chmod(0o600)
    # Keep the live user on Dakota's own environment and user unit graph.
    # The installed first boot enables these files only
    # after verifying the imported Foundation closure.
    for name in ('nami-daemon.service', 'home-first-login', 'finite-home-command',
                 'finite-nix.sh', '90-finite-nix', 'finite-home-seed.service',
                 'finite-home-first-login.service'):
        install(assets / name, config / name, 0o755 if name in ('finite-home-command', '90-finite-nix') else 0o644)
    for path, value in ((config / 'payload.sha256', digest), (seed / 'provider', 'determinate')):
        with path.open('x') as output:
            output.write(value + '\n')
        path.chmod(0o600)
    if (assets / 'finite-ipu7.der').exists():
        install(assets / 'finite-ipu7.der', config / 'finite-ipu7.der')
    # Dakota's /usr/local points at persistent /var/usrlocal. Keep the
    # signed /usr/bin/ujust and every upstream recipe intact.
    install(assets / 'ujust', directory(tree, 'var/usrlocal/bin') / 'ujust', 0o755)
    install(assets / 'first-boot.py', config / 'first-boot.py')
    install(assets / 'select-provider', config / 'select-provider', 0o755)
    # Dakota's live user has no password. Authorize just the two selector
    # invocations and have the vendor remove the grant with the live account.
    grant = directory(tree, 'etc/sudoers.d') / 'zz-finite-nix'
    install(assets / grant.name, grant, 0o440)
    listing = directory(tree, 'var/opt/dakota-installer') / 'cleanup-paths'
    if listing.is_symlink() or not listing.is_file() or not listing.read_bytes().endswith(b'\n'):
        raise ValueError('Missing Dakota live cleanup list')
    listing.chmod(0o644)
    with listing.open('a') as cleanup:
        cleanup.write(f'/{grant.relative_to(tree)}\n')
    units = directory(tree, 'etc/systemd/system')
    install(assets / UNIT, units / UNIT)
    wants = directory(units, 'multi-user.target.wants')
    (wants / UNIT).symlink_to('../' + UNIT)
    return tree


if __name__ == '__main__':
    tree = installer_tree(Path('/usr/share/dakota-live-installer'), Path('/build'), *sys.argv[1:4])
    os.environ['INSTALLER_TREE'] = str(tree)
    os.execv(sys.executable, [sys.executable, *sys.argv[4:]])
