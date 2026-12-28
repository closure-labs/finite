"""Switch an installed Finite GNOME daemon under the caller's provisioning lock.

The pending marker always points at a complete, rooted copy of the old
generation. Only a successful live check promotes that marker to previous.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile


STATE = Path('/var/lib/finite-nix')
STORE = Path('/nix')
UNITS = Path('/etc/systemd/system')
VERIFY = Path(__file__).resolve().with_name('provision-nix.sh')
PREPARE = Path('/usr/libexec/finite-nix-prepare-executables')
SERVICE = 'finite-nix-daemon.service'
SOCKETS = ('finite-nix-daemon.socket', 'finite-nix-companion.socket')
ENV = {'HOME': '/root', 'PATH': '/usr/bin:/bin', 'LC_ALL': 'C'}
OVERRIDE = b'''[Service]
ExecStart=
ExecStart=/.finite-nix/determinate-nixd --nix-bin /var/lib/finite-nix/runtime-bin daemon
'''


def _trusted(path, directory=False):
    info = path.lstat()
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    if not kind(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise ValueError(f'Unsafe Finite Nix path: {path}')
    return path


def _layout():
    if PREPARE.exists() or (UNITS / 'finite-nix-prepare.service').exists():
        raise ValueError('Foundation UKI requires a matching qualified runtime')
    for path in (VERIFY, UNITS / SERVICE, STATE / 'control/ready', STORE / '.finite-provider'):
        for directory in reversed(path.parents):
            _trusted(directory, directory=True)
        _trusted(path)
    if (STORE / '.finite-provider').read_text().strip() != 'determinate':
        raise ValueError('Only a Finite Determinate installation can be upgraded')
    roots = STORE / 'var/nix/gcroots/finite-dakota-runtimes'
    for directory in roots.parents:
        _trusted(directory, directory=True)
    _trusted(roots, directory=True)
    history = STATE / 'determinate-upgrades'
    history.mkdir(mode=0o700, exist_ok=True)
    _trusted(history, directory=True)
    _sync(STATE)
    return history, roots


def _sync(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write(path, data, mode=0o444):
    with tempfile.TemporaryDirectory(dir=path.parent) as temp:
        staged = Path(temp) / 'file'
        with staged.open('xb') as stream:
            stream.write(data)
            stream.flush()
            os.fchmod(stream.fileno(), mode)
            os.fsync(stream.fileno())
        staged.replace(path)
    _sync(path.parent)


def _link(path, target):
    if path.exists() and not path.is_symlink():
        raise ValueError(f'Unexpected file at {path}')
    with tempfile.TemporaryDirectory(dir=path.parent) as temp:
        link = Path(temp) / 'link'
        link.symlink_to(target)
        link.replace(path)
    _sync(path.parent)


def _slot(marker):
    if not os.path.lexists(marker):
        return None
    value = _trusted(marker).read_text()
    if value not in ('a', 'b'):
        raise ValueError('Invalid Determinate upgrade journal')
    return value


def parse_receipt(raw):
    info = json.loads(raw)
    if (not isinstance(info, dict) or info.get('schema') != 1
            or not all(isinstance(info.get(name), str) for name in ('runtime', 'version', 'provider', 'library'))
            or not all(isinstance(info.get(key), str) and re.fullmatch('[0-9a-f]{64}', info[key])
                       for key in ('binarySha256', 'librarySha256', 'companionSha256'))):
        raise ValueError('Incomplete Determinate runtime receipt')
    runtime = info['runtime']
    match = re.fullmatch(r'/nix/store/[0-9a-z]{32}-determinate-nix-([0-9]+\.[0-9]+\.[0-9]+)', runtime)
    if (not match or match[1] != info['version'] or info['provider'] != 'determinate'
            or not re.fullmatch(r'/nix/store/[0-9a-z]{32}-determinate-nix-store-' +
                                re.escape(match[1]) + r'/lib/libnixstore\.so', info['library'])):
        raise ValueError('Invalid Determinate runtime receipt')
    return info


def _stage(directory, receipt, companion):
    directory.mkdir(mode=0o700, exist_ok=True)
    _trusted(directory, directory=True)
    raw = _trusted(receipt).read_bytes()
    info = parse_receipt(raw)
    runtime = info['runtime']
    binary = _trusted(companion).read_bytes()
    if hashlib.sha256(binary).hexdigest() != info['companionSha256']:
        raise ValueError('Determinate companion does not match its receipt')
    _write(directory / 'runtime.json', raw)
    _write(directory / 'runtime', (runtime + '\n').encode())
    _write(directory / 'determinate-nixd', binary, 0o555)
    _link(directory / 'runtime-bin', runtime + '/bin')
    subprocess.run(['/usr/bin/bash', '-euc', 'source "$1"; verify_runtime_files /nix/store "$2"',
                    'verify', VERIFY, directory / 'runtime.json'], env=ENV, check=True)
    return runtime


def _override():
    directory = UNITS / (SERVICE + '.d')
    directory.mkdir(mode=0o755, exist_ok=True)
    _trusted(directory, directory=True)
    path = directory / '50-finite-runtime.conf'
    if os.path.lexists(path):
        if _trusted(path).read_bytes() != OVERRIDE:
            raise ValueError('Unexpected Determinate daemon override')
    return path


def _switch(staged):
    control = STATE / 'control'
    subprocess.run(['systemctl', 'stop', *SOCKETS, SERVICE], env=ENV, check=True)
    for name in ('runtime.json', 'runtime', 'determinate-nixd'):
        (staged / name).replace(control / name)
    (staged / 'runtime-bin').replace(STATE / 'runtime-bin')
    _sync(control)
    _sync(STATE)
    subprocess.run(['systemctl', 'daemon-reload'], env=ENV, check=True)
    subprocess.run(['systemctl', 'start', *SOCKETS], env=ENV, check=True)
    subprocess.run([STATE / 'runtime-bin/nix', 'store', 'info', '--store', 'daemon'],
                   env=dict(ENV, NIX_CONF_DIR=str(control / 'config'), NIX_REMOTE='daemon',
                            NIX_USER_CONF_FILES='/dev/null'),
                   check=True, timeout=60)
    pid = subprocess.check_output(['systemctl', 'show', '--value', '--property=MainPID', SERVICE],
                                  text=True, env=ENV).strip()
    subprocess.run(['/usr/bin/bash', '-euc', 'source "$1"; check_provider_runtime "$2" "$3"',
                    'verify', VERIFY, pid, control / 'runtime.json'], env=ENV, check=True, timeout=60)


def _discard(history, roots, slot):
    if not slot:
        return
    directory = _trusted(history / slot, directory=True)
    # A power loss during an earlier staging attempt can leave a temporary
    # file in the slot. Only remove our known files, never recursively purge it.
    for name in ('runtime.json', 'runtime', 'determinate-nixd', 'runtime-bin', 'override'):
        (directory / name).unlink(missing_ok=True)
    (roots / ('finite-determinate-' + slot)).unlink(missing_ok=True)


def recover():
    """Restore a transaction interrupted before its health check committed."""
    history, roots = _layout()
    pending = history / 'pending'
    slot = _slot(pending)
    if not slot:
        return False
    if slot == _slot(history / 'previous'):
        raise ValueError('Ambiguous Determinate upgrade journal')
    old = _trusted(history / slot, directory=True)
    runtime = _stage(history / 'next', old / 'runtime.json', old / 'determinate-nixd')
    override = _override()
    if not _trusted(old / 'override').read_bytes():
        override.unlink(missing_ok=True)
        _sync(override.parent)
    elif not override.exists():
        _write(override, OVERRIDE)
    _switch(history / 'next')
    _link(roots / 'finite-determinate-active', runtime)
    pending.unlink()
    _sync(history)
    _discard(history, roots, slot)
    return True


def activate(receipt: Path, companion: Path):
    """Stage first, then switch the clients and service together under the lock."""
    history, roots = _layout()
    control = STATE / 'control'
    pending = history / 'pending'
    if _slot(pending):
        raise ValueError('Recover the interrupted Determinate upgrade first')
    previous = _slot(history / 'previous')
    slot = 'b' if previous == 'a' else 'a'
    runtime = _stage(history / 'next', receipt, companion)
    current = _stage(history / slot, control / 'runtime.json', control / 'determinate-nixd')
    if (_trusted(control / 'runtime').read_text().strip() != current
            or os.readlink(STATE / 'runtime-bin') != current + '/bin'):
        raise ValueError('Installed Determinate runtime differs from its receipt')
    override = _override()
    _write(history / slot / 'override', OVERRIDE if override.exists() else b'')
    _link(roots / ('finite-determinate-' + slot), current)
    _write(pending, slot.encode())
    try:
        # /var is already bound read-only into the private service root.
        # Leave the original service unit intact across runtime changes.
        if not override.exists():
            _write(override, OVERRIDE)
        _link(roots / 'finite-determinate-active', runtime)
        _switch(history / 'next')
        pending.replace(history / 'previous')
    except BaseException:
        recover()
        raise
    _sync(history)
    _discard(history, roots, previous)


def rollback():
    """Restore the last working generation, or repair an interrupted upgrade."""
    if recover():
        return
    history, _ = _layout()
    slot = _slot(history / 'previous')
    if not slot:
        raise ValueError('No prior Determinate generation to restore')
    old = _trusted(history / slot, directory=True)
    activate(old / 'runtime.json', old / 'determinate-nixd')
