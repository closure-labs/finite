# Foundation delivery

Finite selects the Foundation maintenance branch in
[`sources/foundation-release-line`](../sources/foundation-release-line), currently
`release-0.6`. It builds the exact source revision and content
hash in [its Tack lock](../.tack/pins.lock.json). The resolver evaluates Foundation
with its own pinned Home Manager dependencies. Finite's `flake.lock` covers
Finite's remaining Nix tools.

## Finite's acceptance policy

The [scheduled updater](../.github/workflows/update-foundation.yml) selects the
exact tip of the configured maintenance branch, including commits ahead
of its latest tag. It requires a successful
`CI gate` in the latest attempt of Foundation's canonical
`.github/workflows/check.yml` push run for that branch and commit. The declared
source version must belong to the configured series. It keeps the existing pin
while the branch or its CI is pending.

An explicit tagged release requires matching source version metadata and a
successful `Release validation / CI gate` in the latest attempt of Foundation's
canonical `.github/workflows/release.yml` tag-push run for that exact revision.
A pending or failed qualification leaves the current pin in place. Drafts,
prereleases, and manual workflow runs cannot qualify a release.

Development consumers can set the tracking file to `main`. An existing main
pin follows the exact canonical main push with a successful `CI gate`.
An existing release pin stays fixed in that mode unless a maintainer explicitly
selects a newer release.

The updater verifies the immutable source, forward ancestry and a nondecreasing
version. It rechecks the selected ref and its CI attempt before writing.
Every proposal updates `.tack/pins.lock.json` and `sources/foundation.json`.
A branch proposal writes the maintenance branch URL to `.tack/pins.toml` and
records the branch and CI attempt in the receipt. A tagged proposal records the
exact tag URL, release ID, and tag-push CI attempt. The hashed Foundation tree
includes the lock for its Home Manager dependencies.

The workflow opens or refreshes a proposal with the scoped Decider identity
after upstream validation. Scheduled release-line proposals and explicit version
proposals have separate automation branches. Finite requires maintainer approval
and the protected merge queue. This workflow stops at PR creation.

## Check and propose an update

On a provisioned build host, use the same launcher as CI to preview
the configured selection.

```bash
nix shell --file lib/ci-tools.nix ci-foundation-update -c finite-update-foundation --check
```

To switch to a published release or advance a release pin, pass the exact tag.
Replace `vX.Y.Z` with the released version.

```bash
nix shell --file lib/ci-tools.nix ci-foundation-update -c finite-update-foundation --check --version vX.Y.Z
gh workflow run update-foundation.yml -R closure-labs/finite --ref main -f version=vX.Y.Z
```

Omit `--check` when preparing the files in a local checkout. To switch the
scheduled updater to a new series, change the tracking file in a reviewed Finite
PR, such as to `release-0.7`. An explicit `--version` leaves that policy in place.
When the latest published tag predates the currently selected commit, wait for a
forward release that includes it.

Tack's general `update` command discovers upstream pins. Use the qualified
updater for this pin so the proposal carries the matching CI evidence. Nix's
general flake lock updater covers the remaining Finite inputs.

For a public-source proposal without GitHub CLI credentials, explicitly set
`FINITE_FOUNDATION_PUBLIC_API=1`. This selects unauthenticated, read-only requests
to the official GitHub API without redirects. It preserves qualification,
ancestry or source validation. The default remains the
GitHub CLI transport used by the scheduled workflow. Neither mode falls back to
the other after an authorization failure. Public rate limits fail closed within
the same bounded retry budget.

## Qualify a GNOME ISO

A successful Foundation CI run covers the source. The updater branches
use the `automation/` prefix. Only a push to `fix/dakota-qualification/<topic>`
runs [Qualify Finite GNOME](../.github/workflows/dakota-pilot.yml) with
a revision eligible for publication. When preparing an ISO, include the
reviewed pin in a [governed qualification change](dakota-physical-pilot.md#qualify-and-publish-an-image).
Keep the PR in draft until both providers and final packaging pass.
Merging any new pin changes the qualification inputs. Finish publication
of an earlier candidate before merging if you still intend to ship it.

The [exporter](../scripts/dakota/export-foundation.sh) compares the Home
Manager template with the selected Foundation revision and exports the
Nix store paths needed for setup. The [first boot service](../files/dakota/iso/first-boot.py)
verifies the embedded archive and installed paths before enabling the
desktop services. Review the [installed Home Manager evidence](gnome-closure-verification.md)
from both providers. The signed bootc origin inventory covers a different
set of files.

## Installed Home Manager configurations

First login seeds an editable personal flake from the installed tools.
Activation can download packages. Updating the OS leaves existing personal
configurations in place. The [personal updater](configuration.md#update-foundation)
uses the account's own channel and lock. Its revision can differ from the
one shipped on the ISO. Compare the exact commit and content hash when
investigating a package issue, even if both report the same version.
