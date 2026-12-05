"""Carry authenticated scan inputs forward while their native tool and policy evidence is current."""
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import tempfile

from archive_read import single_archive_reader
from github_api import get_metadata


ROOT = Path(__file__).resolve().parents[2]
POLICY = ROOT / 'automation/security/image-policy.json'


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


reuse = load('release_candidate_security', ROOT / 'scripts/ci/reuse-candidate-security.py')
inventory = load('release_inventory', ROOT / 'scripts/ci/inventory-evidence.py')


def usable(directory, profile, image):
    """The caller authenticates the archive/packet. Only obsolescence is a cache miss."""
    security = reuse.security
    policy = security.load_policy(POLICY)
    original = reuse.read_json(directory / 'security-result.json')
    if type(original.get('schema')) is not int or original['schema'] != 1 or original.get('image') != image:
        raise ValueError('Release scan does not identify this exact digest')
    if original.get('status') in ('pass', 'blocked') and original.get('mode') != 'maintainer-decision':
        print(f'Refreshing {profile} scan produced under the legacy security policy', flush=True)
        return False
    if (original.get('status') != 'complete' or original.get('scannerHealth') != 'healthy'
            or original.get('approvedBaseline', {}).get('profile') != profile):
        raise ValueError('Release scan does not identify a healthy observation for this profile and digest')
    if original.get('policySha256') != security.file_sha256(POLICY):
        print(f'Refreshing {profile} scan after policy change', flush=True)
        return False
    try:
        reuse.require_fresh(original, policy)
        inventory.verify(directory, image, security, risk_mode=True)
    except (reuse.Unavailable, inventory.Unavailable) as error:
        print(f'Refreshing {profile} scan: {error}', flush=True)
        return False
    version = json.loads(subprocess.check_output(['grype', 'version', '-o', 'json'], text=True, timeout=30))['version']
    if original['scanner'] != version:
        print(f'Refreshing {profile} scan after Grype version change', flush=True)
        return False
    # Recompute the report from the authenticated manifests, SBOM, DB coverage,
    # and vulnerability observations. Human authority is read at the write boundary.
    evaluated = security.evaluate_evidence(directory, image, POLICY)
    if evaluated != {key: value for key, value in original.items() if key != 'admission'}:
        raise ValueError('Authenticated release scan report differs from its raw evidence')
    return True


def from_build(run, profile, image, destination):
    """Only consume the exact security job/artifact in the already authenticated build."""
    run_id, attempt = str(run['id']), run['run_attempt']
    prefix = f'repos/{reuse.publication.REPOSITORY}/actions/runs/{run_id}'
    jobs = [job for page in get_metadata(f'{prefix}/attempts/{attempt}/jobs?per_page=100',
                                         collection='jobs') for job in page['jobs']]
    artifacts = [artifact for page in get_metadata(f'{prefix}/artifacts?per_page=100',
                                                   collection='artifacts') for artifact in page['artifacts']]
    try:
        artifact, _ = reuse.security_artifact(run, jobs, artifacts, profile, run_id)
    except reuse.Unavailable as error:
        print(f'Refreshing {profile} scan: {error}', flush=True)
        return False
    with tempfile.TemporaryDirectory(dir=destination.parent) as temporary:
        evidence = Path(temporary) / 'evidence'
        evidence.mkdir()
        with single_archive_reader(artifact, reuse.publication.REPOSITORY, max_bytes=reuse.ARCHIVE_LIMIT,
                                   timeout=300) as archive:
            reuse.extract(archive, artifact, evidence)
        if not usable(evidence, profile, image):
            return False
        evidence.rename(destination)
    print(f'Reused authenticated {profile} scan from run {run_id}, attempt {attempt}', flush=True)
    return True


def from_packet(packet, profile, image, destination):
    origin = packet / ('security-' + profile)
    # Signed recovery packets may only carry manifests. Obtain fresh evidence in that case.
    if not origin.exists():
        return False
    if not usable(origin, profile, image):
        return False
    shutil.copytree(origin, destination)
    print(f'Reused authenticated release-packet scan for {profile}', flush=True)
    return True
