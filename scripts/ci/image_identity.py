#!/usr/bin/env python3
"""Versioned identities for image inputs, independent of documentation revisions."""
import hashlib
import json
from pathlib import Path
import subprocess


# This is the hashed contract version, not the evidence transport version.
# A contract change requires new image bytes/evidence; never relabel old images.
IMAGE_INPUT_SCHEMA = 5

# The published OSTree tags have new names. Keep the build profile identifiers
# stable so old signed images and qualification receipts retain their meaning.
VINTAGE_TAGS = {'finite': 'finite-vintage', 'finite-dev': 'finite-vintage-dev'}

# A profile identifies a distinct published filesystem and its upstream parent.
# Stable native is selectable for qualification; its release policy is separate.
PRODUCTS = {
    'finite': ('bluefin', [VINTAGE_TAGS['finite'], 'finite', 'latest']),
    'finite-dev': ('bluefin-dx', [VINTAGE_TAGS['finite-dev'], 'finite-dev']),
    'finite-native': ('bluefin', ['finite-native']),
    'finite-native-dev': ('bluefin-dx', ['finite-native-dev']),
}
NATIVE_PRODUCTS = frozenset({'finite-native', 'finite-native-dev'})
NATIVE_BUILD = '.github/workflows/build.yml'

# These inputs build or seal native roots. None is consumed by the OSTree recipes.
NATIVE_ONLY = frozenset({
    'recipes/shared/native-root.yml', 'sources/bootc-runtime.json',
    'sources/native-bootc.json', 'sources/native-composefs-verifier.json',
    'sources/boot-signing.json', 'lib/native-bootc.nix',
    '.github/workflows/native-qualification-inputs.yml',
    'scripts/bluebuild/bootc-runtime.Containerfile', 'scripts/bluebuild/build-bootc-runtime.sh',
    'scripts/bluebuild/stage-bootc-runtime.py', 'scripts/bluebuild/seal-native.py',
    'scripts/bluebuild/verify-native-oci.py', 'scripts/bluebuild/native_oci.py', 'scripts/bluebuild/dakota_uki.py',
    'scripts/bluebuild/native-handoff.py', 'files/scripts/native-initramfs.sh',
    'files/scripts/lib/native-kargs.toml', 'scripts/native-installer/shared-importer.sh',
})

# These reviewed inputs run after an immutable OS image has been assembled.
# qualification-context.py binds the VM/ISO inputs separately. Keep this list
# explicit: a newly added BlueBuild helper remains an image input until reviewed.
QUALIFICATION_ONLY = {
    # Host timing observations do not enter the assembled OS filesystem.
    'scripts/bluebuild/measure.py',
    "scripts/bluebuild/check-vm-gdm-labels.sh", "scripts/bluebuild/local-vm.sh",
    'scripts/bluebuild/native-publication.py', 'scripts/bluebuild/native-publication-evidence.sh',
    'automation/security/image-policy.json', 'automation/security/decision-proposal.schema.json', '.github/workflows/publication.yml',
    '.github/workflows/iso.yml', '.github/workflows/vm-acceptance.yml',
    '.github/workflows/qualification.yml', 'sources/bluebuild-installer.json',
    'sources/installer-security.json',
    'files/installer/Containerfile', 'files/installer/install_finite_fstab',
    'files/installer/secure-boot.pem',
    'scripts/bluebuild/security-policy.py', 'scripts/bluebuild/security-scan.py',
    'scripts/bluebuild/security-run.sh', 'scripts/bluebuild/audit-published.sh',
    'scripts/bluebuild/check-vm-desktop.py', 'scripts/bluebuild/check-vm-encryption.sh',
    'scripts/bluebuild/check-vm-mok.sh', 'scripts/bluebuild/check-vm-security.sh',
    'scripts/bluebuild/check-vm-user-labels.sh', 'scripts/bluebuild/desktop-qualification.py',
    'scripts/bluebuild/iso.sh', 'scripts/bluebuild/prepare-installer.sh',
    'scripts/bluebuild/prepare-vm-firmware.sh', 'scripts/bluebuild/prepare-vm-iso.sh',
    'scripts/bluebuild/prepare-vm-predecessor-home.sh',
    'scripts/bluebuild/prepare-vm-predecessor-policy.sh',
    'scripts/bluebuild/prune-qualified-isos.py', 'scripts/bluebuild/qualification-context.py',
    'scripts/bluebuild/publication-current.py',
    'scripts/bluebuild/qualification-preflight.py', 'scripts/bluebuild/collect-qualification.py', 'scripts/bluebuild/qualify.sh',
    'scripts/bluebuild/redact-vm-logs.py', 'scripts/bluebuild/release-evidence.py',
    'scripts/bluebuild/reuse-predecessor-iso.py', 'scripts/bluebuild/reuse-qualification.py',
    'scripts/bluebuild/sign-release.sh', 'scripts/bluebuild/unlock-vm.py',
    'scripts/bluebuild/vm-acceptance.sh', 'scripts/bluebuild/vm-diagnostics.sh',
    'scripts/bluebuild/vm-upgrade.py', 'scripts/bluebuild/wait-nix.sh',
}


