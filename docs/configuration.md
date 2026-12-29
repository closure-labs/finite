# Configure your environment

On Finite GNOME, wait for [first desktop login](dakota-physical-pilot.md#first-desktop-login)
to finish before editing your configuration. Run the commands below as
your desktop user. Both Nix providers use the same Foundation tools.

## Nami on Finite GNOME

Fresh installations include the host service and shared Mesa drivers.
Skip the standalone Nami installer and Foundation’s host setup on these
machines. Check the daemon and the installed catalog with `nami status --json`.

On an older installation, a [stable OS update](finite-stable-updates.md)
keeps the original installer payload. Check the host before switching your
personal flake to Foundation 0.7.

```bash
systemctl is-enabled nami-daemon.service
systemctl is-active nami-daemon.service
readlink -e /run/opengl-driver /run/opengl-driver-32
```

If the host has no Nami service or graphics provider, an administrator can
[prepare the host with Foundation’s System Manager module](https://github.com/closure-labs/foundation/blob/release-0.7/docs/NAMI.md#prepare-the-host).
Use a reviewed Foundation revision. If the host already uses System Manager,
add the module to the existing configuration. Keep one owner for the daemon
and driver links. `nix-system-graphics` supplies the links through tmpfiles,
so there is no separate graphics daemon to start.

Run `nami config --user path` to locate your personal `user.nami`. Foundation
includes a generated `foundation.nami` beside it. Keep personal packages in
`user.nami`. Editing the generated file blocks the next switch. Back up
both files and `nami.lock` before migrating an existing configuration.

To inspect the combined selections and preview changes, run these commands.
Preparing the plan may require downloads or local builds.

```bash
nami show --flat "$(nami config --user path)"
nami apply --user --plan
```

## Your personal configuration

Run `finite-configure` to choose roles, then use **Additional tools** for
individual apps and capabilities. The
[account setup service](../files/dakota/iso/home-first-login) creates
`~/.config/home-manager/` for the `bluefin-gnomeos` preset. Keep your
account identity and `home.stateVersion` unchanged during routine updates.

| File | Purpose |
| --- | --- |
| `profile.json` | Account, hardware, roles and package choices |
| `customize.nix` and `modules/local.nix` | Additional Nami packages and personal Home Manager settings |
| `flake.nix` and `flake.lock` | Declared inputs and their exact revisions |

For example, add a Nixpkgs tool and a shell alias in `customize.nix`.

```nix
{
  foundation.nami.nixpkgs = [ "ripgrep" ];
  programs.zsh.shellAliases.ll = "ls -lah";
}
```

The check builds the Home Manager generation. Applying it also runs Nami.

```bash
foundation home check
foundation home apply
foundation home software inventory
```

Check [which provider supplies an app](application-sources.md#identify-the-active-command)
before adding a duplicate. Review [application updates](application-sources.md#keep-applications-current)
separately from Foundation updates. Back up your configuration and application
data. Keep secrets out of Nix expressions and files copied into the Nix store.

For the Support role, check [Espanso's host requirements](https://github.com/closure-labs/foundation/blob/release-0.7/docs/ESPANSO.md)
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
runs Foundation's home updater. It uses Tack to resolve the selected source.
New accounts on this ISO follow `release-0.7`. The updater checks the exact
upstream revision and CI result on that branch. An explicit release
pin stays fixed until you select a release. The personal `flake.lock`
records the exact source. Before [installing another GNOME pilot](gnome-transition.md),
back up your personal modules. Restore them selectively into the new flake.

If the build fails, check the user journal before changing resource
limits. [Foundation](https://github.com/closure-labs/foundation/blob/release-0.7/docs/ACTIVATION.md#recover-from-a-failure)
requests a 5 GiB memory limit for the Nix client. Daemon builds run
outside that user scope. After an activation failure, check the previous
generation and the `~/.config/home-manager.previous.*` backups.
Use `nami history` to check package changes. Restoring a Home Manager
generation cannot guarantee that package changes or app data are restored.
See [GNOME recovery](troubleshooting.md#finite-gnome-nix-recovery).

## Migrate the former copied template

For a move from Vintage or Native, [back up and reinstall from the GNOME ISO](gnome-transition.md).
Keep the newly generated flake and restore reviewed personal settings
selectively. The [legacy template instructions](https://github.com/closure-labs/finite/blob/1936faa30428743fff45892dbc0826e826b4e5ce/docs/configuration.md#migrate-the-former-copied-template)
apply only to existing legacy accounts.

## Enable GPU access for Nix apps

On Finite GNOME, `nix-system-graphics` supplies the shared Mesa libraries.
[Check both driver links](dakota-physical-pilot.md#verify-nix-after-installation)
before diagnosing an application. The `non-nixos-gpu-setup` helper applies
only to legacy installations where Home Manager requests it.
