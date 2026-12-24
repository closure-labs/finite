"""Publish the bootc origin only for an exact, merged, qualified Dakota ISO."""
import argparse
import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

import dakota_release_candidate as qualification
from dakota_release_candidate import REPOSITORY, ROOT, require
from release_set import GitHubClient

sys.path.insert(0, str(ROOT / 'scripts/dakota'))
import native_layer
import vendor_oci

WORKFLOW = f'{REPOSITORY}/.github/workflows/dakota-native-origin.yml@refs/heads/main'
IMAGE = 'ghcr.io/closure-labs/finite-gnome'
FINITE_IMAGE = 'ghcr.io/closure-labs/finite'
ISSUER = 'https://token.actions.githubusercontent.com'


def protected_revision():
    revision = os.environ.get('GITHUB_SHA', '')
    required = {
        'GITHUB_ACTIONS': 'true', 'GITHUB_REPOSITORY': REPOSITORY,
        'GITHUB_REF': 'refs/heads/main', 'GITHUB_REF_PROTECTED': 'true',
        'GITHUB_EVENT_NAME': 'workflow_dispatch', 'GITHUB_WORKFLOW_REF': WORKFLOW,
    }
    require(all(os.environ.get(key) == value for key, value in required.items())
            and qualification.matches(qualification.COMMIT, revision)
            and subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True, timeout=15).strip() == revision,
            'Native Dakota promotion requires its exact protected main checkout and workflow dispatch')
    return revision


def check_pin(pin):
    require(pin.get('nativeImage') in (IMAGE, FINITE_IMAGE)
            and all(qualification.matches(qualification.DIGEST, pin.get(key)) for key in ('nativeDigest', 'digest'))
            and pin['nativeDigest'] != pin['digest'], 'Expected the reviewed Finite GNOME native image pin')


def isolated_environment(directory):
    # No inherited registry credentials, tokens, Docker helpers or Cosign configuration.
    directory.mkdir(mode=0o700)
    (directory / 'config.json').write_bytes(b'{"auths":{}}')
    return {**{key: os.environ[key] for key in ('PATH', 'SSL_CERT_FILE', 'NIX_SSL_CERT_FILE') if key in os.environ},
            'HOME': str(directory), 'DOCKER_CONFIG': str(directory), 'REGISTRY_AUTH_FILE': str(directory / 'config.json')}


def command(args, environment, *, timeout=300, data=None, check=True):
    # Never send registry responses, redirect URLs or authentication data to CI logs.
    result = subprocess.run(args, env=environment, cwd=ROOT, input=data, capture_output=True, timeout=timeout)
    if check and result.returncode:
        raise ValueError(f'{args[0]} {args[1]} failed during native Dakota promotion')
    return result


def signed_reference(pin, ids):
    check_pin(pin)
    run, attempt, pr = ids
    return (f"{pin['nativeImage']}@{pin['nativeDigest']}",
            ['-a', f'qualification={run}/{attempt}/{pr}', '-a', f"vendor={pin['digest']}"])


def signature_matches(pin, ids, public):
    reference, annotations = signed_reference(pin, ids)
    result = command(['cosign', 'verify', '--certificate-identity', 'https://github.com/' + WORKFLOW,
                      '--certificate-oidc-issuer', ISSUER, *annotations, reference], public, check=False)
    return result.returncode == 0


def verify_public_manifest(tag, digest, public, *, image=IMAGE):
    require(image in (IMAGE, FINITE_IMAGE) and qualification.matches(qualification.DIGEST, digest)
            and tag in ('stable', 'candidate-' + digest[7:]), 'Unrecognized Finite manifest reference')
    result = command(['skopeo', 'inspect', '--no-creds', '--raw', 'docker://' + image + ':' + tag], public, check=False)
    require(result.returncode == 0, 'Native image unavailable anonymously. Check GHCR package visibility and retry.')
    require('sha256:' + hashlib.sha256(result.stdout).hexdigest() == digest,
            'Published native Dakota manifest differs from the qualified pin')


def verify_candidate(pin, ids, public):
    check_pin(pin)
    require(pin['nativeImage'] == FINITE_IMAGE, 'Candidate must target the Finite registry')
    digest = pin['nativeDigest']
    verify_public_manifest('candidate-' + digest[7:], digest, public, image=FINITE_IMAGE)
    require(signature_matches(pin, ids, public), 'Candidate qualification signature is missing')


