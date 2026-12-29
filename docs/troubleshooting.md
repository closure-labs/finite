# Troubleshooting

For Finite GNOME, start with [the installed system and desktop checks](#finite-gnome-nix-recovery).
Include the booted image digest and the failing step when reporting an
issue. Keep recovery keys, unredacted logs and account data private.

## Kernel panic before LUKS unlock

If boot stops with `VFS: Unable to mount root fs on unknown-block(0,0)` before
the passphrase or security-key prompt, select the previous working deployment
in the boot menu. Keep it until the replacement boots successfully.

On OSTree, check that each `/boot/loader/entries/*.conf` entry references its
kernel (`linux`) and initramfs (`initrd`).

### Recover an existing Native installation

If the first LUKS prompt appears in Dracut emergency mode after the root
device timed out, save the first error and `/run/initramfs/rdsosreport.txt`
privately before rebooting. Manual activation can race the running cryptsetup
service. Use the previous working boot path. A replacement signed UKI must
match the exact composefs root digest. Verify the production boot certificate
against the [reviewed fingerprint](boot-signing.md) and keep the existing
module-signing MOK.

If a legacy installation was interrupted during partitioning or staging,
stop writes. From trusted rescue media, check disk identity, the partition
table, encrypted volume, filesystem and EFI files against your recovery
records. Preserve both roots and the saved GPT, LUKS header and EFI backups.
Do not restore old disk metadata over a changed layout. For an interrupted
EFI update, [recover the prepared journal](efi-updates.md) for the affected
ESP and check the original firmware boot path before restarting.

## Check the running system

```bash
sudo bootc status
journalctl -b -p warning
```

Use the **booted** deployment in `bootc status` to identify the running
image. A staged update may have a different digest. For GNOME, check the
[verified pilot origin](dakota-physical-pilot.md#check-the-published-gnome-origin).
For [legacy installations](installation.md), check `/usr/share/finite/profile.json`
and, on OSTree only, `rpm-ostree status`.

## First-login setup or app activation fails

For Finite GNOME on Dakota, start with [the Dakota checks](#finite-gnome-nix-recovery).

On legacy images, reopen the selector with `finite-configure`. Check
the user service and build your current configuration to see the error.

```bash
systemctl --user status finite-home-first-login.service
journalctl --user -b -u finite-home-first-login.service
nh home build
```

Find profile choices in `~/.config/finite/profile.json`, personal settings in
`~/.config/home-manager/customize.nix`, and backups in timestamped
`home-manager.previous.*` directories.

If first login stops on an invalid saved profile, provisioning seed or
incomplete `~/.config/home-manager` directory, repair it before retrying. The
journal records the error. Check profile support with
`finite-home-init --capabilities` where available.

## Nix does not start

The following mount and SELinux checks apply to the legacy BlueBuild images.
For the Dakota installer, see [Finite GNOME Nix recovery](#finite-gnome-nix-recovery).

Inspect persistent-state initialization, its mount, and the daemon sockets:

```bash
systemctl status finite-nix-seed.service finite-nix-selinux.service nix.mount
systemctl status nix-daemon.socket nix-daemon.service determinate-nixd.socket
journalctl -b -u finite-nix-seed -u finite-nix-selinux -u nix-daemon
findmnt /nix
```

`/nix` is a writable bind mount backed by `/var/home/nix`. First boot initializes
it from `/usr/lib/finite/determinate-nix-seed` and installs the SELinux policy
before starting the daemon sockets. Allow this initialization to complete.

If the seed service stops on malformed persistent state, preserve `/var/home/nix`
for diagnosis. Restore or repair it before retrying.

## Finite GNOME Nix recovery

After an interrupted in-place update or System Manager handoff, follow
the [Foundation and OS recovery instructions](finite-stable-updates.md#withdrawals-and-recovery)
before retrying services. The first-boot archive is for initial provisioning.

These checks assume a GNOME ISO with embedded Nix and Foundation.
Earlier installers require a [clean installation](gnome-transition.md)
to use the current setup.

If `nix --version` reports Determinate but `sudo determinate-nixd upgrade`
cannot find the command, follow the [in-place upgrade instructions](dakota-physical-pilot.md#upgrade-determinate-nix-in-place).
Earlier native installations can add the command without reseeding the store.

### Check the installed system

The [Finite GNOME installer with Foundation](dakota-physical-pilot.md)
sets up Nix and the Foundation tools offline on first boot. Inspect the
service log before updating the OS. On the native image, check
`systemctl status nix.mount` and `findmnt --mountpoint /nix`. The mount
must refer to the same directory as `/var/home/nix`.

```bash
sudo journalctl -b -u finite-nix-first-boot.service
```

If the payload failed verification, stop and recheck the installation media
against the release checksums. Leave the digest and provider markers intact.
Otherwise, after correcting the failure, retry the retained payload with
`sudo systemctl restart finite-nix-first-boot.service`. Successful setup
removes the archives and later boots skip the unit. Restart into the
installed system after a repair so the desktop starts with the store mounted.

Check the selected provider, the active receipt, both daemons and the
graphics driver links.

```bash
cat /var/home/nix/.finite-provider
jq '{provider,version,runtime}' /var/lib/finite-nix/control/runtime.json
systemctl status finite-nix-daemon.socket finite-nix-daemon.service
journalctl -b -u finite-nix-daemon
systemctl status nami-daemon.service
journalctl -b -u nami-daemon.service
readlink -e /run/opengl-driver /run/opengl-driver-32
/var/lib/finite-nix/bin/finite-nix namespace /usr/bin/findmnt --mountpoint /nix
```

If the native mount fails, check the provider marker and runtime receipt
before restarting services. Keep the store intact. Older images using a
private desktop mount may require a host text console for system commands.

### Check your desktop account

In a GNOME terminal, run these checks as the affected user.

```bash
test /nix -ef /var/home/nix
command -v nix nami foundation finite-configure nh
nami status --json
nami info ripgrep
journalctl --user -b -u finite-home-seed.service -u finite-home-first-login.service
ls -la ~/.config/home-manager/
readlink -e ~/.local/state/home-manager/gcroots/current-home
```

The seed service creates the editable flake offline. At first login,
Finite checks the local routing table for up to 15 seconds. Without an
outbound route it leaves setup pending. With a route it waits up to two
minutes for the Nami socket and graphics links, then tries to refresh the
catalog before activation. If the refresh fails, setup tries the installed
catalog. Package downloads still need a working connection. If
`~/.config/home-manager/.finite-activation-pending` remains after a network
failure, reconnect and sign out and back in. To retry immediately with the
unchanged configuration, run
`systemctl --user restart finite-home-first-login.service`.

If the journal reports an existing directory, an invalid profile or edits
made before activation, preserve your files. Review the saved selection in
`~/.config/finite/profile.json`, any provisioned profile in
`/etc/finite/home-profiles/` and the contents of `~/.config/home-manager/`.
The initializer will not overwrite an existing flake. For an existing
configuration you trust, review your changes with `foundation home check`
and run `foundation home apply` yourself.

Check DNS and network access before retrying failed downloads. If an older
catalog references a retired build definition, run `nami update --refresh`
and retry. Keep signature verification and sandboxing enabled.

### Missing apps after a failed build

If **Build and apply** failed before activation, your new choices may never
have been saved. As your desktop user, run `foundation home configure`,
reselect the missing apps, review the preview and choose **Build and apply**.
Use `foundation home apply` only to retry the saved configuration.

For a missing 1Password browser helper, check the
[immutable package requirement](https://github.com/closure-labs/foundation/blob/release-0.7/docs/PASSWORD-MANAGERS.md#1password-desktop)
before [interactive setup](password-manager-host.md#finite-gnome-on-dakota).
You can use 1Password Desktop without browser integration.

If the updater reports an unexpected branch, check `foundation home status`,
`flake.nix` and `flake.lock` in your [personal configuration](configuration.md#update-foundation).
Verify the intended branch before applying any changes.

If Nami reports a configuration error, run
`nami check "$(nami config --user path)"` and inspect the reported file
and line. Save personal edits to `foundation.nami` elsewhere before
restoring the generated file. Keep personal selections in `user.nami`.

After a successful activation, check the commands and launchers in both
profiles. The default desktop includes Nami GUI.

```bash
hash -r
command -v nix home-manager nami nami-gui nvim
nami list
ls ~/.local/state/nami/profile/bin
ls "${XDG_DATA_HOME:-$HOME/.local/share}/applications/nami.desktop"
printf '%s\n' "${XDG_DATA_DIRS-}" | tr ':' '\n'
```

If a launcher exists but is missing from GNOME, sign out of GNOME and back
in. The new session should include `$HOME/.nix-profile/share` and
`$HOME/.local/state/nami/profile/share` in
`XDG_DATA_DIRS`. Opening another terminal alone cannot refresh GNOME Shell's
environment. Signing in again cannot restore packages absent from the profile.

### Other deployments and recovery

On the separate Foundation UKI also check
`findmnt --mountpoint /nix`, `test /nix -ef /var/home/nix` and
`journalctl -b -u finite-nix-prepare`. A failed runtime or mount check
blocks socket activation. Only a
Determinate installation has `finite-nix-companion.socket`. If rollback
restored a deployment that predates Nix setup, boot the provisioned
deployment in systemd-boot to recover its units and build accounts.

For a previously interrupted storage migration, keep users logged out.
Stop both legacy sockets and the daemon. Preserve both trees and any
`/var/home/.nix-migration.*` staging directory. Use trusted rescue media
and the original offline backup. Follow the [original recovery procedure](https://github.com/closure-labs/finite/blob/1936faa30428743fff45892dbc0826e826b4e5ce/docs/troubleshooting.md#other-deployments-and-recovery)
on the matching deployment. Never combine store databases or edit the
provider marker.

## Login screen is slow after unlocking LUKS

On Finite GNOME, check [first boot and the Nix mount](#check-the-installed-system).
The SELinux procedure below applies to legacy installations.

Run `systemd-analyze critical-chain gdm.service` to identify the delay. GDM
waits for the Nix store because it needs the Nix GPU setup.

`restorecon -D` caches successful SELinux labeling of immutable store paths.
New paths and changed rules require a scan. Finite checks mutable Nix state
on every boot and stops Nix startup if labeling fails.

To force a relabel after manual changes or suspected label damage, run
`sudo restorecon -RFI /var/home/nix/store`. Expect a full scan.
[restorecon reference](https://github.com/SELinuxProject/selinux/blob/main/policycoreutils/setfiles/restorecon.8)

Finite prepares the standard Home Manager user-unit directory with per-user
tmpfiles at login. The service uses the desktop account and applies labels from
the installed SELinux policy. For label diagnostics, run
`journalctl --user -b -u systemd-tmpfiles-setup.service`
and `matchpathcon -V "$(realpath -e "$HOME/.config/systemd/user")"`.

## Nix apps need GPU setup

Dakota supplies Ghostty. The following commands apply to legacy images
with `finite-nix-gpu.service`.

If Ghostty reports `Failed to create EGL display` and `/run/opengl-driver` is
missing, check the service that restores the link after mounting `/nix`.

```bash
systemctl status finite-nix-gpu.service
journalctl -b -u finite-nix-gpu.service
sudo systemctl restart finite-nix-gpu.service
```

Close and reopen the affected application after restoring the driver link.

Check the driver link and its persistent configuration.

```bash
readlink /run/opengl-driver
readlink /etc/tmpfiles.d/non-nixos-gpu.conf
readlink /nix/var/nix/gcroots/non-nixos-gpu.conf
```

See [GPU configuration](configuration.md#enable-gpu-access-for-nix-apps) for the
supported graphics path.

## Home Manager reports a missing custom input

Check `journalctl --user -b -u finite-home-first-login.service`. If the error
names an input used by `customize.nix`, verify its declaration in
`~/.config/home-manager/flake.nix` and its pin in `flake.lock`.

Restore a missing flake or lock from the timestamped
`~/.config/home-manager.previous.*` backups before retrying. A failed staged
build leaves the existing configuration in place. For a newly added input,
[check the new lock](configuration.md#add-custom-flake-inputs) and run
`foundation home check` before `foundation home apply`.

## An update reports a 1980 timestamp

Stop before applying an unexpectedly old image. Verify its digest,
source and signature against the intended release. For GNOME, follow
[the signed origin checks](dakota-physical-pilot.md#verify-the-gnome-origin).
For an unpublished Vintage build, check whether Docker Buildx inherited
`SOURCE_DATE_EPOCH=315532800` from a Nix shell. Finite's wrapper clears
the variable before invoking BlueBuild. Do not bypass downgrade protection
to install a candidate.

## An update fails signature verification

For GNOME, stop and [verify the signed pilot](dakota-physical-pilot.md#check-the-published-gnome-origin).
For Vintage or Native, compare the image reference and public key with the
successful build's evidence.
Check the Finite entry in `/etc/containers/policy.json`, its public-key file,
and the registry's `use-sigstore-attachments` setting. The
[signing reference](ci-and-releases.md#image-signing) lists the expected files.

In hosted acceptance, rejection after **Testing rejection with the wrong
signing key** is expected. The next phase restores the correct policy.

## A repository check fails

Record the source revision and first failing check from the job log.
[Finite Actions](https://github.com/closure-labs/finite/actions)

Use hosted runners for full Nix, image and VM checks. For local fixtures, see
[Run checks](development.md#run-checks).

## An image or ISO build fails

For GNOME, inspect the failed job in [Qualify Finite GNOME](../.github/workflows/dakota-pilot.yml)
on the exact revision and attempt. Identify the provider and boot path
before comparing evidence. A successful UKI trial cannot replace a failed
installed ISO test. Keep the PR out of the merge queue until the entire
[qualification](dakota-physical-pilot.md#qualify-and-publish-an-image) succeeds.

For Vintage builds, inspect the generated Containerfile, base digest, labels and
final-image verification log. For ISOs, inspect `installation.json`,
`signature.json`, `SHA256SUMS` and the installer log.

A profile/channel mismatch means the requested digest belongs to a different
recipe. Select a matching digest from a successful image build.

For VM failures, use the guest console and evidence for the affected phase.
The reports include kernel versions, Nix readiness, mounts and bootc status.

## Dell camera or display issues

Use the [Dell XPS 13 9350 guide](dell-xps-9350.md) for display settings, PipeWire
camera checks and kernel diagnostics. The [Secure Boot checks](dell-xps-9350-secure-boot.md)
cover module paths and signatures.

Inspect the libcamera module and sensor tuning selected during camera enumeration:

```bash
LIBCAMERA_LOG_LEVELS='IPAManager:DEBUG,IPAProxy:DEBUG' cam -l
```

This lists cameras without capturing frames. On a migrated workstation, keep
the OV02C10 helper in `/var/lib/finite/libcamera/ipa` and calibration in
`/etc/libcamera/ipa/simple/ov02c10.yaml` until the distribution's IPA supports
the sensor. `Failed to create camera sensor helper` means the replacement
lacks that support. Check exposure and color with an actual capture.

Before changing the module-path override in `/etc/libcamera/configuration.yaml`,
back up the module and tuning. Remove missing paths and move any needed helper
to the Finite-owned location. Verify enumeration and the selected module before
deleting its old copy. Existing sessions keep the loaded module until they
close. Avoid restarting PipeWire or WirePlumber during calls.
