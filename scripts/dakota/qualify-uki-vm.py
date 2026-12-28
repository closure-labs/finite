#!/usr/bin/env python3
"""Install and boot the independently verified Dakota UKI in disposable QEMU guests."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import cache
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import stat
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
ISO = runpy.run_path(str(HERE / 'qualify-dakota-iso.py'))
GUEST = (HERE / 'qualify-uki-vm-guest.sh').read_text()
BOOTSTRAP_FILES = {'installer.raw', 'kernel', 'dakota.der', 'verify.sh', 'install.service'}
BOOTSTRAP = """
set -euo pipefail
container=$(podman create --pull=missing "$1" /bin/true)
trap 'podman rm "$container" >/dev/null' EXIT
tree=$(podman mount "$container")
cp "$tree/usr/lib/modules/$2/vmlinuz" kernel
cp "$tree/usr/lib/dakota/secure-boot/dakota-secure-boot.der" dakota.der
mkfs.ext4 -q -F -d "$tree" installer.raw
"""
INSTALL_UNIT = """[Unit]
Description=Install the Dakota UKI candidate on the disposable target
DefaultDependencies=no
After=local-fs.target systemd-udevd.service systemd-udev-trigger.service
Wants=local-fs.target systemd-udevd.service systemd-udev-trigger.service
[Service]
Type=oneshot
TimeoutStartSec=20min
ExecStart=/usr/bin/bash /usr/libexec/finite-uki-vm.sh install
StandardOutput=tty
StandardError=tty
TTYPath=/dev/ttyS0
"""


def run(*args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def sha256(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def sparse(path, gib):
    with path.open('xb') as stream:
        stream.truncate(gib * 1024**3)


@contextmanager
def timing(phase):
    # Log only fixed phase names and elapsed seconds, never guest output.
    if phase not in {'bootstrap', 'handoff', 'archives', 'firmware', 'media', 'install', 'install-with-media',
                     'fresh', 'missing-mok',
                     'stage', 'updated', 'rolled-back', 'roundtrip', 'installer-install', 'installer-verify'}:
        raise ValueError('Unknown UKI timing phase')
    start = time.monotonic()
    try:
        yield
    finally:
        print(f'Finite UKI timing {phase} {time.monotonic() - start:.3f}s', flush=True)


def guest(work, name, arguments, seconds, *, negative=False):
    log = work / f'{name}.log'
    launcher = ISO['qemu_launcher'](arguments)
    with timing(name), log.open('xb') as stream, subprocess.Popen(
        [*launcher, '-machine', 'q35,accel=kvm,smm=on', '-cpu', 'host', '-smp', '3',
         '-m', '4096', '-nic', 'none', '-nographic', '-monitor', 'none', '-no-reboot',
         '-qmp', f'unix:{name}.sock,server=on,wait=off',
         '-smbios', 'type=1,product=Finite Dakota UKI Test', *arguments],
        cwd=work, stdout=stream, stderr=subprocess.STDOUT,
    ) as process:
        try:
            if negative:
                deadline = time.monotonic() + seconds
                while process.poll() is None and time.monotonic() < deadline:
                    # OVMF has returned from the rejected disk's boot option.
                    if re.search(rb'BdsDxe: failed to start Boot[^\n]*Security Violation', log.read_bytes(), re.I):
                        break
                    time.sleep(1)
                if process.poll() is None:
                    process.terminate()
                process.wait(timeout=10)
                code = 0
            else:
                code = process.wait(timeout=seconds)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
            raise
    text = log.read_bytes().decode(errors='replace')
    records = work / f'{name}.records'
    if not negative and name != 'install' and not records.is_file():
        raise ValueError('Missing signed boot evidence port for ' + name)
    if records.exists():
        evidence = records.read_bytes().decode(errors='replace')
        # A signed boot attests success only through the private virtio port.
        text = text + '\n' + evidence if negative else evidence
        if guest_marker(evidence, 'FINITE_UKI_VM_PCR11_FAILED'):
            raise ValueError(f'{name} failed measured boot: missing or invalid StubPcrKernelImage (PCR 11)')
        if guest_marker(evidence, 'FINITE_UKI_VM_AUDIT_FAILED'):
            raise ValueError(f'{name} failed kernel audit or lacked complete journal evidence')
    if code or (not negative and re.findall(r'(?m)^FINITE_UKI_VM_EXIT ([^\r\n]*)\r?$', text) != ['0']):
        raise ValueError(f'{name} failed, see {log}')
    return text


def check_bootstrap_inputs(work, pin):
    if sha256(work / 'dakota.der') != pin['bootFiles']['usr/lib/dakota/secure-boot/dakota-secure-boot.der']:
        raise ValueError('Bootstrap MOK differs from its Dakota pin')
    if sha256(work / 'kernel') != pin['bootFiles'][f"usr/lib/modules/{pin['kernelRelease']}/vmlinuz"]:
        raise ValueError('Bootstrap kernel differs from its Dakota pin')


def prepare(work, pin):
    sparse(work / 'installer.raw', 28)
    image = pin['sourceImage'] + '@' + pin['sourceDigest']
    run('podman', 'unshare', 'bash', '-c', BOOTSTRAP, 'bootstrap', image, pin['kernelRelease'], cwd=work)
    check_bootstrap_inputs(work, pin)
    (work / 'verify.sh').write_text(GUEST)
    (work / 'install.service').write_text(INSTALL_UNIT)
    run('debugfs', '-w', '-f', '/dev/stdin', 'installer.raw', cwd=work, input=(
        'write verify.sh /usr/libexec/finite-uki-vm.sh\n'
        'write install.service /usr/lib/systemd/system/finite-uki-install.service\n').encode())


def private_directory(path):
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077
            or path.resolve() != path.absolute()):
        raise ValueError('Bootstrap requires private, unlinked job scratch')


def bootstrap_identity(directory, pin, *, ready=False):
    # This is a one-use handoff within the same private job, never a cache or
    # published receipt. Track the sparse file itself without reading 28 GiB.
    expected = BOOTSTRAP_FILES | {'ready'} if ready else BOOTSTRAP_FILES
    if {p.name for p in directory.iterdir()} != expected:
        raise ValueError('Unexpected or incomplete bootstrap files')
    for name in expected:
        info = (directory / name).lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.geteuid()
                or info.st_mode & 0o022 or (name == 'ready' and info.st_size > 4096)):
            raise ValueError('Unsafe bootstrap file')
    disk = (directory / 'installer.raw').stat()
    if (disk.st_size != 28 * 1024**3 or (directory / 'verify.sh').read_bytes() != GUEST.encode()
            or (directory / 'install.service').read_bytes() != INSTALL_UNIT.encode()):
        raise ValueError('Bootstrap disk or guest inputs differ')
    return json.dumps([pin['sourceImage'], pin['sourceDigest'], pin['kernelRelease'],
                       os.getenv('GITHUB_SHA'), os.getenv('GITHUB_RUN_ID'), os.getenv('GITHUB_RUN_ATTEMPT'),
                       disk.st_dev, disk.st_ino, disk.st_ctime_ns])


def bootstrap(directory, pin):
    private_directory(directory.parent)
    directory.mkdir(mode=0o700)
    mask = os.umask(0o077)
    try:
        with timing('bootstrap'):
            prepare(directory, pin)
            identity = bootstrap_identity(directory, pin)
            with (directory / 'ready').open('x') as stream:
                stream.write(identity)
    finally:
        os.umask(mask)


def take_bootstrap(directory, work, pin):
    private_directory(directory.parent)
    private_directory(directory)
    if directory.parent.resolve() != work.parent or directory == work:
        raise ValueError('Bootstrap requires a separate sibling directory')
    expected = bootstrap_identity(directory, pin, ready=True)
    if (directory / 'ready').read_text() != expected:
        raise ValueError('Bootstrap changed after preparation')
    check_bootstrap_inputs(directory, pin)
    (directory / 'ready').unlink()
    for name in BOOTSTRAP_FILES:
        (directory / name).rename(work / name)
    directory.rmdir()


def verified(archive, receipt, cert):
    archive = archive.resolve(strict=True)
    report = json.loads(receipt.read_text())['integrity']
    if (not archive.is_file() or report['strictVerity'] is not True
            or sha256(archive) != report['archiveSha256']):
        raise ValueError('Expected the exact archive from an independent sealing receipt')
    der = subprocess.check_output(['openssl', 'x509', '-in', cert, '-outform', 'DER'])
    if hashlib.sha256(der).hexdigest() != report['certificateDerSha256']:
        raise ValueError('Signer fingerprint differs from the verified archive')
    uki, = report['ukis']
    index = json.loads(subprocess.check_output(['tar', '-xOf', archive, 'index.json']))
    return {'manifest': index['manifests'][0]['digest'], 'root': report['bootableRootDigest'],
            'ukiSha256': uki['sha256'], 'signerDerSha256': report['certificateDerSha256']}


def run_install(work):
    return guest(work, 'install', [
        '-kernel', 'kernel', '-append',
        'root=/dev/vda rw console=ttyS0 systemd.unit=finite-uki-install.service finite.vm.install=1',
        '-drive', 'if=none,id=bootstrap,format=raw,file=installer.raw',
        '-device', 'virtio-blk-pci,drive=bootstrap,serial=finite-uki-bootstrap',
        '-drive', 'if=none,id=target,format=raw,file=target.raw',
        '-device', 'virtio-blk-pci,drive=target,serial=finite-uki-target',
        '-drive', 'if=none,id=candidate,format=raw,readonly=on,file=candidate.oci.tar',
        '-device', 'virtio-blk-pci,drive=candidate,serial=finite-uki-archive',
    ], 1200)


def can_overlap_media(work, kit):
    # Budget 4 GiB for QEMU, 3 GiB for the host guard and 1 GiB for mkfs.
    # The sparse target and the installer's archive copy need room to grow
    # alongside the full kit and its 512 MiB filesystem allowance.
    try:
        if ISO['ISO']['available_mib']() < 8 * 1024 or work.is_relative_to(kit):
            return False
        size = int(subprocess.check_output(['du', '-sb', '--', kit], text=True, timeout=60).split()[0])
        return size > 0 and shutil.disk_usage(work).free >= 24 * 1024**3 + size + 512 * 1024**2
    except (OSError, ValueError, IndexError, StopIteration, subprocess.SubprocessError):
        return False


def install_with_media(work, args, cert):
    def install():
        run_install(work)
        (work / 'installer.raw').unlink()
        with timing('firmware'):
            make_firmware(work, args.vm_tools.resolve(strict=True), cert)

    def build():
        with timing('media'):
            return ISO['provisioning_media'](media, work) if media else []

    media = args.provisioning_kit or args.installer_trial
    if media:
        media = media.resolve(strict=True)
    disk = work / 'provision-nix.raw'
    if os.path.lexists(disk):
        raise FileExistsError(disk)
    try:
        # The small installer-only payload stays serial. The provider kit
        # writes its own disk, which is never attached to the installer.
        if not args.provisioning_kit or not can_overlap_media(work, media):
            install()
            return build()
        with timing('install-with-media'), ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(build)
            try:
                install()
            finally:
                kit = result.result()
            return kit
    except BaseException:
        # The worker has stopped, so even a partly built disk can be removed.
        disk.unlink(missing_ok=True)
        raise


def make_firmware(work, vmtools, cert):
    firmware = vmtools / 'share/finite-vm/firmware'
    (work / 'firmware.fd').symlink_to(firmware / 'OVMF_CODE_4M.secboot.fd')
    run('openssl', 'x509', '-inform', 'DER', '-in', work / 'dakota.der', '-out', work / 'dakota.pem')
    add = ['--add-mok', '605dab50-e046-4300-abb6-3dd810dd8b23']
    for variables, extra in [('trusted', [*add, cert]), ('missing-mok', [])]:
        run(vmtools / 'bin/virt-fw-vars', '--input', firmware / 'OVMF_VARS_4M.ms.fd',
            '--output', work / (variables + '.fd'), *add, work / 'dakota.pem', *extra, '--sb')
        (work / variables / 'tpm').mkdir(mode=0o700, parents=True)


@cache
def apparmor_verifier():
    """Deliver the pinned verifier even on a clean boot with no Nix store."""
    output = subprocess.check_output([
        'nix', 'build', '--impure', '--no-update-lock-file', '--no-write-lock-file',
        '--no-link', '--print-out-paths', '--file',
        REPO / 'experiments/dakota-foundation/uki/apparmor.nix', 'verifier',
    ], text=True).strip()
    if not re.fullmatch(r'/nix/store/[a-z0-9]{32}-foundation-dakota-apparmor-verify', output):
        raise ValueError('Unexpected Foundation AppArmor verifier output')
    script = (Path(output) / 'bin/foundation-dakota-apparmor-verify').read_text()
    # The guest supplies its own Bash. A store reference in the body would
    # make the installer test depend on an already provisioned system.
    shebang, _, body = script.partition('\n')
    if not shebang.endswith('/bin/bash') or not body.strip() or '/nix/store/' in body:
        raise ValueError('The Foundation verifier must run with Dakota system tools')
    return runpy.run_path(str(HERE / 'dakota_apparmor.py'))['verifier'](script)


def installed(work, phase, action, *, negative=False, media=(), update_manifest=None, provider=None):
    variables = 'missing-mok' if negative else 'trusted'
    command = f'/usr/bin/bash %d/finite-dakota-qa {action}'
    verifier = None if negative else apparmor_verifier()
    with ISO['tpm'](work / variables / 'tpm') as tpm:
        # Let the desktop boot transaction complete while the observer runs.
        # bootc starts a separate systemd service when staging an update.
        extras = {'systemd.unit-dropin.finite-dakota-iso.service': '[Service]\nType=exec\n'}
        if verifier is not None:
            extras['foundation-apparmor-verify'] = verifier
            command += ' ' + hashlib.sha256(verifier.encode()).hexdigest()
        revision = os.getenv('FINITE_UKI_QA_REVISION')
        if revision is not None:
            if not re.fullmatch('[0-9a-f]{40}', revision) or revision != os.getenv('GITHUB_SHA'):
                raise ValueError('UKI update marker differs from the checkout')
            if not negative:
                extras['finite-qa-revision'] = revision
        if update_manifest:
            extras['finite-uki-update-manifest'] = update_manifest
        if provider:
            extras['finite-nix-provider'] = provider
        if action == 'roundtrip':
            extras['finite-provider-roundtrip'] = provider
        snapshot = negative or action == 'roundtrip'
        return guest(work, phase, [
            '-global', 'driver=cfi.pflash01,property=secure,value=on',
            '-drive', 'if=pflash,unit=0,format=raw,readonly=on,file=firmware.fd',
            '-drive', f'if=pflash,unit=1,format=raw,file={variables}.fd',
            '-drive', 'if=none,id=target,format=raw,file=target.raw' + (',snapshot=on' if snapshot else ''),
            '-device', 'virtio-blk-pci,drive=target,serial=finite-uki-target',
            '-device', 'virtio-rng-pci', *tpm, *media,
            '-chardev', f'file,id=evidence,path={phase}.records',
            '-device', 'virtio-serial-pci,id=evidencebus',
            '-device', 'virtserialport,bus=evidencebus.0,chardev=evidence,name=org.finite.qualification',
            *ISO['credentials'](GUEST, command, extras),
        ], 1200 if action == 'stage' or provider or action.startswith('installer-') else 240, negative=negative)


def field(console, name):
    match = re.search(r'(?m)^FINITE_UKI_VM_' + name + r' (.+?)\r?$', console)
    if not match:
        raise ValueError('Missing guest evidence field: ' + name)
    return match.group(1)


def guest_marker(console, name):
    # The user manager's journal is relayed with a diagnostic prefix.
    # Only an independent line from the guest script can attest a result.
    lines = re.findall(r'^' + re.escape(name) + r'\r?$', console, re.MULTILINE)
    if len(lines) > 1:
        raise ValueError('Duplicate guest evidence marker: ' + name)
    return bool(lines)


def compare(console, expected, provider=None, *, phase='fresh'):
    facts = json.loads(field(console, 'EVIDENCE'))
    if facts.get('StubPcrKernelImage') != '11':
        raise ValueError(f'{phase} lacks PCR 11 boot evidence')
    if {'firstProvisioning', 'nixDaemonTrusted', 'appArmorEnforcing'}.intersection(facts):
        raise ValueError('Boot metadata must not supply qualification results')
    digest = field(console, 'BOOTED_SHA')
    if (facts['manifest'] != expected['manifest'] or digest != expected['ukiSha256']
            or facts['composefs']['verity'] != expected['root']):
        raise ValueError('Booted manifest, root or UKI differs from the verified archive')
    if not guest_marker(console, 'FINITE_UKI_VM_APPARMOR_ENFORCING'):
        raise ValueError('Missing live AppArmor enforcement evidence')
    check_denials(console, phase)
    result = dict(facts, ukiSha256=digest, signerDerSha256=expected['signerDerSha256'], appArmorEnforcing=True)
    if guest_marker(console, 'FINITE_UKI_VM_NIX_UNPRIVILEGED'):
        result['nixDaemonTrusted'] = False
    if guest_marker(console, 'FINITE_UKI_VM_NIX_PROVISIONED'):
        result['firstProvisioning'] = True
    if provider:
        if result.get('nixDaemonTrusted') is not False or field(console, 'PROVIDER') != provider:
            raise ValueError('Expected the selected provider with an unprivileged daemon connection')
        result['provider'] = provider
    return result


def verify_activation(console):
    markers = re.findall(r'^FINITE_UKI_VM_(RESTRICTED_USER_MANAGER|FOUNDATION_ACTIVATED)\r?$', console, re.MULTILINE)
    if markers != ['RESTRICTED_USER_MANAGER', 'FOUNDATION_ACTIVATED']:
        raise ValueError('Missing or out-of-order restricted Foundation activation evidence')


def check_denials(text, phase):
    if (not guest_marker(text, 'FINITE_UKI_VM_AUDIT_COLLECTED')
            or any(line.startswith(('FINITE_UKI_VM_AUDIT_FAILED', 'FINITE_UKI_VM_AVC')) for line in text.splitlines())):
        raise ValueError('Missing or failed kernel audit evidence for ' + phase)


def audit(work, provider):
    """Require the guest's own isolation and audit checks on every provider boot."""
    for phase in ('fresh', 'stage', 'updated', 'rolled-back', 'roundtrip'):
        text = (work / (phase + '.records')).read_text(errors='replace')
        check_denials(text, phase)
        isolated = re.findall(r'^FINITE_UKI_VM_SERVICE_ISOLATED ([^\r\n]*)\r?$', text, re.MULTILINE)
        if isolated != [provider]:
            raise ValueError('Missing or mismatched Nix service isolation in ' + phase)
    return True


