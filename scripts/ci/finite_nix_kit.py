"""Refresh one installed native Nix provider from an authenticated Dakota kit.

The host transaction owns .provision.lock, the extracted kit, writes, rollback
and GC roots. Never run the installer or select a different provider here.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile


STATE = Path('/var/lib/finite-nix')
CONTROL = STATE / 'control'
UNITS = Path('/etc/systemd/system')
LOCAL = Path('/var/usrlocal/bin/determinate-nixd')
STORE = Path('/nix')
PREPARE = Path('/usr/libexec/finite-nix-prepare-executables')
SERVICE = 'finite-nix-daemon.service'
COMPANION = 'finite-nix-companion.socket'
OVERRIDE = '[Service]\nExecStart=\nExecStart=/.finite-nix/determinate-nixd --nix-bin /var/lib/finite-nix/runtime-bin daemon\n'
ENV = {'HOME': '/root', 'PATH': '/usr/bin:/bin', 'LC_ALL': 'C', 'NIX_REMOTE': 'daemon',
       'NIX_USER_CONF_FILES': '/dev/null', 'NIX_CONF_DIR': str(CONTROL / 'config')}


def _require(ok, reason):
    if not ok:
        raise ValueError('Finite Nix kit: ' + reason)


def _run(*args):
    return subprocess.check_output(args, env=ENV, text=True, timeout=1200).strip()


def _verify(script, function, *args):
    _run('/usr/bin/bash', '-euo', 'pipefail', '-c', 'source "$1"; shift; "$@"',
         'verify', script, function, *args)


def _sockets(provider):
    _require(provider in ('determinate', 'community'), 'unknown provider')
    return ['finite-nix-daemon.socket'] + ([COMPANION] if provider == 'determinate' else [])


def _payload(kit, provider):
    return kit / 'usr/lib/finite/dakota-nix' / ('payload-community' if provider == 'community' else 'payload')


def _runtime(directory, provider, companion):
    receipt = json.loads((directory / 'runtime.json').read_bytes())
    package = 'determinate-nix' if provider == 'determinate' else 'nix'
    runtime = (directory / 'runtime').read_text().strip()
    match = re.fullmatch(r'/nix/store/[0-9a-z]{32}-' + package + r'-([0-9]+\.[0-9]+\.[0-9]+)', runtime)
    _require(match and receipt['schema'] == 1 and receipt['provider'] == provider
             and receipt['version'] == match[1] and receipt['runtime'] == runtime
             and re.fullmatch(r'/nix/store/[0-9a-z]{32}-' + package + '-store-' + re.escape(match[1])
                              + r'/lib/libnixstore\.so', receipt['library'])
             and all(re.fullmatch('[0-9a-f]{64}', receipt[key]) for key in ('librarySha256', 'binarySha256')),
             'provider or runtime receipt mismatch')
    if provider == 'determinate':
        with companion.open('rb') as stream:
            _require(hashlib.file_digest(stream, 'sha256').hexdigest() == receipt['companionSha256'],
                     'companion differs from runtime receipt')
    return receipt


def _check_service(script, provider, old, new):
    # Compare against the literal unit templates emitted by the installer.
    # Only allow its two resolver layouts and the stock Determinate upgrade drop-in.
    source = script.read_text()
    sockets = _sockets(provider)
    override = UNITS / (SERVICE + '.d/50-finite-runtime.conf')
    upgraded = os.path.lexists(override)
    if upgraded:
        _require(provider == 'determinate' and not override.is_symlink() and override.read_text() == OVERRIDE,
                 'unexpected daemon override')
    service = (UNITS / SERVICE).read_text()
    runtime = old
    if upgraded:
        # An independent upgrade deliberately retains the original unit.
        original = re.search(r'^ExecStart=/\.finite-nix/determinate-nixd --nix-bin '
                             r'(/nix/store/[0-9a-z]{32}-determinate-nix-[0-9.]+)/bin daemon$', service, re.M)
        _require(original, 'unexpected original daemon')
        runtime = original[1]
    daemon = (f'/.finite-nix/determinate-nixd --nix-bin {runtime}/bin daemon'
              if provider == 'determinate' else runtime + '/bin/nix-daemon')
    values = {'$data': '/var/home/nix', '$control': '/var/lib/finite-nix/control',
              '$rootfs': '/var/lib/finite-nix/rootfs', '$provider': provider,
              '${sockets[*]}': ' '.join(sockets), '$daemon': daemon}
    for unit in [*sockets, SERVICE]:
        path = UNITS / unit
        dropins = UNITS / (unit + '.d')
        _require(not dropins.is_symlink() and all(file == override for file in dropins.glob('*.conf')),
                 f'local override for {unit}')
        template = source.partition(f'cat > "$units/{unit}" <<UNIT\n')[2].partition('\nUNIT\n')[0] + '\n'
        for key, value in values.items():
            template = template.replace(key, value)
        _require(not path.is_symlink() and path.read_text() in
                 [template.replace('${resolver_bind}', bind) for bind in ('', '-/etc/resolv.conf:/etc/resolv.conf')],
                 f'locally modified {unit}')
        _require(_run('systemctl', 'show', '-P', 'FragmentPath', unit) == str(path)
                 and _run('systemctl', 'show', '-P', 'DropInPaths', unit)
                 == (str(override) if upgraded and unit == SERVICE else '')
                 and _run('systemctl', 'show', '-P', 'NeedDaemonReload', unit) == 'no',
                 f'unexpected loaded configuration for {unit}')
    if not upgraded and new != old:
        return service.replace(old + '/bin', new + '/bin')


def _live(script, provider, *, starting=False):
    for socket in _sockets(provider):
        _run('systemctl', 'is-active', '--quiet', socket)
    pid = '0' if starting else _run('systemctl', 'show', '-P', 'MainPID', SERVICE)
    if pid == '0':
        # A healthy socket may not have received its first client yet.
        _run(STATE / 'runtime-bin/nix', 'store', 'info', '--store', 'daemon')
        pid = _run('systemctl', 'show', '-P', 'MainPID', SERVICE)
    _require(re.fullmatch('[1-9][0-9]*', pid), 'daemon did not start')
    _verify(script, 'check_provider_runtime', pid, CONTROL / 'runtime.json')


def _helpers(files, kit, directory):
    source = kit / directory
    _require(source.is_dir() and not source.is_symlink(), f'missing {directory} helpers')
    for path in source.rglob('*'):
        _require(not path.is_symlink(), f'linked {directory} helper')
        if path.is_dir():
            continue
        # Do not replace enrollment material or the signed camera payload.
        if directory == 'xps9350-webcam' and path.name in ('finite-ipu7.der', 'intel_cvs.ko', 'libcamera.so.0.8'):
            continue
        _require(path.is_file() and path.suffix not in ('.der', '.pem', '.key'), f'unexpected {directory} entry')
        files[STATE / path.relative_to(kit)] = (path, 0o755 if path.stat().st_mode & 0o111 else 0o644)


def prepare(kit: Path, provider: str) -> dict[Path, tuple[Path, int] | str]:
    _sockets(provider)
    payload = _payload(kit, provider)
    script = kit / 'provision-nix.sh'
    _require((STORE / '.finite-provider').read_text().strip() == provider
             and (payload / 'provider').read_text().strip() == provider and (CONTROL / 'ready').is_file()
             and not os.path.lexists(PREPARE) and not os.path.lexists(UNITS / 'finite-nix-prepare.service')
             and not os.path.lexists(STATE / 'determinate-upgrades/pending'), 'unexpected provider or pending upgrade')
    # This is the installer-owned baseline. Never replace site policy in
    # nix.conf or nix.custom.conf, or guess at merging a locally edited baseline.
    host = CONTROL / 'config/finite-host.conf'
    _require(not host.is_symlink() and host.read_bytes() == (kit / 'host.conf').read_bytes(),
             'finite-host.conf differs from the qualified host configuration')
    old = _runtime(CONTROL, provider, CONTROL / 'determinate-nixd')
    new = _runtime(payload, provider, kit / 'usr/bin/determinate-nixd')
    _require(os.readlink(STATE / 'runtime-bin') == old['runtime'] + '/bin', 'unexpected client runtime')
    _require(tuple(map(int, new['version'].split('.'))) >= tuple(map(int, old['version'].split('.'))),
             'refusing to downgrade the installed runtime')
    _verify(script, 'verify_runtime_receipt', provider, new['runtime'], kit / (provider + '-nix.json'),
            payload / 'runtime.json')
    _verify(script, 'verify_runtime_files', payload / 'store', payload / 'runtime.json')
    _verify(script, 'verify_runtime_files', STORE / 'store', CONTROL / 'runtime.json')
    unit = _check_service(script, provider, old['runtime'], new['runtime'])
    files = {CONTROL / 'provision-nix.sh': (script, 0o400),
             CONTROL / 'nix-seed.sh': (kit / 'nix-seed.sh', 0o444),
             CONTROL / 'config/finite-host.conf': (kit / 'host.conf', 0o444),
             CONTROL / 'provision-nix-namespace.sh': (kit / 'provision-nix-namespace.sh', 0o555)}
    _helpers(files, kit, 'xps9350-webcam')
    if provider == 'determinate':
        _helpers(files, kit, 'upgrader')
        command = STATE / 'bin/determinate-nixd'
        entry = '../upgrader/scripts/dakota/determinate_upgrade.py'
        _require(STATE / 'upgrader/scripts/dakota/determinate_upgrade.py' in files
                 and (not os.path.lexists(command) or command.is_symlink() and os.readlink(command) == entry),
                 'unexpected Determinate upgrade command')
        files[command] = entry
        if not os.path.lexists(LOCAL) or LOCAL.is_symlink() and os.readlink(LOCAL) == str(command):
            files[LOCAL] = str(command)
    else:
        _require(not os.path.lexists(UNITS / COMPANION) and not os.path.lexists(CONTROL / 'determinate-nixd'),
                 'unexpected Determinate installation')
    if new != old:
        _verify(script, 'verify_seed_ownership', payload, STORE)
        _verify(script, 'verify_runtime_files', STORE / 'store', payload / 'runtime.json', 'partial')
        files[CONTROL / 'runtime.json'] = (payload / 'runtime.json', 0o444)
        files[CONTROL / 'runtime'] = (payload / 'runtime', 0o644)
        files[STATE / 'runtime-bin'] = new['runtime'] + '/bin'
        if provider == 'determinate':
            files[CONTROL / 'determinate-nixd'] = (kit / 'usr/bin/determinate-nixd', 0o555)
        if unit:
            with tempfile.NamedTemporaryFile(dir=kit, mode='w', delete=False) as staged:
                staged.write(unit)
            files[UNITS / SERVICE] = (Path(staged.name), 0o644)
    _live(script, provider)
    return files


def restart_needed(files):
    return CONTROL / 'runtime.json' in files


def stop(provider: str):
    _run('systemctl', 'stop', *_sockets(provider), SERVICE)


def seed(kit: Path, provider: str):
    # The seed script removes stale sockets. Never run it against a live daemon.
    for unit in [*_sockets(provider), SERVICE]:
        _require(_run('systemctl', 'show', '-P', 'ActiveState', unit) == 'inactive', f'{unit} is still active')
    payload = _payload(kit, provider)
    script = kit / 'provision-nix.sh'
    _run(CONTROL / 'provision-nix-namespace.sh', 'seed', payload)
    _verify(script, 'verify_seed_ownership', payload, STORE)
    _verify(script, 'verify_runtime_files', STORE / 'store', payload / 'runtime.json')


def start(provider: str):
    sockets = _sockets(provider)
    _run('systemctl', 'daemon-reload')
    _run('systemctl', 'start', *sockets)
    _live(CONTROL / 'provision-nix.sh', provider, starting=True)
