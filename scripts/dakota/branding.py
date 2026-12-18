"""Finite identity shared by the live ISO, installed Type 1 deployments and UKIs."""
import argparse
import base64
import hashlib
import json
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[2]
ASSETS = ROOT / 'files/dakota/branding'
FIN = ROOT / 'files/system/usr/share/finite/finite-logo.png'
WATERMARK = 'usr/share/plymouth/themes/spinner/watermark.png'
# Both reviewed Dakota manifests put that single initramfs in layer 5.
INITRD_LAYER = 5


def checked(path, sha256):
    if path.is_symlink() or not path.is_file():
        raise ValueError('Expected a regular Finite artwork file')
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != sha256:
        raise ValueError('Review the README fin and its Plymouth copy together')
    return data


def watermark():
    # Pre-rendered once to keep the signed image independent of the host's PNG encoder.
    return checked(ASSETS / 'watermark.png', '5e464bec56fafdda8b3a688c96c0d5ccec00f83bad52c675ef60e8801964f133')


def root_files(selected):
    # Use the version from the actual image, which can predate the release tag.
    version = selected['osVersion']
    if not re.fullmatch(r'[0-9]{8}', version):
        raise ValueError('Expected the pinned Dakota OS version')
    identity = (ASSETS / 'os-release.in').read_bytes().replace(b'@VERSION@', version.encode('ascii'))
    logo = checked(FIN, '9c182f9a1c5786cff68c4e9382970c261748561fcf90fa9ae03bfedc6545b826')
    mark = watermark()
    # Dakota's login-screen setting uses an absolute SVG path. Keep the
    # existing GDM settings and use a self-contained, transparent mark.
    gdm = (b'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
           b'width="88" height="88" viewBox="0 0 88 88"><image width="88" height="88" '
           b'xlink:href="data:image/png;base64,' + base64.b64encode(mark) + b'"/></svg>\n')
    return {
        'usr/lib/os-release': identity,
        'usr/share/pixmaps/finite.png': logo,
        'usr/share/finite/branding/finite.png': logo,
        'usr/share/pixmaps/bluefin-gdm-wordmark.svg': gdm,
        'usr/share/pixmaps/bluefin-boot-logo.png': mark,
        WATERMARK: mark,
        'usr/share/plymouth/themes/spinner/silverblue-watermark.png': mark,
    }


def check_root(root, selected):
    root = Path(root).resolve(strict=True)
    for relative, expected in root_files(selected).items():
        path = root / relative
        if (path.resolve() != path or not path.is_file() or stat.S_IMODE(path.stat().st_mode) != 0o644
                or path.read_bytes() != expected):
            raise ValueError('Unexpected Finite image identity or artwork at ' + relative)


def _record(name, contents, mode):
    """One SVR4 newc record. Only regular root-owned data and the trailer."""
    filename = name.encode('ascii') + b'\0'
    fields = (1, mode, 0, 0, 1, 0, len(contents), 0, 0, 0, 0, len(filename), 0)
    header = b'070701' + ''.join(f'{n:08x}' for n in fields).encode('ascii') + filename
    return header + bytes(-len(header) % 4) + contents + bytes(-len(contents) % 4)


def append_watermark(data):
    """Preserve microcode and vendor zstd archive byte-for-byte. The kernel
    unpacks concatenated cpio archives in order, before Plymouth starts.
    """
    overlay = _record(WATERMARK, watermark(), stat.S_IFREG | 0o644) + _record('TRAILER!!!', b'', 0)
    return data + (bytes(-len(data) % 4) + overlay + bytes(-len(overlay) % 512))


def initrd_path(selected):
    # The original pins predate kernelRelease and both used the 7.3.8 kernel.
    release = selected.get('kernelRelease', '7.3.8')
    if not isinstance(release, str) or not re.fullmatch(r'[0-9][a-zA-Z0-9._+-]{0,63}', release):
        raise ValueError('Invalid pinned Dakota kernel release')
    return f'usr/lib/modules/{release}/initramfs.img'


def read_initrd(image, manifest, selected):
    path = initrd_path(selected)
    layer = manifest['layers'][INITRD_LAYER]
    digest = layer['digest']
    if (layer['mediaType'] != 'application/vnd.oci.image.layer.v1.tar+zstd'
            or not re.fullmatch(r'sha256:[a-f0-9]{64}', digest) or not 0 < layer['size'] <= 256 * 2**20):
        raise ValueError('Expected the reviewed Dakota initramfs layer')
    member = image.members['blobs/sha256/' + digest[7:]]
    if member.size != layer['size']:
        raise ValueError('Incorrect Dakota initramfs layer size')
    # Authenticate the entire compressed blob before parsing. Never restore
    # an input path, owner, link or device from this archive on the build host.
    with tempfile.TemporaryFile() as source:
        with image.archive.extractfile(member) as compressed:
            shutil.copyfileobj(compressed, source, 2**20)
        source.seek(0)
        if hashlib.file_digest(source, 'sha256').hexdigest() != digest[7:]:
            raise ValueError('Incorrect Dakota initramfs layer digest')
        source.seek(0)
        result = None
        with subprocess.Popen(['zstd', '-dc'], stdin=source, stdout=subprocess.PIPE) as proc:
            try:
                with tarfile.open(fileobj=proc.stdout, mode='r|', bufsize=2**20) as archive:
                    for entry in archive:
                        if entry.name.removeprefix('./') != path:
                            continue
                        if result is not None or not entry.isfile() or not 0 < entry.size <= 256 * 2**20:
                            raise ValueError('Unexpected Dakota initramfs member')
                        with archive.extractfile(entry) as stream:
                            result = stream.read()
                while proc.stdout.read(2**20):
                    pass
            finally:
                proc.stdout.close()
            if proc.wait() or not result:
                raise ValueError('Incomplete Dakota initramfs layer')
    return result


def branded_initrd(data, selected):
    if hashlib.sha256(data).hexdigest() != selected['vendorInitrdSha256']:
        raise ValueError('Unexpected vendor initramfs digest')
    result = append_watermark(data)
    if hashlib.sha256(result).hexdigest() != selected['nativeInitrdSha256']:
        raise ValueError('Unexpected Finite initramfs digest')
    return result


def image_files(image, vendor_manifest, selected):
    data = read_initrd(image, vendor_manifest, selected)
    return {**root_files(selected), initrd_path(selected): branded_initrd(data, selected)}


def stage(destination):
    destination.mkdir(mode=0o755)
    for relative, data in root_files(json.loads((ROOT / 'sources/dakota.json').read_bytes())).items():
        path = destination / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('xb') as stream:
            stream.write(data)
        path.chmod(0o644)


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('command', choices=('stage',))
    cli.add_argument('destination', type=Path)
    stage(cli.parse_args().destination)
