# Configure your environment

On Finite GNOME, wait for [first desktop login](dakota-physical-pilot.md#first-desktop-login)
to finish before editing your configuration. Run the commands below as
your desktop user. Both Nix providers use the same Foundation tools.

## Your personal configuration

Run `finite-configure` to choose roles and optional packages. The
[account setup service](../files/dakota/iso/home-first-login) creates
`~/.config/home-manager/` for the `bluefin-gnomeos` preset. Keep your
account identity and `home.stateVersion` unchanged during routine updates.

| File | Purpose |
| --- | --- |
| `profile.json` | Account, hardware, roles and package choices |
| `customize.nix` and `modules/local.nix` | Personal Home Manager settings |
| `flake.nix` and `flake.lock` | Declared inputs and their exact revisions |

For example, add a Nix package and a user Flatpak in `customize.nix`.

```nix
{pkgs, ...}: {
  home.packages = [pkgs.jq];
  services.flatpak.packages = ["org.gimp.GIMP"];
}
```

Build the candidate, review the result and activate it.

```bash
foundation home check
foundation home apply
foundation home software inventory
```

Check [which provider supplies an app](application-sources.md#identify-the-active-command)
before adding a duplicate. Review [Flatpak and Homebrew updates](application-sources.md#keep-applications-current)
separately. Back up your configuration and application data. Keep secrets
out of Nix expressions and any files copied into the Nix store.

For the Support role, check [Espanso's host requirements](https://github.com/closure-labs/foundation/blob/7350db496c229ecc82cf4bdb2fc2b09824180da2/docs/ESPANSO.md)
before granting keyboard access. The legacy `finite-keyboard-access`
helper belongs to the BlueBuild images.

## Add custom flake inputs

Declare extra inputs in `~/.config/home-manager/flake.nix` and use
`inputs` in your personal modules. Save the existing flake and lock first.
Run `nix flake lock ~/.config/home-manager` and review the lock diff.
If Foundation or its dependency pins changed unexpectedly, stop and restore
the saved files. Run `foundation home check` before `foundation home apply`.

## Update Foundation

Check the installed channel and preview the candidate.

```bash
foundation home status
finite-home-update --check
```

Run `finite-home-update` to resolve the candidate again, build it and
activate it. The [installed wrapper](../scripts/dakota/home-tools.nix)
runs Foundation's home updater. On a maintenance branch, the updater
checks the exact upstream revision and CI result. An explicit release
pin stays fixed until you select a release. The personal `flake.lock`
records the exact source. Before [installing another GNOME pilot](gnome-transition.md),
back up your personal modules. Restore them selectively into the new flake.

If the build fails, check the user journal before changing resource
limits. The [pilot's Foundation revision](https://github.com/closure-labs/foundation/blob/7350db496c229ecc82cf4bdb2fc2b09824180da2/docs/ACTIVATION.md#recover-from-a-failure)
requests a 5 GiB memory limit for the Nix client. Daemon builds run
outside that user scope. After an activation failure, check the previous
generation and the `~/.config/home-manager.previous.*` backups.
Restoring a generation cannot undo separate Flatpak or Homebrew changes.
See [GNOME recovery](troubleshooting.md#finite-gnome-nix-recovery).

## Migrate the former copied template

For a move from Vintage or Native, [back up and reinstall from the GNOME ISO](gnome-transition.md).
Keep the newly generated flake and restore reviewed personal settings
selectively. The [legacy template instructions](https://github.com/closure-labs/finite/blob/1936faa30428743fff45892dbc0826e826b4e5ce/docs/configuration.md#migrate-the-former-copied-template)
apply only to existing legacy accounts.

## Enable GPU access for Nix apps

On legacy installations, use the generated `non-nixos-gpu-setup` helper
only if Home Manager requests it. On Finite GNOME, check the
[installed desktop and active generation](dakota-physical-pilot.md#verify-nix-after-installation)
before diagnosing an application.
