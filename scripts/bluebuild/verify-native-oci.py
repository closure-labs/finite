#!/usr/bin/env python3
"""Independently import a final OCI archive and verify its signed UKI root digest."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import native_oci as oci
import dakota_uki as dakota


ROOT = Path(__file__).resolve().parents[2]


def sha256(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def capture(command):
    return subprocess.check_output(list(map(str, command)), text=True).strip()


def run(command):
    subprocess.run(list(map(str, command)), check=True)


def digest_arguments(cmdline, *, profile=None):
    """Require strict, unambiguous V1 verification; reject optional/fallback roots."""
    if profile == dakota.PROFILE:
        dakota.check_apparmor(cmdline)
    args = cmdline.strip('\0\n ').split()
    digests = [arg for arg in args if arg.startswith(('composefs=', 'composefs.digest='))]
    if len(digests) != 1 or not re.fullmatch(r'composefs.digest=v1-sha512-12:[0-9a-f]{128}', digests[0]):
        raise ValueError('Expected exactly one strict V1 composefs digest in the signed UKI')
    if 'rw' not in args or 'ro' in args or any(arg.startswith('ostree=') for arg in args):
        raise ValueError('UKI must use a writable physical sysroot and the native backend')
    return digests[0].rsplit(':', 1)[1]


def check_importer(bootc, lock):
    actual = sha256(bootc)
    accepted = {lock['bootcSha256'], *lock.get('additionalBootcSha256', [])}
    if platform.machine() != lock['architecture'] or actual not in accepted:
        raise ValueError(f'Canonical importer differs from its reviewed pin (sha256:{actual})')
    version = capture([bootc, '--version'])
    if version != lock['bootcVersion']:
        raise ValueError(f'Canonical importer differs from its reviewed version ({version}, sha256:{actual})')
    return actual


def import_root(bootc, layout, repo, container_pin=None):
    if container_pin:
        repo.mkdir(mode=0o700)
        directory = Path(layout.removeprefix('oci:').removesuffix(':candidate'))
        mounts = [(directory, '/layout', 'ro'), (repo, '/repo', 'rw')]
        cfs = [*dakota.podman_command(container_pin, '/usr/bin/bootc', mounts),
               'internals', 'cfs', '--', '--repo', '/repo']
        layout = 'oci:/layout:candidate'
    else:
        cfs = [bootc, 'internals', 'cfs', '--', '--repo', repo]
    run([*cfs, 'init', '--insecure'])
    run([*cfs, 'oci', 'pull', '--bootable', layout, 'candidate'])
    imported = capture([*cfs, 'oci', 'compute-id', '--bootable', 'candidate'])
    if not re.fullmatch(r'[0-9a-f]{128}', imported):
        raise ValueError('Importer produced an unexpected bootable-root digest')
    return imported


def importer_identity(bootc, lock, container):
    if container:
        if platform.machine() != lock['architecture']:
            raise ValueError('Dakota container importer requires the pinned architecture')
        return dakota.check_container(lock)
    return check_importer(bootc, lock)


def import_and_unpack(archive, bootc, work, container_pin, *, rootfs_only, workers):
    with dakota.timing('verification-layout'):
        layout = oci.extract_layout(archive, work / 'oci')

    def import_final():
        with dakota.timing('verification-import'):
            return import_root(bootc, layout, work / 'repo', container_pin)

    def discard_repo():
        with dakota.timing('verification-repo-cleanup'):
            shutil.rmtree(work / 'repo')

    def unpack_final():
        with dakota.timing('verification-unpack'):
            dakota.unpack_validation_root(work)

    # Both readers use the completed archive's fresh layout. Only the importer
    # writes the repository. The rootless extraction writes a separate bundle.
    if rootfs_only and oci.can_overlap(work):
        with dakota.timing('verification-parallel'):
            pool = workers.enter_context(ThreadPoolExecutor(max_workers=2))
            unpack = pool.submit(unpack_final)
            try:
                digest = import_final()
                # Section checks read the separate bundle. Drain cleanup and
                # propagate any error before releasing scratch or writing evidence.
                workers.callback(pool.submit(discard_repo).result)
                return digest
            finally:
                unpack.result()  # Join before checking signatures or releasing scratch.

    digest = import_final()
    discard_repo()
    if rootfs_only:
        unpack_final()
    else:
        run(['umoci', 'unpack', '--rootless', '--image', f'{work / "oci"}:candidate', work / 'bundle'])
    return digest


def verify_dakota_sections(uki, root, lock, work):
    """Reconstruct the expected signed sections from the independently unpacked root."""
    release = lock['kernelRelease']
    initrd = root / 'kernel' / release / 'initramfs.img'
    expected = {
        '.linux': lock['bootFiles'][f'usr/lib/modules/{release}/vmlinuz'],
        '.initrd': hashlib.sha256(dakota.branded_initrd(initrd, lock)).hexdigest(),
        '.osrel': sha256(root / 'usr/lib/os-release'),
    }
    for section, digest in expected.items():
        extracted = work / ('uki' + section)
        run(['objcopy', '-O', 'binary', '--only-section=' + section, uki, extracted])
        if sha256(extracted) != digest:
            raise ValueError('Signed UKI contains an unexpected Dakota ' + section)


def verify(args):
    profile = getattr(args, 'profile', 'finite-native')
    container = getattr(args, 'dakota_importer_container', False)
    if container and profile != dakota.PROFILE:
        raise ValueError('Container importer is restricted to the pinned Dakota profile')
    for tool in ('podman' if container else 'bootc', 'openssl', 'umoci', 'sbverify', 'objcopy'):
        if not shutil.which(tool):
            raise ValueError('Missing canonical verification tool: ' + tool)
    lock = dakota.verifier_pin(profile, ROOT)
    bootc = Path(shutil.which('bootc') or '/missing-bootc').resolve()
    importer_sha = importer_identity(bootc, lock, container)
    archive = args.archive.resolve(strict=True)
    certificate = args.certificate.resolve(strict=True)
    if not re.fullmatch(r'[0-9a-f]{64}', args.certificate_sha256):
        raise ValueError('Supply the expected certificate DER SHA256')
    der = subprocess.check_output(['openssl', 'x509', '-in', certificate, '-outform', 'DER'])
    if hashlib.sha256(der).hexdigest() != args.certificate_sha256:
        raise ValueError('Signing certificate differs from the expected fingerprint')
    run(['openssl', 'x509', '-in', certificate, '-checkend', '0', '-noout'])
    if args.output.exists():
        raise ValueError('Refusing to overwrite verification evidence')
    identity = json.loads((ROOT / 'sources/boot-signing.json').read_text())
    validation_only = (getattr(args, 'validation_only', False)
                       or args.certificate_sha256 != identity['certificateDerSha256'])
    archive_hash = sha256(archive)
    if profile == dakota.PROFILE:
        image = oci.Image(archive)
        try:
            if image.config.get('architecture') != 'amd64' or image.config.get('os') != 'linux':
                raise ValueError('Dakota UKI requires the Linux x86_64 image')
            dakota.check_labels(image.config.get('config', {}).get('Labels', {}), lock)
        finally:
            image.close()
    # A new repository for every final image prevents cached roots from masking
    # a bad archive. Insecure build storage does not relax installed fs-verity.
    scratch = tempfile.TemporaryDirectory(prefix='finite-native-import-', dir=getattr(args, 'temporary_root', None))
    with scratch as directory, ExitStack() as workers:
        work = Path(directory)
        raw = profile == dakota.PROFILE and validation_only and getattr(args, 'rootfs_only', False)
        imported = import_and_unpack(archive, bootc, work, lock if container else None, rootfs_only=raw, workers=workers)
        rootfs = work / 'bundle/rootfs'
        uki_dir = rootfs / 'boot/EFI/Linux'
        ukis = sorted(uki_dir.glob('*.efi'))
        if not ukis or uki_dir.resolve() != uki_dir:
            raise ValueError('Completed image has no independent UKI directory')
        if profile == dakota.PROFILE:
            dakota.check_boot_files(rootfs, lock, work, sealed=True)
            if getattr(args, 'qa_image', None):
                dakota.check_update_marker(rootfs, args.revision if args.qa_image == 'update' else None)
            if ukis != [uki_dir / (lock['kernelRelease'] + '.efi')]:
                raise ValueError('Dakota final image must contain exactly its pinned Type 2 UKI')
        verified = []
        for index, uki in enumerate(ukis):
            if not uki.is_file() or uki.resolve() != uki:
                raise ValueError('UKI must be a regular image file')
            run(['sbverify', '--cert', certificate, uki])
            section = work / f'cmdline-{index}'
            run(['objcopy', '-O', 'binary', '--only-section=.cmdline', uki, section])
            if digest_arguments(section.read_text(), profile=profile) != imported:
                raise ValueError('Signed UKI root digest differs from the independently imported final OCI')
            if profile == dakota.PROFILE:
                verify_dakota_sections(uki, rootfs, lock, work)
            verified.append({'path': str(uki.relative_to(rootfs)), 'sha256': sha256(uki)})
        if sha256(archive) != archive_hash:
            raise ValueError('OCI archive changed during verification')
        final_importer_sha = dakota.check_container(lock) if container else sha256(bootc)
        if final_importer_sha != importer_sha:
            raise ValueError('Canonical importer changed during verification')
        report = {'schema': 1, 'archiveSha256': archive_hash,
                  'bootableRootDigest': imported, 'strictVerity': True,
                  'certificateDerSha256': args.certificate_sha256,
                  'importerBinarySha256': importer_sha, 'validationOnly': validation_only,
                  'importer': lock, 'ukis': verified,
                  'scope': 'artifact integrity only; not release or migration approval'}
    with args.output.open('x') as stream:
        json.dump(report, stream, indent=2)
        stream.write('\n')
    print('Every signed UKI matches the independently imported final OCI root.')


def main():
    os.umask(0o077)
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--profile', choices=('finite-native', 'finite-native-dev', dakota.PROFILE), default='finite-native')
    p.add_argument('--dakota-importer-container', action='store_true',
                   help='run only the upstream digest-pinned Dakota importer in isolated Podman')
    p.add_argument('--archive', type=Path, required=True)
    p.add_argument('--certificate', type=Path, required=True)
    p.add_argument('--certificate-sha256', required=True)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--temporary-root', type=Path)
    args = p.parse_args()
    try:
        verify(args)
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        p.exit(1, str(exc) + '\n')


if __name__ == '__main__':
    main()
