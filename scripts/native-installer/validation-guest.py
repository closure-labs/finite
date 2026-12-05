#!/usr/bin/python3
"""Observe boot and drive lifecycle transitions in the disposable native ISO guest."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time

from finite_mok import enrolled_mok_certificates
from serial_records import emit_record

SENTINELS = (Path('/etc/finite-validation-persistence'), Path('/var/lib/finite-validation-persistence'))
NIX_SENTINEL = Path('/nix/.finite-validation-persistence')
SENTINEL = 'finite native lifecycle\n'


def efi_string(name):
    value = Path('/sys/firmware/efi/efivars', name + '-4a67b082-0a4c-41cf-b6c7-440b29bb8c4f')
    return value.read_bytes()[4:].decode('utf-16-le').rstrip('\0')


def capture(*args):
    return subprocess.check_output(args, text=True, timeout=120).strip()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def graphical_unlock_agent(command_line):
    # Fallback is allowed on real machines. The graphical acceptance guest
    # must exercise the signed renderer preference and Plymouth password agent.
    renderer = [arg for arg in command_line if arg.startswith('plymouth.use-simpledrm')]
    require(renderer == ['plymouth.use-simpledrm=0'], 'Booted UKI lacks the native Plymouth renderer preference')
    agent = 'systemd-ask-password-plymouth.service'
    started = '39f53479d3a045ac8e11786248231fbf'  # SD_MESSAGE_UNIT_STARTED
    record = capture('journalctl', '--boot', '--quiet', '--no-pager', '--lines=1',
                     '--output=cat', '--output-fields=MESSAGE_ID', '_PID=1', '_RUNTIME_SCOPE=initrd',
                     'UNIT=' + agent, 'MESSAGE_ID=' + started)
    require(record == started, 'The Plymouth password agent did not start on this boot')
    return agent


def partition(path, guid, size):
    device = capture('findmnt', '-n', '-o', 'SOURCE', '--mountpoint', path)
    require(capture('findmnt', '-n', '-o', 'FSTYPE', '--mountpoint', path) == 'vfat', path + ' must be VFAT')
    require(capture('lsblk', '-dnro', 'PARTTYPE', device).lower() == guid, path + ' partition type differs')
    require(int(capture('blockdev', '--getsize64', device)) == size, path + ' partition size differs')
    return device


def sha256(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def bootc_status():
    return json.loads(capture('bootc', 'status', '--json'))['status']


def matches_deployment(deployment, identity):
    deployment = deployment or {}
    return (deployment.get('image', {}).get('imageDigest') == identity['imageDigest']
            and deployment.get('composefs', {}).get('verity') == identity['verity'])


def remove_test_candidate(receipt):
    # This VM first installed the candidate. After booting the predecessor,
    # drop that exact inactive test deployment so switch has to stage it anew.
    predecessor, candidate = receipt['booted'], receipt['target']
    status = bootc_status()
    require(status['staged'] is None and status['rollbackQueued'] is False
            and predecessor['verity'] != candidate['verity']
            and matches_deployment(status['booted'], predecessor)
            and matches_deployment(status['rollback'], candidate)
            and status['rollback']['pinned'] is False,
            'Expected the verified predecessor and an inactive, unpinned copy of the candidate')
    subprocess.run(['bootc', 'delete-deployment', candidate['verity']], check=True, timeout=300)
    status = bootc_status()
    require(status['rollback'] is None and status['staged'] is None
            and matches_deployment(status['booted'], predecessor),
            'Expected only the verified predecessor after removing the inactive test candidate')


def lifecycle(phase, sentinels=None):
    sentinels = SENTINELS if sentinels is None else sentinels
    if phase in {'stage', 'stage-predecessor', 'stage-candidate'}:
        media = Path('/dev/disk/by-id/virtio-FINITEUPDATE')
        require(capture('blockdev', '--getro', media) == '1', 'Update disk is writable')
        # bootc tracks the archive path as the image source across boots.
        # Give each transition a different source even when the media layout matches.
        mount = Path('/var/mnt/finite-validation') / phase
        mount.mkdir(parents=True, exist_ok=True)
        capture('mount', '-t', 'ext4', '-o', 'ro,noload,nodev,nosuid,noexec', media, mount)
        try:
            archive = mount / 'update.oci.tar'
            receipt = json.loads((mount / 'update.json').read_text())
            require(sha256(archive) == receipt['archiveSha256'], 'Update archive hash differs')
            for path in sentinels:
                if phase == 'stage-candidate':
                    require(path.is_file() and path.read_text() == SENTINEL, 'Persistence sentinel differs')
                else:
                    with path.open('x') as stream:
                        stream.write(SENTINEL)
            if phase == 'stage-candidate':
                remove_test_candidate(receipt)
            subprocess.run(['bootc', 'switch', '--transport', 'oci-archive', archive], check=True, timeout=1800)
        finally:
            capture('umount', mount)
    elif phase == 'rollback':
        subprocess.run(['bootc', 'rollback'], check=True, timeout=180)
    else:
        require(phase in {'updated', 'restored', 'verified'}, 'Unexpected lifecycle phase')
    if phase in {'stage', 'stage-predecessor', 'stage-candidate', 'rollback'}:
        emit_record('FINITE_NATIVE_TRANSITION', {'phase': phase, 'status': bootc_status()})
    capture('sync')
    emit_record('FINITE_NATIVE_SHUTDOWN', {'phase': phase})
    capture('systemctl', '--no-block', 'poweroff')


def main():
    require(capture('systemd-detect-virt', '--vm') in {'kvm', 'qemu'}, 'Expected a disposable VM')
    serial = Path('/sys/class/dmi/id/product_serial')
    identifier = serial.read_text().strip() if serial.is_file() else ''
    if identifier.startswith('finite-migration-'):
        # The migration-specific observer verifies both boot chains and the
        # Btrfs mounts without imposing the fresh install's fallback policy.
        return
    require(capture('mokutil', '--sb-state').splitlines()[0] == 'SecureBoot enabled', 'Secure Boot disabled')
    require(capture('getenforce') == 'Enforcing', 'SELinux is not enforcing')
    lockdown = Path('/sys/kernel/security/lockdown').read_text()
    require('[integrity]' in lockdown or '[confidentiality]' in lockdown, 'Kernel lockdown inactive')
    line = Path('/proc/cmdline').read_text().split()
    digest = [arg.removeprefix('composefs.digest=v1-sha512-12:') for arg in line
              if arg.startswith('composefs.digest=v1-sha512-12:')]
    require(len(digest) == 1 and len(digest[0]) == 128, 'Strict sealed root digest missing')
    status = json.loads(capture('bootc', 'status', '--json'))['status']['booted']['composefs']
    require(status['bootloader'] == 'systemd' and status['bootType'] == 'Uki'
            and status['missingVerityAllowed'] is False, 'Unexpected bootc loader or integrity settings')
    root = capture('findmnt', '-n', '-o', 'SOURCE', '--mountpoint', '/sysroot')
    require(capture('lsblk', '-dnro', 'TYPE', root) == 'crypt', 'Sysroot is not backed by a crypt mapping')
    partition('/efi', 'c12a7328-f81f-11d2-ba4b-00a0c93ec93b', 600 * 1024**2)
    partition('/boot', 'bc13c2ff-59e6-4262-a352-b275fd6f7172', 4 * 1024**3)
    require(any(Path('/boot/EFI/Linux').rglob('*.efi')), 'XBOOTLDR has no UKI')
    require(not any(Path('/efi/EFI/Linux').rglob('*.efi')), 'ESP contains a UKI')
    require(Path('/efi/EFI/finite/shimx64.efi').is_file(), 'Finite shim is missing')
    require(Path('/efi/EFI/BOOT/BOOTX64.EFI').is_file(), 'Maintained fallback shim is missing')
    state = Path('/var/lib/finite/efi-updates')
    require(any(state.glob('*/journal.json')), 'Persistent EFI recovery journal missing')
    updater = 'finite-efi-update.service'
    service = dict(line.split('=', 1) for line in capture(
        'systemctl', 'show', '--property=Result', '--property=ExecMainStartTimestampMonotonic', updater
    ).splitlines())
    if service.get('Result') != 'success' or int(service.get('ExecMainStartTimestampMonotonic', '0')) <= 0:
        subprocess.run(['journalctl', '--boot', '--unit', updater, '--no-pager', '--lines=12'], timeout=30)
        raise ValueError('The installed EFI updater did not complete successfully')
    runtime = json.loads(Path('/usr/share/finite/bootc-runtime.json').read_text())
    for name, expected in runtime['files'].items():
        with open(name, 'rb') as stream:
            require(hashlib.file_digest(stream, 'sha256').hexdigest() == expected, 'Runtime bytes differ: ' + name)
    require(Path('/etc/pki/akmods/certs/akmods-ublue.der').read_bytes() in enrolled_mok_certificates(),
            'Module-signing certificate is absent from the enrolled MOKs')
    # v4l2loopback is required. Follow the upstream image for ZFS, and
    # still require signed loading under lockdown whenever it is provided.
    zfs = subprocess.run(['modinfo', '-n', 'zfs'], text=True, capture_output=True, timeout=120)
    zfs_provided = zfs.returncode == 0
    require(zfs_provided or zfs.stderr.strip() == 'modinfo: ERROR: Module zfs not found.',
            'Could not determine upstream ZFS availability: ' + zfs.stderr.strip())
    modules = ['zfs', 'v4l2loopback'] if zfs_provided else ['v4l2loopback']
    for module in modules:
        capture('modprobe', module)
        require(Path('/sys/module', module).is_dir() and capture('modinfo', '-F', 'signer', module),
                'Signed module did not load: ' + module)
    facts = {
        'profile': Path('/usr/share/finite/build-profile').read_text().strip(),
        'bootableRootDigest': digest[0], 'secureBoot': True, 'selinuxEnforcing': True,
        'encryptedRoot': True, 'efiUpdaterSucceeded': True, 'zfsProvided': zfs_provided, 'signedModules': modules,
        'espBytes': 600 * 1024**2, 'xbootldrBytes': 4 * 1024**3,
    }
    graphical_upgrade = identifier == 'finite-production-lifecycle-rollback-graphical'
    if graphical_upgrade:
        identifier = identifier.removesuffix('-graphical')
    production_lifecycle = identifier.startswith('finite-production-lifecycle-')
    sentinels = SENTINELS
    if production_lifecycle and facts['profile'] == 'finite-native':
        mount = capture('findmnt', '--noheadings', '--output', 'TARGET', '--mountpoint', NIX_SENTINEL.parent)
        require(mount == '/nix', 'Stable lifecycle requires the persistent /nix mount')
        sentinels += (NIX_SENTINEL,)
    phase = (identifier.removeprefix('finite-production-lifecycle-') if production_lifecycle
             else identifier.removeprefix('finite-lifecycle-'))
    if phase != identifier:
        facts.update({
            'kernelRelease': capture('uname', '-r'),
            'bootId': Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
            'loaderInfo': efi_string('LoaderInfo'),
            'espLoaderSha256': sha256(Path('/efi/EFI/finite/grubx64.efi')),
            'fallbackLoaderSha256': sha256(Path('/efi/EFI/BOOT/grubx64.efi')),
            'persistence': {str(path): path.is_file() and path.read_text() == SENTINEL for path in sentinels},
        })
    graphical = identifier in {'finite-graphical-graphical', 'finite-graphical-details'}
    if identifier == 'finite-production-boot' or graphical or production_lifecycle:
        loader = efi_string('LoaderInfo')
        loader_path = efi_string('LoaderImageIdentifier')
        stub = efi_string('StubInfo')
        require(loader.startswith('systemd-boot ') and loader_path == r'\EFI\finite\grubx64.efi'
                and stub.startswith('systemd-stub '), 'Production boot did not select the signed shim chain')
        uki_path = efi_string('StubImageIdentifier')
        uki = Path('/boot', uki_path.lstrip('\\').replace('\\', '/')).resolve(strict=True)
        require(uki.is_relative_to('/boot/EFI/Linux') and uki.is_file(), 'Booted UKI is not on XBOOTLDR')
        facts.update({'loaderInfo': loader, 'loaderPath': loader_path, 'stubInfo': stub, 'ukiPath': uki_path,
                      'installedUkiSha256': sha256(uki), 'kernelRelease': capture('uname', '-r'),
                      'bootId': Path('/proc/sys/kernel/random/boot_id').read_text().strip()})
    if graphical or graphical_upgrade:
        facts['unlockAgent'] = graphical_unlock_agent(line)
        deadline = time.monotonic() + 90
        while capture('systemctl', 'show', '--property=ActiveState', '--value', 'display-manager.service') != 'active':
            require(time.monotonic() < deadline, 'Display manager did not become active')
            time.sleep(1)
        facts['displayManagerActive'] = True
    if identifier == 'finite-native-kiri-smoke':
        from kiri_smoke import probe
        facts['kiriSmoke'] = probe()
    emit_record('FINITE_NATIVE_FRESH_BOOT', facts)
    if identifier == 'finite-production-boot' or graphical:
        capture('sync')
        capture('systemctl', '--no-block', 'poweroff')
    if phase != identifier:
        lifecycle(phase, sentinels)


if __name__ == '__main__':
    try:
        main()
    except (KeyError, OSError, ValueError, subprocess.SubprocessError) as error:
        print(f'FINITE_NATIVE_FRESH_BOOT_FAILED {error}', file=sys.stderr, flush=True)
        sys.exit(1)
