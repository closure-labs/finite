# Finite GNOME physical pilot

Use a spare x86-64-v3 UEFI machine with TPM 2.0, a blank test disk, and trusted
rescue media. Download the ISO parts, `SHA256SUMS`, and `nix-provisioning.tar.gz`
from the Finite GNOME prerelease linked in the hardware check PR. The ISO
installs the exact signed Dakota image. Use the Nix kit after booting the
installed OS.

The qualification workflow retains a validation kit in Actions. A maintainer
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
awk '$2 ~ /^finite-gnome-dakota[.]iso([.]part[0-9][0-9])?$/ || $2 == "nix-provisioning.tar.gz"' SHA256SUMS |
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

- [Dakota live installer and media documentation](https://github.com/projectbluefin/dakota/blob/4e72c01c2fa12198221a2f5e501c7e6545efec84/docs/live-iso.md)
- [Dakota Secure Boot commands](https://github.com/projectbluefin/dakota/blob/4e72c01c2fa12198221a2f5e501c7e6545efec84/README.md#secure-boot)

## Provision Determinate Nix after installation

Boot the installed system and extract the verified kit from a user-owned
working directory. Run the standalone hash check below for an Actions
validation kit. For a release download, the public checksum manifest above
covers the same archive.

```bash
sha256sum --check nix-provisioning.sha256
```

Then provision Nix from the verified archive.

```bash
tar -xzf nix-provisioning.tar.gz
sudo bash nix-provisioning/provision-nix.sh nix-provisioning
/var/lib/finite-nix/bin/nix store ping --store daemon
```

The daemon and its client commands see a private `/nix` backed by persistent
`/var/lib/finite-nix` data. Run store binaries inside that namespace. This
pilot provides shared CLI access. Desktop launchers and host Home Manager
links need their own integration to resolve private store paths.

```bash
/var/lib/finite-nix/bin/finite-nix namespace /usr/bin/findmnt --mountpoint /nix
```

## Browser camera capture on Intel IPU6 and IPU7

Finite checks the Intel camera controller's PCI ID before applying its browser
settings. On the sealed pilot, provisioning installs this aspect when it finds
an IPU6 or IPU7. To add it to an already provisioned machine, run
`sudo bash nix-provisioning/ipu-browser/install.sh` from the extracted kit.

At boot the aspect supplies Firefox's `media.webrtc.camera.allow-pipewire`
preference for all native profiles, including Nix Firefox. At login it enables
`enable-webrtc-pipewire-camera` in the browser-wide Local State of Chromium
and Ungoogled Chromium. This covers existing and future named profiles in both
user-data directories. If a browser is already open, the service defers its update. To apply the
setting in the current session, close that browser and run the service.

```sh
systemctl --user daemon-reload
systemctl --user start finite-ipu-chromium.service
```

The browser still asks for site camera access. To check the result, open a local
WebRTC preview or select **Built-in Front Camera** in the meeting preview.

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

Hosted qualification drives the same installation and unlock paths and stages
the exact verified newer Dakota image from a local OCI archive. The Nix kit is
detached after initial provisioning. Later boots check that the service and
shared store survive without reinstalling the kit.
