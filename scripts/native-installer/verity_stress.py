"""Look for lost writes in fs-verity files on the rehearsal's Btrfs root.

Three rehearsal runs failed while staging because blocks of one large
composefs object read back wrong after fs-verity was enabled. This writes
large files the way an object store does (an unnamed temporary file, verity
enabled, then linked), drops the page cache and reads them back. Each round
also writes a control file without verity and compares its hash.

Rounds vary how the data is written and whether memory is tight, because the
failing guest had 3 GiB and the fragmented extents pointed at writeback
during the write.
"""
import errno
import fcntl
import hashlib
import os
from pathlib import Path
import struct
import subprocess
import time

BLOCK = 4096
MIB = 1 << 20
# _IOW('f', 133, struct fsverity_enable_arg), a 128-byte argument.
FS_IOC_ENABLE_VERITY = 0x40806685
FS_VERITY_HASH_ALG_SHA512 = 2
DROP_CACHES = Path('/proc/sys/vm/drop_caches')
# An odd size leaves a partly filled page at the end of every write.
ODD_CHUNK = 1_000_003


def enable_argument():
    """Match composefs: SHA-512 over 4096-byte blocks, no salt or signature."""
    return struct.pack('<IIIIQIIQ11Q', 1, FS_VERITY_HASH_ALG_SHA512, BLOCK, 0, 0, 0, 0, 0, *([0] * 11))


def chunks(size, mode):
    """Sizes of the successive writes that make up one file."""
    step = size if mode == 'whole' else ODD_CHUNK
    return [min(step, size - offset) for offset in range(0, size, step)]


def available_bytes(meminfo=Path('/proc/meminfo')):
    line = next(line for line in meminfo.read_text().splitlines() if line.startswith('MemAvailable:'))
    return int(line.split()[1]) * 1024


def ballast_bytes(available, size, reserve):
    """Memory to pin so that little beyond the file being written stays free."""
    return max(0, available - size - reserve)


def write_file(directory, name, size, mode, *, verity):
    """Write random data and return its SHA-256. Mirrors a composefs object write."""
    digest = hashlib.sha256()
    writer = os.open(directory, os.O_TMPFILE | os.O_RDWR, 0o644)
    try:
        for length in chunks(size, mode):
            data = os.urandom(length)
            digest.update(data)
            view = memoryview(data)
            while view:
                view = view[os.write(writer, view):]
        reader = os.open(f'/proc/self/fd/{writer}', os.O_RDONLY)
    finally:
        os.close(writer)
    try:
        if verity:
            fcntl.ioctl(reader, FS_IOC_ENABLE_VERITY, enable_argument())
        else:
            os.fsync(reader)
        os.link(f'/proc/self/fd/{reader}', directory / name, follow_symlinks=True)
    finally:
        os.close(reader)
    return digest.hexdigest()


def read_back(path, expected):
    """Return the bad block numbers and whether the content hash still matches."""
    digest, bad, size = hashlib.sha256(), [], path.stat().st_size
    descriptor = os.open(path, os.O_RDONLY)
    try:
        for offset in range(0, size, MIB):
            try:
                digest.update(os.pread(descriptor, MIB, offset))
            except OSError as error:
                if error.errno != errno.EIO:
                    raise
                # Narrow the failed megabyte to its blocks.
                for block in range(offset, min(offset + MIB, size), BLOCK):
                    try:
                        os.pread(descriptor, BLOCK, block)
                    except OSError:
                        bad.append(block // BLOCK)
    finally:
        os.close(descriptor)
    return bad, not bad and digest.hexdigest() == expected


def one_round(directory, index, size, mode):
    """Write a verity file and a plain control, then read both from disk."""
    names = {'verity': f'verity-{index}', 'control': f'control-{index}'}
    expected = {kind: write_file(directory, name, size, mode, verity=kind == 'verity')
                for kind, name in names.items()}
    os.sync()
    DROP_CACHES.write_text('3\n')
    result = {'mode': mode}
    for kind, name in names.items():
        bad, intact = read_back(directory / name, expected[kind])
        result[kind] = {'intact': intact, 'badBlocks': len(bad), 'firstBad': bad[:12]}
        (directory / name).unlink()
    return result


def kernel_reports():
    output = subprocess.run(['dmesg', '--level=err,warn'], capture_output=True, text=True,
                            timeout=30, check=True).stdout
    return {line for line in output.splitlines() if 'FILE CORRUPTED' in line}


def run(directory, *, size=256 * MIB, rounds=6, reserve=640 * MIB, budget=1500):
    """Run every variant and summarise. Stops early when the time budget runs out."""
    before = kernel_reports()
    started, results, index = time.monotonic(), [], 0
    summary = {'sizeMiB': size // MIB, 'memAvailableMiB': available_bytes() // MIB, 'variants': {}}
    for pressure in ('none', 'tight'):
        ballast = None
        if pressure == 'tight':
            # A filled buffer, so the kernel cannot leave the pages unbacked.
            ballast = bytearray(b'\x01') * ballast_bytes(available_bytes(), size, reserve)
            summary['ballastMiB'] = len(ballast) // MIB
        for mode in ('whole', 'odd'):
            for _ in range(rounds):
                if time.monotonic() - started > budget:
                    break
                result = dict(one_round(directory, index, size, mode), pressure=pressure)
                results.append(result)
                index += 1
        del ballast
    for result in results:
        entry = summary['variants'].setdefault(f'{result["pressure"]}/{result["mode"]}',
                                               {'rounds': 0, 'verityCorrupt': 0, 'controlCorrupt': 0})
        entry['rounds'] += 1
        entry['verityCorrupt'] += not result['verity']['intact']
        entry['controlCorrupt'] += not result['control']['intact']
    summary['failures'] = [result for result in results
                           if not (result['verity']['intact'] and result['control']['intact'])][:8]
    summary['kernelCorruptionReportsBefore'] = len(before)
    summary['kernelCorruptionReports'] = len(kernel_reports() - before)
    summary['seconds'] = round(time.monotonic() - started)
    return summary
