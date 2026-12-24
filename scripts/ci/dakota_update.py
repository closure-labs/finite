"""Derive a complete Finite GNOME proposal from a freshly authenticated Dakota image."""
import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import tempfile

import dakota_kernel
import dakota_upstream as upstream

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/dakota'))
import branding
import native_layer
import vendor_oci as oci

SOURCE = 'sources/dakota.json'
VERIFIER = 'sources/dakota-uki-verifier.json'
CONTAINER = 'experiments/dakota-foundation/native/Containerfile'
CERT = 'usr/lib/dakota/secure-boot/dakota-secure-boot.der'
AUTOSIGNER = 'B8868C80BA62A1FFFAF5FDA9632D3A06589DA6B1'
UPDATER = 'closure-labs/finite/.github/workflows/update-bluefin.yml@refs/heads/main'


class PinReviewRequired(ValueError):
    """A signed candidate differs from a trust pin. Never authorize a write."""
    def __init__(self, component, expected, measured):
        super().__init__('Review the changed Dakota ' + component + ' before repinning it')
        self.component, self.expected, self.measured = component, expected, measured

    def report(self, candidate):
        if not (os.environ.get('GITHUB_OUTPUT') and os.environ.get('RUNNER_TEMP')):
            return
        report = dict(candidate=candidate, component=self.component, pinnedSha256=self.expected,
                      measuredSha256=self.measured, authorizesUpdate=False)
        with (Path(os.environ['RUNNER_TEMP']) / 'dakota-review.json').open('x') as out:
            json.dump(report, out, indent=2)
        with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
            print('review_required=true', file=output)
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as summary:
            print(f"### Review required for Dakota {self.component}\n\n"
                  f"Signed image `{upstream.IMAGE}@{candidate['digest']}` at `{candidate['revision']}`\n\n"
                  f"Pinned SHA-256 `{self.expected}`\n\nMeasured SHA-256 `{self.measured}`\n\n"
                  "No pins changed. Follow the [review procedure]"
                  "(https://github.com/closure-labs/finite/blob/main/docs/dakota-importer-review.md).", file=summary)


def reviewed_importer(candidate):
    digest = os.environ.get('DAKOTA_REVIEWED_IMAGE', '')
    binary = os.environ.get('DAKOTA_REVIEWED_BOOTC', '')
    version = os.environ.get('DAKOTA_REVIEWED_VERSION', '')
    if not (digest or binary or version):
        return None
    if (os.environ.get('GITHUB_EVENT_NAME') != 'workflow_dispatch'
            or os.environ.get('GITHUB_WORKFLOW_REF') != UPDATER
            or os.environ.get('GITHUB_REF') != 'refs/heads/main'
            or os.environ.get('GITHUB_REF_PROTECTED') != 'true'
            or digest != candidate['digest'] or not re.fullmatch(r'sha256:[0-9a-f]{64}', digest)
            or not re.fullmatch(r'[0-9a-f]{64}', binary)
            or not re.fullmatch(r'bootc [0-9]+\.[0-9]+\.[0-9]+', version)):
        raise ValueError('Expected an exact reviewed Dakota digest, bootc SHA-256 and version on protected main')
    return {'bootcSha256': binary, 'bootcVersion': version}


def check_importer(rootfs, reviewed, measured):
    if measured != reviewed['bootcSha256']:
        raise ValueError('Reviewed bootc hash differs from the signed image')
    # Only execute explicitly selected bytes. The rootless container gets the
    # unpacked vendor tree, no workspace mounts, host proxy or network.
    result = subprocess.run([
        'podman', 'run', '--rm', '--network=none', '--http-proxy=false',
        '--cap-drop=all', '--read-only', '--security-opt=no-new-privileges',
        '--rootfs', str(rootfs), '/usr/bin/bootc', '--version',
    ], stdin=subprocess.DEVNULL, capture_output=True, timeout=60,
        env={name: os.environ[name] for name in ('HOME', 'PATH', 'XDG_RUNTIME_DIR', 'USER') if name in os.environ})
    if result.returncode or result.stdout.strip() != reviewed['bootcVersion'].encode():
        raise ValueError('Isolated Dakota bootc version check failed')


