# Application sources

Finite GNOME uses the `bluefin-gnomeos` Foundation preset on Bluefin Dakota.
The [live installer](dakota-physical-pilot.md#check-the-image-and-choose-a-provider)
defaults to **Determinate Nix**. You can select **community Nix** in the live
session before installation. Both providers use the same Foundation catalog
and share the Nix store with Nami. Each desktop account has its own Home
Manager generation and Nami profile.

Connect to the network at [first desktop login](dakota-physical-pilot.md#first-desktop-login).
Wait for the first Home Manager generation to activate before changing packages.

## Choose where to add an app

| What you want | Where to look |
| --- | --- |
| A role, capability or package | Run `finite-configure` and review the roles and **Additional tools**. |
| Another Nixpkgs package in your Foundation profile | Find the attribute in Nami and use `foundation home software install ripgrep`, replacing `ripgrep` with the attribute. |
| Personal apps independent of the profile | Keep your selections in [`user.nami`](configuration.md#nami-on-finite-gnome). |
| A binary missing from Nixpkgs | Add its Homebrew formula to `foundation.nami.formula` in `customize.nix` if you have a writable Homebrew prefix. |
| An app requiring a Flatpak | Add its Flathub ID to `foundation.nami.flathub` in `customize.nix`. |

Dakota supplies Git, Ghostty, Podman and `just`. The preset uses Dakota's
system Flatpaks for Firefox and Extension Manager. Nami installs Neovim
and Nami GUI in the default profile. The Developer role adds
`podman-compose` and `uv`. Its shell integration looks for system Fzf first
and can use Dakota's Homebrew Fzf.

Foundation prefers Nami’s Nixpkgs catalog for apps the host does not supply.
The Home Manager flake pins Foundation. Nami records resolved package
versions in `nami.lock`. See the [profile guide](https://github.com/closure-labs/foundation/blob/release-0.7/docs/PROFILES.md)
for the selections on each preset.

## Identify the active command

Run these commands as the desktop user in a fresh terminal after activation.

```bash
cat /var/home/nix/.finite-provider
foundation home software inventory
nami list
command -v git
command -v nvim
flatpak list --system --app
flatpak list --user --app
/home/linuxbrew/.linuxbrew/bin/brew --prefix
/home/linuxbrew/.linuxbrew/bin/brew --version
```

The inventory lists providers Foundation recognizes. Shell lookup shows
which executable will run. Check both Flatpak lists for the same application
ID. The expected Homebrew prefix is `/home/linuxbrew/.linuxbrew`.

### What the ISO tests cover

Read the [qualification receipt](dakota-physical-pilot.md#check-the-image-and-choose-a-provider)
for the ISO you installed. The stock tests use an installed GNOME Wayland
session. They check that the Nami daemon serves the installed catalog and
that GNOME discovers the Nami GUI launcher for the activated account.
The separate Foundation UKI trials use a different boot path.

Stock receipt schemas 5 and 6 require both tests below on each provider under
the installed AppArmor policy. The Flatpak must launch in an isolated
sandbox and draw a frame in the active Wayland session. Homebrew must
install, link and execute a local formula in a temporary prefix. The
observer verifies enforcement before and after the tests and rejects
relevant audit denials. Neither probe needs a remote catalog.

The [December 21 pilot](https://github.com/closure-labs/finite/releases/tag/finite-gnome-pilot-50771938360-1)
uses schema 4. It checks AppArmor enforcement, a headless Neovim run,
both Flatpak inventory queries, Bubblewrap network isolation and Homebrew's
prefix and version. Schemas 5 and 6 retain these checks. An empty Flatpak list
can pass the inventory check. Test your chosen app, desktop portal, Flathub
download or formula separately.

### Launch an isolated Flatpak offline

After first login, open a terminal in a trusted Finite checkout and run the
[offline smoke test](../tests/integration/gnome-flatpak.sh) as the regular
desktop user. Run it separately on each Nix provider you intend to test.

```bash
bash tests/integration/gnome-flatpak.sh
```

The test builds a minimal command-line app and runtime from the host Bash
and its libraries. It uses a temporary installation and checks that Flatpak
runs the app in a sandbox without access to a known host file, the Nix store
or the Homebrew tree. The script cleans up on exit. Record the result
alongside the installed AppArmor checks. A successful launch cannot establish
AppArmor enforcement or access to graphical portals.

To test a graphical launch, run the following in a local GNOME Wayland
terminal. This repeats the command-line check, then uses the OS Python
interpreter to submit a small blue window. It waits for a frame callback
from the compositor and verifies that the app has a separate network
namespace. The window may disappear before you see it.

```bash
bash tests/integration/gnome-flatpak.sh --wayland
```

### Install a local Homebrew formula offline

Run the [Homebrew test](../tests/integration/gnome-homebrew.sh) from the
same checkout as your regular desktop user. Allow about 512 MiB of free
memory. Keep AppArmor and the Nix sandbox enabled.

```bash
bash tests/integration/gnome-homebrew.sh
```

Bubblewrap gives the test a private home at `/home/qa`, temporary files
and a separate network namespace. The script extracts the image's Homebrew
seed into a disposable `/home/linuxbrew/.linuxbrew` inside the sandbox,
installs a checksummed local formula and verifies the receipt, link and
command output. The test discards the temporary prefix on exit. It does
not exercise your existing prefix, remote bottles or Brew's own build
sandbox.

For each provider, record the commands that passed and check for new
[AppArmor denials](dakota-physical-pilot.md#check-apparmor-after-installation).
If a check fails, keep protections enabled and report the failing step
with private details removed. Never include environment dumps in a report.

## Keep applications current

After editing your [personal configuration](configuration.md#your-personal-configuration),
run these commands as the desktop user.

```bash
foundation home check
foundation home apply
```

The check builds the generation. Applying it asks Nami to resolve new
selections and keep existing versions locked. To refresh the catalog and
upgrade **all Nami packages in your account**, including your personal
selections, run

```bash
FOUNDATION_NAMI_UPGRADE=1 foundation home apply
```

Use [`ujust update`](configuration.md#follow-the-installed-finite-release)
to follow the installed Finite release’s Foundation branch. To stay on
your account’s current branch, use `finite-home-update --check` and
`finite-home-update`. The personal `flake.lock` records the Foundation
revision separately from the packages in `nami.lock`.

Review Flatpak installations and the host Homebrew prefix separately.
Run Homebrew as its owning desktop user. System Flatpak updates can require
administrator authorization.

```bash
flatpak update --user
flatpak update --system
brew update
brew outdated
brew upgrade
```

## Review local choices

List explicitly requested formulas and casks with `brew leaves --installed-on-request`
and `brew list --cask`. Keep your configuration and application data backed
up before changing an app's source. Moving to a Nix version can leave a
previous Flatpak installed with its own data.

## Profile export and provisioning

Finite GNOME accepts schema 4 profiles for `bluefin-gnomeos`. Saved selections
take precedence over provisioning seeds. An invalid profile stops setup.
To preview a profile for your own GNOME account without changing it, run

```bash
foundation home profile --foundation bluefin-gnomeos \
  --roles productivity --capabilities playback
```

For an existing installation, use `finite-configure` to change selections.
The profile command accepts `--hardware` as shorthand or separate host
options such as `--form-factor`, `--cpu`, `--gpus`, `--model`, `--camera`
and `--fingerprint`.

Back up older profiles and personal modules before following
[Foundation's schema 3 migration guide](https://github.com/closure-labs/foundation/blob/8e8395e05a7ac69cb735f34c5f21f2d7a5e776d1/docs/MIGRATION.md#moving-from-schema-3).
The home profile schema is independent of the stock qualification schema.

### Legacy Bluefin images

The repository's `profile-export` and `cloud-init` apps use the legacy image
catalog. The following example targets a Bluefin Classic account on a
[legacy image](installation.md).

```bash
nix run .#profile-export -- --foundation bluefin --user family-member \
  --roles productivity --capabilities playback \
  --form-factor laptop --cpu amd --gpus amd-integrated \
  --output ./family-profile
```

Transfer `profile.yaml` to the target machine. For an account without an
existing configuration, run `foundation home init --profile ./family-profile/profile.yaml`
as the named user. Use `nix run .#cloud-init --` with the same selections for
NoCloud media. Cloud-init requires ISO tooling and explicit administrator
enablement on the target.

On legacy images that ship these recipes, `ujust bluefin-cli` opts into
Bluefin's optional CLI bundle and `ujust update` runs the OS, Flatpak and
Homebrew updates before Foundation. See
[Bluefin user environment ownership](https://github.com/closure-labs/foundation/blob/main/docs/bluefin-user-environment.md).
