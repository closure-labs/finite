#!/usr/bin/env python3
"""Seal a validation-only OCI archive with an isolated disposable key."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import datetime
import hashlib
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tempfile
import tomllib

import native_oci as oci
import dakota_uki as dakota

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('native_verify', Path(__file__).with_name('verify-native-oci.py'))
verification = importlib.util.module_from_spec(spec)
spec.loader.exec_module(verification)


def run(command, **kwargs):
    return subprocess.run(list(map(str, command)), check=True, **kwargs)


def regular(root, relative):
    path = root / relative
    if not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(root):
        raise ValueError('Image boot input must be a contained regular file: ' + relative)
    return path


def existing_parents(root, files):
    """Use only directory existence from unpacking; never hash mounted metadata."""
    result = set()
    for entry in files:
        for parent in PurePosixPath(entry.name).parents:
            if str(parent) == '.':
                continue
            path = root / str(parent)
            if path.is_symlink() or not path.resolve().is_relative_to(root):
                raise ValueError('Boot payload parent escapes the source image')
            if path.is_dir():
                result.add(str(parent))
    return result


def kernel_arguments(root, digest, *, profile=None):
    arguments = []
    directory = root / 'usr/lib/bootc/kargs.d'
    if directory.exists() and (directory.is_symlink() or not directory.resolve().is_relative_to(root)):
        raise ValueError('Kernel argument directory must remain inside the image')
    for path in sorted(directory.glob('*.toml')):
        data = tomllib.loads(regular(root, str(path.relative_to(root))).read_text())
        if set(data) - {'kargs', 'match-architectures'}:
            raise ValueError('Unsupported bootc kernel argument configuration')
        if 'x86_64' in data.get('match-architectures', ['x86_64']):
            values = data.get('kargs', [])
            if not isinstance(values, list):
                raise ValueError('Kernel arguments must be an array')
            arguments.extend(values)
    if any(not isinstance(arg, str) or not arg or any(c.isspace() or c == '\0' for c in arg)
           for arg in arguments):
        raise ValueError('Unsupported kernel argument encoding')
    if ('rw' not in arguments or 'ro' in arguments or any(arg.startswith(
            ('ostree=', 'composefs=', 'composefs.digest=')) for arg in arguments)):
        raise ValueError('Native input must require rw and must not override the authenticated root')
    cmdline = ' '.join([*arguments, 'composefs.digest=v1-sha512-12:' + digest])
    if profile == dakota.PROFILE:
        dakota.check_apparmor(cmdline)
    return cmdline


def remove_unpacked_tree(path):
    def writable_retry(operation, name, _):
        entry = Path(name)
        entry.parent.chmod(0o700)
        if not entry.is_symlink():
            entry.chmod(0o700)
        operation(name)

    shutil.rmtree(path, onerror=writable_retry)


def sign_efi(unsigned, signed, key_data, certificate, epoch):
    # Only the signing invocation inherits the anonymous key descriptor.
    signing_env = dict(os.environ, TZ='UTC', FAKETIME_DONT_FAKE_MONOTONIC='1')
    signing_env.pop('FAKE_RANDOM', None)
    stamp = datetime.datetime.fromtimestamp(epoch, datetime.timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
    with os.fdopen(os.memfd_create('finite-boot-signing-key', os.MFD_CLOEXEC), 'wb') as key:
        os.fchmod(key.fileno(), 0o600)
        key.write(key_data)
        key.flush()
        run(['faketime', '-f', stamp, 'sbsign', '--key', f'/proc/self/fd/{key.fileno()}',
             '--cert', certificate, '--output', signed, unsigned],
            env=signing_env, pass_fds=(key.fileno(),))
    run(['sbverify', '--cert', certificate, signed])


class LifecycleSource:
    """One process owns the unsigned extraction for a disposable pair."""
    def __init__(self):
        self.digest = None
        self.bundle = None

    def unpack(self, work, role, digest):
        if role == 'base':
            self.digest = digest
        elif digest != self.digest:
            raise ValueError('Unsigned archive changed between lifecycle seals')
        elif self.bundle is not None:
            # Only the filesystem view moves. The base canonical layout has
            # already been discarded. The successor gets its own fresh one.
            with dakota.timing('source-handoff'):
                if (not self.bundle.is_dir() or self.bundle.resolve() != self.bundle
                        or os.path.lexists(work / 'bundle')):
                    raise ValueError('Expected private unsigned bundle and fresh successor destination')
                self.bundle.rename(work / 'bundle')
                self.bundle = work / 'bundle'
            return
        with dakota.timing('source-unpack'):
            dakota.unpack_validation_root(work)
        self.bundle = work / 'bundle'

    def release(self):
        if self.bundle is not None:
            remove_unpacked_tree(self.bundle)
            self.bundle = None


def seal_pair(args, secret):
    if args.profile != dakota.PROFILE or args.keep_work or not args.validation_only:
        raise ValueError('Paired sealing requires disposable Dakota validation without retained work')
    update_work, update_output = args.dakota_qa_successor
    paths = (args.work, args.output, update_work, update_output)
    if (len({p.resolve() for p in paths}) != 4 or any(os.path.lexists(p) for p in paths)
            or len({p.resolve().parent for p in paths}) != 1):
        raise ValueError('Use four fresh siblings for the lifecycle workspaces and archives')
    pair = LifecycleSource()
    try:
        for role, work, output in (('base', args.work, args.output), ('update', update_work, update_output)):
            request = argparse.Namespace(**vars(args))
            request.dakota_qa_image, request.work, request.output = role, work, output
            seal(request, secret, pair=pair)
    finally:
        pair.release()


def seal(args, secret, *, pair=None):
    destination = args.output.resolve()
    if args.output.is_symlink() or destination.exists() or destination.is_relative_to(args.work.resolve()):
        raise ValueError('Use a fresh output archive outside the signing workspace')
    # Publish the already verified inode without replacing an existing output.
    with tempfile.TemporaryDirectory(prefix='.finite-uki-', dir=destination.parent) as tmp:
        staged = Path(tmp) / 'sealed.oci.tar'
        # The next importer must not inherit the first seal's removed TMPDIR.
        original = {name: os.environ.get(name) for name in ('PATH', 'TMPDIR')}
        try:
            seal_and_verify(args, secret, staged, pair=pair)
        finally:
            for name, value in original.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value
        os.link(staged, destination)


@contextmanager
def release_canonical(work, *, direct, keep):
    """Discard only the completed import repo while writing the signed image."""
    def cleanup():
        with dakota.timing('canonical-repo-cleanup'):
            shutil.rmtree(work / 'canonical-root')

    if keep:
        yield
    elif direct and oci.can_overlap(work):
        with ThreadPoolExecutor(max_workers=1) as pool:
            task = pool.submit(cleanup)
            try:
                yield
            finally:
                task.result()  # No final verification or publication on failure.
    else:
        cleanup()
        if not direct:
            shutil.rmtree(work / 'layout-canonical-root')
        yield


def seal_and_verify(args, secret, output, *, pair=None):
    if secret or not args.validation_only or not args.validation_key or not args.validation_certificate:
        raise ValueError('Validation requires explicit disposable credentials and no production key')
    if (args.profile not in ('finite-native', 'finite-native-dev', dakota.PROFILE)
            or not re.fullmatch('[0-9a-f]{40}', args.revision)):
        raise ValueError('An exact profile and source revision are required')
    if not 0 <= args.epoch <= 4102444799:
        raise ValueError('Unsupported reproducible signing epoch')
    tools = args.tools.resolve(strict=True)
    if not tools.is_relative_to('/nix/store'):
        raise ValueError('Use the native-boot-tools output from the locked Nix toolchain')
    required = ('ukify', 'sbsign', 'sbverify', 'faketime', 'openssl', 'umoci', 'objcopy')
    if any(not (tools / 'bin' / name).is_file() for name in required):
        raise ValueError('Incomplete locked signing toolchain')
    os.environ['PATH'] = str(tools / 'bin') + ':' + os.environ['PATH']
    bootc = Path(shutil.which('bootc') or '/missing-bootc').resolve()
    is_dakota = args.profile == dakota.PROFILE
    role = args.dakota_qa_image
    if role and not is_dakota:
        raise ValueError('The QA marker is restricted to the Dakota validation profile')
    direct = is_dakota and not args.keep_work
    if args.dakota_importer_container and not is_dakota:
        raise ValueError('Container importer is restricted to the pinned Dakota profile')
    pin = dakota.verifier_pin(args.profile)
    importer_sha = verification.importer_identity(bootc, pin, args.dakota_importer_container)
    certificate = args.validation_certificate.resolve(strict=True)
    key_data = args.validation_key.read_bytes()
    der = subprocess.check_output(['openssl', 'x509', '-in', certificate, '-outform', 'DER'])
    certificate_hash = hashlib.sha256(der).hexdigest()
    identity = json.loads((ROOT / 'sources/boot-signing.json').read_text())
    if certificate_hash == identity['certificateDerSha256']:
        raise ValueError('The production certificate cannot be used for disposable qualification')
    run(['openssl', 'x509', '-in', certificate, '-checkend', '0', '-noout'])
    source, work = args.source.resolve(strict=True), args.work.resolve()
    if work.exists():
        raise ValueError('Use a fresh work directory and independent output archive')
    work.mkdir(mode=0o700, parents=True)
    (work / 'tmp').mkdir(mode=0o700)
    os.environ['TMPDIR'] = str(work / 'tmp')
    source_hash = oci.sha256(source)
    image = oci.Image(source)
    try:
        labels = image.config.get('config', {}).get('Labels', {})
        if image.config.get('architecture') != 'amd64' or image.config.get('os') != 'linux':
            raise ValueError('Only Linux x86_64 native candidates are supported')
        if is_dakota:
            dakota.check_labels(labels, pin, args.revision)
    finally:
        image.close()
    with dakota.timing('source-layout'):
        oci.extract_layout(source, work / 'oci')
    # Rootless unpack reads the signing inputs. The OCI layers used for the
    # output and root digest retain their original capability xattrs.
    if pair is not None:
        pair.unpack(work, role, source_hash)
    elif direct:
        with dakota.timing('source-unpack'):
            dakota.unpack_validation_root(work)
    else:
        run(['umoci', 'unpack', '--rootless', '--image', f'{work / "oci"}:candidate', work / 'bundle'])
        if not args.keep_work:
            shutil.rmtree(work / 'oci')
    root = work / 'bundle/rootfs'
    if is_dakota:
        dakota.check_boot_files(root, pin, work)
    else:
        regular(root, 'usr/lib/composefs/setup-root-conf.toml')
        if any((root / name).exists() for name in ('usr/lib/ostree/prepare-root.conf', 'etc/ostree/prepare-root.conf', 'usr/bin/bootupctl')):
            raise ValueError('Native root retains OSTree setup or bootupd')
    kernels = list((root / 'kernel').glob('*/vmlinuz')) or list((root / 'usr/lib/modules').glob('*/vmlinuz'))
    if len(kernels) != 1:
        raise ValueError('Expected exactly one kernel payload')
    kernel = regular(root, str(kernels[0].relative_to(root)))
    initrd = regular(root, str(kernel.parent.relative_to(root)) + '/initramfs.img')
    release = kernel.parent.name
    if not re.fullmatch('[A-Za-z0-9._+-]+', release):
        raise ValueError('Unsupported kernel release')
    stub = regular(root, 'usr/lib/systemd/boot/efi/linuxx64.efi.stub')
    if not is_dakota:
        loader = regular(root, 'usr/lib/systemd/boot/efi/systemd-bootx64.efi')
        shim_candidates = sorted((root / 'usr/lib/efi/shim').glob('*/EFI/fedora/shimx64.efi'))
    signed_loader, signed_uki = work / 'systemd-bootx64.efi.signed', work / 'kernel.efi'
    files = []
    if not is_dakota:
        sign_efi(loader, signed_loader, key_data, certificate, args.epoch)
        files = [oci.File('usr/lib/systemd/boot/efi/systemd-bootx64.efi.signed', signed_loader),
                 oci.File('usr/lib/finite/efi/grubx64.efi', signed_loader)]
        files.append(oci.File('usr/share/finite/secure-boot/finite-boot.pem', certificate))
        payloads = {'grubx64.efi': oci.sha256(signed_loader)}
        if len(shim_candidates) == 1:
            for name in ('shimx64.efi', 'mmx64.efi'):
                path = regular(root, str((shim_candidates[0].parent / name).relative_to(root)))
                files.append(oci.File('usr/lib/finite/efi/' + name, path))
                payloads[name] = oci.sha256(path)
        files.append(oci.File('usr/lib/finite/efi/manifest.json', oci.encoded({
            'schema': 1, 'certificateDerSha256': certificate_hash, 'files': payloads})))
    if kernel.is_relative_to(root / 'usr/lib/modules'):
        for name, path in [('vmlinuz', kernel), ('initramfs.img', initrd)]:
            files.append(oci.File(f'kernel/{release}/{name}', path))
            files.append(oci.File(f'usr/lib/modules/{release}/.wh.{name}', b''))
    # Both lifecycle seals start from the same unmodified archive. The
    # marker becomes part of the imported, signed update root.
    if role:
        dakota.check_update_marker(root)
        if role == 'update':
            files.append(oci.File(dakota.UPDATE_MARKER, (args.revision + '\n').encode()))
    unsigned_root = work / 'bootable-root.oci.tar'
    with dakota.timing('canonical-layout'):
        parents = existing_parents(root, files)
        if direct:
            canonical = oci.append_layout(source, work / 'oci', files, existing_directories=parents)
            layout = canonical.transport
        else:
            oci.append(source, unsigned_root, files, existing_directories=parents)
            layout = oci.extract_layout(unsigned_root, work / 'layout-canonical-root')
    with dakota.timing('canonical-import'):
        digest = verification.import_root(bootc, layout, work / 'canonical-root',
                                          pin if args.dakota_importer_container else None)
    with release_canonical(work, direct=direct, keep=args.keep_work):
        cmdline = work / 'cmdline'
        cmdline.write_text(kernel_arguments(root, digest, profile=args.profile) + '\n')
        if is_dakota:
            # Leave the pinned initramfs in the composefs root for independent verification.
            branded = work / 'tmp/finite-initramfs.img'
            branded.write_bytes(dakota.branded_initrd(initrd, pin))
            initrd = branded
        unsigned_uki = work / 'unsigned.efi'
        run(['ukify', '--config=/dev/null', 'build', '--linux=' + str(kernel), '--initrd=' + str(initrd),
             '--stub=' + str(stub), '--uname=' + release, '--os-release=@' + str(regular(root, 'usr/lib/os-release')),
             '--cmdline=@' + str(cmdline), '--output=' + str(unsigned_uki)],
            env=dict(os.environ, SOURCE_DATE_EPOCH=str(args.epoch)))
        if is_dakota and not args.keep_work:
            branded.unlink()
        sign_efi(unsigned_uki, signed_uki, key_data, certificate, args.epoch)
        uki_files = [oci.File(f'boot/EFI/Linux/{release}.efi', signed_uki)]
        with dakota.timing('sealed-archive'):
            parents = existing_parents(root, uki_files)
            if direct:
                canonical.append(output, uki_files, existing_directories=parents)
                shutil.rmtree(work / 'oci')
            else:
                oci.append(unsigned_root, output, uki_files, existing_directories=parents)
    if not args.keep_work:
        # Only a paired base retains the unsigned tree across final validation.
        # Under pressure fall back to unpacking the source again for the update.
        if pair is None:
            remove_unpacked_tree(work / 'bundle')
        elif role == 'update' or not oci.can_overlap(work, free_gib=40):
            pair.release()
        if not direct:
            unsigned_root.unlink()
    # A fresh independent importer and unpack, not the signing work repository.
    (work / 'verification').mkdir(mode=0o700)
    verification.verify(argparse.Namespace(archive=output, certificate=certificate, profile=args.profile,
                         dakota_importer_container=args.dakota_importer_container, validation_only=args.validation_only,
                         certificate_sha256=certificate_hash, output=work / 'integrity.json',
                         temporary_root=work / 'verification', rootfs_only=direct, qa_image=role,
                         revision=args.revision))
    if oci.sha256(source) != source_hash:
        raise ValueError('Source archive changed while sealing')
    report = {'schema': 1, 'profile': args.profile, 'sourceRevision': args.revision,
              'sourceArchiveSha256': source_hash, 'archiveSha256': oci.sha256(output),
              'bootableRootDigest': digest, 'certificateDerSha256': certificate_hash,
              'kernelRelease': release, 'epoch': args.epoch, 'validationOnly': args.validation_only,
              'tools': str(tools), 'importerSha256': importer_sha,
              'integrity': json.loads((work / 'integrity.json').read_text())}
    if (report['integrity']['bootableRootDigest'] != digest
            or report['integrity']['archiveSha256'] != report['archiveSha256']):
        raise ValueError('Independently verified root or archive differs from the sealed image')
    with (work / 'sealed.json').open('x') as stream:
        json.dump(report, stream, indent=2)
        stream.write('\n')
    if not args.keep_work:
        for name in ('verification', 'tmp'):
            remove_unpacked_tree(work / name)
        if is_dakota:
            (work / 'dakota.pem').unlink()
        else:
            signed_loader.unlink()
        for name in ('unsigned.efi', 'kernel.efi', 'cmdline'):
            (work / name).unlink()
    print('Native archive sealed and independently verified; validationOnly=' + str(args.validation_only).lower(),
          flush=True)


def main():
    os.umask(0o077)
    # Strip the secret before any child process or image input is inspected.
    secret = os.environ.pop('FINITE_BOOT_SIGNING_KEY', '')
    p = argparse.ArgumentParser(description=__doc__)
    for name in ('source', 'output', 'work', 'tools'):
        p.add_argument('--' + name, type=Path, required=True)
    p.add_argument('--profile', required=True)
    p.add_argument('--dakota-importer-container', action='store_true',
                   help='run only the upstream digest-pinned Dakota importer in isolated Podman')
    p.add_argument('--revision', required=True)
    p.add_argument('--epoch', type=int, required=True)
    p.add_argument('--validation-only', action='store_true')
    qa = p.add_mutually_exclusive_group()
    qa.add_argument('--dakota-qa-image', choices=('base', 'update'),
                    help='require an unmarked source and add the revision marker only for the update')
    qa.add_argument('--dakota-qa-successor', nargs=2, type=Path, metavar=('WORK', 'OUTPUT'),
                    help='also seal and independently verify the marked successor from this same source')
    p.add_argument('--keep-work', action='store_true')
    p.add_argument('--validation-key', type=Path)
    p.add_argument('--validation-certificate', type=Path)
    args = p.parse_args()
    try:
        if args.dakota_qa_successor:
            seal_pair(args, secret)
        else:
            seal(args, secret)
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        p.exit(1, str(exc) + '\n')


if __name__ == '__main__':
    main()
