# <img src="files/system/usr/share/finite/finite-logo.png" width="56" height="56" align="middle" alt=""> Finite

Finite is a Bluefin-based GNOME desktop. Choose your apps and work tools, then
use Nix and Home Manager to keep your settings across system updates.

## Get started

**Finite GNOME** is available as a [Dakota pilot for spare hardware](docs/dakota-physical-pilot.md).
The pilot ISO offers Determinate or community Nix and a pinned Foundation flake.
Connect to the internet at first login so Home Manager can install your apps.

**Vintage and Native are winding down.** Their published images still receive
daily security scans. New builds and package updates require a
[manual request](docs/ci-and-releases.md) and may be interrupted.
There is no automatic migration to GNOME.
[Plan a trial and a return to your current system](docs/gnome-transition.md).

Existing Vintage systems use `finite-vintage` for Bluefin or
`finite-vintage-dev` for Bluefin DX at `ghcr.io/closure-labs/finite`.
The `finite`, `latest`, and `finite-dev` tags remain available.

- [Download, verify, and install an ISO](docs/installation.md)
- [Switch an existing native installation to Finite Dev](docs/installation.md#switch-an-existing-native-installation-to-finite-dev)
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