def download_evidence(records, kit, order):
    """Bind each HTTP 416 proof to the tested executable and its daemon."""
    payloads = kit / 'usr/lib/finite/dakota-nix'
    runs = re.split(r'(?m)^FINITE_UKI_VM_DOWNLOADS ', records)[1:]
    if len(runs) != len(order):
        raise ValueError('Expected download tests on both providers')
    results = {}
    for provider, run_text in zip(order, runs):
        runtime, output = run_text.split('\n', 1)
        payload = 'payload-community' if provider == 'community' else 'payload'
        expected = json.loads((payloads / payload / 'runtime.json').read_text())
        if expected['provider'] != provider or runtime != expected['runtime']:
            raise ValueError('Download test used a different Nix runtime')
        # The isolated prefetch emits a pretty-printed JSON record. The
        # daemon test emits one compact record. Keep the originals in the log.
        decoder = json.JSONDecoder()
        resume, end = decoder.raw_decode(output)
        signed, _ = decoder.raw_decode(output[end:].lstrip())
        if (not isinstance(resume, dict) or resume.get('binary') != runtime + '/bin/nix'
                or resume.get('status') != 'pass'
                or resume.get('delivered') is not True or resume.get('exitStatus') != 0
                or resume.get('payloadBytes') != 262144 or resume.get('ranges') != [None, 'bytes=262144-']):
            raise ValueError('Incomplete or mismatched completed-download proof')
        signatures = [('signed', True, 1), ('unsigned', False, 0), ('wrong-key', False, 0),
                      ('bad-hash', False, 1), ('signed-complete', True, 2)]
        cases = signed.get('cases') if isinstance(signed, dict) else None
        if (not isinstance(cases, list) or len(cases) != len(signatures)
                or signed.get('status') != 'pass' or signed.get('target') != 'daemon'
                or signed.get('requireSignatures') is not True or signed.get('persistentTrustChanged') is not False
                or any(not isinstance(case, dict) or case.get('case') != name
                       or case.get('accepted') is not accepted or case.get('narRequests') != requests
                       for case, (name, accepted, requests) in zip(cases, signatures))):
            raise ValueError('Missing signed download or rejection evidence')
        results[provider] = {'runtime': runtime, 'ranges': resume['ranges'], 'cases': cases}
    return results


