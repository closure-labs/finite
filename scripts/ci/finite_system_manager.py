"""Handoff for the standalone Foundation release-0.7 systemConfigs.default only."""
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess


# Reviewed together with the engine and Userborn behavior below. Never infer
# an executable profile from the machine's mutable links or transaction log.
STANDALONE = '/nix/store/s912jdi17y5rb54qh4kdfaj59pq2z177-system-manager'
_ROOT = Path('/')
_OWNER = 0
_CURRENT = 'nix/var/nix/gcroots/system-manager-current'
_PROFILE = 'nix/var/nix/profiles/system-manager-profiles/system-manager'
_STATE = 'var/lib/system-manager/state/system-manager-state.json'
_USERBORN = 'var/lib/userborn/previous-userborn.json'
_NAMI = 'etc/systemd/system/nami-daemon.service'
_GRAPHICS = 'etc/tmpfiles.d/00-system-manager.conf'


def _require(ok, detail):
    if not ok:
        raise ValueError(f'Cannot hand off System Manager: {detail}')


def _present(path):
    """Check each mutable parent before following a path, including on recovery."""
    parent = _ROOT
    for part in path.relative_to(_ROOT).parts:
        parent /= part
        try:
            info = parent.lstat()
        except FileNotFoundError:
            return False
        _require(info.st_uid == _OWNER and (stat.S_ISLNK(info.st_mode) or not info.st_mode & 0o022),
                 f'untrusted owner or permissions at {parent}')
        _require(parent == path or stat.S_ISDIR(info.st_mode), f'unexpected parent at {parent}')
    return True


def _link(path, target):
    _require(_present(path) and path.is_symlink() and os.readlink(path) == str(target),
             f'unexpected link at {path}')


def _state():
    path = _ROOT / _STATE
    if not _present(path):
        _require(not _present(_ROOT / _CURRENT) and not _present(_ROOT / _PROFILE),
                 'registered profile without activation state')
        return set(), {}
    _require(path.is_file() and not path.is_symlink() and path.stat().st_nlink == 1,
             f'unexpected state at {path}')
    state = json.loads(path.read_text())
    # The pinned engine writes version 1 on activation and 0 on deactivation.
    _require(isinstance(state, dict) and set(state) == {'version', 'fileTree', 'services'}
             and state['version'] in (0, 1) and isinstance(state['services'], dict),
             'unrecognized activation state')
    tree = state['fileTree']
    _require(isinstance(tree, dict) and set(tree) == {'files', 'backedUpFiles'}
             and tree['backedUpFiles'] == [] and isinstance(tree['files'], list)
             and all(isinstance(name, str) for name in tree['files']), 'unknown files or backups')
    return set(tree['files']), state['services']


