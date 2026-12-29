"""Recover the qualified Foundation export and Nix kit from a Finite ISO without mounting it."""
import hashlib
import os
from pathlib import Path
import resource
import stat
import struct
import subprocess
import tempfile
from uuid import UUID
import zlib

from dakota_release_candidate import MAX_KIT, MAX_PILOT, SHA, matches, require
from release_set import sha256

SECTOR = 512
CHUNK = 4 * 1024**2
ROOT_TYPE = UUID('4f68bce3-e8cd-4db1-96e7-fbcaf984b709').bytes_le
INSTALLER = Path('state/os/default/var/lib/finite-installer')
ARCHIVE = INSTALLER / 'foundation.export.gz'
KIT = INSTALLER / 'nix-provisioning.tar.gz'
# btrfs restore also has to match each directory it descends through.
ARCHIVE_FILTER = (r'^/(|state(|/os(|/default(|/var(|/lib(|/finite-installer'
                  r'(|/foundation[.]export[.]gz|/nix-provisioning[.]tar[.]gz)))))))$')


def seed_extent(block, size):
    # Dakota's files/live-iso/build.py uses systemd-repart with 512-byte
    # sectors and a GPT even on El Torito media. Bound all parsing to the
    # first chunk of the same stream we hash. GPT end sectors are inclusive.
    header = block[SECTOR:SECTOR + 92]
    require(len(header) == 92 and header[:8] == b'EFI PART', 'Missing primary GPT')
    length, checksum = struct.unpack_from('<II', header, 12)
    require(length == len(header) and zlib.crc32(header[:16] + bytes(4) + header[20:]) == checksum,
            'Invalid primary GPT header')
    first, last = struct.unpack_from('<QQ', header, 40)
    lba, count, width, checksum = struct.unpack_from('<QIII', header, 72)
    end = lba * SECTOR + count * width
    require(lba >= 2 and count and width == 128 and end <= len(block)
            and end <= first * SECTOR and first <= last < size // SECTOR, 'Invalid GPT bounds')
    entries = block[lba * SECTOR:end]
    require(zlib.crc32(entries) == checksum, 'Invalid GPT partition table')
    roots = [(start, stop, label) for kind, start, stop, label in struct.iter_unpack('<16s16xQQ8x72s', entries)
             if kind == ROOT_TYPE]
    require(len(roots) == 1, 'Expected one x86-64 root partition')
    start, stop, label = roots[0]
    require(label == 'dakota-live'.encode('utf-16-le').ljust(72, b'\0')
            and first <= start <= stop <= last, 'Invalid dakota-live partition')
    return start * SECTOR, (stop + 1) * SECTOR


def copy_seed(iso, publication, seed):
    size = publication['isoSize']
    require(type(size) is int and 0 < size <= MAX_PILOT and size % SECTOR == 0
            and matches(SHA, publication['isoSha256']), 'Invalid published ISO identity')
    digest = hashlib.sha256()
    require(stat.S_ISREG(iso.lstat().st_mode), 'Expected a regular Finite ISO file')
    with os.fdopen(os.open(iso, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as source:
        info = os.fstat(source.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_size == size, 'Expected the published regular ISO file')
        for offset in range(0, size, CHUNK):
            length = min(CHUNK, size - offset)
            block = source.read(length)
            require(len(block) == length, 'Truncated Finite ISO')
            digest.update(block)
            if offset == 0:
                start, end = seed_extent(block, size)
            if offset < end and offset + length > start:
                seed.write(block[max(start - offset, 0):end - offset])
        require(not source.read(1) and digest.hexdigest() == publication['isoSha256'],
                'Finite ISO differs from attested publication')


def limit_restore():
    soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
    if soft == resource.RLIM_INFINITY or soft > MAX_PILOT:
        resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_PILOT, hard))


def extract(iso: Path, publication: dict, media: dict, work: Path) -> tuple[Path, Path]:
    """Use the caller's private scratch space and already authenticated receipts."""
    require(os.geteuid() != 0, 'Extract the Finite ISO as an ordinary user')
    require(matches(SHA, media.get('foundationArchiveSha256')), 'Invalid Foundation archive digest')
    require(matches(SHA, media.get('nixPayloadSha256')), 'Invalid Nix provisioning kit digest')
    with tempfile.NamedTemporaryFile(dir=work, suffix='.btrfs') as seed:
        copy_seed(iso, publication, seed)
        seed.flush()
        # No mounts, symlinks, snapshots, permissions or extended attributes.
        dest = Path(tempfile.mkdtemp(dir=work, prefix='foundation-'))
        subprocess.run(['btrfs', 'restore', '--path-regex', ARCHIVE_FILTER, seed.name, str(dest)],
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, check=True, timeout=600,
                       preexec_fn=limit_restore)
    archive, kit = dest / ARCHIVE, dest / KIT
    for path, expected, limit in ((archive, media['foundationArchiveSha256'], MAX_PILOT),
                                  (kit, media['nixPayloadSha256'], MAX_KIT)):
        require(not path.is_symlink() and path.is_file() and 0 < path.stat().st_size <= limit
                and sha256(path) == expected, f'Restored {path.name} differs from qualified media')
    return archive, kit
