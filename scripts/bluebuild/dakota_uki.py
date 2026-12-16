"""Reviewed Dakota boot inputs and the optional isolated upstream importer."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import native_oci as oci

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/dakota'))
PROFILE = 'finite-dakota-foundation'
CERT = 'usr/share/finite/secure-boot/finite-boot.pem'


def source_pin(root=ROOT):
    return json.loads((root / 'sources/dakota.json').read_bytes())


def verifier_pin(profile, root=ROOT):
    if profile != PROFILE:
        return json.loads((root / 'sources/native-composefs-verifier.json').read_text())
    lock = json.loads((root / 'sources/dakota-uki-verifier.json').read_text())
    upstream = source_pin(root)
    if (lock['sourceImage'] != upstream['image'] or lock['sourceDigest'] != upstream['digest']
            or lock['sourceRevision'] != upstream['revision']
            or lock['bootFiles']['usr/lib/dakota/secure-boot/dakota-secure-boot.der'] != upstream['bootCertificateDerSha256']):
        raise ValueError('Dakota boot input pins differ from the reviewed upstream source')
    return lock


def check_labels(labels, lock, revision=None):
    candidate = labels.get('org.opencontainers.image.revision', '')
    if (labels.get('io.finite.profile') != PROFILE
            or labels.get('io.finite.boot-architecture') != 'native-composefs'
            or labels.get('io.finite.dakota.base-digest') != lock['sourceDigest']
            or not re.fullmatch('[0-9a-f]{40}', candidate)
            or (revision is not None and candidate != revision)):
        raise ValueError('Dakota candidate differs from the reviewed base, source revision or profile')


def check_signing_workflow(identity):
    workflow = identity['repository'] + '/.github/workflows/dakota-uki-candidate.yml@refs/heads/main'
    if (os.environ.get('GITHUB_WORKFLOW_REF') != workflow or os.environ.get('GITHUB_EVENT_NAME') != 'workflow_dispatch'
            or os.environ.get('GITHUB_REF_PROTECTED') != 'true'):
        raise ValueError('Production Dakota signing requires the protected main candidate workflow')


def check_apparmor(cmdline):
    """Require GNOME OS's AppArmor selector in the signed kernel arguments."""
    # lsm= overrides security=. Reject competing selectors, mode overrides and
    # ambiguous encodings, including arguments passed to init after "--".
    line = cmdline.rstrip('\0\n')
    args = line.split()
    selectors = [arg for arg in args if arg.partition('=')[0] in ('security', 'lsm', 'apparmor')
                 or arg.startswith('apparmor.')]
    if (not line.isascii() or not line.isprintable() or '"' in line or '--' in args
            or selectors != ['security=apparmor']
            or {'systemd.mask=apparmor', 'systemd.mask=apparmor.service',
                'audit=0', 'enforcing=0', 'selinux=0'}.intersection(args)):
        raise ValueError('Dakota UKI requires exactly one unambiguous AppArmor selection')


def check_boot_files(root, lock, work, sealed=False, *, installer_trial=False):
    importer = root / 'usr/bin/bootc'
    if importer.resolve() != importer or not importer.is_file() or oci.sha256(importer) != lock['bootcSha256']:
        raise ValueError('Image bootc differs from the pinned Dakota importer')
    release = lock['kernelRelease']
    split_kernels = list((root / 'usr/lib/modules').glob('*/vmlinuz'))
    retained_kernels = list((root / 'kernel').glob('*/vmlinuz'))
    if sealed:
        if split_kernels or retained_kernels != [root / 'kernel' / release / 'vmlinuz']:
            raise ValueError('Unexpected split kernel in the sealed Dakota root')
    elif (retained_kernels or split_kernels != [root / 'usr/lib/modules' / release / 'vmlinuz']
          or list((root / 'boot/EFI/Linux').glob('*.efi'))):
        raise ValueError('Expected only the pinned split kernel in the unsigned Dakota root')
    for relative, digest in lock['bootFiles'].items():
        if sealed:
            relative = relative.replace('usr/lib/modules/', 'kernel/')
        path = root / relative
        if path.resolve() != path or not path.is_file() or oci.sha256(path) != digest:
            raise ValueError('Boot input differs from the pinned Dakota image: ' + relative)
    import branding
    branding.check_root(root, source_pin())
    import native_layer
    if installer_trial:
        if any(os.path.lexists(root / name) for name in native_layer.PASSWORD_MANAGER_FILES):
            raise ValueError('The clean upstream trial must not include Finite password-manager files')
    else:
        native_layer.check_password_manager(root)
    path = root / CERT
    production = ROOT / json.loads((ROOT / 'sources/boot-signing.json').read_text())['certificate']
    if (path.resolve() != path or not path.is_file() or path.stat().st_size != production.stat().st_size
            or path.read_bytes() != production.read_bytes()):
        raise ValueError('Dakota root must ship the reviewed Finite enrollment certificate')
    pem = work / 'dakota.pem'
    subprocess.run(['openssl', 'x509', '-inform', 'DER', '-in', root / 'usr/lib/dakota/secure-boot/dakota-secure-boot.der',
                    '-out', pem], check=True)
    subprocess.run(['sbverify', '--cert', pem, root / 'usr/lib/systemd/boot/efi/systemd-bootx64.efi.signed'], check=True)


def branded_initrd(path, lock):
    """Keep the reviewed image intact and overlay only the early Plymouth watermark."""
    import branding
    selected = source_pin()
    vendor = lock['bootFiles'][f'usr/lib/modules/{lock["kernelRelease"]}/initramfs.img']
    if vendor != selected['vendorInitrdSha256']:
        raise ValueError('Dakota UKI and Type 1 initramfs pins differ')
    return branding.branded_initrd(path.read_bytes(), selected)


def podman_command(lock, executable, mounts=()):
    """Run only the pinned upstream executable. Never mount the signing workspace."""
    command = ['podman', 'run', '--rm', '--pull=never', '--network=none', '--cap-drop=all',
               '--read-only', '--security-opt=no-new-privileges', '--http-proxy=false']
    for source, destination, mode in mounts:
        if ':' in str(source):
            raise ValueError('Unsupported colon in importer mount path')
        command.extend(['--volume', f'{source}:{destination}:{mode}'])
    return [*command, '--entrypoint', executable, lock['sourceImage'] + '@' + lock['sourceDigest']]


def check_container(lock):
    digest = subprocess.check_output([*podman_command(lock, '/usr/bin/sha256sum'), '/usr/bin/bootc'], text=True).split()[0]
    version = subprocess.check_output([*podman_command(lock, '/usr/bin/bootc'), '--version'], text=True).strip()
    if digest != lock['bootcSha256'] or version != lock['bootcVersion']:
        raise ValueError('Packaged Dakota importer differs from the upstream pin')
    return digest