def verify_origin(pin, ids, public):
    check_pin(pin)
    verify_public_manifest('stable', pin['nativeDigest'], public, image=pin['nativeImage'])
    require(signature_matches(pin, ids, public), 'Missing protected signature for this exact native Dakota qualification')


def promote(client, ids, revision, pin, work, public):
    check_pin(pin)
    image = pin['nativeImage']

    def recheck():
        _, pins, *_ = qualification.verify_producer(client, *ids, revision)
        require(pins['dakota.json'] == pin, 'Native Dakota source changed since qualification')

    recheck()
    # No build artifacts cross the job boundary. Reconstruct the small mount
    # layer from protected main on top of a Cosign and SLSA verified source.
    vendor, native = work / 'vendor.tar', work / 'native.tar'
    command(['bash', 'scripts/dakota/upstream.sh', 'base', '--archive', str(vendor)], public, timeout=1500)
    native_layer.build(vendor, native, pin, 'base')
    vendor.unlink()
    digest = pin['nativeDigest']
    require(native_layer.verify(native, pin, 'base') == digest, 'Native archive differs from qualification')

    # Convert only the outer transport without attempting root ownership
    # restoration in skopeo's oci-archive extractor on an unprivileged runner.
    layout = vendor_oci.extract_layout(native, work / 'layout')
    native.unlink()
    private = isolated_environment(work / 'registry')
    command(['skopeo', 'login', '--authfile', private['REGISTRY_AUTH_FILE'], '--username', os.environ['GITHUB_ACTOR'],
             '--password-stdin', 'ghcr.io'], private, data=os.environ['GH_TOKEN'].encode())
    copy = ['skopeo', 'copy', '--preserve-digests', '--retry-times', '2']
    candidate = 'candidate-' + digest.removeprefix('sha256:')
    command([*copy, layout, 'docker://' + image + ':' + candidate],
            private, timeout=1500)
    verify_public_manifest(candidate, digest, public, image=image)
    reference, annotations = signed_reference(pin, ids)
    if not signature_matches(pin, ids, public):
        # Only signing needs the GitHub OIDC request credential.
        signing = {**private, **{key: os.environ[key] for key in (
            'GITHUB_ACTIONS', 'ACTIONS_ID_TOKEN_REQUEST_URL', 'ACTIONS_ID_TOKEN_REQUEST_TOKEN')}}
        command(['cosign', 'sign', '--yes', *annotations, reference], signing)
        require(signature_matches(pin, ids, public), 'Native Dakota signature failed anonymous verification')

    recheck()
    # A renamed candidate must pass the independent public installer audit
    # before a separate release job can activate it. Never move stable here.
    if image == FINITE_IMAGE:
        verify_candidate(pin, ids, public)
        return
    command([*copy, 'docker://' + reference, 'docker://' + IMAGE + ':stable'], private, timeout=600)
    verify_origin(pin, ids, public)


def positive(text):
    if not re.fullmatch('[1-9][0-9]{0,19}', text):
        raise argparse.ArgumentTypeError('Expected a positive decimal identifier')
    return int(text)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('qualify', 'promote', 'verify'))
    for arg in ('run', 'attempt', 'pr'):
        parser.add_argument('--' + arg, type=positive, required=True)
    args = parser.parse_args()
    ids = args.run, args.attempt, args.pr
    require(args.attempt <= 999, 'Invalid qualification attempt')
    pin = qualification.object_json((ROOT / 'sources/dakota.json').read_bytes())
    check_pin(pin)
    with tempfile.TemporaryDirectory(prefix='finite-native-origin-') as scratch:
        work = Path(scratch)
        public = isolated_environment(work / 'public')
        if args.action == 'verify':
            verifier = verify_candidate if pin['nativeImage'] == FINITE_IMAGE else verify_origin
            verifier(pin, ids, public)
        else:
            revision = protected_revision()
            client = GitHubClient(REPOSITORY)
            if args.action == 'qualify':
                candidate = qualification.stage(client, *ids, revision, work / 'media')
                require(candidate['baseManifest'] == pin['nativeDigest'], 'Qualification used a different native image')
            else:
                promote(client, ids, revision, pin, work, public)
    print(f"Verified {args.action} for {pin['nativeImage']}@{pin['nativeDigest']}")


if __name__ == '__main__':
    main()
