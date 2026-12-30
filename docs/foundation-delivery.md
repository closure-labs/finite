# Foundation delivery

Finite selects the Foundation maintenance branch in
[`sources/foundation-release-line`](../sources/foundation-release-line), currently
`release-0.7`. It builds the exact source revision and content
hash in [its Tack lock](../.tack/pins.lock.json). The resolver evaluates Foundation
with its own pinned Home Manager dependencies. Finite's `flake.lock` covers
Finite's remaining Nix tools.

## Finite's acceptance policy

The [scheduled updater](../.github/workflows/update-bluefin.yml) selects the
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

The [daily candidate](ci-and-releases.md#daily-finite-candidate) combines
these inputs with verified Dakota changes and Monday's general Nix locks.
The Decider App opens one immutable qualification draft for the selected
inputs. Finite requires maintainer approval and the protected merge queue.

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
gh workflow run update-bluefin.yml -R closure-labs/finite --ref main -f scope=foundation -f version=vX.Y.Z
```

Omit `--check` when preparing the files in a local checkout. To switch the
scheduled updater to a new series, change the tracking file in a reviewed Finite
PR and run the updater to regenerate the matching pin and receipt.
An explicit `--version` leaves that policy in place.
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

Foundation validates its source. The daily updater pushes the exact
qualified pin on a `fix/dakota-qualification/inputs-<hash>` branch to start
[installed ISO qualification](../.github/workflows/dakota-pilot.yml).
A Foundation-only update also requires both providers and packaging.
Wait for the protected review checks and follow the [publication
procedure](dakota-physical-pilot.md#qualify-and-publish-an-image).
Finish an earlier publication before merging a new pin.

The [exporter](../scripts/dakota/export-foundation.sh) compares the Home
Manager template with the selected Foundation revision and exports the
Nix store paths needed for setup. The [first boot service](../files/dakota/iso/first-boot.py)
verifies the embedded archive and installed paths before enabling the
desktop services. Review the [installed Home Manager evidence](gnome-closure-verification.md)
from both providers. The signed bootc origin inventory covers a different
set of files.

### Nami and graphics in the installer

The same export keeps the Nami daemon, a signed catalog and both Mesa
driver trees reachable from the installed Nix GC root. The
[host module](../lib/nami-host.nix) uses the pinned `nix-system-graphics`
module to generate tmpfiles rules. Both the daemon and the account setup
use the Nami binary exported by the selected Foundation revision.
The daily candidate picks up new stable Nami versions once the Foundation
maintenance branch containing the updated package passes its push checks.
Finite takes the version and hash-checked Linux binary from that one
qualified package. The exporter records its version in
`share/finite/nami-version`, checks the executable reports the same stable
`X.Y.Z` version, and checks that the export contains a single Nami package.
The installed guest verifies that the desktop, login shell, Home Manager
generation and daemon use the same executable.

On an installed host, use the [signed stable update](finite-stable-updates.md)
to receive that version of the daemon and host CLI. Running
`nami self-update` can replace the managed daemon and install a competing
graphics rule. `nami update --refresh` refreshes the app catalog independently
of the Nami release.

ISO preparation takes a snapshot of Nami’s `nixos-unstable` channel. The
[catalog builder](../lib/nami-catalog.nix) verifies the compressed index
against the upstream signing key. Hosted preparation reuses that snapshot
for export. Retain the snapshot directory for later rebuilds because the
channel rotates. To test the daemon without networking and reproduce the
tools on a Linux builder with user namespaces enabled, run as a regular user
with the build dependencies already in the store.

```bash
tools=$(nix build --file scripts/dakota/home-tools.nix --impure --no-link --print-out-paths)
bash tests/dakota/nami-catalog.sh "$tools"
snapshot=$(readlink -e "$tools/share/finite/nami-catalog")
nix build --file scripts/dakota/home-tools.nix --impure --offline --no-link --print-out-paths \
  --argstr namiSnapshot "$snapshot"
```

The two builds should report the same store path. Set `FINITE_NAMI_SNAPSHOT`
to the saved directory to use it in a subsequent ISO export.
On the installed system, [nami-daemon.service](../files/dakota/iso/nami-daemon.service)
recreates the driver links after the native mount, checks both Mesa driver
files, seeds the catalog offline and waits for the socket. The installed
guest checks that the service is enabled across reboots. A failed first
start leaves the installer archives
in place for retry. Nami verifies the index again at import and retains an
existing catalog on subsequent boots. The optional icon archive and package
build definitions require network access.

### Existing Finite stable installations

The [stable updater](finite-stable-updates.md) imports the verified Nix
kit and Foundation export from the target ISO, including Nami and both
Mesa driver trees. It refreshes the provider runtime, helpers and service
even when the bootc manifest stays fixed. The existing provider, store and
original installer identity persist.
An explicit handoff lets Finite replace the recognized standalone Foundation
System Manager configuration. Existing accounts retain their own flakes.

## Installed Home Manager configurations

First login seeds an editable personal flake from the installed tools.
The first online activation tries to refresh the catalog before Nami
installs the selected apps. Back up personal modules, `user.nami` and
`nami.lock` before a [clean ISO installation](gnome-transition.md).

The installer and the host migration install
[`/usr/local/bin/ujust`](../files/dakota/iso/ujust).
For [`ujust update` and `ujust upgrade`](configuration.md#follow-the-installed-finite-release),
Finite runs Dakota’s command first. Foundation’s updater then follows the
installed host’s release branch for eligible accounts and activates the
invoking user’s Home Manager generation. The direct
`finite-home-update` command uses the account’s existing channel. Either
path can select a newer revision than the ISO. Compare the exact commit
and content hash when investigating a package issue, even if both report
the same version.
