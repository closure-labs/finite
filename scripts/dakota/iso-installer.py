"""Extend the pinned Dakota installer tree without modifying its OS or boot files."""
import hashlib
import os
from pathlib import Path
import re
import shutil
import sys


UNIT = 'finite-nix-first-boot.service'
PAYLOAD = 'nix-provisioning.tar.gz'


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


def installer_tree(vendor, work, digest):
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
    install(work / PAYLOAD, seed / PAYLOAD, 0o600)
    hashed = hashlib.sha256()
    with (seed / PAYLOAD).open('rb') as payload:
        for block in iter(lambda: payload.read(1024 * 1024), b''):
            hashed.update(block)
    if not re.fullmatch('[0-9a-f]{64}', digest) or hashed.hexdigest() != digest:
        raise ValueError('The embedded Nix payload differs from the prepared archive')
    for path, value in ((config / 'payload.sha256', digest), (seed / 'provider', 'determinate')):
        with path.open('x') as output:
            output.write(value + '\n')
        path.chmod(0o600)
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
    for folder, name in (('profile.d', 'finite-nix.sh'), ('environment.d', '90-finite-nix.conf')):
        install(assets / name, directory(tree, f'etc/{folder}') / name)
    units = directory(tree, 'etc/systemd/system')
    install(assets / UNIT, units / UNIT)
    wants = directory(units, 'multi-user.target.wants')
    (wants / UNIT).symlink_to('../' + UNIT)
    return tree


if __name__ == '__main__':
    tree = installer_tree(Path('/usr/share/dakota-live-installer'), Path('/build'), sys.argv[1])
    os.environ['INSTALLER_TREE'] = str(tree)
    os.execv(sys.executable, [sys.executable, *sys.argv[2:]])
