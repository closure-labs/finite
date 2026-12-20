#!/usr/bin/env python3
"""Select CI work conservatively from the event's complete Git diff."""
import json
import os
from pathlib import Path
import re
import subprocess
from image_identity import (NATIVE_BUILD, NATIVE_ONLY, NATIVE_PRODUCTS, PRODUCTS,
                            QUALIFICATION_ONLY as IMAGE_QUALIFICATION_ONLY, native_producers)

PROFILES = {profile: profile for profile in PRODUCTS if profile not in NATIVE_PRODUCTS}
# These files qualify an existing immutable image; they are not filesystem
# inputs. Keep source/security checks while reusing already validated builds.
QUALIFICATION_ONLY = {
    # Local-only alternative builder: never production filesystem inputs.
    'experiments/containerfile/Containerfile',
    'experiments/containerfile/LICENSE.bluebuild',
    'experiments/containerfile/build.sh',
    'experiments/containerfile/image-config.py',
    'experiments/containerfile/parity.json',
    'experiments/containerfile/prepare.py',
    'experiments/containerfile/signing-policy.json',
    '.github/workflows/containerfile-experiment.yml',
    'tests/ci/containerfile-experiment.py',
    # The Fedora Nix pilot produces a separate local-validation image.
    '.github/workflows/fedora-nix-pilot.yml',
    'experiments/native-nix/README.md',
    'experiments/native-nix/backport.Containerfile',
    'experiments/native-nix/fedora-nix-2.35.6-completed-resume.patch',
    'experiments/native-nix/hosted-preflight.sh',
    'experiments/native-nix/hosted-roundtrip.sh',
    'experiments/native-nix/install-backport.sh',
    'experiments/native-nix/preflight.py',
    'experiments/native-nix/prepare.py',
    'experiments/native-nix/qualify-roundtrip.py',
    'experiments/native-nix/roundtrip-guest.service',
    'experiments/native-nix/test_pilot.py',
    'experiments/native-nix/test_roundtrip.py',
    # Static analysis scheduling does not change or qualify OS image inputs.
    '.github/workflows/codeql.yml',
    'scripts/ci/lint-workflows.py',
    # Read-only upstream watcher for the updater workflow; never enters an image.
    'scripts/ci/native-backport-watch.py',
    'scripts/ci/dakota_upstream.py', 'scripts/ci/dakota-uki-watch.py', '.github/workflows/dakota-uki-watch.yml',
    'scripts/ci/dakota_proposal.py', 'scripts/ci/dakota_update.py', 'scripts/ci/dakota_kernel.py',
    'experiments/dakota-foundation/README.md', 'experiments/dakota-foundation/uki/README.md',
    'experiments/dakota-foundation/procfs.md', 'files/dakota/branding/README.md',
    '.github/actions/setup-cosign/action.yml', '.github/actions/setup-cosign/download/.curlrc',
    # Trusted metadata-only admission starts CI; it never changes OS inputs.
    '.github/workflows/ci-run-admission.yml', 'scripts/ci/ci-run-admission.py',
    "scripts/ci/release_handoff.py", "scripts/ci/nix-checks.py", "scripts/ci/nix_observation.py", "lib/check-sources.nix",
    'scripts/ci/source_proof.py',
    'scripts/ci/foundation_timings.py',
    'scripts/workstation/cleanup-brew.py',
    'scripts/ci/decision-check.py',
    "scripts/ci/github_api.py", "scripts/ci/release_readiness.py",
    "scripts/ci/release-readiness.py", "scripts/ci/delivery-health.py",
    'scripts/ci/release_versions.py', 'scripts/ci/release-cycle.py',
    'scripts/ci/release_set.py', 'scripts/ci/release_artifact.py',
    'scripts/ci/release_scans.py',
    'scripts/ci/archive_read.py', 'scripts/ci/publisher_health.py',
    'scripts/ci/prepare-release-set.py', 'scripts/ci/execute-release-set.py',
    ".github/workflows/delivery-health.yml",
    "scripts/ci/vm-selection.py", "scripts/ci/local_vm.py",
    'scripts/bluebuild/publication-current.py',
    'scripts/bluebuild/qualification-context.py', 'scripts/bluebuild/reuse-qualification.py',
    'scripts/bluebuild/prune-qualified-isos.py', 'scripts/bluebuild/reuse-predecessor-iso.py',
    'scripts/ci/build-native-recovery-addon.sh', 'scripts/ci/sign-native-recovery-addon.sh',
    'scripts/ci/inventory-evidence.py', 'scripts/ci/reuse-image-inventory.py',
    'scripts/ci/nix-cache.py', 'scripts/ci/cache-publish.py', 'scripts/ci/devenv_cache.py',
    'scripts/ci/cache-sqlite.py', 'scripts/ci/runtime-cache.py', '.github/workflows/runtime-cache.yml',
    'scripts/ci/xinux-cache.py', '.github/workflows/xinux-cache.yml',
    'scripts/ci/ci-options.py', 'sources/secretspec.json',
    'secretspec.toml', 'devenv.nix', 'devenv.yaml', 'devenv-tasks.nix',
    'scripts/ci/prune-ci-caches.py', '.github/workflows/cache-maintenance.yml',
    'scripts/ci/reuse-candidate-security.py',
    'scripts/bluebuild/native-publication.py', 'scripts/bluebuild/native-publication-evidence.sh',
    'automation/security/image-policy.json',
    'scripts/ci/approved-baseline.py', 'scripts/ci/security-remediation-diff.py',
    # Reviewed decision controls run after image assembly. Keep their source
    # contracts while avoiding OS rebuilds for controller-only changes.
    '.github/workflows/decision-proposals.yml', '.github/workflows/decision-authority.yml',
    '.github/workflows/release-set.yml', '.github/workflows/publish-release-set.yml',
    '.github/workflows/attest-image.yml', 'scripts/ci/verify-attestation-subject.py',
    'scripts/ci/decision-authority.py', 'scripts/ci/decision-controller.py', 'scripts/ci/governed_tree.py',
    'scripts/ci/reconcile-decisions.py', 'scripts/ci/recovery_completion.py',
    'scripts/ci/decision_controller.py', 'scripts/ci/security_admission.py',
    'scripts/ci/decision_packets.py',
    'scripts/ci/native_iso_reconciliation.py', '.github/workflows/native-iso-reconciliation.yml',
    'scripts/ci/native_iso_recovery.py', 'scripts/ci/native_iso_transport.py', 'lib/native-iso-age.nix',
    '.github/workflows/dakota-iso-reconciliation.yml', 'scripts/ci/dakota_iso_reconciliation.py',
    '.github/workflows/dakota-published-audit.yml', 'scripts/ci/dakota_published_audit.py',
    'scripts/ci/dakota_release_attestation.py', 'scripts/ci/dakota_release_candidate.py',
    'scripts/ci/dakota_release_transport.py', 'scripts/ci/dakota_provider_evidence.py',
    'scripts/ci/bluefin-upstream.py', 'scripts/ci/impact.py', 'scripts/ci/image_identity.py',
    'scripts/bluebuild/security-policy.py', 'scripts/bluebuild/security-scan.py',
    'scripts/bluebuild/security-run.sh', 'scripts/bluebuild/audit-published.sh',
    'scripts/bluebuild/publication.py',
    '.github/workflows/publication.yml', '.github/workflows/image-security.yml',
    'scripts/ci/release-selection.py',
    'scripts/ci/remediation-preflight.py', 'scripts/ci/applicability-evidence.py',
    'scripts/ci/native-evidence-summary.py',
    'scripts/ci/diagnose-built-candidate.sh', 'scripts/ci/rpm-file-evidence.py',
    'scripts/ci/extraction-layout-smoke.py',
    'scripts/ci/freerdp-reference-evidence.py',
    'scripts/ci/podman-reference-evidence.py',
    'scripts/ci/httpd-reference-evidence.py',
    'scripts/ci/go-consumer-reference.py',
    'scripts/ci/rclone-compatibility.py',
    'scripts/bluebuild/desktop-qualification.py',
    'scripts/bluebuild/check-vm-desktop.py',
    'scripts/bluebuild/vm-acceptance.sh', 'scripts/bluebuild/qualify.sh',
    'scripts/bluebuild/vm-upgrade.py', 'scripts/bluebuild/redact-vm-logs.py',
    'scripts/bluebuild/unlock-vm.py',
    'scripts/bluebuild/release-evidence.py', '.github/workflows/qualification.yml',
    'scripts/ci/release-request.py',
    # These reviewed helpers only transport/sign already qualified release
    # packets; they are not image payload or ISO/VM qualification inputs.
    'scripts/ci/release-recovery.py', 'scripts/ci/create-release-draft.sh',
    '.github/workflows/release-recovery.yml',
    'scripts/ci/vm_tools.py', 'scripts/ci/vm-host.py', '.github/actions/setup-vm-tools/action.yml',
    # Read-only cost observation does not build images or qualify candidates.
    # Keep this explicit so new CI helpers still take the conservative path.
    'scripts/ci/workflow-costs.py', 'scripts/ci/workflow_costs.py',
    'scripts/ci/cost_receipts.py', '.github/workflows/workflow-costs.yml',
}
# Read-only host secret scanning is not an image/payload input. Keep this an
# exact inventory: unknown siblings and mixed image inputs stay conservative.
HOST_SCANNER_ONLY = frozenset({
    '.github/workflows/incoming-secret-scan.yml',
    '.github/actions/setup-gitleaks/action.yml',
    '.github/actions/setup-gitleaks/install.sh',
    '.github/workflows/finding-id-fixtures.yml',
    '.github/workflows/repository-secret-history.yml',
    '.github/security/history-baseline-41338989009.json',
    '.github/security/history-identifiers.gitleaksignore',
    '.github/security/history-identifiers.json',
    'scripts/ci/finding_id_packets.py',
    'scripts/ci/history_finding_ids.py',
    'scripts/ci/history_identifiers.py',
    'scripts/ci/history_frozen_refs.py',
    'scripts/ci/history_snapshot.py',
    'scripts/ci/history_scan_summary.py',
})
QUALIFICATION_ONLY |= HOST_SCANNER_ONLY
QUALIFICATION_ONLY |= IMAGE_QUALIFICATION_ONLY
# The native installer and its test observers are separate from both OSTree
# images. Changes exercise the native media workflow on the protected checkout.
NATIVE_MEDIA = 'scripts/native-installer/'

