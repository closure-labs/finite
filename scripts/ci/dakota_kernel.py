"""Read the kernel BTF used by the Dakota xps9350 module build."""
import hashlib
import os
from pathlib import Path
import resource
import struct
import subprocess
import tempfile
import zlib


def btf_sha256(kernel: Path) -> str:
    """Hash .BTF in the gzip-compressed x86-64 bzImage boot payload."""
    with tempfile.TemporaryDirectory(prefix='dakota-btf-') as work:
        elf = Path(work) / 'vmlinux'
        btf = Path(work) / 'kernel.btf'
        with kernel.open('rb') as image, elf.open('wb') as output:
            header = image.read(0x250)
            if (len(header) != 0x250 or header[0x1fe:0x200] != b'\x55\xaa'
                    or header[0x202:0x206] != b'HdrS' or struct.unpack_from('<H', header, 0x206)[0] < 0x208
                    or not header[0x211] & 1):
                raise ValueError('Expected an x86 bzImage with a kernel payload descriptor')
            offset, length = struct.unpack_from('<II', header, 0x248)
            start = ((header[0x1f1] or 4) + 1) * 512 + offset
            if not 0 < length <= 128 << 20 or start + length > os.fstat(image.fileno()).st_size:
                raise ValueError('Invalid bzImage payload extent')
            image.seek(start)
            inflater = zlib.decompressobj(wbits=16 + zlib.MAX_WBITS)
            while length:
                chunk = image.read(min(length, 16 * 1024))
                if not chunk:
                    raise ValueError('Truncated bzImage payload')
                length -= len(chunk)
                try:
                    decoded = inflater.decompress(chunk)
                except zlib.error as error:
                    raise ValueError('Expected a valid gzip kernel payload') from error
                if output.tell() + len(decoded) > 512 << 20 or inflater.unused_data:
                    raise ValueError('Oversized kernel or trailing data inside its gzip payload')
                output.write(decoded)
            if not inflater.eof:
                raise ValueError('Incomplete gzip kernel payload')

        with elf.open('rb') as vmlinux:
            header = vmlinux.read(20)
            if header[:7] != b'\x7fELF\x02\x01\x01' or header[16:20] != b'\x02\x00\x3e\x00':
                raise ValueError('Expected an x86-64 Linux kernel executable')

        def limit_objcopy():
            resource.setrlimit(resource.RLIMIT_FSIZE, (64 << 20, 64 << 20))
            resource.setrlimit(resource.RLIMIT_AS, (2 << 30, 2 << 30))

        subprocess.run(['objcopy', '-I', 'elf64-x86-64', '--dump-section', '.BTF=kernel.btf',
                        'vmlinux', os.devnull], cwd=work, check=True, timeout=60,
                       preexec_fn=limit_objcopy)
        if not btf.is_file() or not btf.stat().st_size:
            raise ValueError('Kernel has no nonempty .BTF section')
        with btf.open('rb') as data:
            return hashlib.file_digest(data, 'sha256').hexdigest()
