"""Local part of a verified stable update. No downloads, mounts or user configuration."""
import base64
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import uuid

if __name__ == '__main__':
    # Invoked with python -IB from the operator's trusted checkout.
    sys.path.append(str(Path(__file__).resolve().parent))

import finite_system_manager as manager
import finite_nix_kit as kits


UNIT = 'nami-daemon.service'
ASSETS = (UNIT, 'home-first-login', 'finite-home-command', 'finite-nix.sh', '90-finite-nix',
          'finite-home-seed.service', 'finite-home-first-login.service')
STATE = Path('/var/lib/finite-nix')
CONTROL = STATE / 'control'
CONFIG = Path('/etc/finite-nix')
SYSTEM = Path('/etc/systemd/system')
ROOTS = Path('/var/home/nix/var/nix/gcroots/finite-dakota-runtimes')
DRIVERS = (Path('/run/opengl-driver'), Path('/run/opengl-driver-32'))
UJUST = Path('/var/usrlocal/bin/ujust')
TOOLS = STATE / 'home-tools'
RECEIPT = CONFIG / 'foundation.json'
SOURCE = CONTROL / 'foundation.json'
MANAGED = CONTROL / 'foundation-update.json'
PENDING = CONTROL / '.foundation-pending.json'
BACKUP = CONTROL / '.foundation-rollback.json'
LINKS = {SYSTEM / UNIT: '../../finite-nix/' + UNIT,
         SYSTEM / 'multi-user.target.wants' / UNIT: '../' + UNIT}
STORE = r'/nix/store/[0-9a-z]{32}-'
HOME_TOOLS = STORE + 'finite-dakota-home-tools'


def require(ok, detail):
    if not ok:
        raise ValueError(detail)


def trusted(path, directory=False):
    info = path.lstat()
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    require(kind(info.st_mode) and not info.st_uid and not info.st_gid and not info.st_mode & 0o022
            and (directory or info.st_nlink == 1), f'Unsafe Finite path {path}')
    return path


def command(*args):
    return subprocess.check_output(args, text=True, timeout=1800).strip()


def systemctl(*args):
    return command('/usr/bin/systemctl', *args)


def read(path):
    return json.loads(trusted(path).read_bytes())


def contents(text, mode):
    return {'text': text, 'mode': mode}


def record(data, mode=0o600):
    return contents(json.dumps(data, sort_keys=True) + '\n', mode)


def file_entry(path, mode):
    # Only changed files go in the journal. Keep binary companions and
    # camera helpers byte-exact without copying the immutable Nix store.
    trusted(path)
    raw = path.read_bytes()
    try:
        return contents(raw.decode('utf-8'), mode)
    except UnicodeDecodeError:
        return {'binary': base64.b64encode(raw).decode('ascii'), 'mode': mode}


def snapshot(path):
    if not os.path.lexists(path):
        return None
    if path.is_symlink():
        require(not path.lstat().st_uid, f'Untrusted symlink {path}')
        return {'link': os.readlink(path)}
    return file_entry(path, stat.S_IMODE(path.stat().st_mode))


def write(path, item):
    # Same-filesystem rename for every receipt, executable and symlink.
    if item is None:
        path.unlink(missing_ok=True)
    else:
        with tempfile.TemporaryDirectory(dir=path.parent) as directory:
            new = Path(directory) / path.name
            if 'link' in item:
                new.symlink_to(item['link'])
            else:
                with new.open('xb') as output:
                    output.write(item['text'].encode() if 'text' in item else base64.b64decode(item['binary'], validate=True))
                    output.flush()
                    os.fchmod(output.fileno(), item['mode'])
                    os.fsync(output.fileno())
            new.replace(path)
    sync_directory(path.parent)


