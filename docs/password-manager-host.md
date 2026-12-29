# Password-manager host setup

Foundation owns selection, native-messaging manifests and the immutable
`foundation-password-managers.json` generation requirement.

## Finite GNOME on Dakota

Select 1Password in `finite-configure` and choose **Build and apply**.
Nami installs the desktop app. The privileged browser helper also requires
a [matching immutable Nix package](https://github.com/closure-labs/foundation/blob/release-0.7/docs/PASSWORD-MANAGERS.md#1password-desktop).
Foundation can detect that package in `home.packages`. Otherwise, merge
this setting into `~/.config/home-manager/customize.nix`.

```nix
{ pkgs, ... }: {
  foundation.passwordManagers.onePassword.package = pkgs._1password-gui;
}
```

Check the package version against the desktop app after upgrades. Run
`foundation home apply` interactively. If the matching browser helper is
missing, Foundation asks whether to connect supported browser extensions
to the desktop app for unlocking and filling passwords.

- **Yes** requires sudo. Review the displayed package and hashes first.
  Foundation runs its own pinned installer from the Nix store. In a graphical
  session without a terminal, a terminal opens for sudo. The system wrapper
  is specific to that version. A matching installation needs no further prompt.
- **No** or Enter keeps the selected apps without browser integration for
  this activation. For a persistent opt-out set
  `foundation.passwordManagers.onePassword.enable = false;` in
  `~/.config/home-manager/customize.nix`. Remove that setting to opt back in.

Background activation cannot authorize installation. Dakota
does not ship the Classic administrator command in the system image.

## Finite Classic

Classic also supplies the root-owned
`/usr/libexec/finite/password-manager-setup` administrator utility.

Resolve the generation requirement link with `readlink -f` and inspect that canonical
immutable store JSON file before installation. Installation requires literal
approval of the selected package output and both helper and native-wrapper
SHA-256 values. A user-generated requirement never authorizes itself. Each new
version requires a separate privileged invocation; no automatic or passwordless
privilege grant is installed.

The image provisions `/var/lib/finite` as root-owned with mode `0711` so Home
Manager and browsers can traverse to the wrapper. The native installer uses
the same mode for the parent and mode `0700` for the EFI recovery journal.
On a running native workstation, the following validates the active bootloader
and repairs a parent created by an older deployment. Pass the canonical
requirement from `foundation home apply` to check that exact helper as well.

```sh
sudo scripts/workstation/validate-native-boot-state.sh --repair
```

Run `foundation home apply` as your usual user after validation. If the selected
helper is missing, review the request and use the installer command it prints.

The utility validates immutable source paths and content, copies only the pinned
native security wrapper, uses root ownership with group `onepassword` and mode
`2755`, and retains GC roots for the package and wrapper closures. It does not
execute user setup scripts, assign users to the helper group, use setuid, or
replace the Nix store binary's permissions. SELinux labeling remains enforced.

The group GID must be greater than 1000, as required by 1Password. New groups use
ordinary `groupadd`; existing groups with GIDs at or below 1000 require an
explicit administrator correction. Installation and status reject invalid GIDs,
including otherwise matching existing installations. After changing a group's
GID, correct the installed wrapper's group and restore mode `2755`, then restart
the desktop app and browser. Do not add the user to this identity group.

Review status after installation. Preserve prior helper versions and their
closure roots for Home Manager rollback; removal refuses to invalidate retained
generation references. A package or wrapper hash mismatch is a failure, never a
reason to relax validation or install a different executable.

The administrator utility is intentionally narrow. It is not a general service
or command-elevation API. Browser integration still requires an actual connection
test with the desktop app and the intended browser extension.

Run removal only while Home Manager operations are quiescent; concurrent
activation/removal is not supported.
