"""Transport two sealed stock OCIs without sending their shared blobs twice.

Only pack parses the already verified, uncompressed tar files. Restore treats
both inputs as bytes. The caller authenticates both full files before use.
"""
from contextlib import contextmanager
import os
from pathlib import Path
import re
import stat
import struct
import sys
import tarfile
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ci"))
from dakota_provider_evidence import MAX_PILOT

MAGIC = b"FSTOCK01"
HEADER = struct.Struct(">8sQQI")  # version, base bytes, update bytes, range count
RANGE = struct.Struct(">QQQ")     # update offset, base offset, length
MAX_RANGES = 4096                 # At most 96 KiB of fixed-width range records.


@contextmanager
def source(path):
    if path.parent.is_symlink():
        raise ValueError("Linked stock archive directory")
    with open(path, "rb", opener=lambda p, flags: os.open(p, flags | os.O_NOFOLLOW | os.O_NONBLOCK)) as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size <= MAX_PILOT:
            raise ValueError("Expected a bounded regular stock archive file")
        yield stream, info.st_size


@contextmanager
def output(path):
    with tempfile.NamedTemporaryFile(dir=path.parent) as stream:
        yield stream
        stream.flush()
        os.link(stream.name, path)  # Publish only a complete file, never overwrite.


def blobs(stream, size):
    result = {}
    with tarfile.open(fileobj=stream, mode="r:") as archive:
        for index, member in enumerate(archive):
            if (index >= MAX_RANGES or not member.isreg() or member.issparse()
                    or member.size < 0 or member.offset_data + member.size > size):
                raise ValueError("Invalid stock OCI member")
            if member.name in ("index.json", "oci-layout"):
                continue
            if not re.fullmatch(r"blobs/sha256/[0-9a-f]{64}", member.name) or member.name in result:
                raise ValueError("Invalid or duplicate stock OCI blob")
            result[member.name] = (member.offset_data, member.size)
    return result


def delta_size(base_size, update_size, ranges):
    # Ranges must be ordered in the update. Base members may appear in a
    # different order, but no source byte may be expanded more than once.
    for limit, spans in ((update_size, [(u, n) for u, _, n in ranges]),
                         (base_size, sorted((b, n) for _, b, n in ranges))):
        end = 0
        for start, length in spans:
            if not length or start < end or start + length > limit:
                raise ValueError("Invalid or overlapping stock archive ranges")
            end = start + length
    size = HEADER.size + RANGE.size * len(ranges) + update_size - sum(n for _, _, n in ranges)
    if size > MAX_PILOT:
        raise ValueError("Oversized stock archive delta")
    return size


def read(stream, size):
    data = stream.read(size)
    if len(data) != size:
        raise ValueError("Truncated stock archive")
    return data


def copy(stream, out, length):
    while length:
        chunk = read(stream, min(length, 1024**2))
        out.write(chunk)
        length -= len(chunk)


def pack(root):
    with source(root / "base.oci.tar") as (base, size), source(root / "update.oci.tar") as (update, total):
        try:
            known, incoming = blobs(base, size), blobs(update, total)
        except tarfile.TarError as error:
            raise ValueError("Invalid uncompressed stock OCI archive") from error
        ranges = [(offset, known[name][0], length) for name, (offset, length) in incoming.items()
                  if length and name in known and known[name][1] == length]
        delta_size(size, total, ranges)
        with output(root / "update.oci.delta") as delta:
            delta.write(HEADER.pack(MAGIC, size, total, len(ranges)))
            for span in ranges:
                delta.write(RANGE.pack(*span))
            update.seek(0)
            for offset, _, length in ranges:
                copy(update, delta, offset - update.tell())
                update.seek(offset + length)
            copy(update, delta, total - update.tell())


def restore(root):
    path = root / "update.oci.delta"
    with source(root / "base.oci.tar") as (base, size), source(path) as (delta, received):
        magic, expected, total, count = HEADER.unpack(read(delta, HEADER.size))
        if magic != MAGIC or expected != size or not 0 < total <= MAX_PILOT or count > MAX_RANGES:
            raise ValueError("Invalid stock archive delta header")
        ranges = [RANGE.unpack(read(delta, RANGE.size)) for _ in range(count)]
        if received != delta_size(size, total, ranges):
            raise ValueError("Stock archive delta length differs")
        with output(root / "update.oci.tar") as update:
            for offset, start, length in ranges:
                copy(delta, update, offset - update.tell())
                base.seek(start)
                copy(base, update, length)
            copy(delta, update, total - update.tell())
            if delta.read(1):
                raise ValueError("Unexpected trailing stock archive data")
    path.unlink()