def kernel_source(release):
    """Read the kernel.org signed checksum list without running downloaded code."""
    version = release.removesuffix('.0')
    major = release.split('.')[0]
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        for name, url in (
            ('key', f'https://git.kernel.org/pub/scm/docs/kernel/pgpkeys.git/plain/keys/{AUTOSIGNER[-16:]}.asc'),
            ('sums', f'https://cdn.kernel.org/pub/linux/kernel/v{major}.x/sha256sums.asc'),
        ):
            subprocess.run(['curl', '-qfsSL', '--proto', '=https', '--retry', '2', '--max-time', '30',
                            '--max-filesize', '4194304', '-o', work / name, url], check=True, timeout=120)
        keyring = work / 'autosigner.gpg'
        subprocess.run(['gpg', '--no-options', '--homedir', tmp, '--batch', '--dearmor',
                        '--output', keyring, work / 'key'], check=True, timeout=15)
        status = subprocess.check_output(['gpg', '--no-options', '--homedir', tmp, '--batch', '--no-autostart',
                                          '--no-default-keyring', '--keyring', keyring, '--status-fd=1',
                                          '--output', work / 'checked', '--decrypt', work / 'sums'],
                                         text=True, timeout=15)
        if not re.search(r'^\[GNUPG:\] VALIDSIG ' + AUTOSIGNER + ' ', status, re.M):
            raise ValueError('Unexpected kernel.org checksum signer')
        digest, = re.findall(r'^([a-f0-9]{64})  ' + re.escape(f'linux-{version}.tar.xz') + '$',
                             (work / 'checked').read_text(), re.M)
        return digest


def contained(root, relative):
    path = root / relative
    if path.resolve() != path or not path.is_file():
        raise ValueError('Expected a regular Dakota input at ' + relative)
    return path


def refresh(pin, lock, candidate, image, rootfs, *, reviewed=None):
    """Hash the merged root, then reconstruct the signed-source delta from its archive."""
    if (lock['sourceDigest'] != pin['digest'] or lock['sourceImage'] != pin['image']
            or lock['sourceRevision'] != pin['revision'] or candidate['release'] <= pin['release']
            or candidate['digest'] in (pin['digest'], pin['update']['digest'])
            or image.index['manifests'][0]['digest'] != candidate['digest']):
        raise ValueError('Stale or inconsistent Dakota proposal inputs')
    kernel, = (rootfs / 'usr/lib/modules').glob('*/vmlinuz')
    release = kernel.parent.name
    if not re.fullmatch(r'[1-9][0-9]*\.[0-9]+\.[0-9]+', release):
        raise ValueError('Expected a stable Dakota kernel release')
    directory = f'usr/lib/modules/{release}/'
    previous = f"usr/lib/modules/{lock['kernelRelease']}/"
    files = {path.replace(previous, directory): oci.sha256(contained(rootfs, path.replace(previous, directory)))
             for path in lock['bootFiles']}
    if files[CERT] != pin['bootCertificateDerSha256']:
        raise PinReviewRequired('Secure Boot certificate', pin['bootCertificateDerSha256'], files[CERT])
    measured = oci.sha256(contained(rootfs, 'usr/bin/bootc'))
    if reviewed:
        if measured == lock['bootcSha256']:
            raise ValueError('The Dakota importer has not changed')
        check_importer(rootfs, reviewed, measured)
        lock = {**lock, **reviewed}
    elif measured != lock['bootcSha256']:
        raise PinReviewRequired('bootc importer', lock['bootcSha256'], measured)
    identity = contained(rootfs, 'usr/lib/os-release').read_text()
    if not re.search(r'^VERSION_ID="?' + re.escape(candidate['osVersion']) + '"?$', identity, re.M):
        raise ValueError('Dakota OS version differs from the signed image label')

    # Preserve the complete previous derivative as the offline switch target.
    fields = ('release', 'digest', 'revision', 'workflowRevision', 'osVersion',
              'nativeDigest', 'vendorInitrdSha256', 'nativeInitrdSha256')
    rollback = {key: pin[key] for key in fields if key in pin}
    rollback['kernelRelease'] = lock['kernelRelease']
    selected = {**pin, **candidate, 'kernelRelease': release, 'update': rollback,
                'installerRevision': candidate['revision']}
    path = branding.initrd_path(selected)
    vendor = branding.read_initrd(image, image.manifest, selected)
    if hashlib.sha256(vendor).hexdigest() != files[path]:
        raise ValueError('An image layer overrides the Dakota initrd')
    branded = branding.append_watermark(vendor)
    selected['vendorInitrdSha256'] = files[path]
    selected['nativeInitrdSha256'] = hashlib.sha256(branded).hexdigest()
    selected['nativeDigest'] = native_layer.derive(
        image.manifest, image.config, candidate['digest'], {**branding.root_files(selected), path: branded})[0]
    del vendor, branded
    # Use the qualification verifier on the proposed pins before writing any file.
    native_layer.source_and_delta(image, selected, 'base', derived=False)

    xps = {'configSha256': oci.sha256(contained(rootfs, directory + 'config')),
           'bridgeSha256': oci.sha256(contained(rootfs, directory + 'kernel/drivers/media/pci/intel/ipu-bridge.ko.zst')),
           'btfSha256': dakota_kernel.btf_sha256(kernel),
           'kernelSourceSha256': kernel_source(release)}
    return selected, {**lock, 'sourceDigest': candidate['digest'], 'sourceRevision': candidate['revision'],
                      'kernelRelease': release, 'bootFiles': files, 'xps9350': xps}


