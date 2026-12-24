# Vintage and Native installation and recovery

For Finite, follow the [Finite installation guide](dakota-physical-pilot.md)
on spare hardware. The instructions below cover legacy images on x86-64 UEFI
systems. Fresh production builds have ended for Vintage and Native.
Existing installations may stop receiving fixes through these channels.
Back up your system before testing GNOME. GNOME requires a clean ISO installation.

On a historical OSTree installation, identify
`finite-vintage` for the Bluefin GNOME desktop or `finite-vintage-dev` for the
Bluefin DX developer environment. On a Dell XPS 13 9350, also follow the
[hardware guide](dell-xps-9350.md).

## Get an ISO

Use the [verified Finite installer](dakota-physical-pilot.md#download-verify-and-install-dakota).
Old Vintage, Native and Dev installers are retired. Keep a known-good
recovery copy before replacing an existing machine.

## Install and sign in

Use the [first login guide](dakota-physical-pilot.md#first-desktop-login)
after the clean install. Keep personal recovery material offline.

### Switch an existing OSTree installation

Changing an OSTree origin cannot install Finite. Follow the
[backup and restore guide](gnome-transition.md).

## Existing Native installations

Builds, ISO uploads and tag updates for `finite-native` and `finite-native-dev`
have ended. Both published tags remain in place and receive daily security
audits. Installed systems will receive no new image fixes through those tags.

Keep your working deployment and recovery media. You can still
[verify a retained Native Stable ISO](native-stable-promotion.md#download-the-published-stable-iso).
To move to Finite, [back up your data and prepare for a clean ISO
installation](gnome-transition.md). Do not use `bootc switch` to convert the system.

## Update your system

For Finite, [check the booted digest](../SECURITY.md#identify-your-image)
and keep the original stable receipt. Use the [verified direct update](finite-stable-updates.md)
for adjacent compatible versions. A pilot or a legacy image needs a
[clean installation from the verified ISO](gnome-transition.md).
Vintage and Native tags are frozen. Keep your current recovery media.
A system update on a frozen channel cannot deliver new image fixes.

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

The hosted Vintage installer builder has been retired. Existing
receipts refer to the [historical workflow](https://github.com/closure-labs/finite/blob/c1db61e58289333d0b4e943c31f3e83e9733781a/.github/workflows/build.yml).
Use [GNOME qualification](development.md#validate-an-iso) for current images.

To check an image independently, download the selected profile's evidence
from the successful build. Set `image_ref` to the digest reference in
`*-image-ref.txt` and verify it from the Finite checkout.

```bash
cosign verify --new-bundle-format=false --key cosign.pub "$image_ref"
```

This key applies to historical images. For the current installer, use the
[attested Finite receipts and checksums](dakota-physical-pilot.md#finite-rc-and-stable-downloads).
