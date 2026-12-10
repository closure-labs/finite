# Finite GNOME physical pilot

Use a spare x86-64-v3 UEFI machine with TPM 2.0, a blank test disk, and trusted
rescue media. Download the `finite-gnome-physical-pilot-<run>-<attempt>` artifact
from the reviewed Finite GNOME workflow. Its ISO installs the exact signed
Dakota image. The separate Nix kit is used only after booting the installed OS.

The hosted workflow stages a validation-only pilot in GitHub Actions after the
automated checks pass. Public promotion is a separate release step. For a public
pilot, conduct the hardware review after publication and open a follow-up
revocation pull request if it fails.

The workflow also retains `finite-gnome-validation-inputs-<run>-<attempt>` for
three days after preparation. Its receipt identifies the exact ISO, update
archive, and Nix kit handed to the VM. Use the separate physical pilot artifact
for installation after hosted qualification passes.

To retry the VM on the same revision while the prepared artifact is still
retained, use GitHub Actions **Re-run failed jobs**. The qualification job reads
the original preparation receipt from that workflow run. Its `inputs.json`
preserves the preparation attempt even when the physical pilot artifact name
contains a later qualification attempt.

## Verify and install Dakota

Match `inputs.json` to the reviewed Finite revision, run, preparation attempt,
and Dakota image digests. The ISO builder binds the ISO to the exact base image
manifest and Dakota installer source.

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
working directory.

```bash
sha256sum --check nix-provisioning.sha256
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
