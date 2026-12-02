# Install and update

Install the Bluefin GNOME desktop on an x86_64 UEFI system. Choose `finite`
for everyday use or `finite-dev` for the Bluefin DX developer environment.
For a Dell XPS 13 9350, follow the [hardware guide](dell-xps-9350.md) too.

## Get an ISO

Published releases provide durable downloads for each channel. The
[release list](https://github.com/closure-labs/finite/releases) uses
`finite-VERSION` for standard Finite and `finite-dev-VERSION` for the developer
environment starting with v0.8.1. Earlier releases retain their original names
and filenames. Choose the channel recorded in `installation.json`.

Download the release assets into one directory. Verify the checksum manifest
with the committed public key before trusting its checksums:

```bash
cosign verify-blob --key cosign.pub --bundle SHA256SUMS.bundle.json SHA256SUMS
sha256sum --check SHA256SUMS
```

When an ISO is split, concatenate its numbered `.part-*` files in filename order
after verification. For example, for standard Finite starting with v0.8.1:

```bash
cat finite.iso.part-* > finite.iso
jq -r '.qualification.qualifiedIso | .sha256 + "  " + .name' provenance.json |
  sha256sum --check
```

The release provenance records the original qualified ISO's SHA-256. Verify the
reconstructed ISO against that value before writing installation media.

ISOs are generated on demand from a signed image. Repository maintainers can
start the workflows below; the resulting download appears in the run's
**Artifacts** section.

1. Open a successful [Build Finite run](https://github.com/closure-labs/finite/actions/workflows/build.yml)
   and download the selected profile's small image evidence artifact.
   Its `*-image-ref.txt` contains the image digest. From a Finite checkout with
   Cosign installed, verify that reference with `cosign verify --key cosign.pub IMAGE_REFERENCE`.
2. Open [Build installation ISO](https://github.com/closure-labs/finite/actions/workflows/iso.yml),
   choose **Run workflow** on `main`, and enter the digest and matching update
   channel. The digest starts with `sha256:`.
3. Download and extract the finished ISO artifact. In its directory, verify:

   ```bash
   sha256sum -c SHA256SUMS
   ```

4. Read `installation.json` to confirm the image, profile and continuing update
   channel. Write the ISO to installation media with your preferred image writer.

The ISO uses the Kinoite installer interface and installs the selected Bluefin
GNOME image. Back up the target system before choosing its installation disk.

## Install and sign in

Boot the installation media in UEFI mode, follow the installer, and boot the
installed system. At first login, Finite prepares Nix and opens the environment
selector. Choose any combination of roles and optional packages, or keep the
base environment. You can open the selector again with `finite-configure`.

If Home Manager prints a GPU setup command, follow the
[GPU setup steps](configuration.md#enable-gpu-access-for-nix-apps).

The ISO records a one-time installation source. After installation, confirm the
running profile and choose the continuing channel listed in `installation.json`:

```bash
sudo bootc status
cat /usr/share/finite/profile.json
cat /usr/share/finite/update-image
```

To switch an existing bootc installation to standard Finite:

```bash
sudo bootc switch --enforce-container-sigpolicy \
  ghcr.io/closure-labs/finite:finite
sudo bootc status
sudo systemctl reboot
```

Review the staged image in `bootc status` before rebooting. Use your selected
channel in the command; the DX channel is `finite-dev`. To leave a retired Next
variant, switch to the corresponding active channel with the same signature
enforcement and review the staged deployment before rebooting.

## Switch an existing native installation to Finite Dev

After the protected workflow publishes the `finite-native-dev` channel,
download and verify a signed deployment from that channel:

```bash
sudo bootc switch --enforce-container-sigpolicy --download-only ghcr.io/closure-labs/finite:finite-native-dev
sudo bootc status --verbose
```

Check that the staged image is `finite-native-dev` before unlocking it for the
next reboot. The download-only deployment requires an explicit apply.

```bash
sudo bootc switch --from-downloaded
sudo systemctl reboot
```

After reboot, check `bootc status` and `/usr/share/finite/profile.json` for the
new image and the `bluefin-dx` foundation. The prior deployment remains
available through bootc rollback.

## Update your system

Fetch and stage the next image on your current channel:

```bash
sudo bootc upgrade
sudo bootc status
sudo systemctl reboot
```

Your home directory and persistent Nix state carry across image updates.
Finite provisions Home Manager from a pinned [Foundation](https://github.com/closure-labs/foundation)
release. Existing personal configurations and pins remain independent of OS
updates. Explicit `ujust update` runs also build and apply supported published
Foundation releases; background checks only notify.

Use `finite-home-update --check` to inspect releases and `finite-home-update` to
update the user configuration separately. Existing copied templates first need
`finite-home-migrate --check`, followed by `finite-home-migrate` after reviewing
the candidate. See [configuration and migration](configuration.md) for backups,
rollback and personal settings.

## Return to a previous system

Stage the previous deployment, review it, then reboot:

```bash
sudo bootc rollback
sudo bootc status
sudo systemctl reboot
```

Before a hardware or channel transition, retain the current deployment with
`sudo ostree admin pin booted`. Check graphics, camera, Espanso, suspend/resume
and authentication after booting the new image. Existing installations need
the [current signing key and registry policy](ci-and-releases.md#image-signing)
before selecting signature-enforced updates.

## How the installer is built

The workflow verifies an image digest and copies it to a unique short tag for
BlueBuild's `generate-iso`. `installation.json` records the source digest,
update channel and installer inputs; `SHA256SUMS` covers the ISO and that record.

`sources/bluebuild-installer.json` pins upstream installer v1.5.0. The ephemeral
runner adds Finite's post-install hook and supplies the local alias expected by
CLI v0.9.37. The hook verifies the physical-root boot arguments and finalizes
`fstab` for composefs, preserving the other mounts. See the
[bootc installation reference](https://github.com/bootc-dev/bootc/blob/main/docs/src/bootc-install.md).

The [hosted VM test](development.md#validate-an-iso) checks installation, first
boot, signed updating, persistent configuration and rollback.
