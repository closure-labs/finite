# Finite GNOME physical pilot

The Finite GNOME ISO includes **Determinate Nix and community Nix**. Choose
community Nix in the live session or leave the default, Determinate Nix.
The first boot of the installed OS sets up the selected provider offline.
You only need the verified ISO on your installation media.

Use a spare x86-64-v3 UEFI machine with TPM 2.0, a blank test disk, and trusted
rescue media. Use the Finite GNOME prerelease linked in the hardware check PR.
[Download and verify the image](#download-verify-and-install-dakota) before
booting it.

**Earlier ISOs** including `finite-gnome-pilot-49546074274-1` from PR #698
still require their matching Nix kit. Use the
[guide for that release](https://github.com/closure-labs/finite/blob/04835fb65ba161ab40e0dd5a05c3e4fdd6f78bfc/docs/dakota-physical-pilot.md).

## Qualify and publish an image

For publication, push a branch named `fix/dakota-qualification/<topic>` in
this repository and open a draft PR against `main`. **Keep it out of the
merge queue until Qualify Finite GNOME succeeds on the exact PR head.**
Wait for both providers on stock Dakota and the Foundation UKI, the upstream
installer trial and final packaging. Then obtain the required human
`/decider approve <full PR head SHA>` review and use the merge queue.
If the PR merges too early, a fresh qualification PR is required. Manual
runs on `main` provide validation only.

The qualification workflow retains the ISO and evidence for seven days.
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
archive, and embedded Nix payload. The Foundation UKI jobs use an internal
copy of that same payload. Stock ISO jobs install from the ISO alone.

To retry the VM on the same revision while the prepared artifact is still
retained, use GitHub Actions **Re-run failed jobs**. The qualification job reads
the original preparation receipt from that workflow run. Its `inputs.json`
preserves the preparation attempt even when the physical pilot artifact name
contains a later qualification attempt.

## Download, verify, and install Dakota

Start in an empty directory. Download `SHA256SUMS`, `iso-integrity.json`,
`dakota-iso-qualification.json` and `finite-gnome-publication.json` from the
same release. Authenticate the publication receipt and its checksum manifest
using a GitHub CLI version that supports attestations.

```bash
set -euo pipefail
gh attestation verify finite-gnome-publication.json --repo closure-labs/finite \
  --signer-workflow closure-labs/finite/.github/workflows/dakota-iso-reconciliation.yml \
  --source-ref refs/heads/main --deny-self-hosted-runners \
  --predicate-type https://slsa.dev/provenance/v1
jq -er '.assets[] | select(.name == "SHA256SUMS") | "\(.sha256)  \(.name)"' finite-gnome-publication.json |
  sha256sum --check
```

### Option 1. Download one ISO

Sign in to GitHub and follow the qualification run link in the release notes.
The final job uploads `finite-gnome-dakota-<run>-<attempt>.iso` and links it
in the run summary for seven days after qualification. Save the file as
`finite-gnome-dakota.iso`. Verify the whole ISO and both receipts against
the authenticated release manifest.

```bash
awk '$2 == "finite-gnome-dakota.iso" || $2 == "iso-integrity.json" || $2 == "dakota-iso-qualification.json"' SHA256SUMS |
  sha256sum --check
```

### Option 2. Reassemble the permanent release parts

GitHub requires each release asset to be under 2 GiB. Download all numbered
ISO parts from the same prerelease, then verify the parts, the combined image
and both receipts.

```bash
export LC_ALL=C
cat finite-gnome-dakota.iso.part[0-9][0-9] > finite-gnome-dakota.iso
sha256sum --check SHA256SUMS
```

### Check the image and choose a provider

With either download, check that the qualification receipt covers both
providers and the payload embedded in this ISO. The `kitSha256` field
identifies that payload.

```bash
iso_sha=$(sha256sum < finite-gnome-dakota.iso | cut -d' ' -f1)
jq -e --arg iso "$iso_sha" --slurpfile image iso-integrity.json '
  .schema == 2 and .isoSha256 == $iso and $image[0].isoSha256 == $iso and
  (.kitSha256 | test("^[0-9a-f]{64}$")) and .kitSha256 == $image[0].nixPayloadSha256 and
  (.providers | keys == ["community", "determinate"])' dakota-iso-qualification.json
```

Write the verified ISO to the installation media and boot it. For
**Determinate Nix**, proceed directly to installation. For **community Nix**,
open a terminal in the live session and run this before starting the install.

```bash
sudo /etc/finite-nix/select-provider community
```

To restore the default in the same live session, run
`sudo /etc/finite-nix/select-provider determinate`.

Install to the blank disk with encryption and Secure Boot enrollment selected.
Save the recovery key securely. Choose a login name other than `nix` so
`/var/home/nix` remains available for the shared store.
Use Dakota's instructions for the installer,
MokManager, and enabling Secure Boot. Dakota owns shim, its signing certificate,
the `dakota:stable` update origin, and its bootloader refresh service.

- [Dakota live installer and media documentation](https://github.com/projectbluefin/dakota/blob/a1d710dc4462bb57483be21404d64c51c9961b43/docs/live-iso.md)
- [Dakota Secure Boot commands](https://github.com/projectbluefin/dakota/blob/a1d710dc4462bb57483be21404d64c51c9961b43/README.md#secure-boot)

## Verify Nix after installation

Restart into the installed system even if Dakota took you straight to the
desktop after account setup. On first boot, `finite-nix-first-boot.service`
verifies the embedded payload and provisions Nix. It removes the archive
after successful setup. Login shells and the user manager get the Nix
wrappers on `PATH`. Check the selected provider and the shared daemon
as a regular user.

```bash
cat /var/home/nix/.finite-provider
nix --version
/var/lib/finite-nix/bin/nix store ping --store daemon
```

If setup fails, check the [recovery instructions](troubleshooting.md#finite-gnome-nix-recovery)
before updating the OS.

Finite builds community Nix from the NixOS 2.36.1 source release with its
[completed-download fix](native-nix-resume-backport.md#community-nix-on-finite-gnome).
The ISO carries the patched CLI, daemon and store library for offline use.
Qualification runs the original NixOS installer on its own fresh VM.

Both providers use the [community](https://github.com/NixOS/nix-installer/blob/2.36.1/src/planner/ostree.rs)
and [Determinate](https://github.com/DeterminateSystems/nix-installer/blob/v3.25.0/src/planner/ostree.rs)
OSTree default of `/var/home/nix` for the store, database, profiles and GC
roots. Reserve this path for Nix. Finite keeps the client wrappers,
service root and receipts under `/var/lib/finite-nix`. Back up both trees.

The stock Dakota ISO leaves the signed root untouched. Client commands and
the daemon see a private bind mount at `/nix`. Run store binaries inside that
namespace. For desktop launchers and Home Manager use the matching
[Foundation UKI](../experiments/dakota-foundation/README.md), which supplies a
system-wide mount and a private systemd service root. Only the signed
Foundation UKI [selects AppArmor by default](../experiments/dakota-foundation/uki/README.md#apparmor-on-the-foundation-uki).
The stock ISO keeps Dakota's kernel arguments.
The experimental Fedora SELinux overlay has been retired for Dakota.

```bash
/var/lib/finite-nix/bin/finite-nix namespace /usr/bin/findmnt --mountpoint /nix
```

## Existing installations

The live selector applies to fresh installations only. Changing the provider
of an existing installation is blocked. Switching is tested only on disposable
VM disk snapshots. An unsuccessful upstream trial, including the
[completed-download regression](native-nix-resume-backport.md), blocks
publication. A validation artifact alone does not qualify a release.

If a rollback restores a deployment without Nix units, return to the
provisioned deployment before continuing. See
[recovery guidance](troubleshooting.md#finite-gnome-nix-recovery).
For a legacy Determinate installation with `/var/lib/finite-nix/data`, use
the [legacy migration instructions](https://github.com/closure-labs/finite/blob/04835fb65ba161ab40e0dd5a05c3e4fdd6f78bfc/docs/dakota-physical-pilot.md#existing-installations)
with the matching verified kit and a full offline backup.

## Enable the webcam on a Dell XPS 13 9350 (2024)

First boot also installs an optional setup script for the
OV02C10 webcam on the Intel Lunar Lake XPS. This fix was tested with Dakota
`stable-20261210`, kernel 7.3.8, and libcamera 0.8.0. Follow the build and signing
instructions in `/var/lib/finite-nix/xps9350-webcam/README.md` to obtain the
module for the running kernel and the patched libcamera library. Enroll the
module signer's public certificate with MokManager if the laptop has not
already enrolled it. Then install both artifacts.

```bash
sudo bash /var/lib/finite-nix/xps9350-webcam/install.sh /path/to/signed/intel_cvs.ko /path/to/tested/libcamera.so.0.8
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
testing image or requiring a downgrade on physical hardware. The stock jobs
check that first boot provisions the selected provider without a second
disk for Nix. Later boots check that the service and shared store survive
without running provisioning again.

Both Foundation UKI trials must also prove live AppArmor enforcement,
service isolation and GC safety. Each successful UKI boot must pass
the pinned Foundation aspect's privileged verifier. The Home Manager
hook reports status to the user and cannot establish enforcement.
The packaged evidence requires
`appArmorEnforcing`, `serviceIsolation` and `liveGc` for each UKI provider,
alongside the copied-store round trip, HTTP 416 recovery and signed NAR
controls. AppArmor evidence covers the vendor policy. Nix has no dedicated
profile in this release of Dakota.
