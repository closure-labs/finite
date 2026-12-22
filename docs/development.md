# Develop Finite

Finite GNOME uses Bluefin Dakota. The installer includes both Nix providers
and the pinned Foundation tools. Start with the [GNOME release path](ci-and-releases.md#finite-gnome-release-path).
BlueBuild recipes apply to [legacy images](#unpublished-vintage-validation).

## Choose where to make a change

| Change | Start here |
| --- | --- |
| Dakota stable image and boot pins | [Upstream resolution](ci-and-releases.md#finite-gnome-qualification), [source pin](../sources/dakota.json) and [boot files](../sources/dakota-uki-verifier.json) |
| Finite branding and the signed origin | [Branding](../scripts/dakota/branding.py), [image layer](../scripts/dakota/native_layer.py) and [promotion](../.github/workflows/dakota-native-origin.yml) |
| Installer and provider selection | [ISO builder](../scripts/dakota/build-dakota-iso.sh), [installer](../scripts/dakota/iso-installer.py) and [installed files](../files/dakota/iso/) |
| Home Manager tools and first login | [Home tools](../scripts/dakota/home-tools.nix), [first boot](../files/dakota/iso/first-boot.py) and [account setup](../files/dakota/iso/home-first-login) |
| Installed desktop checks | [Guest checks](../scripts/dakota/qualify-iso-home.sh), [provider evidence](../scripts/ci/dakota_provider_evidence.py) and [fixtures](../tests/dakota/) |
| Release eligibility and asset checks | [Candidate verifier](../scripts/ci/dakota_release_candidate.py) and [download verifier](../scripts/ci/dakota_verify_download.py) |
| PR and merge queue checks | [Build Finite](../.github/workflows/build.yml), [source selection](../scripts/ci/impact.py) and [fixtures](../tests/ci/) |

For a Jujutsu checkout with colocated Git metadata, start with `jj status`
and `jj log`. Preserve existing work, then fetch with
`jj git fetch --remote origin`. Create an independent change with
`jj new main@origin`. Use `jj describe`, review `jj diff` and run the
focused checks below. Push the named PR bookmark explicitly with
`jj git push --bookmark NAME`. Never reset the colocated working tree
over unrelated changes.

## Run checks

Run the relevant fixtures from the repository root with Python 3.12,
PyYAML, Bash and jq. These commands use local test data.

```bash
python3 -B tests/ci/dakota-update.py
python3 -B tests/ci/dakota-release-candidate.py
python3 -B tests/ci/dakota-verify-closures.py
bash tests/dakota/home-first-login.sh
```

For documentation changes, run the same checks as **Build Finite** from
the checkout root with Git and Python 3. The check includes tracked files
and untracked files outside Git's ignore rules. It skips symlinks and
checks local Markdown file targets without following external URLs.

```bash
python3 -I scripts/ci/repository-check.py
```

Keep aggregate Nix evaluation, full image builds, ISO generation and VM
qualification on GitHub-hosted runners. Local evaluation has exhausted
workstation memory before any builds started. Fixtures check the code
paths. Installed desktop evidence comes from the hosted qualification.

## Work on Home Manager

Change the catalog, roles, Nixpkgs inputs and shared modules in
[Foundation](https://github.com/closure-labs/foundation). Finite selects
a [CI-qualified source](foundation-delivery.md) for the ISO. Both Nix
providers use the `bluefin-gnomeos` preset. The first boot installs the
tools offline. The first desktop activation needs network access.

To test personal changes on an installed pilot, follow the
[configuration guide](configuration.md) and check the selected
[application providers](application-sources.md). The Developer role adds
`podman-compose` and `uv` to Dakota's Podman installation. You can
change roles with `finite-configure` on the same GNOME installation.

## Validate an ISO

For a publishable GNOME change, push `fix/dakota-qualification/<topic>`
and open a draft against `main`. Confirm the PR includes a
[governed change](../scripts/ci/governed_tree.py). Keep it out of the
queue until **Qualify Finite GNOME** passes on the exact head. A manual
run on main can validate changes but cannot authorize publication.
Follow the [qualification and publication procedure](dakota-physical-pilot.md#qualify-and-publish-an-image)
for review, merge and the two publication steps.

Compare the [installed Home Manager evidence](gnome-closure-verification.md)
from both providers with the [signed origin inventory](gnome-inventory.md).
Check [physical hardware](dakota-physical-pilot.md#record-the-result)
separately after a [clean installation](gnome-transition.md).

### Unpublished Vintage validation

Use **Build Finite** on a validation branch with one Vintage target and
`qualify=true`. For example, if your branch is `qualification/foundation`,
run the following command.

```bash
gh workflow run build.yml --ref qualification/foundation -f target=finite-vintage-dev -f qualify=true
```

The hosted runner builds the selected image, installs it in a disposable
Secure Boot VM and retains receipts in the `image-*` artifact. Check
`vm-local-fresh/initialized-home.json` for the installed Foundation
revision and content hash. These results cover branch validation only.
Protected main can [recover a retained Vintage candidate](ci-and-releases.md#build-and-validate)
by exact run and digest. Native builds have ended.