# These inputs stage a Dakota pilot with built-in Nix. None is
# consumed by the Finite image producers. Keep their normal source checks.
DAKOTA_PILOT_ONLY = {
    '.github/workflows/dakota-pilot.yml', '.github/workflows/dakota-community-nix.yml',
    'sources/dakota-community-nix.json',
    'lib/community-nix-backport.nix', 'patches/nix/community-completed-resume-416.patch',
    'patches/nix/community-rejected-import-lock.patch',
    'patches/nix/community-required-userns.patch',
    'scripts/dakota/community-payload.sh', 'scripts/dakota/check-community-runtime.sh',
    'scripts/dakota/community-installer-trial.sh', 'scripts/dakota/check-provider-runtime.sh',
    'scripts/dakota/prepare-kit.sh',
    'scripts/dakota/provision-nix-migrate.sh',
    'scripts/dakota/qualify-uki-home.nix',
    'scripts/dakota/qualify-uki-home.sh',
    'scripts/dakota/qualify-uki-providers.sh',
    'scripts/dakota/qualify-uki-vm-guest.sh',
    'scripts/dakota/qualify-uki-vm.py',
    'scripts/dakota/tpm-qemu.py',
    'scripts/dakota/test-provider-switch.sh',
    'files/dakota/common/usr/lib/finite/dakota-nix/host.conf',
    'files/dakota/common/usr/lib/sysusers.d/finite-dakota-nix.conf',
    'files/dakota/common/usr/libexec/finite/dakota-nix-runtime',
    'scripts/dakota/build-dakota-iso.sh', 'scripts/dakota/iso-installer.py',
    'scripts/dakota/installer-branding.py', 'scripts/dakota/branding.py',
    'files/dakota/branding/os-release.in', 'files/dakota/branding/watermark.png',
    'files/dakota/iso/finite-nix-first-boot.service', 'files/dakota/iso/first-boot.py',
    'files/dakota/iso/zz-finite-nix',
    'files/dakota/iso/finite-home-command',
    'files/dakota/iso/finite-home-first-login.service', 'files/dakota/iso/finite-home-seed.service',
    'files/dakota/iso/home-first-login',
    'scripts/dakota/export-foundation.sh', 'scripts/dakota/home-tools.nix',
    'scripts/dakota/qualify-iso-home.sh',
    'files/dakota/iso/select-provider', 'files/dakota/iso/finite-nix.sh', 'files/dakota/iso/90-finite-nix',
    'scripts/dakota/dakota-mok-console.py',
    'scripts/ci/dakota_native_origin.py', '.github/workflows/dakota-native-origin.yml',
    'scripts/dakota/native_layer.py', 'scripts/dakota/graphical-console.py',
    'scripts/dakota/gnome-setup.py', 'scripts/dakota/graphical-install.py',
    'scripts/dakota/prepared-inputs.py',
    'scripts/dakota/provision-nix-namespace.sh',
    'scripts/dakota/provision-nix.sh',
    'scripts/dakota/provisioning-payload.nix',
    'scripts/dakota/qualify-dakota-iso-guest.sh',
    'scripts/dakota/qualify-dakota-iso.py',
    'scripts/dakota/qualify-hosted.sh',
    'scripts/dakota/qualify-iso-install.py',
    'scripts/dakota/qualify-iso-phase.sh',
    'scripts/dakota/runtime-payload.sh',
    'scripts/dakota/type1-evidence.py',
    'scripts/dakota/upstream.sh',
    'scripts/dakota/vendor_oci.py',
    'sources/dakota-determinate-successor.json',
    'sources/dakota.json', 'sources/dakota-uki-verifier.json',
    'experiments/dakota-foundation/native/Containerfile',
    'experiments/dakota-foundation/native/build-hook.conf',
    'experiments/dakota-foundation/native/finite-nix-prepare-executables',
    'experiments/dakota-foundation/native/finite-nix-prepare.service',
    'experiments/dakota-foundation/native/finite-user-manager',
    'experiments/dakota-foundation/native/nix-client',
    'experiments/dakota-foundation/native/nix.mount',
    'experiments/dakota-foundation/native/require-nix-prepare.conf',
    'experiments/dakota-foundation/uki/10-dakota-uki.toml',
    'experiments/dakota-foundation/uki/Containerfile',
    'experiments/dakota-foundation/uki/Containerfile.xps9350',
    'experiments/dakota-foundation/uki/apparmor.nix',
    'experiments/dakota-foundation/build-uki-root.sh',
    'experiments/dakota-foundation/build-xps9350-webcam-layer.sh',
    'experiments/dakota-foundation/uki/install-xps9350.sh',
}