def round_trip(work, base, kit, provider):
    console = installed(work, 'roundtrip', 'roundtrip', media=kit, provider=provider)
    boot = compare(console, base, provider, phase='roundtrip')
    evidence = json.loads(field(console, 'ROUNDTRIP'))
    other = 'community' if provider == 'determinate' else 'determinate'
    live_gc = re.findall(r'^FINITE_UKI_VM_LIVE_GC ([^\r\n]*)\r?$', console, re.MULTILINE)
    if live_gc != [f'{provider} initial', f'{other} alternate', f'{provider} restored']:
        raise ValueError('Missing or mismatched live GC roots on the disposable store')
    if (evidence.get('from') != provider or evidence.get('via') != other
            or evidence.get('restored') != provider or evidence.get('databaseSchema') != 10
            or any(evidence.get(check) is not True for check in
                   ('signedNars', 'completedResume', 'profiles', 'sandbox'))):
        raise ValueError('Incomplete provider round trip or failed transfer fixture')
    return dict(evidence, liveGc=True, appArmorEnforcing=boot['appArmorEnforcing'])


def installer_trial(work, base, media):
    result = {}
    for mode in ('install', 'verify'):
        action = 'installer-' + mode
        console = installed(work, action, action, media=media)
        result[mode] = compare(console, base, phase=action)
        if not guest_marker(console, f'FINITE_COMMUNITY_INSTALLER_{mode.upper()}_OK'):
            raise ValueError('Missing community installer evidence: ' + mode)
    return result


