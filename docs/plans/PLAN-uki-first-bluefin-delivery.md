# Secure delivery plan for UKI-first Finite

Ship `finite-native` on digest-pinned Bluefin Classic with Secure Boot,
strict composefs integrity, LUKS2, enforcing SELinux, and the pinned
Determinate Nix runtime. Keep the legacy GRUB route usable throughout the
workstation cutover. Evaluate Fedora-packaged upstream Nix on a separate
BlueBuild candidate after the release path is established.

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
[Runbook](../workstation-native-migration-runbook.md)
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

Use [Build Finite](../../.github/workflows/build.yml) on protected main to
build the root, seal the UKI, independently verify the final OCI root and
produce the ISO. Keep signing keys in protected environments. Reuse the
reviewed exact-production migration harness from the historical rehearsal.
The current validation workflow builds disposable media, so wire a consumer
for the production ISO and its receipts before relying on it as a release
gate. Arrange same-run artifact access or an authenticated handoff to keep
qualification tied to the producing run and attempt. The current ISO upload
is dispatch-only, so verify the chosen path retains the bytes long enough
for qualification and recovery.
[Validation workflow](../../.github/workflows/native-migration-rehearsal.yml)
[Boot signing boundary](../boot-signing.md)

In the same source revision, extend Build Finite's scan, attestation, signing,
and promotion jobs to accept `finite-native` under the receipt requirements
used for `finite-native-dev`. Reserve the public tag write for step 4. When
creating a channel with no published predecessor, bind lifecycle testing to
an explicitly reviewed signed stable native baseline with a distinct root.
Once the tag exists, qualify against its actual published digest.
[Native publication validator](../../scripts/bluebuild/native-publication.py)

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

On the XPS, start with a read-only inventory of deployments, disk layout,
firmware entries, and BootOrder. Verify the backup and recovery credentials,
the enrolled production MOK, and the working legacy boot. Test the exact
qualified rescue media. If the existing native deployment is usable, use it
to stage the signed candidate by digest. Apply the parallel migration only
where a workstation still has the matching legacy-only layout and needs it.

Record an attended boot into the signed candidate, the real graphical
prompt, the return to legacy, and a native update and rollback. For a new
parallel install, retain the cold readback and one-time BootNext results too.
Keep the recorded BootOrder during staging and retain the proved legacy
fallback through acceptance. If a checkpoint fails, pause promotion and
recover through the legacy route in the runbook. After acceptance, promote
the approved digest, read back the tag and its signature, and retain the
previous accepted digest for recovery.
[Workstation runbook](../workstation-native-migration-runbook.md)

Record elapsed time from merge to qualification and from approval to public
tag verification on the first protected-main release. Keep artifact transfer,
VM time, and retry time visible when evaluating Streamline's savings.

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