def prepare(root, candidate, archive, work, *, reviewed=None):
    pin = json.loads((root / SOURCE).read_text())
    lock = json.loads((root / VERIFIER).read_text())
    container = (root / CONTAINER).read_text()
    before = f"FROM {upstream.IMAGE}@{pin['digest']}\n"
    if not container.startswith(before):
        raise ValueError('Native Containerfile differs from the reviewed Dakota base')
    with closing(oci.Image(archive)) as image:
        if image.index['manifests'][0]['digest'] != candidate['digest']:
            raise ValueError('Registry archive differs from the signed Dakota candidate')
        oci.extract_layout(archive, work / 'oci')
        # Raw unpack avoids an unneeded second filesystem inventory for repacking.
        subprocess.run(['umoci', 'raw', 'unpack', '--rootless', '--image', str(work / 'oci') + ':candidate',
                        work / 'rootfs'], check=True, timeout=1200, env={**os.environ, 'GOMEMLIMIT': '512MiB'})
        updated, verifier = refresh(pin, lock, candidate, image, work / 'rootfs', reviewed=reviewed)
    (root / SOURCE).write_text(json.dumps(updated, indent=2) + '\n')
    (root / VERIFIER).write_text(json.dumps(verifier, indent=2) + '\n')
    (root / CONTAINER).write_text(f"FROM {upstream.IMAGE}@{candidate['digest']}\n" + container[len(before):])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive', type=Path, help='reuse a downloaded OCI archive after verifying its digest')
    args = parser.parse_args()
    inspect = runpy.run_path(str(ROOT / 'scripts/ci/bluefin-upstream.py'))['inspect']
    report = upstream.observe(ROOT, inspect)
    candidate = report['candidate']
    if not report['changed'] or candidate != json.loads(os.environ.get('DAKOTA_CANDIDATE', json.dumps(candidate))):
        raise ValueError('Dakota stable changed after discovery or is already pinned')
    reviewed = reviewed_importer(candidate)
    with tempfile.TemporaryDirectory(prefix='dakota-proposal-') as tmp:
        work = Path(tmp).resolve()
        archive = args.archive or work / 'vendor.oci.tar'
        if not args.archive:
            subprocess.run(['skopeo', '--tmpdir', work, 'copy', '--retry-times', '2', '--preserve-digests',
                            f"docker://{upstream.IMAGE}@{candidate['digest']}",
                            f'oci-archive:{archive}:candidate'], check=True, timeout=1200)
        try:
            prepare(ROOT, candidate, archive, work, reviewed=reviewed)
        except PinReviewRequired as error:
            error.report(candidate)
            raise


if __name__ == '__main__':
    main()