# Same shapes as dependency_update.py, kept local: this stdlib selector is a
# declared input of several narrow checks and must not import worker modules.
WORKFLOW = re.compile(r'\.github/workflows/[A-Za-z0-9_.-]+\.ya?ml')
ACTION = re.compile(r'\.github/actions/(?:[A-Za-z0-9_.-]+/)+action\.ya?ml')
USES_PIN = re.compile(r'^([ \t]*(?:-[ \t]+)?uses:[ \t]+[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*)@[0-9a-f]{40}'
                      r'(?:[ \t]+# v[0-9]+(?:\.[0-9]+){0,2})?[ \t]*$', re.MULTILINE)


def actions_file(path):
    return bool(WORKFLOW.fullmatch(path) or ACTION.fullmatch(path))


def pin_only(before, after):
    """Byte-level test that two Actions documents differ only in immutable pins.

    This steers premerge work selection for any author and grants no review
    authority: dependency_update.classify() remains the only dependency
    exception and still authenticates each pin against its published tag.
    """
    def normalized(source):
        return USES_PIN.sub(lambda match: match[1] + '@<pin>', source)
    return before != after and normalized(before) == normalized(after)


def product_plan(paths, pins=frozenset(), *, native_jobs_changed=True):
    """Select work from paths; `pins` names Actions files whose diff is pin-only."""
    checks, nix = not paths, False
    profiles = set(PRODUCTS) if not paths else set()
    for path in paths:
        if path in {'README.md', 'CHANGELOG.md', 'LICENSE', 'LICENSE.md', '.great_cto/tasks.md'} or path.startswith('docs/'):
            continue
        checks = True
        if path == NATIVE_BUILD:
            if native_jobs_changed:
                profiles.update(NATIVE_PRODUCTS)
            continue
        if path.startswith(NATIVE_MEDIA) or path in NATIVE_ONLY:
            if path not in pins or not actions_file(path):
                profiles.update(NATIVE_PRODUCTS)
            continue
        if path in DAKOTA_PILOT_ONLY or path.startswith('scripts/dakota/xps9350-webcam/'):
            nix = True
            continue
        if path in QUALIFICATION_ONLY or path in pins and actions_file(path):
            continue
        if path.startswith('automation/security/') or path in {'sources/bluefin-trust.json', 'sources/bluefin.pub'}:
            profiles.update(PRODUCTS)
            continue
        if path.startswith(('tests/', 'automation/')):
            continue
        if path in {
            'devenv.lock', 'scripts/ci/http-get.py',
            '.github/workflows/update-bluefin.yml', '.github/workflows/upstream-health.yml', 'scripts/ci/bluefin-pr-identity.py',
            '.github/workflows/repository-security.yml', 'scripts/ci/repository-security-report.py',
            '.github/dependabot.yml', '.github/workflows/update-foundation.yml',
            '.github/workflows/update-flake-lock.yml', '.github/workflows/update-determinate-nix.yml',
            '.github/workflows/queue-dependabot.yml',
            '.github/workflows/release.yml',
            '.github/workflows/desktop-security-evidence.yml',
            'scripts/ci/go-binary-evidence.go', 'scripts/ci/go-binary-evidence_test.go',
            'scripts/ci/go-desktop-evidence.py',
            'scripts/ci/local-candidate-evidence.py',
        }:
            continue
        if path.startswith(('.tack/', 'lib/', 'modules/', 'templates/')) or path in {
            '.github/actions/setup-nix/action.yml',
            'flake.nix', 'flake.lock', 'VERSION', 'sources/determinate-nix.json',
        }:
            nix = True
        elif path in {f'recipes/{profile}.yml' for profile in PRODUCTS}:
            profiles.add(Path(path).stem)
        elif path == '.github/workflows/image.yml':
            profiles.update(PRODUCTS)
        elif WORKFLOW.fullmatch(path):
            # Control-plane changes still run source checks.
            continue
        else:
            profiles.update(PRODUCTS)
    return {'checks': checks, 'nix': nix, 'profiles': sorted(profiles)}


