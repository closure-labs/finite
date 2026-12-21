# Troubleshooting

Include the running image digest and relevant logs when reporting an issue.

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
rpm-ostree status
cat /usr/share/finite/profile.json
journalctl -b -p warning
```

`bootc status` shows the booted, staged and rollback deployments. Use
`rpm-ostree status` on OSTree. [Install and update](installation.md#update-your-system)

## First-login setup or app activation fails

For Finite GNOME on Dakota, start with [the Dakota checks](#finite-gnome-nix-recovery).

Reopen the selector with `finite-configure`. Check the user service and build
your current configuration to see the error.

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

The following mount and SELinux checks apply to the standard Finite images.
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

If you installed `finite-gnome-pilot-49546074274-1` from PR #698, that
release installed stock Dakota. Follow its
[Nix kit instructions](https://github.com/closure-labs/finite/blob/04835fb65ba161ab40e0dd5a05c3e4fdd6f78bfc/docs/dakota-physical-pilot.md).
It has no automatic Foundation setup.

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

Check the selected provider, the active receipt, and the daemon.

```bash
cat /var/home/nix/.finite-provider
jq '{provider,version,runtime}' /var/lib/finite-nix/control/runtime.json
systemctl status finite-nix-daemon.socket finite-nix-daemon.service
journalctl -b -u finite-nix-daemon
/var/lib/finite-nix/bin/finite-nix namespace /usr/bin/findmnt --mountpoint /nix
```

If the native mount fails, check the provider marker and runtime receipt
before restarting services. Keep the store intact. Older images using a
private desktop mount may require a host text console for system commands.

### Check your desktop account

In a GNOME terminal, run these checks as the affected user.

```bash
test /nix -ef /var/home/nix
command -v nix foundation finite-configure nh
journalctl --user -b -u finite-home-seed.service -u finite-home-first-login.service
ls -la ~/.config/home-manager/
readlink -e ~/.local/state/home-manager/gcroots/current-home
```

The seed service creates the editable flake offline. At first login,
Finite checks the local routing table for up to 15 seconds. Without an
outbound route it leaves setup pending. With a route it tries to download
packages and activate Home Manager. DNS, cache or activation errors still
fail the service and appear in its journal. If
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

On older Finite GNOME media, a network change can leave the running Nix
daemon with a stale copy of the resolver. If a build fails binding
`/etc/resolv.conf` into a `.drv.chroot` with “No such file or directory”,
connect to the network and wait for other Nix jobs to finish. Run
`sudo systemctl restart finite-nix-daemon.service`. The restart only lasts
until another resolver replacement. New installations follow the live
systemd-resolved stub through the daemon's read-only `/run` mount.
A rejected cache signature is a separate warning. Keep signature verification
and sandboxing enabled.

### Missing apps after a failed build

If **Build and apply** failed before activation, your new choices may never
have been saved. As your desktop user, run `foundation home configure`,
reselect the missing apps, review the preview and choose **Build and apply**.
Use `foundation home apply` only to retry the saved configuration.

For a missing 1Password browser helper, follow the
[interactive setup instructions](password-manager-host.md#finite-gnome-on-dakota).
You can decline browser integration and still activate the selected apps.

If a Dakota installation with a `release-0.6` receipt still checks `main`,
run the corrected updater directly as your desktop user. Confirm that the
first command reports `release-0.6` before proceeding with the second.

```bash
nix run github:closure-labs/foundation/release-0.6#home-update -- --check
nix run github:closure-labs/foundation/release-0.6#home-update
hash -r
```

An explicit update repairs older generated branch references even if the
revision is current. A custom input or divergent history needs manual review.

After a successful activation, check the commands and launchers in the
active profile. The default desktop includes Nix Software Center.

```bash
hash -r
command -v nix home-manager nix-software-center
ls ~/.nix-profile/bin
ls ~/.nix-profile/share/applications
printf '%s\n' "${XDG_DATA_DIRS-}" | tr ':' '\n'
```

If a launcher exists but is missing from GNOME, sign out of GNOME and back
in. The new session should include `$HOME/.nix-profile/share` in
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
For an older release that supplied a separate kit, follow its
[versioned instructions](https://github.com/closure-labs/finite/blob/04835fb65ba161ab40e0dd5a05c3e4fdd6f78bfc/docs/dakota-physical-pilot.md#existing-installations).

If a [storage migration](dakota-physical-pilot.md#existing-installations)
stops, keep users logged out. Stop both legacy sockets and the daemon.
Preserve both trees and any `/var/home/.nix-migration.*` staging directory.
Use rescue media to recover the original deployment from your offline backup.
If the migration reached the backup step, `/var/lib/finite-nix/legacy-storage`
contains the original `data` and `control` directories and three unit files.
Restore those directories under `/var/lib/finite-nix` and the unit files
under `/etc/systemd/system` on the matching previous deployment, preserving
ownership, xattrs and links. Set the new tree aside first. Never merge two
databases or edit the provider marker. Verify the daemon and profiles after
booting the previous deployment before resuming work.

## Login screen is slow after unlocking LUKS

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

Run the helper from the current Home Manager profile when activation requests it.

```bash
sudo "$(command -v non-nixos-gpu-setup)"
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
run `nix flake lock ~/.config/home-manager`, then `nh home build` and
`nh home switch`. See [custom flake inputs](configuration.md#add-custom-flake-inputs).

## An update reports a 1980 timestamp

If an image dated `Tue 01 Jan 1980` is rejected as older than the installed
deployment, check whether Docker Buildx inherited `SOURCE_DATE_EPOCH=315532800`
from a Nix shell. Rebuild the affected channel with Finite's wrapper, which
clears the variable before invoking BlueBuild.

For a verified OSTree image, bypass the timestamp check once.

```bash
sudo rpm-ostree upgrade --allow-downgrade
```

Reboot after the upgrade succeeds. This flag applies only to `rpm-ostree`.

## An update fails signature verification

Compare the image reference and public key with the successful build's evidence.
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

Open the profile job in [Finite Actions](https://github.com/closure-labs/finite/actions).
For image builds, inspect the generated Containerfile, base digest, labels and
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