def reject(work, root_digest):
    console = installed(work, 'missing-mok', 'verify', negative=True)
    image = rf'\EFI\Linux\bootc\bootc_composefs-{root_digest}.efi'
    clean = re.sub(r'\x1b\[[0-?]*[ -/]*[@-~]', '', console)
    rejection = re.search(re.escape(image) + r': (?:security (?:policy )?violation|access denied)', clean, re.I)
    if 'FINITE_UKI_VM_CHECK_START' in console or not rejection:
        raise ValueError(f'Missing explicit rejection without the signer MOK, see {work}/missing-mok.log')
    return rejection.group(0)


def lifecycle(work, base, successor, nix_media=(), *, preprovisioned=False, provider=None):
    media = ['-drive', 'if=none,id=update,format=raw,readonly=on,file=update.oci.tar',
             '-device', 'virtio-blk-pci,drive=update,serial=finite-uki-update']
    console = installed(work, 'stage', 'stage', media=media, update_manifest=successor['manifest'],
                        provider=provider if preprovisioned else None)
    original = compare(console, base, provider if preprovisioned else None, phase='stage')
    staged = json.loads(field(console, 'STAGED'))
    if staged != {'manifest': successor['manifest'], 'root': successor['root']}:
        raise ValueError('Unexpected staged deployment')
    updated_console = installed(work, 'updated', 'rollback', media=nix_media, provider=provider)
    updated = compare(updated_console, successor, provider, phase='updated')
    if nix_media and updated.get('firstProvisioning') is not True:
        raise ValueError('Updated guest did not attest first provisioning')
    restored = compare(installed(work, 'rolled-back', 'verify', provider=provider), base, provider, phase='rolled-back')
    if preprovisioned and any(boot.get('nixDaemonTrusted') is not False for boot in (original, updated, restored)):
        raise ValueError('The unprivileged Nix daemon must work before the switch, after the switch, and after rollback')
    return {'original': original, 'staged': staged, 'updated': updated, 'rolledBack': restored}


