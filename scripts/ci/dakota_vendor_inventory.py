"""Authenticate the upstream BuildStream source graph for a qualified GNOME origin."""
import hashlib
import json
import resource
import subprocess
import tempfile

from dakota_release_transport import FINITE_IMAGE, PILOT_TAG, release_channel
from dakota_release_candidate import COMMIT, DIGEST, matches, object_json, require


VENDOR = 'ghcr.io/projectbluefin/dakota'
REPOSITORY = 'https://github.com/projectbluefin/dakota'
SIGNER = REPOSITORY + '/.github/workflows/publish.yml@refs/heads/testing'
ISSUER = 'https://token.actions.githubusercontent.com'
OCI = 'application/vnd.oci.image.manifest.v1+json'
SPDX = 'application/vnd.spdx+json'
MAX_MANIFEST = 1024**2
MAX_SBOM = 32 * 1024**2

# Several build stages use distinct versions of the same source. Never select
# a version by name alone or infer installation from these dependency edges.
COMPONENTS = {
    'linux': 'core/linux-fdsdk.bst',
    'gnome-shell': 'gnome-build-meta.bst:core/gnome-shell.bst',
    'gtk': 'gnome-build-meta.bst:sdk/gtk.bst',
    'flatpak': 'gnome-build-meta.bst:core-deps/flatpak.bst',
    'systemd': 'gnome-build-meta.bst:core-deps/systemd-base.bst',
    'bootc': 'gnomeos-deps/bootc.bst',
}


def read_oras(args, env, limit):
    # Never extract a registry-supplied filename or log registry responses.
    with tempfile.TemporaryFile() as output:
        subprocess.run(['oras', *args], stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.DEVNULL,
                       cwd=env['HOME'], env=env, check=True, timeout=180,
                       preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit)))
        output.seek(0)
        raw = output.read(limit + 1)
    require(0 < len(raw) <= limit, 'Missing or oversized Dakota OCI response')
    return raw


def descriptor(item, media_type, limit):
    require(isinstance(item, dict) and item.get('mediaType') == media_type
            and matches(DIGEST, item.get('digest')) and type(item.get('size')) is int
            and 0 < item['size'] <= limit and 'urls' not in item and 'data' not in item,
            'Invalid Dakota OCI descriptor')
    return item['digest'], item['size']


def fetch(kind, digest, size, env):
    raw = read_oras([kind, 'fetch', '--output', '-', VENDOR + '@' + digest], env, size)
    require(len(raw) == size and 'sha256:' + hashlib.sha256(raw).hexdigest() == digest,
            'Dakota OCI bytes differ from their descriptor')
    return raw


def summarize(document, revision):
    """Count BuildStream elements and their sources separately in the default image graph."""
    require(document.get('spdxVersion') == 'SPDX-2.3' and document.get('SPDXID') == 'SPDXRef-DOCUMENT'
            and document.get('name') == 'dakota'
            and document.get('documentNamespace') == REPOSITORY + '/sbom/' + revision
            and isinstance(document.get('creationInfo'), dict)
            and document['creationInfo'].get('creators') == ['Tool: buildstream-sbom', 'Organization: projectbluefin'],
            'Unexpected Dakota BuildStream SPDX identity')
    packages, edges = document.get('packages'), document.get('relationships')
    require(isinstance(packages, list) and 0 < len(packages) <= 50000
            and isinstance(edges, list) and 0 < len(edges) <= 100000, 'Invalid Dakota SPDX graph size')
    elements, sources, versions = {}, {}, {}
    for item in packages:
        require(isinstance(item, dict), 'Invalid Dakota SPDX package')
        key, name, refs = item.get('SPDXID'), item.get('name'), item.get('externalRefs')
        require(matches(r'SPDXRef-[A-Za-z0-9.-]{1,256}', key) and key != 'SPDXRef-DOCUMENT'
                and key not in elements and key not in sources and isinstance(name, str) and name.strip()
                and isinstance(refs, list) and len(refs) == 1 and isinstance(refs[0], dict)
                and refs[0].get('referenceCategory') == 'OTHER' and refs[0].get('referenceType') == 'bst-element',
                'Invalid or duplicate Dakota package identity')
        locator = refs[0].get('referenceLocator')
        require(isinstance(locator, str) and locator.endswith('.bst'), 'Missing BuildStream element')
        if 'versionInfo' not in item:
            elements[key] = locator
            continue
        sources[key] = locator
        version = item['versionInfo']
        require(isinstance(version, str) and version.strip(), 'Missing BuildStream source version')
        if COMPONENTS.get(name) == locator:
            require(name not in versions and matches(r'[A-Za-z0-9][A-Za-z0-9.+_~-]{0,127}', version),
                    'Ambiguous or invalid Dakota source version')
            versions[name] = version

    root = 'SPDXRef-oci-bluefin.bst'
    require(elements.get(root) == 'oci/bluefin.bst' and sources, 'Missing default Dakota image or sources')
    graph = {key: set() for key in elements}
    described = False
    for edge in edges:
        require(isinstance(edge, dict), 'Invalid Dakota SPDX relationship')
        left, right, kind = edge.get('spdxElementId'), edge.get('relatedSpdxElement'), edge.get('relationshipType')
        if kind == 'DESCRIBES':
            require(not described and left == 'SPDXRef-DOCUMENT' and right == root,
                    'Dakota SPDX describes a different image')
            described = True
            continue
        require(isinstance(left, str) and left in elements and isinstance(right, str)
                and ((kind == 'GENERATED_FROM' and sources.get(right) == elements[left])
                     or (kind == 'DEPENDS_ON' and right in elements)), 'Invalid Dakota dependency edge')
        graph[left].add(right)
    seen, pending = {root}, [root]
    while pending:
        for child in graph.get(pending.pop(), ()):
            if child not in seen:
                seen.add(child)
                pending.append(child)
    require(described and len(seen) == len(packages), 'Incomplete Dakota BuildStream graph')
    return {'packages': len(packages), 'elements': len(elements), 'sources': len(sources), 'versions': versions}


