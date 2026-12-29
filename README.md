# <img src="files/system/usr/share/finite/finite-logo.png" width="56" height="56" align="middle" alt=""> Finite

Finite is a GNOME desktop delivered with bootc built on Bluefin Dakota. Choose Determinate
or community Nix during installation. [Foundation](https://github.com/closure-labs/foundation)
supplies a pinned Home Manager configuration for each account. The installer
prepares the shared Nami daemon and 64-bit and 32-bit Mesa drivers through
`nix-system-graphics` before the first GNOME login.

## Install Finite

**Install Finite from the verified stable ISO on a blank disk.** Back up
your data and verify that you can restore it before you start. Moving from
Vintage, Native, Dev or an earlier GNOME pilot requires a clean installation.
The GitHub **Latest** badge can point to a legacy image.

1. From a trusted checkout of `main`, run
   `python3 scripts/ci/dakota_verify_download.py --channel stable`.
   If stable is unavailable, wait for publication.
2. [Verify the receipt, ISO and checksums](docs/dakota-physical-pilot.md#download-verify-and-install-dakota).
   Keep Secure Boot enabled. Save the original installer’s `finite-publication.json`
   for future updates. Store your recovery key separately.
3. [Sign in to GNOME](docs/dakota-physical-pilot.md#first-desktop-login) with
   network access and wait for Home Manager to activate. Then
   [verify the Nix daemon and generation](docs/dakota-physical-pilot.md#verify-nix-after-installation).

Run `finite-configure` to choose roles and additional tools. Foundation
includes those apps in your [Nami configuration](docs/configuration.md#nami-on-finite-gnome).
Keep personal apps in `user.nami` and Home Manager settings in
`~/.config/home-manager/customize.nix`. Run `foundation home check` before
`foundation home apply`.

## Update Finite GNOME

Use the [verified stable updater](docs/finite-stable-updates.md) to refresh
the Nix kit, Foundation, Nami and shared graphics in place, even when the
OS digest stays the same. An RC already running the identical stable OS
can [adopt the stable payload](docs/finite-stable-updates.md#adopt-stable-from-a-release-candidate).
Existing systems using Foundation’s standalone System Manager configuration
can hand off these services to Finite.

Once the host is ready, run [`ujust update`](docs/configuration.md#follow-the-installed-finite-release)
or `ujust upgrade` as each desktop user. After Dakota’s regular update
succeeds, Finite advances that account’s Home Manager flake to the
installed Foundation release branch. Explicit pins stay fixed.

## Existing Vintage and Native installations

Vintage and Native releases have ended, including both Dev channels.
Existing tags are frozen. Daily security audits continue, but they do
not deliver fixes.

Run `sudo bootc status` to [identify the booted image](SECURITY.md#identify-your-image).
Keep your working deployment and recovery media. Moving to Finite
requires a [backup and clean ISO installation](docs/gnome-transition.md).

## Help and development

- [Back up and reinstall](docs/gnome-transition.md)
- [Recover a GNOME installation](docs/troubleshooting.md#finite-gnome-nix-recovery)
- [Optional hardware checks](docs/dakota-physical-pilot.md#record-the-result)
- [Qualify and publish Finite](docs/finite-delivery.md)
- [Documentation](docs/README.md)