def _validate(expected, files, services, *, recovering=False):
    _require(expected == STANDALONE, 'unrecognized Foundation release')
    profile = Path(expected)
    _link(_ROOT / _CURRENT, profile)
    registered = _ROOT / _PROFILE
    _require(_present(registered) and registered.is_symlink()
             and re.fullmatch(r'system-manager-[0-9]+-link', os.readlink(registered)),
             'unrecognized registered generation')
    _link(registered.parent / registered.readlink(), profile)
    _require(profile.is_dir() and not profile.is_symlink() and profile.stat().st_uid == _OWNER
             and not profile.stat().st_mode & 0o022, 'untrusted store profile')

    # Deactivation acts on the entire state file, even with --store-path.
    # Derive the exact service set and canonical /etc links from the pin.
    units = json.loads((profile / 'services/services.json').read_text())
    static = Path(json.loads((profile / 'etcFiles/etcFiles.json').read_text())['staticEnv'])
    links = {}
    for directory, _, names in os.walk(static, followlinks=True):
        for name in names:
            source = Path(directory, name)
            links['/etc/' + str(source.relative_to(static))] = source.resolve(strict=True)
    _require('/' + _NAMI in links and '/' + _GRAPHICS in links and 'userborn.service' in units,
             'incomplete Foundation profile')
    _require(files <= links.keys() and all(key in units and units[key] == value
                                          for key, value in services.items()),
             'foreign managed files or services')
    if not recovering:
        _require(files == links.keys() and services == units, 'incomplete activation')
    for name, target in links.items():
        path = _ROOT / name.lstrip('/')
        if not recovering or _present(path):
            _link(path, target)
    for unit in units:
        _require(not _present(_ROOT / 'etc/systemd/system' / (unit + '.d')),
                 f'local overrides for {unit}')
    for conflict in ('etc/systemd/system/multi-user.target.wants/nami-daemon.service',
                     'etc/tmpfiles.d/nami.conf', 'etc/tmpfiles.d/non-nixos-gpu.conf'):
        _require(not _present(_ROOT / conflict), f'conflicting configuration at /{conflict}')
    rules = links['/' + _GRAPHICS].read_text().splitlines()
    for suffix in ('', '-32'):
        path = _ROOT / ('run/opengl-driver' + suffix)
        prefix = f'L+ /run/{path.name} - - - - '
        targets = [line.removeprefix(prefix) for line in rules if line.startswith(prefix)]
        _require(len(targets) == 1, f'unexpected graphics rule for {path}')
        if _present(path):
            _link(path, targets[0])

    # Only this immutable configuration is safe to restart in mutable-users
    # mode. It has no password overrides and manages only root and nobody.
    userborn = _ROOT / _USERBORN
    commands = Path(units['userborn.service']['storePath']).read_text().splitlines()
    configs = [line.split()[1] for line in commands if line.startswith('ExecStart=') and len(line.split()) == 3]
    _require(len(configs) == 1, 'unexpected Userborn unit')
    _link(userborn, configs[0])
    _require(_managed_shells() <= {('root', '/run/system-manager/sw/bin/bash'),
                                   ('nobody', '/run/system-manager/sw/bin/nologin')},
             'custom login shell depends on System Manager')


def _managed_shells():
    users = (line.split(':') for line in (_ROOT / 'etc/passwd').read_text().splitlines())
    return {(user[0], user[6]) for user in users
            if len(user) == 7 and user[6].startswith('/run/system-manager/sw')}


def detect(expected: str) -> bool:
    files, services = _state()
    if not files and not services:
        # Deactivation deliberately retains the historical Nix generation.
        _require(not _present(_ROOT / _GRAPHICS), 'unmanaged graphics configuration')
        if _present(_ROOT / _NAMI):
            _link(_ROOT / _NAMI, '../../finite-nix/nami-daemon.service')
        return False
    _validate(expected, files, services)
    return True


def _run(argv, *, check=True, env=None):
    # Userborn and service logs may describe local accounts. Report only the
    # fixed command and its status through the privileged update helper.
    return subprocess.run(argv, env=env, check=check, stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def deactivate(expected: str):
    if not detect(expected):
        return
    _require(os.geteuid() == _OWNER, 'root required')
    # bin/deactivate adds Userborn to PATH, causing the engine to lock every
    # managed account. Use the same engine without Userborn so that only the
    # original FHS shells, files and services are restored.
    path = '/usr/bin:/bin'
    _require(shutil.which('userborn', path=path) is None, 'another Userborn is installed')
    _run([expected + '/bin/system-manager-engine', 'deactivate', '--store-path', expected],
         env={**os.environ, 'PATH': path})
    # The pinned engine can return success after a partial deactivation.
    _require(not detect(expected) and not _managed_shells(), 'incomplete deactivation')
    units = json.loads((Path(expected) / 'services/services.json').read_text())
    status = _run(['/usr/bin/systemctl', 'is-active', '--quiet', *sorted(units)], check=False)
    _require(status.returncode in (3, 4), 'cannot confirm all System Manager units stopped')


def restore(expected: str):
    # Only the caller's durable transaction record authorizes restoration.
    # A power loss can leave just a subset of the original files and state.
    _require(os.geteuid() == _OWNER, 'root required')
    _validate(expected, *_state(), recovering=True)
    for action in ('register-profile', 'activate'):
        _run([expected + '/bin/' + action])
    _require(detect(expected), 'incomplete restoration')
    _run(['/usr/bin/systemctl', 'is-active', '--quiet', 'nami-daemon.service'])
