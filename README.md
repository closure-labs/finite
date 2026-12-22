# <img src="files/system/usr/share/finite/finite-logo.png" width="56" height="56" align="middle" alt=""> Finite

Finite GNOME is a bootc desktop built on Bluefin Dakota. Choose Determinate
or community Nix during installation. [Foundation](https://github.com/closure-labs/foundation)
supplies a pinned Home Manager configuration for each account.

## Try the GNOME pilot

**Use a fresh ISO on a blank test disk.** This is a prerelease for spare
hardware. Back up your data and verify that you can restore it before you
start. Moving from Vintage, Native or an older installer requires a clean
installation. The GitHub **Latest** badge can point to a legacy image.

1. From a trusted checkout of `main`, run
   `python3 scripts/ci/dakota_verify_download.py` to find the most recently
   published GNOME pilot. Older pilots can still have open hardware checks.
2. [Verify the receipt, ISO and checksums](docs/dakota-physical-pilot.md#download-verify-and-install-dakota).
   Keep Secure Boot enabled. Store your recovery key separately.
3. [Sign in to GNOME](docs/dakota-physical-pilot.md#first-desktop-login) with
   network access and wait for Home Manager to activate. Then
   [verify the Nix daemon and generation](docs/dakota-physical-pilot.md#verify-nix-after-installation).

Run `finite-configure` to change roles and optional packages. Edit
`~/.config/home-manager/customize.nix` for personal settings. Run
`foundation home check` before `foundation home apply`.

## Existing Vintage and Native installations

Fresh production builds have ended for Vintage and Native, including both
Dev channels. Daily security audits continue, but they do not deliver fixes.
Native tags are frozen. Vintage tags can advance only through recovery of
a retained candidate.

Run `sudo bootc status` to [identify the booted image](SECURITY.md#identify-your-image).
Keep your working deployment and recovery media. Moving to Finite GNOME
requires a [backup and clean ISO installation](docs/gnome-transition.md).

## Help and development

- [Back up and reinstall](docs/gnome-transition.md)
- [Recover a GNOME installation](docs/troubleshooting.md#finite-gnome-nix-recovery)
- [Report a physical test result](docs/dakota-physical-pilot.md#record-the-result)
- [Qualify and publish a pilot](docs/ci-and-releases.md)
- [Documentation](docs/README.md)
