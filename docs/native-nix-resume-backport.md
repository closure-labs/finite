# Native completed-download recovery draft

Determinate Nix 3.24.1 can receive a complete HTTP response body, lose the
terminal chunk/stream marker, and resume at the completed length. Its HTTP 416
response then fails substitution. The temporary native backport accepts only
a successful GET transfer with prior bytes and a valid Content-Range total
exactly equal to the delivered length. Other 416 responses remain errors.

Upstream: NixOS/nix#16722; DeterminateSystems/nix-src#750. Both were still open
on 2026-11-29 and the latest release was 3.24.3, so the backport stays. The
installer-version assertion deliberately blocks a newer installer from silently
being combined with this older runtime. The backport is retired through the
switch below once the released fix and its guest behavior are verified.

## The switch

`sources/determinate-nix.json` has a required `nativeBackport` field:

- an object `{"revision", "patchSha256"}` keeps the backport. `revision` must
  equal the locked `native-nix` flake input and `patchSha256` the bytes of
  `patches/nix/completed-resume-416.patch`; `lib/native-nix-backport.nix`
  asserts both, together with installer version 3.24.2.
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

1. Flip the switch to `null`, normally together with the installer bump to the
   release that contains the fix. The watcher described in "Upstream watcher"
   proposes exactly this change.
2. That change touches `sources/determinate-nix.json`, so it takes the full
   path: both images and the Secure Boot VMs. The signed-NAR complete-body/416
   control then runs against stock Nix and is the guest verification this
   document requires. It must pass before merge.
3. Prerequisite: `scripts/bluebuild/shared-payload.py` must already accept a
   payload without `nix-runtime/` when its pin is retired (the `complete()`
   check, see `docs/shared-image-payload.md`). Confirm that change has merged
   before the retiring change is queued.
4. Hosts upgraded from an image with the backport keep the patched 3.24.2
   runtime already selected in their persistent default profile. The retired
   service does not replace, downgrade or remove it; it has the fix. Fresh
   installations get the installer's Nix from the seed.
5. Afterwards, as ordinary reviewed cleanup: delete the `native-nix` input from
   `flake.nix` and `flake.lock`, `lib/native-nix-backport.nix`,
   `patches/nix/`, the guarded text in `lib/image-payload.nix`, the pinned
   branches of the consumers above, and the field itself.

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