def sync_directory(directory):
    fd = os.open(directory, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def active_kit(plan):
    digest = plan['kit']
    if os.path.lexists(MANAGED):
        installed = read(MANAGED)
        require(installed['originalKit'] == digest, 'Different original installation kit')
        digest = installed['activeKit']
    for directory in (CONTROL, CONFIG):
        require(trusted(directory / 'payload.sha256').read_text() == digest + '\n',
                'Installed Nix kit differs from its receipt')
    return digest


def store_command(plan):
    runtime = trusted(CONTROL / 'runtime').read_text().strip()
    provider = plan['provider']
    package = {'community': 'nix', 'determinate': 'determinate-nix'}[provider]
    control = read(CONTROL / 'runtime.json')
    require(control['provider'] == provider and control['runtime'] == runtime
            and trusted(Path('/var/home/nix/.finite-provider')).read_text().strip() == provider
            and re.fullmatch(STORE + package + r'-[0-9]+\.[0-9]+\.[0-9]+', runtime)
            and os.readlink(STATE / 'runtime-bin') == runtime + '/bin',
            'Installed Nix runtime or installation kit changed')
    return [STATE / 'bin/finite-nix', 'namespace', '/usr/bin/env', 'NIX_REMOTE=local', runtime + '/bin/nix-store']


def unpack_kit(stream, expected, work):
    size = int.from_bytes(stream.read(8), 'big')
    require(0 < size <= 1024**3, 'Invalid Nix kit size')
    with tempfile.TemporaryFile(dir=work) as archive:
        digest = hashlib.sha256()
        while archive.tell() < size:
            chunk = stream.read(min(size - archive.tell(), 1024 * 1024))
            require(chunk, 'Truncated Nix kit')
            archive.write(chunk)
            digest.update(chunk)
        require(digest.hexdigest() == expected, 'Provisioning kit changed after extraction')
        archive.seek(0)
        subprocess.run(['/usr/bin/tar', '--extract', '--gzip', '--same-permissions', '--no-same-owner',
                        '--file', '-', '--directory', work], stdin=archive, check=True)
    return trusted(work / 'nix-provisioning', directory=True)


def import_tools(plan, stream):
    store = store_command(plan)
    # The operator can still modify the extracted file. Authenticate a private
    # copy before allowing the store importer to see any of its bytes.
    with tempfile.TemporaryFile(dir=CONTROL) as archive:
        digest = hashlib.sha256()
        while chunk := stream.read(1024 * 1024):
            archive.write(chunk)
            require(archive.tell() <= 8 * 1024**3, 'Oversized Foundation export')
            digest.update(chunk)
        require(archive.tell() and digest.hexdigest() == plan['archive'], 'Foundation export changed')
        archive.seek(0)
        with subprocess.Popen(['/usr/bin/gzip', '-dc'], stdin=archive, stdout=subprocess.PIPE) as unpack:
            try:
                imported = subprocess.check_output([*store, '--import'], stdin=unpack.stdout, text=True, timeout=1800)
            finally:
                unpack.stdout.close()
            require(unpack.wait() == 0, 'Damaged Foundation export')
    matches = [line for line in imported.splitlines() if re.fullmatch(HOME_TOOLS, line)]
    require(len(matches) == 1, 'Missing or ambiguous Foundation tools')
    tools = Path(matches[0])
    root = ROOTS / tools.name
    created = not os.path.lexists(root)
    if created:
        root.symlink_to(tools)
    require(snapshot(root) == {'link': str(tools)}, 'Unexpected Foundation GC root')
    try:
        paths = command(*store, '--query', '--requisites', tools).splitlines()
        require(str(tools) in paths, 'Incomplete Foundation closure')
        command(*store, '--verify-path', *paths)
    except BaseException:
        if created:
            root.unlink()
        raise
    return tools


def payload(tools, source):
    share = tools / 'share/finite'
    metadata = (share / 'foundation-source.json').read_bytes()
    actual = json.loads(metadata)
    require(all(actual.get(key) == value for key, value in source.items())
            and metadata == (share / 'home-manager-template/foundation.json').read_bytes(),
            'Foundation template or source differs from the qualified pin')
    for program in ('nami', 'seed-nami-catalog', 'foundation', 'finite-configure', 'finite-home-update', 'nh'):
        require(os.access(tools / 'bin' / program, os.X_OK), f'Missing Foundation program {program}')
    require((share / 'nami-catalog/index-vendor-version').stat().st_size, 'Missing Nami catalog')
    rules = (share / 'nix-system-graphics.conf').read_text().splitlines()
    drivers = {}
    for link, rule in zip(DRIVERS, rules, strict=True):
        target = rule.split()[-1]
        require(rule == f'L+ {link} - - - - {target}' and re.fullmatch(STORE + r'graphics-drivers(-32bit)?', target)
                and (Path(target) / 'lib/dri/swrast_dri.so').stat().st_size, f'Invalid graphics rule for {link}')
        drivers[link] = {'link': target}
    return metadata.decode(), drivers


def healthy(tools, drivers):
    systemctl('is-active', '--quiet', UNIT)
    pid = systemctl('show', '-P', 'MainPID', UNIT)
    require(systemctl('is-enabled', UNIT) == 'enabled' and re.fullmatch('[1-9][0-9]*', pid)
            and Path('/proc', pid, 'exe').samefile(tools / 'bin/nami')
            and Path('/run/nami/daemon.sock').is_socket()
            and all(snapshot(link) == value for link, value in drivers.items()),
            'Nami or the shared graphics drivers are not active')
    # Nami opens the store directly as root and reports daemon=false even
    # with a healthy service. Probe the client path with the invoking user's
    # identity, without their home, inherited configuration or extra groups.
    uid, gid = (os.environ.get(key, '') for key in ('SUDO_UID', 'SUDO_GID'))
    require(all(re.fullmatch('[1-9][0-9]*', value) for value in (uid, gid)),
            'Run the updater as an ordinary user with sudo access')
    status = json.loads(subprocess.check_output(
        [tools / 'bin/nami', 'status', '--json'], user=int(uid), group=int(gid), extra_groups=(),
        env={'HOME': '/nonexistent', 'PATH': '/var/lib/finite-nix/runtime-bin:/usr/bin:/bin', 'LC_ALL': 'C'},
        cwd='/', stdin=subprocess.DEVNULL, text=True, timeout=30))
    require(status['daemon'] is True, 'Nami client is not using the daemon')
    packages = status['catalog']['packages']
    require(type(packages) is int and packages > 0, 'Nami catalog is unavailable')


def managed_files(plan):
    return {CONFIG / name: contents(plan['assets'][name], 0o755 if name in ('finite-home-command', '90-finite-nix')
                                   else 0o644) for name in ASSETS}


def hashes(files):
    require(all(not item or 'text' in item for item in files.values()), 'Locally modified Foundation file or symlink')
    return {path.name: hashlib.sha256(item['text'].encode()).hexdigest() for path, item in files.items() if item}


def inspect(plan):
    store_command(plan)
    standalone = manager.detect(manager.STANDALONE)
    for path in (SYSTEM / (UNIT + '.d'), Path('/etc/tmpfiles.d/nami.conf'),
                 Path('/etc/tmpfiles.d/non-nixos-gpu.conf')):
        require(not os.path.lexists(path), f'Conflicting local override at {path}')
    receipt = read(RECEIPT)
    tools = Path(receipt['tools'])
    require(re.fullmatch(HOME_TOOLS, str(tools)) and snapshot(TOOLS) == {'link': str(tools)}
            and snapshot(ROOTS / tools.name) == {'link': str(tools)}
            and read(SOURCE)['rev'] == receipt['revision'], 'Inconsistent installed Foundation receipts')
    dispatcher = snapshot(UJUST)
    wanted = contents(plan['ujust'], 0o755)
    expected = plan['originals']
    adopted = None
    if os.path.lexists(MANAGED):
        installed = read(MANAGED)
        require(installed['receipt'] == receipt, 'Installed payload differs from the last update')
        expected = installed['files']
        adopted = installed.get('adoptedFrom')
        require(adopted == plan.get('adoptedFrom'), 'Installation receipt differs from the recorded adoption')
        require(dispatcher is None or hashes({UJUST: dispatcher}) == installed['dispatcher'],
                'Locally modified Finite ujust')
    else:
        if plan.get('adoptedFrom'):
            require(plan.get('originalArchive') == receipt['archiveSha256'], 'RC archive differs from the verified installer')
        require(dispatcher in (None, wanted), 'Another command owns /usr/local/bin/ujust')
        require(receipt['revision'] == plan['original'], 'Foundation differs from the original installation')
    files = {path: snapshot(path) for path in managed_files(plan)}
    require(hashes(files) == expected, 'Locally modified Foundation files. Resolve the changes first.')
    native = UNIT in expected
    require(not (native and standalone), 'Two Nami owners detected')
    if not standalone:
        for path, target in LINKS.items():
            require(snapshot(path) == ({'link': target} if native else None), f'Unexpected Nami unit at {path}')
        if native:
            _, drivers = payload(tools, read(SOURCE))
            healthy(tools, drivers)
        else:
            require(all(not os.path.lexists(path) for path in (*DRIVERS, Path('/run/nami/daemon.sock')))
                    and not systemctl('show', '-P', 'FragmentPath', UNIT), 'Unmanaged graphics or Nami service')
    kit = active_kit(plan)
    current = (native and kit == plan['nextKit'] and receipt['revision'] == plan['source']['rev'] and receipt['archiveSha256'] == plan['archive']
               and files == managed_files(plan))
    if current:
        payload(tools, plan['source'])
    configured = dispatcher == wanted and adopted == plan.get('adoptedFrom')
    return dict(current=current and configured, standalone=standalone, native=native,
                dispatcherOnly=current and not configured)


def rollback(transaction=None):
    # The journal is root-owned. Refuse to overwrite a newer update or an
    # administrator's changes, including during an interrupted handoff.
    path = PENDING if os.path.lexists(PENDING) else BACKUP
    require(os.path.lexists(path), 'No Foundation transaction to restore')
    journal = read(path)
    require(transaction is None or journal['transaction'] == transaction, 'Foundation transaction changed')
    before, after = journal['before'], journal['after']
    standalone = journal['state']['standalone']
    for name in before:
        dest = Path(name)
        if name in journal['kitFiles']:
            kit_parent(dest)
        allowed = [before[name], after[name]]
        if dest in DRIVERS or (standalone and dest in LINKS):
            allowed.append(None)
        require(snapshot(dest) in allowed, f'Cannot restore a modified path {dest}')
    if path == BACKUP:
        BACKUP.replace(PENDING)
        sync_directory(CONTROL)
    only_dispatcher = journal['state']['dispatcherOnly']
    if not only_dispatcher and snapshot(SYSTEM / UNIT) == {'link': LINKS[SYSTEM / UNIT]}:
        systemctl('stop', UNIT)
    if journal['restart']:
        kits.stop(journal['provider'])
    for name, item in before.items():
        dest = Path(name)
        # Only System Manager can reinstall its own service links and state.
        if standalone and dest in LINKS:
            if snapshot(dest) == after[name]:
                write(dest, None)
        elif snapshot(dest) != item:
            write(dest, item)
    if not only_dispatcher:
        systemctl('daemon-reload')
    if journal['restart']:
        kits.start(journal['provider'])
    if standalone:
        manager.restore(manager.STANDALONE)
    elif not only_dispatcher and journal['state']['native']:
        systemctl('start', UNIT)
        tools = Path(os.readlink(TOOLS))
        healthy(tools, payload(tools, read(SOURCE))[1])
    for name in reversed(journal['directories']):
        directory = Path(name)
        if os.path.lexists(directory) and not any(trusted(directory, directory=True).iterdir()):
            directory.rmdir()
    write(PENDING, None)
    return {'restored': True}


def kit_parent(path, missing=None):
    base = next((parent for parent in (STATE, SYSTEM, UJUST.parent) if path.is_relative_to(parent)), None)
    require(base and '..' not in path.parts, 'Unexpected kit destination')
    parent = base
    for part in path.parent.relative_to(base).parts:
        parent /= part
        if os.path.lexists(parent):
            trusted(parent, directory=True)
        elif missing is not None and parent not in missing:
            missing.append(parent)


def kit_changes(sources, missing):
    changes = {}
    for path, value in sources.items():
        kit_parent(path, missing)
        item = {'link': value} if isinstance(value, str) else file_entry(*value)
        previous = snapshot(path)
        if previous == item:
            continue
        if previous and path != STATE / 'runtime-bin':
            require('link' not in previous and 'link' not in item, f'Conflicting Nix link {path}')
        changes[path] = item
    return changes


def apply(plan, stream):
    with tempfile.TemporaryDirectory(dir=STATE) as directory:
        return activate(plan, stream, Path(directory))


def activate(plan, stream, work):
    state = inspect(plan)
    if state['current']:
        return {}
    require(not state['standalone'] or plan['replace'], 'Standalone System Manager needs explicit consent')
    files = managed_files(plan)
    dispatcher = {UJUST: contents(plan['ujust'], 0o755)}
    provider = plan['provider']
    kit_files = {}
    if state['dispatcherOnly']:
        receipt = read(RECEIPT)
        drivers = {}
    else:
        kit = unpack_kit(stream, plan['nextKit'], work)
        if active_kit(plan) != plan['nextKit']:
            kit_files = kits.prepare(kit, provider)
        tools = import_tools(plan, stream)
        metadata, drivers = payload(tools, plan['source'])
        receipt = dict(revision=plan['source']['rev'], archiveSha256=plan['archive'], tools=str(tools))
    require(inspect(plan) == state, 'Nami ownership changed during import')
    managed = dict(tag=plan['tag'], receipt=receipt, files=hashes(files), dispatcher=hashes(dispatcher),
                   adoptedFrom=plan.get('adoptedFrom'), originalKit=plan['kit'], activeKit=plan['nextKit'])
    if state['dispatcherOnly']:
        files = {}
    else:
        files.update({RECEIPT: record(receipt), SOURCE: contents(metadata, 0o444), TOOLS: {'link': str(tools)}})
        files.update({path: {'link': target} for path, target in LINKS.items()})
    files.update(dispatcher)
    files[MANAGED] = record(managed)
    missing = [] if os.path.lexists(UJUST.parent) else [UJUST.parent]
    if not state['dispatcherOnly']:
        files[CONTROL / 'payload.sha256'] = contents(plan['nextKit'] + '\n', 0o400)
        files[CONFIG / 'payload.sha256'] = contents(plan['nextKit'] + '\n', 0o600)
    restart = bool(kit_files) and kits.restart_needed(kit_files)
    changes = kit_changes(kit_files, missing)
    files.update(changes)
    # Record expected driver destinations too. The service applies the
    # qualified tmpfiles rules only after the native Nix mount is active.
    transaction = uuid.uuid4().hex
    after = {str(path): item for path, item in (files | drivers).items()}
    before = {name: snapshot(Path(name)) for name in after}
    write(PENDING, record(dict(transaction=transaction, state=state, before=before, after=after,
                               provider=provider, restart=restart, kitFiles=list(map(str, changes)),
                               directories=list(map(str, missing)))))
    try:
        for directory in missing:
            directory.mkdir(mode=0o755)
            directory.chmod(0o755)
        if state['standalone']:
            manager.deactivate(manager.STANDALONE)
        elif state['native'] and not state['dispatcherOnly']:
            systemctl('stop', UNIT)
        if restart:
            kits.stop(provider)
        for path, item in files.items():
            if snapshot(path) != item:
                write(path, item)
        if not state['dispatcherOnly']:
            systemctl('daemon-reload')
            if CONTROL / 'runtime.json' in kit_files:
                require(restart, 'Runtime replacement requires stopped Nix sockets')
                kits.seed(kit, provider)
            if restart:
                kits.start(provider)
            systemctl('start', UNIT)
        require(inspect(plan)['current'], 'Native Nami activation failed')
        PENDING.replace(BACKUP)
        sync_directory(CONTROL)
    except BaseException:
        rollback(transaction)
        raise
    return {'transaction': transaction}


def run(operation, plan, stream):
    require(os.geteuid() == 0 and 'dakota.live' not in Path('/proc/cmdline').read_text().split(),
            'Expected a provisioned Finite host')
    for directory in (STATE, CONTROL, CONFIG, SYSTEM, SYSTEM / 'multi-user.target.wants', ROOTS):
        trusted(directory, directory=True)
    trusted(UJUST.parent.parent, directory=True)
    if os.path.lexists(UJUST.parent):
        trusted(UJUST.parent, directory=True)
    require(Path('/usr/local').samefile(UJUST.parent.parent), 'Unexpected Dakota /usr/local')
    with trusted(STATE / '.provision.lock').open('rb') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        systemctl('is-active', '--quiet', 'nix.mount')
        os.environ.update(PATH=str(STATE / 'runtime-bin') + ':/usr/bin:/usr/sbin',
                          NIX_CONF_DIR=str(CONTROL / 'config'), NIX_REMOTE='daemon', HOME='/root')
        require(trusted(Path('/nix'), directory=True).samefile(trusted(Path('/var/home/nix'), directory=True)),
                'Expected the native Finite store')
        if operation == 'rollback':
            return rollback(plan and plan['transaction'])
        require(not os.path.lexists(PENDING), 'Interrupted Foundation update. Use --rollback-foundation first.')
        systemctl('is-active', '--quiet', 'finite-nix-daemon.socket')
        if operation == 'check':
            return inspect(plan)
        require(operation == 'apply', 'Unknown host operation')
        return apply(plan, stream)


if __name__ == '__main__':
    # Keep status JSON separate from diagnostics, including child processes.
    with os.fdopen(os.dup(1), 'w') as output:
        os.dup2(2, 1)
        try:
            json.dump(run(sys.argv[1], json.loads(sys.argv[2]), sys.stdin.buffer), output)
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
            sys.exit(f'Finite host update stopped. {error}')
