# Finite GNOME physical pilot

Use a spare x86-64-v3 UEFI machine with TPM 2.0, a blank test disk, and trusted
rescue media. Download the `finite-gnome-physical-pilot-<run>-<attempt>` artifact
from the reviewed Finite GNOME workflow. The workflow produces it after Dakota's
live installer, MOK enrollment, TPM unlock, recovery-key unlock, update, and
rollback pass in a disposable VM.

## Verify the media

The kit includes the Dakota-built ISO under `iso/`, the Type #1 integrity
receipt, the public Dakota certificate, and the VM boot receipts. Match
`inputs.json` and `pilot.json` to the reviewed source revision, Foundation
revision, run, and attempt. The ISO builder binds the ISO to the exact Finite
manifest and Dakota source revision.

```bash
set -euo pipefail
iso_sha=$(jq -er '.isoSha256 | select(test("^[0-9a-f]{64}$"))' iso/iso-integrity.json)
manifest=$(jq -er '.manifestDigest | select(test("^sha256:[0-9a-f]{64}$"))' integrity.json)
jq -e --arg sha "$iso_sha" '.isoSha256 == $sha' dakota-iso-qualification.json
jq -e --arg manifest "$manifest" '.manifestDigest == $manifest' iso/iso-integrity.json
printf '%s  %s\n' "$iso_sha" iso/dakota-live.iso | sha256sum --check
```

## Install and enroll

Use Dakota's live installer on the blank test disk. Keep encryption and Secure
Boot enrollment selected. Store the recovery key securely. Follow Dakota's
instructions for confirming enrollment in MokManager and enabling Secure Boot.
Dakota owns shim, the signing certificate, and its bootloader refresh service.
Use Dakota's enrollment command if the installer could not queue its key.

- [Dakota live installer and media documentation](https://github.com/projectbluefin/dakota/blob/stable-20261208/docs/live-iso.md)
- [Dakota Secure Boot commands](https://github.com/projectbluefin/dakota/blob/stable-20261208/README.md#secure-boot)

The pilot ISO uses a qualification update origin. The hosted lifecycle test
stages a distinct verified OCI archive locally, then boots it and rolls back to
the prior deployment. Registry publication and production updates require their
own evidence.

## Record the hardware result

- Record the ISO checksum, OCI manifest, source revision, Dakota certificate
  fingerprint, machine model, and firmware version.
- Verify shim and Secure Boot, systemd-boot Type #1, kernel lockdown, and the
  expected strict composefs digest with `bootctl status` and `bootc status --json`.
- Verify unattended TPM unlock. Exercise the documented recovery route on
  the authorized spare machine and verify the saved recovery key unlocks it.
  Keep the key out of evidence.
- Verify `/nix`, Determinate Nix, and minimal and developer first login for two
  ordinary users. Reboot offline and check the daemon and both profiles again.
