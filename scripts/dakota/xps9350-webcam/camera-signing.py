"""Sign one camera module per ISO, then bind its signer to the actual offline kit."""
import argparse
import hashlib
from pathlib import Path
import subprocess
import tarfile
import tempfile


MODULE = 'intel_cvs.ko'
CERT = 'finite-ipu7.der'
LIBRARY = 'libcamera.so.0.8'
MARKER = b'~Module signature appended~\n'
KIT = 'nix-provisioning/xps9350-webcam/'


def sign(module, sign_file, certificate):
    unsigned = module.read_bytes()
    if not unsigned.startswith(b'\x7fELF') or unsigned.endswith(MARKER):
        raise ValueError('Expected an unsigned kernel module')
    prefix = hashlib.sha256(unsigned).hexdigest()[:16]
    # Never use Finite's production boot key on qualification branches.
    # Keep the one-use private key outside every build and upload directory.
    with tempfile.TemporaryDirectory(dir='/dev/shm', prefix='finite-ipu7-') as tmp:
        key = Path(tmp) / 'key.pem'
        subprocess.run([
            'openssl', 'req', '-new', '-x509', '-newkey', 'rsa:3072', '-nodes', '-sha512',
            '-days', '3650', '-subj', f'/CN=Finite IPU7 camera {prefix}',
            '-addext', 'basicConstraints=critical,CA:FALSE',
            '-addext', 'keyUsage=critical,digitalSignature',
            '-addext', 'extendedKeyUsage=codeSigning,1.3.6.1.4.1.2312.16.1.2',
            '-keyout', key, '-outform', 'DER', '-out', certificate,
        ], check=True, stderr=subprocess.PIPE)
        subprocess.run([sign_file, 'sha512', key, certificate, module], check=True)
    verify(module.read_bytes(), certificate.read_bytes(), unsigned)


def verify(data, der, original=None):
    # Linux appends detached PKCS#7, struct module_signature and the magic.
    trailer = len(data) - len(MARKER) - 12
    if trailer <= 0 or not data.endswith(MARKER) or data[trailer:trailer+8] != bytes([0, 0, 2, 0, 0, 0, 0, 0]):
        raise ValueError('Invalid Linux PKCS#7 module trailer')
    size = int.from_bytes(data[trailer+8:trailer+12], 'big')
    if not 0 < size < trailer:
        raise ValueError('Invalid module signature length')
    content = data[:trailer-size]
    if original is not None and content != original:
        raise ValueError('Signing changed the driver')
    with tempfile.TemporaryDirectory() as tmp:
        cert = Path(tmp) / 'module.pem'
        module = Path(tmp) / 'unsigned.ko'
        module.write_bytes(content)
        subprocess.run(['openssl', 'x509', '-inform', 'DER', '-out', cert], input=der, check=True)
        # The explicit cert is the only signer. Chain trust is established
        # separately by the physical owner in MokManager.
        subprocess.run(['openssl', 'cms', '-verify', '-binary', '-inform', 'DER',
                        '-nointern', '-certfile', cert, '-noverify', '-content', module,
                        '-out', '/dev/null'], input=data[trailer-size:trailer], check=True, stderr=subprocess.PIPE)


def extract_certificate(archive, dest):
    # Read the authenticated payload without extracting arbitrary tar paths.
    limits = {CERT: 8192, MODULE: 16 << 20, LIBRARY: 64 << 20}
    found = {}
    with tarfile.open(archive, 'r|gz') as stream:
        for item in stream:
            name = item.name.removeprefix(KIT)
            if not item.name.startswith(KIT) or name not in limits:
                continue
            if not item.isfile() or not 0 < item.size <= limits[name] or name in found:
                raise ValueError(f'Unexpected webcam kit entry: {item.name}')
            found[name] = stream.extractfile(item).read()
    if found.keys() != limits.keys() or not found[LIBRARY].startswith(b'\x7fELF'):
        raise ValueError('Missing Finite webcam build outputs')
    verify(found[MODULE], found[CERT])
    dest.write_bytes(found[CERT])


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest='action', required=True)
    signer = commands.add_parser('sign')
    signer.add_argument('directory', type=Path)
    extract = commands.add_parser('extract')
    extract.add_argument('archive', type=Path)
    extract.add_argument('certificate', type=Path)
    args = parser.parse_args()
    if args.action == 'sign':
        sign(args.directory / MODULE, args.directory / 'sign-file', args.directory / CERT)
    else:
        extract_certificate(args.archive, args.certificate)