def qualify(args):
    if os.geteuid() == 0:
        raise ValueError('Run as an unprivileged KVM user with rootless Podman.')
    if bool(args.update_archive) != bool(args.update_receipt):
        raise ValueError('Supply both the update archive and its sealing receipt')
    if args.provision_at == 'updated' and not (args.update_archive and args.provisioning_kit):
        raise ValueError('--provision-at updated requires both a successor and a provisioning kit')
    if args.provider and not args.provisioning_kit:
        raise ValueError('--provider requires a provisioning kit')
    if args.provider_roundtrip and not (args.provider and args.provision_at == 'fresh' and args.update_archive):
        raise ValueError('Round trips require an explicit provider on a fresh installation and an update')
    if args.installer_trial and args.update_archive:
        raise ValueError('The upstream installer trial must run on a separate clean image')
    cert = args.certificate.resolve(strict=True)
    with timing('archives'):
        base = verified(args.archive, args.receipt, cert)
        update = verified(args.update_archive, args.update_receipt, cert) if args.update_archive else None
    if update and (base['manifest'] == update['manifest'] or base['root'] == update['root']):
        raise ValueError('The lifecycle test requires two distinct image roots')
    work = args.work_dir.resolve()
    work.mkdir(mode=0o700, exist_ok=False)
    print(f'VM evidence and temporary disks: {work}', flush=True)
    (work / 'candidate.oci.tar').symlink_to(args.archive.resolve(strict=True))
    pin = json.loads((REPO / 'sources/dakota-uki-verifier.json').read_text())
    if args.bootstrap_dir:
        with timing('handoff'):
            take_bootstrap(args.bootstrap_dir, work, pin)
    else:
        with timing('bootstrap'):
            prepare(work, pin)
    # A new target for every lifecycle, including when the installer was built early.
    sparse(work / 'target.raw', 40)
    kit = install_with_media(work, args, cert)
    if args.installer_trial:
        result = {'installer': installer_trial(work, base, kit)}
    else:
        fresh_kit = kit if args.provision_at == 'fresh' else []
        provider = args.provider if fresh_kit else None
        console = installed(work, 'fresh', 'verify', media=fresh_kit, provider=provider)
        if args.provider_roundtrip:
            verify_activation(console)
        result = {'freshBoot': compare(console, base, provider), 'missingSigner': reject(work, base['root'])}
        if fresh_kit and not result['freshBoot'].get('firstProvisioning'):
            raise ValueError('Fresh guest did not attest first provisioning')
        if update:
            (work / 'update.oci.tar').symlink_to(args.update_archive.resolve(strict=True))
            result['lifecycle'] = lifecycle(work, base, update, kit if args.provision_at == 'updated' else [],
                                            preprovisioned=bool(fresh_kit), provider=args.provider)
        if args.provider_roundtrip:
            # Switch only on an overlay after the initial store survived rollback.
            result['roundTrip'] = round_trip(work, base, kit, args.provider)
            result['downloads'] = download_evidence((work / 'roundtrip.records').read_text(errors='replace'),
                                                     args.provisioning_kit, (provider, result['roundTrip']['via']))
            result['serviceIsolation'] = audit(work, provider)
    (work / 'qualification.json').write_text(json.dumps(result, indent=2) + '\n')
    if kit:
        (work / 'provision-nix.raw').unlink()
    for ephemeral in ('target.raw', 'kernel'):
        (work / ephemeral).unlink()
    print(f"Passed. Evidence in {work / 'qualification.json'}", flush=True)


