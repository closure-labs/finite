# Develop Finite

Use a Finite checkout with Nix and BlueBuild CLI v0.9.37. Keep full image builds,
ISO generation, aggregate Nix evaluation and VM tests on GitHub-hosted runners.
Use already available tools for small local fixture tests and source review.

## Choose where to make a change

This is a Jujutsu (`jj`) repository with colocated Git metadata. Use `jj` for
local changes, bookmarks and rebasing; GitHub Actions still uses Git checkouts.
Start with `jj status` and `jj log`, preserve any existing work, then fetch with
`jj git fetch --remote origin`. Create a separate change on `main@origin` with
`jj new main@origin` when starting independent work. Describe each focused
change with `jj describe`, review it with `jj diff`, and run the checks below.
Use a named bookmark for a pull request and push that bookmark explicitly with
`jj git push --bookmark NAME`. Use GitHub CLI for PR review and CI inspection.
Do not reset the colocated Git working tree or overwrite unrelated jj changes.

| Change | Files |
| --- | --- |
| Image foundation, tags or profile identity | `recipes/*.yml` |
| Shared image packages and modules | `recipes/shared/` |
| System configuration and vendor units | `files/system/` |
| RPM repository definitions | `files/dnf/` |
| Nix lifecycle and upstream kernel preservation | `files/scripts/` |
| Home Manager apps, roles, settings and dependency pins | [Foundation](https://github.com/closure-labs/foundation) |
| Home Manager choices / OS compatibility | Foundation catalog / `lib/domain-catalog.nix` |
| Determinate, upstream image trust and installer pins | `sources/` |
| Build, ISO and VM integration | `scripts/bluebuild/` and `.github/workflows/` |
| CI change selection and required gate | `scripts/ci/` and `tests/ci/` |

The OSTree and native recipes share packages, assets and services through
`from-file` modules. Both consume the same Nix payload for the Home Manager
template, catalog and offline installation files. Rebasing a Jujutsu change can
change its Git revision while leaving the payload derivation identical. Build
Finite can reuse that payload and records the new consuming run alongside its
original producer. Qualification and signing still bind the selected image
digest to its own source and evidence.

## Run checks

The hosted Build Finite workflow runs the pinned aggregate Nix checks and formats
the source. Nix evaluation itself has exhausted workstation memory, including
before a build started. Do not run aggregate evaluation, `nix develop`, devenv
aggregate tests or VM/image operations on this workstation. Job/core limits
alone do not bound evaluator memory.

The checks cover Home Manager configurations, Nix lifecycle, kernel and installer
contracts, UEFI ISO layout, dependency updates, formatting, workflow linting and
repository policy. For a focused local fixture, use an already installed Python
with the test's dependencies, without realizing another shell:

```bash
PYTHONDONTWRITEBYTECODE=1 python3 tests/ci/release-request.py
```

On a suitably provisioned development host, validate a recipe and inspect its
generated Containerfile with an already installed BlueBuild CLI:

```bash
bluebuild validate recipes/finite.yml
bluebuild generate --registry ghcr.io --registry-namespace closure-labs \
  recipes/finite.yml
```

Before an image build, run `bash scripts/bluebuild/stage.sh PROFILE`. This stages
`files/payload` for the selected active recipe. Both variants preserve the
approved upstream kernel and modules. The hosted build workflow performs staging
automatically.

## Work on Home Manager

The Home Manager implementation lives in `closure-labs/foundation`. Finite
consumes its constructor, catalog, template and helpers at an immutable locked
commit discovered from main. Change Home Manager behavior in Foundation and pass
its canonical main CI first; then update Finite's Foundation lock and source
provenance through a reviewed PR. See [Foundation delivery](foundation-delivery.md)
for the exact qualification and rollback policy.
Do not make Foundation follow Finite's Nix dependency pins.

Finite retains image profiles, host compatibility, Nix provisioning and cloud-init
adapters. Image payloads include an offline-ready consumer flake and the exact
Foundation source used for first login. Existing configurations remain user-owned;
Foundation updates run only through explicit user commands.

Run `python3 tests/home/foundation-integration.py` for the small OS adapter fixtures.
Foundation owns Home Manager module/build/migration tests. Hosted Finite checks
also validate the image's consumer template and evaluate supported profiles against
the pinned Foundation API.

## Validate an ISO

Dispatch [Test ISO in UEFI VM](https://github.com/closure-labs/finite/actions/workflows/vm-acceptance.yml)
with a successful ISO run ID. The hosted test verifies the artifact and
signature, installs in a disposable UEFI VM, activates Home Manager, tests
wrong-key rejection, updates the signed channel and rolls back. It checks Nix
persistence, the running kernel and root remounting on each boot.

The Actions log streams the guest console. The installer has a 45-minute limit;
Nix initialization has a three-minute readiness window after SSH starts.
Artifacts retain service logs, kernel reports, mount layouts and bootc status.

Run standard and developer acceptance tests for image or installer changes. Validate
graphics, PipeWire camera, Espanso, suspend/resume and authentication separately
on the target workstation, retaining its previous deployment.

## Go deeper

Use [CI and releases](ci-and-releases.md) for change selection, signing and
publication, [security review](security-review.md) for human findings decisions,
and [workstation qualification](workstation-qualification.md) for exact-image
acceptance and release evidence. The [reports index](reports.md) retains dated
measurements and the early BlueBuild integration baseline.
