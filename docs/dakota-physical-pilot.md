# Finite GNOME physical pilot

Use a spare x86-64-v3 UEFI machine with TPM 2.0, a blank test disk, and trusted
rescue media. Download the ISO parts, `SHA256SUMS`,
`dakota-iso-qualification.json` and `nix-provisioning.tar.gz`
from the Finite GNOME prerelease linked in the hardware check PR. The ISO
installs the exact signed Dakota image. Use the Nix kit after booting the
installed OS.

For publication, push a branch named `fix/dakota-qualification/<topic>` in
this repository and open a draft PR against `main`. **Keep it out of the
merge queue until Qualify Finite GNOME succeeds on the exact PR head.**
Wait for both providers on stock Dakota and the Foundation UKI, the upstream
installer trial and final packaging. Then obtain the required human
`/decider approve <full PR head SHA>` review and use the merge queue.
If the PR merges too early, a fresh qualification PR is required. Manual
runs on `main` provide validation only.

The qualification workflow retains the pilot kit and evidence for seven days.
The packaging job summary lists the run and attempt to use. A maintainer
can publish an approved revision by dispatching **Publish or withdraw Finite
GNOME ISO** on `main` with `operation=publish` and the exact qualification run,
attempt, and merged PR number. The publisher verifies the hosted receipts,
splits the original ISO, and attests the publication receipt before the release
goes public. The publisher then opens the hardware check PR for that release.
Use `operation=propose` with the exact release tag if PR creation needs a retry.
Use **Re-run failed jobs** on the original publication run to resume its draft.

For a failed hardware check, an eligible Super Admin submits the single-line
`/decider revoke-iso <full PR head SHA>` as a **Comment** review on that PR.
After the required checks and merge queue accept the response, the reconciler
withdraws the exact dedicated GitHub prerelease. Record a passing result in the
PR and close it to keep the release available. Keep recovery keys out of the PR.

The workflow also retains `finite-gnome-validation-inputs-<run>-<attempt>` for
three days after preparation. Its receipt identifies the exact ISO, update
archive, and Nix kit handed to the VM. Use the separate physical pilot artifact
for installation after hosted qualification passes.

To retry the VM on the same revision while the prepared artifact is still
retained, use GitHub Actions **Re-run failed jobs**. The qualification job reads
the original preparation receipt from that workflow run. Its `inputs.json`
preserves the preparation attempt even when the physical pilot artifact name
contains a later qualification attempt.

## Download, verify, and install Dakota

Reassemble the numbered assets in the same directory as `SHA256SUMS`. If you
downloaded only the ISO and Nix files, restrict checksum verification to those
files.

```bash
set -euo pipefail
export LC_ALL=C
cat finite-gnome-dakota.iso.part[0-9][0-9] > finite-gnome-dakota.iso
awk '$2 ~ /^finite-gnome-dakota[.]iso([.]part[0-9][0-9])?$/ || $2 == "nix-provisioning.tar.gz" || $2 == "dakota-iso-qualification.json"' SHA256SUMS |
  sha256sum --check
```

You can also download `finite-gnome-publication.json` and authenticate the
publication receipt using a GitHub CLI version that supports attestations.

```bash
gh attestation verify finite-gnome-publication.json --repo closure-labs/finite \
  --signer-workflow closure-labs/finite/.github/workflows/dakota-iso-reconciliation.yml \
  --source-ref refs/heads/main --deny-self-hosted-runners \
  --predicate-type https://slsa.dev/provenance/v1
jq -er '.assets[] | select(.name == "SHA256SUMS") | "\(.sha256)  \(.name)"' finite-gnome-publication.json |
  sha256sum --check
```

For the Actions validation kit, match `inputs.json` to the reviewed revision,
run, preparation attempt, and Dakota image digests. The ISO builder binds the
ISO to the exact base image manifest and Dakota installer source.

```bash
set -euo pipefail
iso_sha=$(jq -er '.isoSha256 | select(test("^[0-9a-f]{64}$"))' iso/iso-integrity.json)
manifest=$(jq -er '.manifestDigest | select(test("^sha256:[0-9a-f]{64}$"))' integrity.json)
jq -e --arg sha "$iso_sha" '.isoSha256 == $sha' dakota-iso-qualification.json
jq -e --arg manifest "$manifest" '.manifestDigest == $manifest' iso/iso-integrity.json
printf '%s  %s\n' "$iso_sha" iso/dakota-live.iso | sha256sum --check
```

Install to the blank disk with encryption and Secure Boot enrollment selected.
Save the recovery key securely. Use Dakota's instructions for the installer,
MokManager, and enabling Secure Boot. Dakota owns shim, its signing certificate,
the `dakota:stable` update origin, and its bootloader refresh service.

