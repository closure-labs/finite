# Application sources

Home Manager manages profiles and user settings. Shared command-line tools
come from Bluefin's Homebrew installation. Other curated apps use Nix or Flatpak.

## Choose where to add an app

| Need | Configuration |
| --- | --- |
| A curated role or optional package | `finite-configure` |
| An additional Nix package | `home.packages` in `customize.nix` |
| A Flathub application | `services.flatpak.packages` in `customize.nix` |
| A Bluefin or local Homebrew tool | The corresponding Brew configuration |

Finite prefers pinned chilled Nixpkgs and uses the weekly set for selected
packages. [Personal configuration](configuration.md#your-personal-configuration)

## Shared CLI tools use Homebrew

The common profile uses Homebrew for these tools on every foundation and role:

`atuin`, `bash-preexec`, `bat`, `bbrew`, `chezmoi`, `direnv`, `dysk`, `eza`, `fd`,
`gh`, `mise`, `podman-tui`, `ripgrep`, `starship`, `tealdeer`, `trash-cli`,
`ugrep`, `uutils-coreutils`, `yq` and `zoxide`.

Home Manager generates `~/.config/finite/Brewfile` from Foundation's list.
`fzf`, `jj`, `uv`, Neovim, Marp and the shared `nh` use Nix providers. Finite's
scripts and build tools use their pinned Nix dependencies.
[Foundation package list](https://github.com/closure-labs/foundation/blob/main/modules/aspects/base/brew-packages.json)

`finite-home-init` and `finite-home-apply` build the requested generation first,
then install any missing shared Brew tools before changing the Home Manager
configuration. Their `--check` mode builds without installing. Bluefin's
`brew-setup.service` must have initialized Homebrew. The installer uses
`brew bundle install --no-upgrade` and keeps existing Brew packages.

If direct Home Manager activation stops because shared Brew tools are missing,
run its suggested command and retry. For an existing profile, use this command.

```bash
brew bundle install --no-upgrade --file="${XDG_CONFIG_HOME:-$HOME/.config}/finite/Brewfile"
```

## Identify the active command

Check which providers the current shell uses.

```bash
command -v git
command -v jq
finite-brew-migration-status
finite-brew-migration-status --check
```

The report flags missing formulas and shadowed commands. `--check` requires
every shared tool to resolve to Homebrew on `PATH`. `--check-installed` checks
the Brew installations directly. After applying a profile, run the active
provider check in a fresh login shell.

Home Manager configures Zsh, its plugins and Fzf. Interactive Zsh puts
Homebrew's uutils and executable directories first on `PATH`. Bluefin sources
Homebrew's `bash-preexec` directly.

Apply the Home Manager configuration to remove duplicates from the active
profile. Keep `home-manager-path` and the Brew alternatives. Older generations
retain their store paths for rollback until you expire them.

## Keep applications current

First login uses the image's Foundation catalog for role labels and ordering.
Saved selections take precedence over provisioning seeds. Invalid or unsupported
profiles stop setup before the selector opens. Convert legacy profiles to schema
3 before retrying. The installed helper must advertise schema 3 initialization
support before the selector can open.

Profile export supports Professional/Personal roles, optional capabilities and
independent host declarations. Export a schema-3 profile from a Finite checkout.

```bash
nix run .#profile-export -- --foundation bluefin --user family-member \
  --roles family,media --form-factor laptop --cpu amd --gpus amd-integrated \
  --output ./family-profile
```

The export contains only `profile.yaml`. Transfer it to the target machine and
import it from the account named in the profile.

```bash
finite-home-init --profile ./family-profile/profile.yaml
```

`--hardware` is shorthand. Schema 3 also accepts `--system`,
`--form-factor`, `--cpu`, `--gpus`, `--model`, `--camera`/`--no-camera`,
`--fingerprint`/`--no-fingerprint` and `--capabilities`. Pass the target username
with `--user`. Export validates the profile before creating its output directory
and preserves existing outputs. The initializer protects existing configurations.

Use `nix run .#cloud-init --` with the same selections if you need NoCloud
media. The app (`finite-cloud-init`) also exports `profile.yaml` and needs ISO
tooling. Cloud-init is disabled by default. An administrator must explicitly
enable privileged provisioning before using the ISO.

Foundation supplies the shared Home Manager modules and dependency pins.
Your personal flake persists across OS updates. Check Foundation availability.

```bash
finite-app-status
finite-app-status --json
finite-home-update --check
```

Run `ujust update` or `finite-home-update` to stage, build and apply an update
after Foundation's main CI passes. Click a background notification to review
the update. Older helpers follow their installed release policy. Direct
`nh home switch -u` updates all personal inputs. The lock records the exact
Foundation source. [Update Foundation](configuration.md#update-foundation)

Pin personal Git sources in local modules with explicit commits and content
hashes. Apply Home Manager after changing those pins.

Update Homebrew and Flatpak separately.

```bash
brew update
brew outdated
brew upgrade
flatpak update --user
flatpak update --system
```

Run Homebrew as its owning desktop user. The `brew-upgrade.service` has a
storage-layout condition. Check `systemctl status brew-update.timer brew-upgrade.timer`
and `journalctl -u brew-upgrade.service`. To check other inherited updates,
inspect `systemctl status uupd.timer` and the service logs.

Run `ujust update` as your desktop user. It runs Bluefin's OS, Flatpak and Brew
updates before Foundation. A failed update command stops the sequence. Bluefin's
conditional probes can still mark a discovery failure as a skip. Use
`finite-home-update` for the staged build, backup and recovery path. Direct NH
can run with `--no-nom`.

Home Manager's Flatpak auto-update is disabled. Check system and user installs
separately.

## Review local choices

List explicitly requested formulas and casks.

```bash
brew leaves --installed-on-request
brew list --cask
```

Use this inventory alongside `customize.nix` when managing local additions such
as AWS CLI or Codex. Keep the configuration and application data needed to
restore a package if you change its provider.