def classify(paths, pins=frozenset()):
    """Expose the existing selector interface to OSTree reconciliation callers."""
    plan = product_plan(paths, pins)
    return {**plan, 'profiles': [name for name in plan['profiles'] if name in PROFILES]}


def revisions(event_name, event):
    if event_name == 'pull_request':
        base = event['pull_request']['base']['sha']
        head = event['pull_request']['head']['sha']
        separator = '...'
    elif event_name == 'merge_group':
        base, head = event['merge_group']['base_sha'], event['merge_group']['head_sha']
        separator = '..'
    elif event_name == 'push':
        base, head = event['before'], event['after']
        separator = '..'
    else:
        return None
    if any(not re.fullmatch(r'[0-9a-f]{40,64}', sha) or set(sha) == {'0'} for sha in (base, head)):
        return None
    return base, head, separator


def changed_paths(event_name, event):
    comparison = revisions(event_name, event)
    if comparison is None:
        return None
    base, head, separator = comparison
    result = subprocess.run(
        ['git', 'diff', '--no-renames', '--name-only', '-z', base + separator + head],
        check=True, stdout=subprocess.PIPE,
    )
    return [os.fsdecode(path) for path in result.stdout.split(b'\0') if path]


def pin_only_paths(paths, base, head):
    """Changed workflow/composite files whose base..head diff is only pins."""
    def read(revision, path):
        return subprocess.run(['git', 'show', f'{revision}:{path}'], check=True, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, timeout=30).stdout.decode('utf-8')
    selected = set()
    for path in paths or ():
        if not actions_file(path):
            continue
        try:
            if pin_only(read(base, path), read(head, path)):
                selected.add(path)
        except (OSError, UnicodeError, subprocess.SubprocessError):
            continue  # Added, deleted or unreadable files keep the conservative route.
    return frozenset(selected)


