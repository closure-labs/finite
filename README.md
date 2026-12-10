# <img src="files/system/usr/share/finite/finite-logo.png" width="56" height="56" align="middle" alt=""> Finite

Finite is a Bluefin-based GNOME desktop. Choose your apps and work tools, then
use Nix and Home Manager to keep your settings across system updates.

## Get started

**Finite Vintage** and **Finite Vintage Dev** are the Fedora Bluefin images
with the OSTree backend. Their registry tags are `finite-vintage` and
`finite-vintage-dev` at `ghcr.io/closure-labs/finite`.

**Finite GNOME** is the GNOME OS-based Bluefin preview using composefs, a
signed UKI, and Determinate Nix 3.24.5 from first boot. Choose the Foundation
developer role at first login to add development tools to the same image.

- [Download, verify, and install a Vintage ISO](docs/installation.md)
- [Install and test the Finite GNOME pilot on spare hardware](docs/dakota-physical-pilot.md)
- [Set up a Dell XPS 13 9350](docs/dell-xps-9350.md)

## Set up your desktop

At first login, choose app bundles for the work you do and add any optional
packages. Run `finite-configure` to change those choices later.

Add your own packages and settings in `~/.config/home-manager/customize.nix`
and apply them with `foundation home apply`. The shared Home Manager modules live in
[Foundation](https://github.com/closure-labs/foundation).

## Updates and help

System updates use signed images and keep the previous deployment available for
rollback. `ujust update` also applies CI-qualified Foundation updates to your
user environment.
[Update and rollback instructions](docs/installation.md#update-your-system)

- [Configure your environment](docs/configuration.md)
- [Troubleshooting](docs/troubleshooting.md)
- [Documentation](docs/README.md)
- [What's new](CHANGELOG.md)