def native_producers(source):
    """Bind only the assembly jobs and workflow settings they inherit."""
    # Most source-only selections do not parse YAML or require this dependency.
    import yaml
    try:
        workflow = yaml.load(source, Loader=yaml.BaseLoader)
        jobs = {name: workflow['jobs'][name] for name in ('native-root', 'native-seal')}
        if not all(isinstance(job, dict) and job for job in jobs.values()):
            raise ValueError('Empty native producer definition')
        return {'env': workflow.get('env', {}), 'defaults': workflow.get('defaults', {}), 'jobs': jobs}
    except (yaml.YAMLError, TypeError, KeyError) as error:
        raise ValueError('Missing or malformed native producer definitions') from error


def identity(profile, root, payload=None):
    if profile not in PRODUCTS:
        raise ValueError('Unsupported image profile')
    root = Path(root)
    if not (root / '.github/workflows/image.yml').is_file():
        raise ValueError('Missing legacy image producer definitions')
    if payload is None:
        payload = subprocess.check_output(
            ['nix', 'eval', '--impure', '--accept-flake-config', '--no-update-lock-file',
             '--no-write-lock-file', '--file', 'lib/ci-payload.nix', '--raw', 'payload.drvPath'],
            cwd=root, text=True, timeout=300).strip()
    if not payload.startswith('/nix/store/') or not payload.endswith('.drv'):
        raise ValueError('Invalid Nix payload identity')
    paths = [root / 'recipes' / (profile + '.yml'), root / 'cosign.pub',
             root / 'sources/boot-signing.json', root / 'sources/native-bootc.json',
             root / 'sources/native-composefs-verifier.json', root / 'lib/native-bootc.nix',
             root / 'sources/legacy-registry-signatures.json',
             root / 'sources/bootc-runtime.json',
             root / 'lib/ci-tools.nix',
             root / 'sources/cosign-runtime.json', root / 'scripts/ci/cosign-runtime.py',
             root / 'scripts/ci/image_identity.py']
    for directory in ('recipes/shared', 'files/scripts', 'files/security', 'files/system', 'files/dnf',
                      'files/installer', 'scripts/bluebuild'):
        paths.extend(path for path in (root / directory).rglob('*') if path.is_file() or path.is_symlink())
    paths.extend((root / 'sources').glob('bluebuild-*.json'))
    paths.extend((root / 'sources').glob('bluebuild-*.pub'))
    paths.extend((root / 'sources').glob('bluefin*'))
    paths.extend((root / 'automation/security').glob('*.json'))
    paths.extend(root / '.github/workflows' / name for name in ('image.yml', 'publication.yml', 'iso.yml', 'vm-acceptance.yml'))
    # These producers were introduced after the original image contract. Bind
    # them when present, so evaluating an older checkout remains possible.
    paths.extend((root / '.github/actions/materialize-image-payload').glob('action.yml'))
    if profile in NATIVE_PRODUCTS:
        paths.extend((root / 'scripts/native-installer').glob('shared-importer.sh'))
    paths.extend((root / '.github/workflows').glob('*qualification*.yml'))
    entries = []
    for path in sorted(set(paths)):
        relative_path = path.relative_to(root)
        relative = relative_path.as_posix()
        # Python imports generate host/checkout-specific bytecode for these
        # build helpers. Exclude only their caches, never similarly named files
        # under shipped payload inputs such as files/system or files/scripts.
        if (relative_path.parts[:2] == ('scripts', 'bluebuild') and
                path.suffix in ('.pyc', '.pyo')):
            continue
        # Installer files build a separate Lorax ISO container, never the OS
        # image: recipes copy files/system and the staged Nix payload instead.
        # Current security policy remains bound by policySha256 before signing.
        if relative in QUALIFICATION_ONLY or (relative in NATIVE_ONLY and profile not in NATIVE_PRODUCTS):
            continue
        content = str(path.readlink()).encode() if path.is_symlink() else path.read_bytes()
        entries.append([relative, bool(path.lstat().st_mode & 0o111), hashlib.sha256(content).hexdigest()])
    # Keep the receipt envelope compatible while versioning the hashed input set.
    value = {'schema': IMAGE_INPUT_SCHEMA, 'profile': profile, 'payload': payload, 'files': entries}
    if profile in NATIVE_PRODUCTS:
        value['nativeProducers'] = native_producers((root / NATIVE_BUILD).read_text())
    return 'v1:' + hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
