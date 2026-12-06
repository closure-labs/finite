# Foundation delivery

Finite can track Foundation's `main` branch or select a published release tag.
It builds from the exact revision and content hash in [its Tack lock](../.tack/pins.lock.json). The resolver evaluates
Foundation with its own pinned Home Manager dependencies. Finite's `flake.lock`
covers Finite's remaining Nix tools. A newer Foundation commit can have the same
milestone version as the installed source.

## Finite's acceptance policy

When tracking `main`, the scheduled Foundation updater proposes the current main commit only after
GitHub's canonical `.github/workflows/check.yml` workflow qualifies that exact
commit in a successful `push` run on `main` in `closure-labs/foundation`.
It checks the newest run and its current attempt, including a successful
`CI gate` job for the same revision. A pull-request, fork, other workflow,
older successful run, failed rerun or pending run cannot authorize a proposal.
Incomplete or inconsistent evidence fails closed. Pending or failed main CI
leaves the existing source in place; there is no fallback to a different commit.
Foundation's main CI can use its documented path-aware checks.

An explicit release selection requires a published, immutable stable release.
The tag must point to a commit with the matching source version and a successful
`Release validation / CI gate` in the latest attempt of Foundation's canonical
`.github/workflows/release.yml` tag-push run for that exact revision. Drafts,
prereleases, and manual workflow runs cannot qualify a selection.

The updater verifies the immutable source, forward ancestry and a nondecreasing
version. It rechecks the selected ref and its CI attempt before writing.
Both policies update `.tack/pins.lock.json` and `sources/foundation.json`.
Selecting a release also writes its tag URL to `.tack/pins.toml` and records the
published release ID and tag in the receipt. The hashed Foundation tree includes
the lock for its Home Manager dependencies.

The workflow opens or refreshes the proposal with the scoped Decider
identity after upstream validation. Explicit version proposals use a separate
branch from scheduled main updates. Finite requires maintainer approval and
its own image, bootstrap, security and merge queue checks before adoption.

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

Omit `--check` when preparing the files in a local checkout. Once Finite merges
a release pin, scheduled and manual runs without a version keep that release
selected. When the latest published tag predates the currently selected commit,
wait for a forward release that includes it.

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
use the personal `flake.lock`. A future personal Tack migration needs support
across those commands and compatibility with existing user configurations.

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
