# Secure delivery plan for UKI-first Finite

This historical plan covers the legacy `finite-native` image on digest-pinned Bluefin
Classic with Secure Boot, strict composefs integrity, LUKS2, enforcing
SELinux and the pinned Determinate Nix runtime. Finite has retired Native
production and workstation conversion. For earlier releases, use the
[media verification and withdrawal guide](../native-stable-promotion.md).
For Finite GNOME, follow the
[clean ISO installation guide](../gnome-transition.md).

## 1. Land the staging readback

Keep the composefs readback, its rehearsal call site, the regression, and the
operator instructions in one small change. Run those checks on the exact PR
head and merge group. A fixture must stop staging on a mid-read `EIO` before
deployment mount or boot activation. The successful path must read through EOF.

The [Streamline PR](https://github.com/closure-labs/finite/pull/516) passed
source checks at `9fd7172`. The readback patch is local as of this plan. The
historical production rehearsal passed 24 stress rounds on kernel
`7.3.6-300.fc45.x86_64`, which both Streamline native recipe pins also declare.
Use those receipts as a baseline for the next qualification.
[Historical trials](../native-rollout-progress.md#historical-boot-trials)
[Historical production evidence](https://github.com/closure-labs/finite/actions/runs/46503896711/artifacts/15420474305)

## 2. Harden the privileged Nix bootstrap

Use an image-owned verifier to check the full executable closure against
image-owned digests before the first invocation from persistent `/nix`.
Evaluate moving the privileged runtime into the sealed image if the verifier
would still leave an executable dependency sourced from unchecked state.
Verify the staged closure before store registration and before changing the
default profile. Run this work in parallel with the qualification wiring in
step 3. Include both changes in the source revision that is qualified.

Require fresh and existing-store boots, an interrupted bootstrap and retry,
rejection of a mismatched runtime or library before execution, and preserved
profiles and GC roots after upgrade and rollback. Exercise daemon socket
activation under enforcing SELinux, sandboxed user builds, signed NAR
acceptance and rejection, and the completed-download HTTP 416 regression.
[Bootstrap implementation](../../files/system/usr/libexec/finite/install-native-nix-runtime)
[Existing Nix qualification](../native-nix-resume-backport.md)

## 3. Qualify the exact signed candidate and its ISO

The [former Build Finite job](https://github.com/closure-labs/finite/blob/0f97b09c5dc0ba010f96e96187815b5935583686/.github/workflows/build.yml)
built the Native root, sealed the UKI, independently verified the final
OCI root and produced the ISO. The [production rehearsal](https://github.com/closure-labs/finite/blob/0f97b09c5dc0ba010f96e96187815b5935583686/scripts/native-installer/hosted-production-migration.sh)
used the same ISO and receipts as the fresh-install job. Both hosted
rehearsals have ended. The [Native evidence checker](../../scripts/bluebuild/native-publication.py)
still requires the matching Btrfs receipt for Native Stable.
[Boot signing boundary](../boot-signing.md)

| Check | Required evidence |
| --- | --- |
| Artifact identity | Reviewed revision, producer run and attempt, OCI digest, composefs root digest, UKI hash, boot certificate fingerprint, and ISO checksum tied to the installation manifest. Verify the actual rescue and installed kernels carry the Btrfs fix. |
| Fresh install | Production ISO boots with Secure Boot and installs onto an encrypted root. Require strict composefs integrity, enforcing SELinux, EFI refresh, and correct UKI placement on XBOOTLDR. |
| Unlock and lifecycle | Record fresh graphical and Escape-to-details prompts and the recovery-key boot. Stage the exact candidate from the signed predecessor, witness the upgraded graphical boot, and boot the restored predecessor after rollback. Check `/etc`, `/var`, and shared `/nix` persistence. |
| Workstation-layout Btrfs | Complete 24 stress rounds at 256 MiB per file with clean verity and control readbacks and zero new fs-verity corruption messages. Perform cold readback during migration, recover from the shrink, EFI-write, and boot-selector interruptions, then boot native via BootNext and return to the legacy default. |
| Release authority | Bind the scan, review, OCI signature, and provenance to the candidate digest. On retry, resolve the original producing attempt and recheck the intended channel and its predecessor before promotion. |

Stop on any `EIO`, new fs-verity corruption message, artifact identity
mismatch, failed boot checkpoint, or unexpected disk geometry. Retain the
failure evidence, diagnose it, and repeat the full qualification after
remediation. A clean rescan cannot clear a failed staging attempt.

## 4. Promote stable native after hardware acceptance

The original acceptance plan covered the signed candidate, the real graphical
unlock prompt, a Native update and rollback, and the existing legacy fallback.
The [Native Stable media guide](../native-stable-promotion.md) records
the first production timings, published digest and historical evidence.
For retained media, verify the existing receipts and signatures. Never
rerun a retired publisher to recreate missing evidence.

## 5. Pilot Fedora-packaged upstream Nix

Start with the Fedora Nix RPMs already used by the shared BlueBuild recipe.
Build a separate native candidate that runs the Fedora daemon from the sealed
root. Reuse the image-owned `/nix` mountpoint, keep the store on encrypted
persistent storage, and order the vendor service and socket after that mount.
Keep builder identities and cache trust settings under image control. The
community and Determinate OSTree installers are useful integration references
for the mount and SELinux policy.
[Fedora Nix daemon](https://packages.fedoraproject.org/pkgs/nix/nix-daemon/)
[Community OSTree planner](https://github.com/NixOS/nix-installer/blob/main/src/planner/ostree.rs)
[Determinate OSTree planner](https://github.com/DeterminateSystems/nix-installer/blob/main/src/planner/ostree.rs)

Use a disposable copy of the shared store for the first migration test. Under
enforcing SELinux, confirm a fresh install, a switch from Determinate with
existing users and profiles, and rollback to Determinate with working store
database access, GC roots, and Home Manager generations. Reuse the sandboxed
build and signed NAR tests from step 2. Switch production providers only
after both migration directions pass and the upstream package demonstrates
the required cache-resume behavior. Keep the signed UKI and composefs boot
path independent of the Nix provider.
