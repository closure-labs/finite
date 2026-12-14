# Application sources

Foundation manages Home Manager profiles and user settings. Curated apps use
Nix, Flatpak, or tools supplied by the image, depending on the selection.

## Choose where to add an app

| Need | Configuration |
| --- | --- |
| A curated role or optional package | `finite-configure` |
| An additional Nix package | `home.packages` in `customize.nix` |
| A Flathub application | `services.flatpak.packages` in `customize.nix` |
| A Bluefin or local Homebrew tool | The corresponding Brew configuration |

Finite prefers pinned chilled Nixpkgs and uses the weekly set for selected
packages. [Personal configuration](configuration.md#your-personal-configuration)

## Bluefin command-line tools

Bluefin owns its Homebrew installation and default provisioning. Foundation's
staged initializer and apply command build one Home Manager generation, wait for
the image's Brew setup, and use Bluefin's default preinstall service on images
that ship it. `foundation home check` builds the generation without activating
it or running host preparation.

Bluefin's shared CLI bundle is optional. Use `ujust bluefin-cli` to opt in to
tools such as `bat`, `eza`, `fd`, and `ripgrep`. You can also declare your own
packages through Home Manager or your own Brewfile.
[Bluefin user environment ownership](https://github.com/closure-labs/foundation/blob/main/docs/bluefin-user-environment.md)

```bash
foundation home check
foundation home apply
```

## Identify the active command

Check which providers the current shell uses.

```bash
command -v git
command -v jq
command -v fzf
command -v starship
```

Run these checks in a fresh shell after applying a profile. Foundation manages
the Zsh configuration and developer prompt. Finite uses Bluefin's system Fzf
when present, with Bluefin's Homebrew Fzf as the fallback. Shell lookup follows
the image's command precedence and your personal settings.

## Keep applications current

First login uses the image's Foundation catalog for role labels and ordering.
Saved selections take precedence over provisioning seeds. Invalid or unsupported
profiles stop setup before the selector opens. The initializer and catalog
must both support schema 4. Back up older profiles and personal modules before
updating your home configuration. Regenerate the profile and review the role
and capability choices using [Foundation's schema 3 migration guide](https://github.com/closure-labs/foundation/blob/8e8395e05a7ac69cb735f34c5f21f2d7a5e776d1/docs/MIGRATION.md#moving-from-schema-3).
Changing the schema number alone leaves retired roles and old defaults in place.

Choose Developer (`developer`), Office and mail (`productivity`) or Support
(`support`), then add optional capabilities and host settings. This example
exports a schema-4 profile with office, mail and media playback.

```bash
nix run .#profile-export -- --foundation bluefin --user family-member \
  --roles productivity --capabilities playback \
  --form-factor laptop --cpu amd --gpus amd-integrated \
  --output ./family-profile
```

The export contains only `profile.yaml`. Transfer it to the target machine and
import it from the account named in the profile.

```bash
foundation home init --profile ./family-profile/profile.yaml
```

`--hardware` is shorthand. Schema 4 also accepts `--system`,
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
foundation home status
foundation home status --json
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
`finite-home-update` for the staged build, backup and recovery path. NH 4.5 and later use their built-in progress monitor in a terminal.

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
