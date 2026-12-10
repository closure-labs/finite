# Develop Finite

Use a Finite checkout with Nix and BlueBuild CLI v0.9.42. Keep full image builds,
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

## Run Kiri alongside Docker

Finite GNOME, Finite Vintage Dev and Finite Native Dev ship Kiri Lite as an
optional container engine. Rootless Podman is the default development choice
across Finite. The Kiri service is disabled by default. It listens on
`/run/kiri/docker.sock` and stores state under `/var/lib/kiri*`. Docker can run
at the same time on `/run/docker.sock`. On Finite GNOME, use **Enable Docker**
in Bluefin Control Center if you need the Docker daemon. [Control Center guide](https://docs.projectbluefin.io/control-center/#features)

An administrator can start Kiri for the current boot and grant a trusted
developer access. Membership in the `kiri` group is equivalent to root access.
Replace `developer` with the intended account, then sign out and back in.

```bash
sudo usermod -aG kiri developer
sudo systemctl start kiri.service
```

From the developer account, create the `kiri` context once. Use it explicitly
to run commands through Kiri while keeping your usual Docker context.

```bash
docker context create kiri --docker host=unix:///run/kiri/docker.sock
docker --context kiri info
```

Stop the optional engine with `sudo systemctl stop kiri.service`. Kiri updates
through the Finite image. [Kiri on Linux](https://docs.runkiri.com/linux/)

The disposable `qualification/native-iso` workflow checks Kiri on the first
encrypted Finite Native Dev boot with SELinux enforcing. Its `fresh-acceptance.json`
includes `kiriSmoke` with the package, Podman version, socket access results,
and the local smoke image ID. The guest starts and stops Kiri without enabling
it and runs a container from its sealed Kiri CLI with networking disabled.

The `kiri` scope of **Qualify Finite GNOME** boots the signed GNOME candidate
on a GitHub runner. It checks the disabled service on first boot, starts Kiri
and Docker on separate sockets, and runs a local fixture container on each
engine's default bridge. It records the checks and service cleanup in
`vm/kiri.json` in the qualification artifact.

## Work on Home Manager

The Home Manager implementation lives in `closure-labs/foundation`. Finite
consumes its constructor, catalog, template and helpers through the immutable
Foundation pin in `.tack/pins.lock.json`. Change Home Manager behavior in
Foundation and qualify it on the relevant maintenance branch. The Foundation
updater can propose its exact CI-qualified commit, Tack lock and source
provenance before the next release tag. Foundation owns its dependency pins.
[Foundation delivery](foundation-delivery.md)

Finite retains image profiles, host compatibility, Nix provisioning and cloud-init
adapters. Image payloads include an offline-ready consumer flake and the exact
Foundation source used for first login. Existing configurations remain user-owned;
Foundation updates run only through explicit user commands.

Run `python3 tests/home/foundation-integration.py` for the small OS adapter fixtures.
Foundation owns Home Manager module/build/migration tests. Hosted Finite checks
also validate the image's consumer template and evaluate supported profiles against
the pinned Foundation API.

## Validate an ISO

For unpublished Finite or Finite Dev changes, dispatch **Build Finite** against
the exact validation branch with one channel and `qualify=true`.

```bash
gh workflow run build.yml --ref qualification/foundation -f target=finite-dev -f qualify=true
```

The hosted runner builds the selected branch image, installs it in a disposable
Secure Boot VM, and retains the boot and Home Manager receipts in the `image-*`
artifact for that run. Finite Dev exercises the Developer shell setup. Check
`vm-local-fresh/initialized-home.json` for the Foundation revision and content
hash actually installed in the guest. These branch receipts cover fresh
installation and the configured headless checks. They carry validation-only
provenance and leave public image tags and release evidence untouched.

Add `-f gnome_wayland=true` to the Finite Dev dispatch to qualify a normal
user's local GDM Wayland session. The disposable guest uses the shipped first-login
service with a provisioned Developer selection. It activates Home Manager,
reapplies from SSH, checks the live Wayland compositor and portal interfaces,
and switches between two managed GNOME themes while the graphical login stays
active. It rolls back the Home Manager generation, checks its SELinux directory
labels, and launches Ghostty as a Wayland client. It then reboots the same
deployment and verifies the retained generation and appearance.
Look in `vm-local-fresh/` of the `image-*` artifact for the qualification context,
session receipts, generation changes, and SELinux diagnostics. The desktop
portal receipts show a completed Save File dialog, a PipeWire frame received
from a monitor screen cast, and the appearance portal's dark color scheme.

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
