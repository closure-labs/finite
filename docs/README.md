# Finite documentation

## Install and use Finite GNOME

- [Prepare for a clean installation](gnome-transition.md)
- [Verify the pilot ISO and install with either Nix provider](dakota-physical-pilot.md#download-verify-and-install-dakota)
- [Activate the desktop and check Nix](dakota-physical-pilot.md#first-desktop-login)
- [Customize Home Manager](configuration.md#your-personal-configuration)
- [Test Flatpak and Homebrew offline](application-sources.md#launch-an-isolated-flatpak-offline)
- [Recover a failed activation](troubleshooting.md#finite-gnome-nix-recovery)
- [Test hardware and record a result](dakota-physical-pilot.md#record-the-result)

## Develop and maintain

- [Change recipes, modules, or automation](development.md)
- [Build, sign, and publish releases](ci-and-releases.md)
- [Review security findings](security-review.md)
- [Configure CL Decider and reviewer access](maintainer-decision-app.md)
- [See the project roadmap](roadmap.md)

## GNOME evidence

- [Verify the public image and installer](dakota-physical-pilot.md#check-the-published-gnome-origin)
- [Inspect signed origin and upstream inventories](gnome-inventory.md)
- [Verify installed Home Manager generations](gnome-closure-verification.md)

## Vintage and Native references

Native production has ended. Vintage retains [recovery on main](ci-and-releases.md#build-and-validate)
and unpublished validation on branches. All four signed public images
still receive daily audits. Moving to
GNOME requires a [clean ISO installation](gnome-transition.md).

- [Legacy installation and recovery](installation.md)
- [Verify or withdraw a published Native Stable ISO](native-stable-promotion.md)
- [Legacy workstation qualification](workstation-qualification.md)
- [Release history](../CHANGELOG.md)

- [Security decision contracts](automation/security-decisions.md)
- [Release coordinator](release-set-controller.md)
- [SBOM reference format](automation/sbom-reference-v1.md)
- [Verify Secure Boot on a Dell XPS](dell-xps-9350-secure-boot.md)
- [Upstream kernel and modules](upstream-kernel-variants.md)
- [Release reports, measurements, and incident reviews](reports.md)
