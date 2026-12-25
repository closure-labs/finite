# Native completed-download recovery draft

Determinate Nix 3.24.1 can receive a complete HTTP response body, lose the
terminal chunk/stream marker, and resume at the completed length. Its HTTP 416
response then fails substitution. The temporary native backport accepts only
a successful GET transfer with prior bytes and a valid Content-Range total
exactly equal to the delivered length. Other 416 responses remain errors.

Track [NixOS/nix#16722](https://github.com/NixOS/nix/pull/16722),
[NixOS/nix#17084](https://github.com/NixOS/nix/pull/17084) and
[DeterminateSystems/nix-src#750](https://github.com/DeterminateSystems/nix-src/issues/750).
The source pinned by
[Determinate 3.25.0](https://github.com/DeterminateSystems/determinate/releases/tag/v3.25.0)
still lacks the completed-download recovery. The installer-version assertion
couples the installer to the patched runtime until a released fix passes both
the transfer fixture and the signed-NAR guest check.

## Community Nix on Finite GNOME

The [NixOS 2.36.1 release](https://github.com/NixOS/nix/releases/tag/2.36.1)
also fails the completed-download test. Finite builds that revision using
its own locked Nixpkgs and package scopes. The community and Determinate
implementations have different transfer callbacks, so each has a separate
patch. The community change accepts one unambiguous `Content-Range: bytes */N`
on a successful curl transfer only when the resumed GET already delivered
exactly `N` bytes. A malformed, missing or duplicate header fails the transfer.

[`sources/dakota-community-nix.json`](../sources/dakota-community-nix.json)
pins the release commit, source tree, patch, original and patched
`filetransfer.cc` hashes, and expected CLI store path.
[`lib/community-nix-backport.nix`](../lib/community-nix-backport.nix)
rebuilds the CLI against the patched store library. A separate unmodified
installer runs on a clean VM to test upstream OSTree integration.

Each patched runtime uses its pinned BLAKE3 library without the optional
oneTBB backend. During startup, oneTBB 2022.3.0 opens
`/proc/sys/vm/nr_hugepages` even with `TBB_MALLOC_USE_HUGE_PAGES=0`.
Omitting this backend avoids the probe for both providers. This also
affects standard images that use the same patched Determinate CLI.
Large BLAKE3 hashes may take longer. Build concurrency and garbage
collection are unchanged.

The same pin records the before and after hashes for `globals.cc`.
Determinate's shared build verifies its own pair of hashes in
`lib/native-nix-backport.nix`. The Foundation UKI sets
`FINITE_DAKOTA_NO_KVM=1` for both providers' daemons and native clients.
This skips the early device probe that would advertise KVM to builds
before Nix reads its configuration. The stock ISO and standard
images retain automatic feature detection. This change is independent of the
transfer fix and must be evaluated separately when retiring that fix.

The UKI service for either provider also requires a user namespace on the real
builder clone. This avoids a separate sysctl probe and prevents a fallback
to a build without a user namespace. The service rejects disabled or
relaxed sandboxing and enabled fallback. The UKI trial checks the build
account mapping in the sandbox and still requires the private store,
host configuration and KVM device to be absent. The stock CLI keeps
the upstream namespace detection code.

Run the same runtime fixtures as ISO preparation and the trusted cache writer.

```bash
nix build --impure --no-link --file scripts/dakota/provisioning-payload.nix 'runtime^out' 'communityRuntime^out'
bash scripts/dakota/check-provider-runtime.sh determinate
bash scripts/dakota/check-provider-runtime.sh community
```

The checks reject a runtime closure containing oneTBB, verify a 1 MiB
BLAKE3 test vector and exercise the KVM opt-out. The transfer fixtures
use disposable local stores and cover range parsing, interrupted
downloads, signatures and hash rejection. ISO preparation also compares
the realized executable and library against the staged receipts. It rejects
a hash mismatch even if the Nix store paths agree. The UKI tests check
the active daemon's mapped library, systemd service, mount namespace and
inherited sandbox settings. When changing the pin, verify a newer release with
these checks before retiring the patch. The Determinate retirement switch
below is independent of this pin.

### Import locks

Both patched runtimes also retire their own fresh import lock after
rejecting a corrupt NAR. The 416 test alone cannot demonstrate this.
Run `scripts/bluebuild/check-native-nix-nars.py` with `--check-rejection`
and a disposable `--isolated-selftest` directory for each candidate.
This checks that a failed import leaves no new lock, preserves a
pre-existing lock and allows a valid retry of the same signed path.
The [UKI notes](../experiments/dakota-foundation/procfs.md#rejected-imports)
describe the stale locks observed during provider switches.

## Workflow privileges and verified results

Run isolated transfer and signed-NAR fixtures as an ordinary user with a
private temporary store. In the Fedora preflight container, UID 0 with all
capabilities dropped stopped at a store ownership error before contacting the
fixture server. The unprivileged account lets the fixture reach the transfer.
The Fedora round-trip guest uses its existing fixture account for the isolated
signed-NAR check and uses root for deployment switches and rollback.

On 2026-12-05, both binaries reached `Range: bytes=262144-` under UID 1000
using the same loopback fixture. Fedora Nix `2.35.6-1.fc45` with libcurl
`8.21.0-9.fc45` exited 1 with HTTP 416. The patched Determinate Nix `3.24.2`
exited 0 and the fixture verified the stored payload hash. In the separate
signed-NAR fixture, the patched binary also accepted the two signed cases and
rejected the unsigned, wrong-key, and bad-hash controls. Fedora Nix stopped at
the signed completed-download case. The runtime backport still applies to
both the standard and DX images built from the shared base recipe, across
OSTree and native delivery.

The hosted CI setup uses the official Determinate action. The updater fetches
a released binary with local builds disabled. The image jobs share the locked
payload containing the patched runtime and can reuse an authenticated artifact
for the same derivation from protected `main`. The production VM uses a trusted
client for its signed-NAR test against the installed daemon, since the client
must pass the fixture's temporary substituter and signing key to that daemon.

## Runner settings and retry

The stock Fedora binary reproduced HTTP 416 with `http2 = false` and both
three and eight `download-attempts`. One attempt stopped at the interrupted
response and saved no payload. The retry limits and protocol setting cannot
recover a completed transfer whose end marker was lost.

The hosted source check can retry the entire Nix command within its existing
retry budget. It requires an earlier interrupted transfer for the exact URL
with a nonzero resume offset before retrying HTTP 416. A fresh command can
recover from a transient interruption if the cache subsequently sends a
complete response. In the loopback test, the first stock Nix command failed
on HTTP 416, then a fresh command requested the whole file and the test
verified its bytes. The workflow still fails for persistent errors or any
reported integrity failure.

## The switch

`sources/determinate-nix.json` has a required `nativeBackport` field:

- an object `{"revision", "patchSha256"}` keeps the backport. `revision` must
  equal the locked `native-nix` flake input and `patchSha256` the bytes of
  `patches/nix/completed-resume-416.patch`; `lib/native-nix-backport.nix`
  asserts both, together with installer version 3.25.0.
- `null` retires it. Nothing else has to change in the same commit.

What each consumer does with the two values:

| Consumer | Object (today) | `null` (retired) |
| --- | --- | --- |
| `lib/image-payload.nix` | Adds `nix-runtime/` and `runtime.json` | Adds neither. `native` is referenced only inside the guarded text, so the `native-nix` input is never evaluated or built and the payload is a few fetches and copies |
| `files/scripts/lib/install-determinate-nix.sh` (image build) | Requires `nix-runtime/`, installs it into the default profile | Requires that `nix-runtime/` is absent and keeps the Nix the pinned installer installed |
| `install-native-nix-runtime` (`finite-nix-runtime.service`, every boot) | Verifies and selects the pinned runtime | Logs one line and exits 0 without touching the store, database or profile |
| `scripts/bluebuild/vm-acceptance.sh` | Runs the guest check without arguments | Runs it with `--retired` |
| `scripts/bluebuild/check-native-nix-guest.py` | Binds client, daemon and libnixstore to `runtime.json` | Requires that no runtime is shipped, that the default profile selects a `determinate-nix` store path, and that the running daemon is that same binary |
| `scripts/bluebuild/vm-functional.sh` | Signed-NAR controls against the pinned runtime | The same controls, including complete-body/416, against the profile's Nix |
| `finite-source-update` | Refuses an installer version other than the coupled one | Updates normally and never turns the switch back on |

Payload and pin must agree in both directions. A pin that declares the backport
with a payload that lacks the runtime fails the image build and the guest
check; so does a retired pin with a leftover runtime. A pin without the field
is rejected, not read as retired.

The unit `finite-nix-runtime.service` and its ordering stay in place in both
states, so no unit dependency changes when the switch flips.

Adding the field changed the payload derivation once: the pin file itself is
copied into the payload. The native runtime derivations are not affected,
because the new assertions never enter a derivation and the manifest receives
the same revision string from the pin that was previously a literal.

### What retiring entails

1. [Prepare a legacy pin change](#prepare-a-legacy-pin-change) that sets the
   switch to `null` and bumps the installer to the release with the proven fix.
2. Before merging a change to `sources/determinate-nix.json`, qualify both
   images and run the Secure Boot VMs. The signed-NAR complete-body/416
   control then runs against stock Nix and is the guest verification this
   document requires. It must pass before merge.
3. Prerequisite: `scripts/bluebuild/shared-payload.py` must already accept a
   payload without `nix-runtime/` when its pin is retired (the `complete()`
   check, see `docs/shared-image-payload.md`). Confirm that change has merged
   before the retiring change is queued.
4. Hosts upgraded from an image with the backport keep the patched 3.25.0
   runtime already selected in their persistent default profile. The retired
   service does not replace, downgrade or remove it; it has the fix. Fresh
   installations get the installer's Nix from the seed.
5. Afterwards, the manual cleanup in "After the switch pull request merges".

## Upstream watcher

The [organization worker](../.github/upstream/README.md) reuses the weekly
observer and checks both Dakota providers independently. It requires further
runtime tests before proposing a draft. During the seven-day shadow period
the original schedules stay enabled.

`.github/workflows/update-determinate-nix.yml` checks upstream weekly. To
refresh the evidence, run `gh workflow run update-determinate-nix.yml --ref main`
in `closure-labs/finite`. Both triggers report evidence without resolving an
installer, requesting queue credentials or opening a pull request.
GNOME uses the separate `sources/dakota-determinate-successor.json` pin.

Both scheduled and manual runs execute
`finite-source-update native-backport-watch`, which is
`scripts/ci/native-backport-watch.py`. The watcher is read-only and reports
`released` only when all four conditions hold, checked in this order:

1. DeterminateSystems/nix-src#750 is closed. Either NixOS/nix#16722 is
   closed or the competing NixOS/nix#17084 has merged.
2. The newest stable nix-src release (`vX.Y.Z`, not a draft or prerelease) was
   published after #750 closed.
3. Content proof: `src/libstore/filetransfer.cc` at that tag contains the
   status `416`, the `content-range` header, the `bytes */` form and a
   comparison with `writtenToSink`. Issue state alone is never trusted. These
   tokens match the patched 3.24.3 source and none of them matches the stock
   3.24.3 source.
4. Behaviour proof: `tests/nix/completed-resume-416.py` passes against the
   released binary and reports that release's version.

The first three checks must pass before the binary test runs. The watcher
prints JSON with the evidence for every condition and writes one line to
the step summary. A failed lookup or malformed response fails the check.

The released binary is fetched with
`nix build --max-jobs 0 github:DeterminateSystems/nix-src/<tag>#default`.
`--max-jobs 0` forbids building, so a cache miss is reported as "not released"
instead of starting the source build this watcher exists to remove. On
2026-11-29 that command substituted 3.24.3 from the FlakeHub cache on a
workstation; whether the workflow's runner can read the same cache is confirmed
only by the first run that reaches condition 4.

### The reproducer

`tests/nix/completed-resume-416.py [nix-prefetch-url | directory]` needs only
an installed Nix. A local server sends the whole payload as a chunked 200 with
`Accept-Ranges: bytes`, closes without the terminating zero-length chunk, and
answers the resumed range request with 416 and `Content-Range: bytes */<length>`.
The download goes to a throwaway store below a temporary directory. Exit 0
means the client stored the expected bytes. Exit 1 requires the designed
exchange and a terminal `HTTP error 416` for the exact fixture URL. Exit 2
covers inconclusive results, including timeouts and unrelated errors. Stock
Determinate Nix 3.24.3 exits 1 with `HTTP error 416`. The fixture can test any
installed Nix.

### Prepare a legacy pin change

Only prepare a change if a remaining Vintage build needs it. From a clean
checkout with Nix, jq and an authenticated GitHub CLI, rerun the checks
locally. Save the report and a proposed review body outside the checkout.

```bash
set -euo pipefail
tool=$(nix build --file lib/ci-tools.nix ci-source-update --no-link --print-out-paths)
evidence=$(mktemp -d)
"$tool/bin/finite-source-update" native-backport-watch "" "$evidence/review.md" >"$evidence/report.json"
jq -r .summary "$evidence/report.json"
```

For `not-released`, keep the coupled installer and backport. For `released`,
use the proven version in the same shell. The updater checks that the latest
installer matches it exactly before changing the pin and retiring the backport.

```bash
version=$(jq -er 'select(.status == "released") | .version | select(type == "string" and length > 0)' "$evidence/report.json")
FINITE_RETIRE_NATIVE_BACKPORT="$version" "$tool/bin/finite-source-update" determinate-nix
git diff -- sources/determinate-nix.json
```

Review the diff and include `$evidence/review.md` in the pull request.
Complete the [image and Secure Boot checks](#what-retiring-entails) and
obtain human approval. If the report already says `retired`, an ordinary
installer refresh uses `"$tool/bin/finite-source-update" determinate-nix`
without the retirement variable.

### After the switch pull request merges

Review the independent Dakota pins and the import-lock test before
removing shared inputs. Use an ordinary reviewed change for cleanup.

1. Keep the `native-nix` input in `flake.nix` and `flake.lock` while the
   Dakota provisioning payload still imports it.
2. Remove `lib/native-nix-backport.nix` and individual patches only after
   their last consumer retires. Community Nix also uses `patches/nix/`,
   including `rejected-import-lock.patch`. Keep the selectors and tests
   for every active input.
3. Delete the guarded text in `lib/image-payload.nix` and the pinned branches
   in `install-determinate-nix.sh`, `install-native-nix-runtime`,
   `check-native-nix-guest.py`, `vm-acceptance.sh` and `vm-functional.sh`.
   Decide then whether `finite-nix-runtime.service` is still wanted.
4. Delete the `nativeBackport` field, the watcher workflow,
   `scripts/ci/native-backport-watch.py` and its test. Keep
   `tests/nix/completed-resume-416.py` as the regression check.
5. Archive this document.

## Source and runtime

The 3.24.2 candidate source is revision `f43bee4f45c2d42e7d1f4e37908ec5c7bb0fdba1`, with its own
locked Nixpkgs graph. The existing component API overrides only libnixstore's
patch phase. It verifies both original and patched source hashes. The patched source bytes match the successful controlled native run
<https://github.com/closure-labs/finite/actions/runs/41370314883>.

The image carries the runtime closure, native closure registration and hashes
of the executable and library. As with the existing installer seed, the OS
signature authenticates these local files. The native registration API and
`nix-store --verify-path` import/check that seed; no network substitution
signature flag, public trust key or global cache policy is changed.

Fresh image assembly installs the runtime into the existing default profile.
Before daemon startup, a service also migrates preserved Nix state, checks all
closure hashes, and uses native nix-env profile replacement. Existing store
bytes are never overwritten. Certificates must remain byte-identical. Unknown
profile formats fail closed. Nixd uses the same default profile to spawn the
daemon. Guest checks independently bind both the client and running daemon ELF
and libnixstore to the image's expected hashes.

## Validation and normal pipeline

Ordinary PR updates retain the full source/runtime checks. The protected merge
queue performs selected fresh-image VM validation, including Secure Boot,
encrypted root, SELinux and required Home Manager/Homebrew checks. The signed
NAR fixture covers ordinary and complete-body/416 substitution, unsigned and
unknown-key rejection, and corrupted data rejection. Its keys are ephemeral,
with per-command trust in disposable guests only.

The focused integration preserves these entry points and the existing queue
time limit. It does not add the isolated branch's manual-dispatch routing or
force another persisted-state VM into the queue. The existing PR-local
predecessor fixture receives its inert, never-started container command fix.

Verified hosted evidence is retained separately:

- [Finite fresh installation and preserved-Nix migration](https://github.com/closure-labs/finite/actions/runs/41408057981):
  the digest-pinned, signature-verified predecessor client was replaced, its
  state remained after reboot, and client/daemon hashes and SELinux types matched.
  Both cohorts passed all five signed-NAR controls using the same candidate ISO.
- [Finite-dev host-space validation](https://github.com/closure-labs/finite/actions/runs/41431341112):
  source checks, fresh installation, signed-NAR controls and functional
  initialization passed. Native runtime hashes matched the finite evidence.

These are isolated guest validations, not signed production OS-upgrade,
deployment or kernel-transition proof. Production signing and promotion remain
subject to the existing independent gates. An updated PR head requires fresh
human review; retained results do not replace that authority.

## 3.24.2 coordinated candidate

The installer and native runtime pins move together to 3.24.2. The upstream
completed-resume fix is not yet merged, so the backport remains. The 3.24.2
filetransfer.cc bytes match the original guarded hash, and the unchanged patch
still produces the guarded patched hash. Both version/revision assertions and
all migration, signature and guest checks remain required.

The hosted evidence above is historical 3.24.1 evidence, not validation of this
candidate. Fresh installation, preserved-state migration and all signed-NAR
controls must pass for this new runtime before merge is recommended.

## Host-space handling

Local validation removes only its owned OCI export after successful ISO
construction and checksum recording. It preserves the ISO and manifests for
subsequent VM use. Before functional initialization, it reclaims only unused
cache from this job's completed, named `bluebuild` builder using native Buildx
free-space targeting. It then checks actual free host bytes and requires
30,000,000,000 bytes after the guest disk has been installed.

Successful finite initialization grew host-backed VM state by up to 19.1 GB;
the threshold leaves about 10.9 GB of margin without claiming a universal
future workload bound. An unsuccessful prune, unavailable measurement or
insufficient space fails before initialization. Guest disks, Docker images,
Nix stores and production publication cache policy are preserved.

The finite-dev validation reported 9.068 GB reclaimed, measured about 34.48 GB
free before initialization and retained about 15.31 GB afterward. These are
resource measurements, not an end-to-end performance comparison. Disk snapshots
remain bounded, and initializer capture retains its 256 MiB compressed limit.
Evidence-storage errors stay fail-closed while draining guest output so a
diagnostic failure does not conceal the guest verdict.