- [Dakota live installer and media documentation](https://github.com/projectbluefin/dakota/blob/a1d710dc4462bb57483be21404d64c51c9961b43/docs/live-iso.md)
- [Dakota Secure Boot commands](https://github.com/projectbluefin/dakota/blob/a1d710dc4462bb57483be21404d64c51c9961b43/README.md#secure-boot)

## Choose Nix after installation

Boot the installed system and extract the verified kit from a user-owned
working directory. Run the standalone hash check below for an Actions
validation kit. For a release download, the public checksum manifest above
covers the same archive.

```bash
sha256sum --check nix-provisioning.sha256
```

A dual-provider release has a schema-2 qualification receipt with successful
stock and Foundation UKI trials for each provider. Earlier kits only contain
Determinate Nix. The command below checks for a dual-provider receipt and
binds it to the downloaded kit. Keep the archive and the verified receipt
together.

```bash
kit_sha=$(sha256sum < nix-provisioning.tar.gz | cut -d' ' -f1)
jq -e --arg kit "$kit_sha" '
  .schema == 2 and .kitSha256 == $kit and
  (.providers | keys == ["community", "determinate"])' dakota-iso-qualification.json
```

Extract the verified kit and choose **one** provisioning command.

```bash
tar -xzf nix-provisioning.tar.gz
```

For Determinate Nix, use the default command.

```bash
sudo bash nix-provisioning/provision-nix.sh nix-provisioning
/var/lib/finite-nix/bin/nix store ping --store daemon
```

To choose community Nix on a fresh installation, use the following
command **instead of** the default provisioning command. The other explicit
choice is `--provider determinate`.

```bash
sudo bash nix-provisioning/provision-nix.sh nix-provisioning --provider community
/var/lib/finite-nix/bin/nix store info --store daemon
```

The community option builds the NixOS 2.36.1 source release with Finite's
[completed-download fix](native-nix-resume-backport.md#community-nix-on-finite-gnome).
The kit carries the patched CLI, daemon and store library for offline use.
Qualification runs the original NixOS installer on its own fresh VM.

Both providers use the [community](https://github.com/NixOS/nix-installer/blob/2.36.1/src/planner/ostree.rs)
and [Determinate](https://github.com/DeterminateSystems/nix-installer/blob/v3.25.0/src/planner/ostree.rs)
OSTree default of `/var/home/nix` for the store, database, profiles and GC
roots. Reserve this path before provisioning. Finite keeps the client wrappers,
service root and receipts under `/var/lib/finite-nix`. Back up both trees.

The stock Dakota ISO leaves the signed root untouched. Client commands and
the daemon see a private bind mount at `/nix`. Run store binaries inside that
namespace. For desktop launchers and Home Manager use the matching
[Foundation UKI](../experiments/dakota-foundation/README.md), which supplies a
system-wide mount and a private systemd service root. Only the signed
Foundation UKI [selects AppArmor by default](../experiments/dakota-foundation/uki/README.md#apparmor-on-the-foundation-uki).
Installing the kit on the stock ISO leaves its kernel arguments unchanged.
The experimental Fedora SELinux overlay has been retired for Dakota.

```bash
/var/lib/finite-nix/bin/finite-nix namespace /usr/bin/findmnt --mountpoint /nix
```

## Existing installations

Re-run the same verified kit and provider to restore missing deployment units.
Changing the provider of an existing installation is blocked. Switching is
tested only on disposable VM disk snapshots. An unsuccessful upstream trial,
including the [completed-download regression](native-nix-resume-backport.md),
blocks publication of the combined kit. A validation artifact alone does not
qualify a release.

For a legacy Determinate deployment with `/var/lib/finite-nix/data`, use the
stock image or the matching new Foundation UKI. The migration accepts the
reviewed Dakota 3.24.5 runtime and the matching current runtime. Make an
offline backup, log out desktop users and stop all Nix clients and builds.
Check available space for a full copy. Leave `/var/home/nix` absent.

```bash
sudo bash nix-provisioning/provision-nix.sh nix-provisioning --migrate-storage
/var/lib/finite-nix/bin/nix store info --store daemon
```

The migration stops socket activation, copies the original store with its
metadata, seeds the verified runtime, and checks store contents before
enabling the daemon. It retains the old store, configuration and units in
`/var/lib/finite-nix/legacy-storage`. Review any local configuration changes
against the new kit defaults before resuming work. See
[recovery guidance](troubleshooting.md#finite-gnome-nix-recovery).

## Enable the webcam on a Dell XPS 13 9350 (2024)

The verified provisioning archive includes an optional installer for the
OV02C10 webcam on the Intel Lunar Lake XPS. This fix was tested with Dakota
`stable-20261210`, kernel 7.3.8, and libcamera 0.8.0. Follow the build and signing
instructions in `nix-provisioning/xps9350-webcam/README.md` to obtain the
module for the running kernel and the patched libcamera library. Enroll the
module signer's public certificate with MokManager if the laptop has not
already enrolled it. Then install both artifacts from the extracted kit.

```bash
cd nix-provisioning
sudo bash xps9350-webcam/install.sh /path/to/signed/intel_cvs.ko /path/to/tested/libcamera.so.0.8
```

After rebooting, open **Built-in Front Camera** in Firefox. Check that the
preview moves, then close and reopen it to verify that capture resumes.

## Record the result

- Verify Secure Boot, systemd-boot Type #1, and the expected strict composefs
  digest with `bootctl status` and `bootc status --json`.
- Verify unattended TPM unlock and a recovery-key unlock using Dakota's
  documented recovery route on the authorized spare. Keep the key out of
  evidence.
- As two ordinary users, ping the daemon and access the same store path before
  updating, after updating, and after rolling back. Record the exact booted
  digest and the surviving store path.

The stock ISO boots the pinned Bluefin Dakota stable release. On disposable
VMs, hosted qualification stages the preceding signed stable image from an
offline OCI archive with `bootc switch`. The `updated` phase checks that
distinct deployment. Rollback restores the exact release shipped on the ISO.
This exercises deployment changes in both directions without installing a
testing image or requiring a downgrade on physical hardware. The kit is
detached after initial provisioning. Later boots check that the service and
shared store survive without reinstalling the kit.

Both Foundation UKI trials must also prove live AppArmor enforcement,
service isolation and GC safety. Each successful UKI boot must pass
the pinned Foundation aspect's privileged verifier. The Home Manager
hook reports status to the user and cannot establish enforcement.
The packaged evidence requires
`appArmorEnforcing`, `serviceIsolation` and `liveGc` for each UKI provider,
alongside the copied-store round trip, HTTP 416 recovery and signed NAR
controls. AppArmor evidence covers the vendor policy. Nix has no dedicated
profile in this release of Dakota.
