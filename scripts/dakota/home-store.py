"""Bound the desktop guest's Nix evidence and validate the same graph on both ends."""
import base64
import json
import re
import sys

MAX_BYTES = 16 * 1024**2
# ASCII JSON strings can double in size when escaped inside a 64 KiB record.
CHUNK = 24 * 1024


def decode_store(raw):
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError
        return result

    try:
        return json.loads(raw, object_pairs_hook=unique)
    except (ValueError, RecursionError):
        raise ValueError('Invalid installed Nix metadata') from None


def validate_home_store(store, generation):
    """Require a closed, fully reachable graph of NAR identities for the active generation."""
    prefix = r'/nix/store/[0-9abcdfghijklmnpqrsvwxyz]{32}-'
    if (not isinstance(generation, str) or not re.fullmatch(prefix + 'home-manager-generation', generation)
            or not isinstance(store, dict) or not 2 <= len(store) <= 16384 or generation not in store):
        raise ValueError('Invalid installed Home Manager closure identity')
    for path, item in store.items():
        if (not isinstance(path, str) or not re.fullmatch(prefix + r'[A-Za-z0-9+._?=-]{1,211}', path)
                or path[44:] in ('.', '..') or path[44:].startswith(('.-', '..-'))
                or not isinstance(item, dict) or item.keys() != {'narHash', 'narSize', 'references'}):
            raise ValueError('Invalid installed Nix store entry')
        digest, size, refs = item['narHash'], item['narSize'], item['references']
        if (not isinstance(digest, str) or not re.fullmatch(r'sha256-[A-Za-z0-9+/]{43}=', digest)
                or base64.b64encode(base64.b64decode(digest[7:], validate=True)).decode() != digest[7:]
                or type(size) is not int or not 0 < size < 2**53):
            raise ValueError('Invalid installed NAR hash or size')
        if (not isinstance(refs, list) or len(refs) > len(store)
                or not all(isinstance(ref, str) and ref in store for ref in refs) or refs != sorted(set(refs))):
            raise ValueError('Invalid installed Nix references')
    seen, pending = set(), [generation]
    while pending:
        path = pending.pop()
        if path not in seen:
            seen.add(path)
            pending.extend(store[path]['references'])
    if len(seen) != len(store):
        raise ValueError('Unreachable installed Nix store entry')
    return sorted(store)


def emit(generation):
    """Only the observer can write to the evidence port. Drop all other path-info fields."""
    raw = sys.stdin.buffer.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError('Oversized path-info output')
    store = decode_store(raw)
    if not isinstance(store, dict) or not 2 <= len(store) <= 16384:
        raise ValueError('Invalid installed Home Manager inventory')
    for path, item in store.items():
        if not isinstance(item, dict) or not isinstance(item.get('references'), list):
            raise ValueError('Incomplete Nix registration')
        store[path] = dict(narHash=item['narHash'], narSize=item['narSize'], references=sorted(item['references']))
    validate_home_store(store, generation)
    data = json.dumps(store, separators=(',', ':'))
    if len(data) > MAX_BYTES:
        raise ValueError('Oversized Nix metadata')
    for offset in range(0, len(data), CHUNK):
        page = dict(generation=generation, size=len(data), offset=offset, data=data[offset:offset + CHUNK])
        print(json.dumps(dict(marker='FINITE_DAKOTA_HOME_CLOSURE', value=page)))


def home_closure(guest):
    """Reassemble a bounded projection of the installed generation without logging guest data."""
    chunks = []
    generation = size = None
    offset = 0
    while size is None or offset < size:
        page = guest.record("FINITE_DAKOTA_HOME_CLOSURE")
        if size is None:
            generation, size = page.get("generation"), page.get("size")
            if (not isinstance(generation, str) or not re.fullmatch(
                    r"/nix/store/[0-9abcdfghijklmnpqrsvwxyz]{32}-home-manager-generation", generation)
                    or type(size) is not int or not 0 < size <= MAX_BYTES):
                raise ValueError("Invalid installed Home Manager closure identity")
        data = page.get("data")
        if (page.keys() != {"generation", "size", "offset", "data"} or page["generation"] != generation
                or type(page["size"]) is not int or page["size"] != size
                or type(page["offset"]) is not int or page["offset"] != offset
                or not isinstance(data, str) or not data.isascii() or len(data) != min(CHUNK, size - offset)):
            raise ValueError("Inconsistent installed Home Manager closure page")
        chunks.append(data)
        offset += len(data)

    store = decode_store("".join(chunks))
    paths = validate_home_store(store, generation)
    return {"generation": generation, "pathCount": len(paths), "paths": paths, "store": store}


if __name__ == '__main__':
    emit(sys.argv[1])