def verify(pin, public, output, publication):
    """Discover by subject, authenticate by immutable digest, and retain only verified evidence."""
    require(pin.get('image') == VENDOR and pin.get('repository') == REPOSITORY
            and pin.get('certificateIdentity') == SIGNER and pin.get('issuer') == ISSUER
            and matches(COMMIT, pin.get('revision')) and matches(DIGEST, pin.get('digest')),
            'Invalid qualified Dakota vendor identity')
    require(matches(DIGEST, pin.get('nativeDigest')) and publication.get('baseManifest') == pin['nativeDigest']
            and publication.get('baseRelease') == pin.get('release') and matches(COMMIT, publication.get('qualificationMerge'))
            and ((publication.get('schema') != 3 and matches(PILOT_TAG, publication.get('tag')))
                 or (publication.get('schema') == 3 and publication.get('channel') in ('stable', 'rc')
                     and publication['channel'] == release_channel(publication.get('tag'))
                     and publication.get('nativeImage') == pin.get('nativeImage') == FINITE_IMAGE)),
            'Invalid GNOME publication for the Dakota inventory')
    env = {key: public[key] for key in ('HOME', 'PATH', 'DOCKER_CONFIG', 'REGISTRY_AUTH_FILE',
                                        'SSL_CERT_FILE', 'NIX_SSL_CERT_FILE') if key in public}
    image = VENDOR + '@' + pin['digest']
    listing = object_json(read_oras(['discover', '--format', 'json', '--depth', '1',
                                    '--artifact-type', SPDX, image], env, MAX_MANIFEST))
    subject = descriptor(listing, OCI, MAX_MANIFEST)
    refs = listing.get('referrers')
    require(subject[0] == pin['digest'] and isinstance(refs, list) and len(refs) == 1
            and isinstance(refs[0], dict) and refs[0].get('artifactType') == SPDX,
            'Expected one direct SPDX referrer on the qualified Dakota digest')
    digest, size = descriptor(refs[0], OCI, MAX_MANIFEST)
    # Dakota signs the attachment manifest itself using a Sigstore bundle.
    # This differs from its legacy image signature and its SLSA attestation.
    subprocess.run(['cosign', 'verify', '--certificate-identity', SIGNER, '--certificate-oidc-issuer', ISSUER,
                    VENDOR + '@' + digest], cwd=env['HOME'], env=env, stdin=subprocess.DEVNULL,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=180, check=True)
    manifest = object_json(fetch('manifest', digest, size, env))
    layers = manifest.get('layers')
    require(type(manifest.get('schemaVersion')) is int and manifest['schemaVersion'] == 2
            and manifest.get('mediaType') == OCI and manifest.get('artifactType') == SPDX
            and descriptor(manifest.get('subject'), OCI, MAX_MANIFEST) == subject
            and isinstance(layers, list) and len(layers) == 1, 'Signed SPDX attachment has the wrong subject or layout')
    blob, size = descriptor(layers[0], SPDX, MAX_SBOM)
    raw = fetch('blob', blob, size, env)
    summary = summarize(object_json(raw), pin['revision'])
    receipt = {'schema': 1, 'image': image, 'revision': pin['revision'], 'manifestDigest': digest,
               'release': publication['tag'], 'qualificationMerge': publication['qualificationMerge'],
               'nativeDigest': pin['nativeDigest'],
               'sha256': blob.removeprefix('sha256:'), 'scope': 'buildstream-dependencies',
               'authorizesPublication': False, **summary}
    with (output / 'vendor.spdx.json').open('xb') as stream:
        stream.write(raw)
    with (output / 'vendor-inventory.json').open('x', encoding='utf-8') as stream:
        json.dump(receipt, stream, indent=2)
        stream.write('\n')
    return receipt
