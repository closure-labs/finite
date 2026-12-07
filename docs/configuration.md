# Configure your environment

Choose roles and optional packages with `finite-configure`. Add personal apps
and settings in `~/.config/home-manager/`. Your Home Manager configuration uses
a pinned [Foundation](https://github.com/closure-labs/foundation) source and
carries across system updates.

## Your personal configuration

Edit `customize.nix` or `modules/local.nix` to add packages and settings. These
modules receive Foundation's `inputs`, `pkgs`, and `finiteHomeAssets`, along
with inputs you declare in your personal flake. Use `profile.json` to see your
selected roles and packages.

```nix
{pkgs, ...}: {
  home.packages = [pkgs.jq];
  services.flatpak.packages = ["org.gimp.GIMP"];
}
```

Run `foundation home check` to build your changes and `foundation home apply`
to prepare and activate the staged generation with rollback support.
Keep `home.stateVersion` unchanged when updating. Track your modules, profile,
`flake.nix`, and `flake.lock` together in your own Git repository.

## Add custom flake inputs

Declare additional inputs in `~/.config/home-manager/flake.nix` and access them
through `inputs` in your personal modules.

```bash
nix flake lock ~/.config/home-manager
nh home build
nh home switch
```

## Update Foundation

Run `finite-home-update --check` to see the available candidate. Run
`finite-home-update` to stage, build and apply it, or use `ujust update` as part
of your regular updates. When the helper tracks Foundation's `main` branch,
it waits for CI to pass before installing that commit. Background checks notify
you when an update is available. Use `finite-app-status --review` to open
the review window or `finite-app-status --json` to read update status.

To manage inputs directly, use `nh home switch -u` for all inputs,
`nh home switch -U foundation` for Foundation alone, or `nh home switch` to
activate the existing lock. These commands use NH's own update and activation
path. Use `flake.lock` to identify the active source if `foundation.json` still
records an earlier revision. To opt in from a fixed commit, set the Foundation
input URL to `github:closure-labs/foundation/main` before updating that input.

The staged updater runs as your desktop user with a 3 GiB memory limit,
one build job and one core. For a larger profile, run
`FOUNDATION_BUILD_MEMORY_MAX=5G finite-home-update`. A successful update keeps
a `home-manager.previous.*` backup. If activation fails, the updater restores
the previous configuration and attempts to reactivate it. Review any Homebrew
and Flatpak changes separately.

## Migrate the former copied template

Run `finite-home-migrate --check` to build and inspect a candidate. When it is
ready, run `finite-home-migrate` to apply it. Migration keeps your account
profile, personal modules, and extra inputs while adopting Foundation's tested
dependency pins, which can select older snapshots. Review modified shared files,
custom flake outputs, Git checkouts and symlinked configurations manually if
the helper stops. Keep the previous configuration and Home Manager generation
for recovery.

If your installation lacks the migration helper, use the published entry point.

```bash
nix run github:closure-labs/foundation/v0.2.0#home-migrate -- --check
```

## Git-backed Espanso snapshots

Keep private repository URLs, commit hashes and content hashes in your personal
`modules/local.nix`. Home Manager can fetch pinned Git snapshots and link the
selected files into Espanso's configuration directory.
[Espanso snapshot setup](https://github.com/closure-labs/foundation/blob/main/docs/ESPANSO.md)

## Host permissions and provisioning

The Support role includes Espanso's Wayland backend. A host administrator can
grant keyboard access with `sudo finite-keyboard-access enable`. This grants
raw keyboard access to programs running as active local seat users. Inspect
the setting with `finite-keyboard-access status`. To revoke it, run
`sudo finite-keyboard-access disable` and reboot.

## Enable GPU access for Nix apps

If Home Manager prompts you after activation, run the generated
`non-nixos-gpu-setup` helper as instructed.

## Provision a user

Run `/usr/libexec/finite/home-init --profile PROFILE` as the account you want to
provision. The initializer accepts YAML or JSON, builds the configuration, and
installs it from the image's pinned Foundation source. To provision with
cloud-init, see [application sources and provisioning](application-sources.md).
Use the update or migration command for existing configurations.