def event_pins(event_name, event, paths):
    comparison = revisions(event_name, event)
    head = os.environ.get('GITHUB_SHA', '')
    if comparison is None or not re.fullmatch(r'[0-9a-f]{40,64}', head):
        return frozenset()
    # GITHUB_SHA is the assembled checkout that the image jobs actually run.
    return pin_only_paths(paths, comparison[0], head)


def native_workflow_changed(event_name, event, paths):
    if NATIVE_BUILD not in (paths or ()):
        return False
    comparison = revisions(event_name, event)
    head = os.environ.get('GITHUB_SHA', '')
    if comparison is None or not re.fullmatch(r'[0-9a-f]{40,64}', head):
        return True

    def producers(revision):
        source = subprocess.check_output(['git', 'show', revision + ':' + NATIVE_BUILD], timeout=30)
        return native_producers(source)

    try:
        return producers(comparison[0]) != producers(head)
    except (ImportError, ValueError, OSError, subprocess.SubprocessError):
        return True  # Older layouts and incomplete comparisons qualify conservatively.


def added_acceptances(event_name, event, paths):
    """Identify accepted snapshots for scheduling only. Publication still needs live authority."""
    if (event_name != 'push' or os.environ.get('GITHUB_REPOSITORY') != 'closure-labs/finite'
            or os.environ.get('GITHUB_REF') != 'refs/heads/main'
            or event.get('after') != os.environ.get('GITHUB_SHA')):
        return {}
    candidates = {path for path in paths or () if re.fullmatch(r'automation/decisions/security/[0-9a-f]{64}\.json', path)}
    if not candidates:
        return {}
    comparison = revisions(event_name, event)
    if comparison is None:
        return {}
    base, head, _ = comparison
    added = subprocess.check_output(['git', 'diff', '--diff-filter=A', '--no-renames', '--name-only', '-z',
                                     base, head, '--', 'automation/decisions/security'])
    # Keep the ordinary path selector importable in narrow Nix source closures.
    import security_admission
    accepted = {}
    for path in sorted(candidates.intersection(os.fsdecode(added).split('\0'))):
        raw = subprocess.check_output(['git', 'show', f'{head}:{path}'])
        try:
            record = security_admission.authority.decode_document(raw)
            if security_admission.authority.proposal_path(record) != path:
                continue
            payload = security_admission.validate_proposal(record, 'closure-labs/finite')
        except (KeyError, TypeError, ValueError):
            continue
        if payload['disposition'] == 'accepted':
            accepted[path] = payload
    return accepted


