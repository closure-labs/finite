# Foundation delivery

Finite tracks the Foundation maintenance branch in
[`sources/foundation-release-line`](../sources/foundation-release-line), starting
with `release-0.6`. It builds the exact source revision and content
hash in [its Tack lock](../.tack/pins.lock.json). The resolver evaluates Foundation
with its own pinned Home Manager dependencies. Finite's `flake.lock` covers
Finite's remaining Nix tools.

## Finite's acceptance policy

The scheduled updater selects the exact tip of the configured maintenance
branch, including commits ahead of its latest tag. It requires a successful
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
and its own image, bootstrap, security and merge queue checks before adoption.

## Check and propose an update

Use the same launcher as CI to preview the configured selection.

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
to the official GitHub API without redirects; it does not change qualification,
ancestry or source validation. The default remains the
GitHub CLI transport used by the scheduled workflow. Neither mode falls back to
the other after an authorization failure. Public rate limits fail closed within
the same bounded retry budget.

## Installed Home Manager configurations

The image includes the exact locked Foundation source. Boot and first login do
not resolve a moving branch, and an OS update does not rewrite an existing
personal configuration. Personal updates are explicit, staged operations owned
by Foundation. Its generated consumer and status, update and rollback commands
use the personal `flake.lock`. Finite's maintenance-branch setting controls
the source shipped in the OS. Foundation's manual `finite-home-update` keeps
its own source-selection and ancestry checks. A future personal Tack migration
needs support across those commands and compatibility with existing user
configurations.

For a selected release, the image and the exported initializer and scaffold pass
the release tag and qualification receipt to Foundation. With a release-aware
Foundation, a new personal configuration declares that tag and locks its exact
commit and content hash. Older published versions, including `v0.5.1`, already
contain their original initializer and update behavior. Finite can still select
those versions for its image, and first-login tag pinning requires a Foundation
release with support for release metadata.

The Tack migration preserved Finite's reviewed Foundation revision
`53f279bc4d6d62515035718a657e91b67ca92f09`, hash and existing upstream CI evidence.
[Foundation qualification](https://github.com/closure-labs/foundation/actions/runs/47199914416)

## Rollout boundary

The initial implementation preserved the reviewed Foundation 0.5.1 lock at
`b72d5abfb1199baca777fdb34c16d30ec0b4747a` while changing its declaration to main.
The first qualified proposal advances to
`5c0cd8d0fcb96613780ce7ac77e3fa4630558cea`, still milestone 0.5.1, using canonical
main-push [run 40622556987, attempt 1](https://github.com/closure-labs/foundation/actions/runs/40622556987).
The original flake-based updater used live public API reads, exact source and
closure validation, and main/CI revalidation around the lock update.

Every newer source proposal must supply full live qualification evidence through
the updater. Offline fixtures exercise the qualification and rollback contract;
they are not a substitute for that end-to-end run. Both supported API transports
check canonical workflow metadata, the current run attempt and gate. No manual
source adoption bypasses those guards. Finite's hosted image, bootstrap and
security checks must still pass before review and any explicit merge decision.
