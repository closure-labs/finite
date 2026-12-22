# Vintage and Native installation and recovery

For Finite GNOME, follow the [Dakota pilot guide](dakota-physical-pilot.md)
on spare hardware. The instructions below cover legacy images on x86-64 UEFI
systems. Fresh production builds have ended for Vintage and Native.
Existing installations may stop receiving fixes through these channels.
Back up your system before testing GNOME. GNOME requires a clean ISO installation.

For the OSTree edition, choose
`finite-vintage` for the Bluefin GNOME desktop or `finite-vintage-dev` for the
Bluefin DX developer environment. On a Dell XPS 13 9350, also follow the
[hardware guide](dell-xps-9350.md).

## Get an ISO

Find the OSTree installer under `finite-VERSION` or `finite-dev-VERSION` on
the [releases page](https://github.com/closure-labs/finite/releases). Download
the assets into one directory and copy the [repository public key](../cosign.pub)
there to verify the signed checksum manifest.

```bash
cosign verify-blob --key cosign.pub --bundle SHA256SUMS.bundle.json SHA256SUMS &&
  sha256sum --check SHA256SUMS
```

After the checksum checks pass, join numbered ISO parts in filename order and
compare the reconstructed ISO with the qualified checksum in `release-set.json`.
Set `profile=finite-dev` for the developer ISO.

```bash
profile=finite
iso="$profile.iso"
cat "$iso".part-* > "$iso"
jq -er --arg profile "$profile" --arg iso "$iso" \
  '.evidence[$profile].isoSha256 | select(test("^[0-9a-f]{64}$")) | . + "  " + $iso' release-set.json |
  sha256sum --check
```

Back up the target system, then write the verified ISO to installation media.

## Install and sign in

Boot the installation media in UEFI mode, select the target disk in the
installer, and reboot into the installed system. At first login, Finite prepares
Nix and opens the environment selector. Choose roles and optional packages,
or keep the base environment. Run `finite-configure` to reopen the selector.
Follow the [GPU setup steps](configuration.md#enable-gpu-access-for-nix-apps)
if Home Manager prompts you.

After installation, check the running profile and update channel.

```bash
sudo bootc status
cat /usr/share/finite/profile.json
cat /usr/share/finite/update-image
```

### Switch an existing OSTree installation

Use the [current signing key and registry policy](ci-and-releases.md#image-signing)
before switching channels. The command below stages Finite Vintage. Use
`finite-vintage-dev` in the image reference to stage Finite Vintage Dev. Switch
only after the target tag has been published. The `finite` and `finite-dev`
aliases still point to the respective Vintage channels. Only a retained
candidate can advance them through [manual recovery](ci-and-releases.md#build-and-validate).
Daily security audits continue without publishing updates.

```bash
sudo bootc switch --enforce-container-sigpolicy ghcr.io/closure-labs/finite:finite-vintage
sudo bootc status
```

Review the staged image, then reboot. Keep OSTree installations on OSTree
channels. Finite no longer supports converting an OSTree workstation to
Native. For Finite GNOME, verify your backup and follow the
[clean ISO installation guide](gnome-transition.md).

## Existing Native installations

Builds, ISO uploads and tag updates for `finite-native` and `finite-native-dev`
have ended. Both published tags remain in place and receive daily security
audits. Installed systems will receive no new image fixes through those tags.

Keep your working deployment and recovery media. You can still
[verify a retained Native Stable ISO](native-stable-promotion.md#download-the-published-stable-iso).
To move to Finite GNOME, [back up your data and prepare for a clean ISO
installation](gnome-transition.md). Do not use `bootc switch` to convert the system.

## Update your system

For Finite GNOME, [check the booted digest](../SECURITY.md#identify-your-image)
and keep the pilot tag with it. Moving to another pilot requires a
[clean installation from the verified ISO](gnome-transition.md).
Native tags are frozen.

The following commands apply **only to Vintage**. Use them if a retained
candidate has been published on your current channel.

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

For a retained Vintage candidate, [Build Finite](https://github.com/closure-labs/finite/actions/workflows/build.yml)
on protected main verifies the signed image, builds the installer and tests a
copy in a [Secure Boot VM](development.md#validate-an-iso). Paired release
recovery requires the approved packet and its original assets. A new
qualification cannot replace a missing approved asset.

To check an image independently, download the selected profile's evidence
from the successful build. Set `image_ref` to the digest reference in
`*-image-ref.txt` and verify it from the Finite checkout.

```bash
cosign verify --new-bundle-format=false --key cosign.pub "$image_ref"
```

Use the [signed release checksums](#get-an-iso) to verify the installer itself.