def route_acceptances(plan, paths, accepted):
    for payload in accepted.values():
        producer = payload['packet']['producer']['workflow'].removeprefix('.github/workflows/')
        # Audits describe already published bytes. Only a candidate needs a new
        # qualification run. Never remove work selected by other changed inputs.
        if payload['profiles'] == ['finite-native-dev'] and producer != 'image-security.yml':
            plan['profiles'] = sorted(set(plan['profiles']) | {'finite-native-dev'})
        # Vintage candidate recovery belongs to the decision coordinator. The
        # independent drift schedule remains active even for audit-only merges.
        if len(paths) == 1 and producer in ('build.yml', 'image-security.yml', 'native-production-validation.yml'):
            plan['acceptance_only'] = True


def main():
    try:
        event_name, event = os.environ['GITHUB_EVENT_NAME'], json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_text())
        paths = changed_paths(event_name, event)
        plan = product_plan(paths or [], event_pins(event_name, event, paths),
                            native_jobs_changed=native_workflow_changed(event_name, event, paths))
        route_acceptances(plan, paths, added_acceptances(event_name, event, paths))
    except (KeyError, ValueError, OSError, subprocess.CalledProcessError) as error:
        print(f'::warning::Change detection unavailable; running full validation ({type(error).__name__}).')
        plan = product_plan([])
    selected = plan['profiles']
    plan['profiles'] = [profile for profile in selected if profile in PROFILES]
    plan['native_profiles'] = [profile for profile in selected if profile in NATIVE_PRODUCTS]
    with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
        for name, value in plan.items():
            print(f'{name}={json.dumps(value, separators=(",", ":"))}', file=output)
    with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as summary:
        summary.write('### Selected checks\n\nDocumentation checks run for every change.\n\n')
        summary.write(f'- Nix/runtime checks: {"run" if plan["checks"] else "skip"}\n')
        summary.write(f'- Compare Nix payloads: {"yes" if plan["nix"] else "no"}\n')
        summary.write(f'- Products selected by paths: {", ".join(selected) or "none"}\n')


if __name__ == '__main__':
    main()