def main(parser, arguments):
    if arguments[:1] == ['bootstrap']:
        parser.add_argument('--work-dir', required=True, type=Path)
        args = parser.parse_args(arguments[1:])
        if os.geteuid() == 0:
            raise ValueError('Run as an unprivileged KVM user with rootless Podman.')
        bootstrap(args.work_dir, json.loads((REPO / 'sources/dakota-uki-verifier.json').read_text()))
        return
    for name in ('archive', 'receipt', 'certificate', 'vm-tools', 'work-dir'):
        parser.add_argument('--' + name, required=True, type=Path)
    parser.add_argument('--bootstrap-dir', type=Path, help='consume a private installer produced by bootstrap')
    media = parser.add_mutually_exclusive_group()
    media.add_argument('--installer-trial', type=Path, help='standalone upstream installer trial media')
    parser.add_argument('--provider', choices=('determinate', 'community'))
    parser.add_argument('--provider-roundtrip', action='store_true', help='test switching on a disposable overlay')
    media.add_argument('--provisioning-kit', type=Path, help='verified, extracted Dakota Nix kit directory')
    parser.add_argument('--provision-at', choices=('fresh', 'updated'), default='fresh',
                        help='first provision before the switch (default) or only on the updated deployment')
    parser.add_argument('--update-archive', type=Path)
    parser.add_argument('--update-receipt', type=Path)
    qualify(parser.parse_args(arguments))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    try:
        main(parser, sys.argv[1:])
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, str(error) + '\n')
