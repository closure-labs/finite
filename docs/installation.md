# Install and update

Install Finite on an x86-64 UEFI system. Choose `finite` for the Bluefin GNOME
desktop or `finite-dev` for the Bluefin DX developer environment. On a Dell
XPS 13 9350, also follow the [hardware guide](dell-xps-9350.md).

## Get an ISO

Find the OSTree installer under `finite-VERSION` or `finite-dev-VERSION` on
the [releases page](https://github.com/closure-labs/finite/releases). Download
the assets into one directory and verify the signed checksum manifest with
the [repository public key](../cosign.pub).

```bash
cosign verify-blob --key cosign.pub --bundle SHA256SUMS.bundle.json SHA256SUMS
sha256sum --check SHA256SUMS
```

If the ISO comes in numbered `.part-*` files, join them in filename order and
check the result against the SHA-256 in `provenance.json`. This example uses
the standard Finite filenames.

```bash
cat finite.iso.part-* > finite.iso
jq -r '.qualification.qualifiedIso | .sha256 + "  " + .name' provenance.json |
  sha256sum --check
```

Check the image, profile and update channel in `installation.json`. Back up the
target system, then write the verified ISO to installation media.

## Install and sign in

Boot the installation media in UEFI mode, select the target disk in the
installer, and reboot into the installed system. At first login, Finite prepares
Nix and opens the environment selector. Choose roles and optional packages,
or keep the base environment. Run `finite-configure` to reopen the selector.
Follow the [GPU setup steps](configuration.md#enable-gpu-access-for-nix-apps)
if Home Manager prompts you.

After installation, check the running profile and the update channel shown in
`installation.json`.

```bash
sudo bootc status
cat /usr/share/finite/profile.json
cat /usr/share/finite/update-image
```

### Switch an existing OSTree installation

Use the [current signing key and registry policy](ci-and-releases.md#image-signing)
before switching channels. The command below stages standard Finite. Use
`finite-dev` in the image reference to stage the developer environment.

```bash
sudo bootc switch --enforce-container-sigpolicy ghcr.io/closure-labs/finite:finite
sudo bootc status
```

Review the staged image, then reboot. For an OSTree-to-native migration, use the
[workstation runbook](workstation-native-migration-runbook.md) for the recorded
Dell XPS disk layout and recovery checkpoints.

## Switch an existing native installation to Finite Dev

On an existing native composefs installation, download the signed
`finite-native-dev` deployment and review it before applying it.

```bash
sudo bootc switch --enforce-container-sigpolicy --download-only ghcr.io/closure-labs/finite:finite-native-dev
sudo bootc status --verbose
```

Confirm the downloaded image is `finite-native-dev`, apply it, and reboot.

```bash
sudo bootc switch --from-downloaded
sudo systemctl reboot
```

After reboot, check `bootc status` and `/usr/share/finite/profile.json` for the
new image and the `bluefin-dx` foundation. Keep the previous deployment available
until you have checked login and the hardware and applications you use.

## Update your system

Stage the next image on your current channel, review it, and reboot.

```bash
sudo bootc upgrade
sudo bootc status
sudo systemctl reboot
```

Your home directory, personal settings and persistent Nix store carry across
system updates. Use `finite-home-update --check` to inspect Home Manager updates
and `finite-home-update` to apply them separately. `ujust update` also runs the
supported Home Manager update as part of its update steps. Follow
[Configure your environment](configuration.md#update-foundation) for backups
and [copied templates](configuration.md#migrate-the-former-copied-template).

## Return to a previous system

Stage the previous deployment, review it, then reboot.

```bash
sudo bootc rollback
sudo bootc status
sudo systemctl reboot
```

On OSTree, use `sudo ostree admin pin booted` before a channel or hardware
transition to retain the current deployment. After booting the new image, check
authentication, graphics, camera, suspend/resume and Espanso if you use it.

## How the installer is built

Repository maintainers can generate an installer from a signed image. In a
successful [Build Finite run](https://github.com/closure-labs/finite/actions/workflows/build.yml),
download the evidence artifact for the selected profile. Set `image_ref` to
the value in `*-image-ref.txt` and verify it from the Finite checkout.

```bash
cosign verify --new-bundle-format=false --key cosign.pub "$image_ref"
```

Run [Build installation ISO](https://github.com/closure-labs/finite/actions/workflows/iso.yml)
on `main` with the verified digest and matching update channel. Download the
artifact, run `sha256sum --check SHA256SUMS`, and check `installation.json`
before using the ISO. See the [VM validation procedure](development.md#validate-an-iso).
