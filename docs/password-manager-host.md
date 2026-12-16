# Password-manager host setup

Selecting the **1Password** desktop app in Foundation enables browser
integration by default. **1Password CLI** alone needs no browser helper.
Finite Classic and the updated Finite GNOME Dakota image provide the
administrator tool at `/usr/libexec/finite/password-manager-setup`.
The image does not preapprove a 1Password version. First login and Home
Manager run as the desktop user.

## Review and install the browser helper

1. Run `foundation home configure` as the desktop user, select the apps and
   choose **Build and apply**. Foundation builds the generation and its
   `foundation-password-managers.json` requirement. If the helper is missing,
   activation stops and Foundation prints a proposed administrator command.
2. Copy just the path after `--requirement` from that request. Use the
   **proposed** generation, since the current generation may still refer to
   the previous version. Inspect the immutable file without `sudo`.

   ```bash
   setup=/usr/libexec/finite/password-manager-setup
   read -r -p 'Paste the requirement path from Foundation > ' requested
   requirement=$(readlink -e -- "$requested") &&
     "$setup" inspect --requirement "$requirement"
   ```

3. An administrator must review the selected package, its browser helper and
   the native wrapper against trusted build inputs. Inspection checks internal
   consistency. It cannot establish provenance. If approved, run
   `sudo /usr/libexec/finite/password-manager-setup install` with that
   exact requirement and the reviewed literal `--approve-package`,
   `--approve-helper-sha256` and `--approve-wrapper-sha256` values. Never pipe
   a generated request into a privileged command.
4. In the same shell, run `"$setup" status --requirement "$requirement"` and
   confirm `"installed": true`. Rerun `foundation home configure` and reselect
   any unsaved choices. Use `foundation home apply` for a saved profile.
5. Restart 1Password and the browser. Confirm the intended extension can
   connect to the desktop app with the vendor's trust checks enabled.
   Dakota's system Firefox is a Flatpak. For a native Firefox profile,
   set `foundation.firefox.enableNativeCompanion = true;` in
   `~/.config/home-manager/customize.nix` and activate **Firefox Nix**.

## Use the app without browser integration

To keep the desktop app and CLI while opting out of Foundation's browser
integration, add the following setting inside the existing module body
in `~/.config/home-manager/customize.nix`. In the shipped template it goes
below `in {`.

```nix
foundation.passwordManagers.enable = false;
```

Reapply the saved profile or reselect unsaved choices. To enable integration
later, remove the setting and follow the review steps above.

## Host checks and maintenance

The image provisions `/var/lib/finite` as root-owned with mode `0711` so Home
Manager and browsers can traverse to the wrapper. On Dakota the utility uses
the installed provider's `/var/lib/finite-nix/bin/nix-store` client. The host
destination under `/var/lib/finite/password-managers/1password` must allow
execution and setgid. Keep the `nosuid` restriction on `/nix`.

The utility validates immutable source paths and content, copies only the pinned
native security wrapper, uses root ownership with group `onepassword` and mode
`2755`, and retains GC roots for the package, helper and wrapper. It does not
execute user setup scripts, assign users to the helper group, use setuid, or
replace the Nix store binary's permissions. Hosts with active SELinux policy
must restore labels successfully.

The utility creates the dedicated `onepassword` group if missing. Never
assign users to it. 1Password requires a GID greater than 1000. Installation
and status reject lower or equal GIDs. If an administrator corrects an old
GID, the installed wrapper must match the new group and retain mode `2755`.
Restart the desktop app and browser after that repair.

Review and approve each changed package or helper version separately. Stop
on any hash mismatch. Keep old versions and their GC roots for rollback.
When no Home Manager operation is running, an administrator can use `remove`
with the old `--requirement` and reviewed `--approve-wrapper-sha256`.
Removal refuses to invalidate retained generation references.

On Finite Classic, `sudo scripts/workstation/validate-native-boot-state.sh --repair`
from the checkout validates the active bootloader and repairs an older
deployment's parent directory. The EFI recovery journal stays private at
mode `0700`. Pass `--requirement "$requirement"` to check that helper too.
