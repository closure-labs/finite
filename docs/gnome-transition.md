# Try Finite GNOME and keep a way back

**Keep your working Vintage or Native system intact.** Finite GNOME is a
Dakota pilot for a separate spare computer with a blank disk. There is no
supported in-place migration from any of the four channels below. If the
only disk you can test holds your working system, stop here.

Vintage and Native still receive daily published-image scans. Their builds
and package updates [require a manual request](ci-and-releases.md#build-and-validate)
and may pause. A scan does not install a fix. No migration deadline has been set.

## Identify your current system

Run these read-only checks on the original machine. Keep the results private
with the recovery instructions for that machine.

```bash
sudo bootc status --verbose
cat /usr/share/finite/profile.json
cat /usr/share/finite/update-image
```

Record the booted image digest, update channel, staged deployment and any
available rollback deployment. An installer tag may differ from the update
channel. Match the installed [profile and channel](../files/scripts/profile.sh)
before choosing recovery media.

| Current system | Installed profile | Channel and aliases in `ghcr.io/closure-labs/finite` | Keep available |
| --- | --- | --- | --- |
| Vintage (stable) | `finite` | `finite-vintage`, `finite`, `latest` | Verified standard OSTree installer |
| Vintage Dev | `finite-dev` | `finite-vintage-dev`, `finite-dev` | Verified Dev OSTree installer and development data |
| Native (stable) | `finite-native` | `finite-native` | Matching native composefs recovery media |
| Native Dev | `finite-native-dev` | `finite-native-dev` | Matching native composefs recovery media and development data |

Use the [Vintage ISO checks](installation.md#get-an-iso) for Vintage.
For Native, retain the verified media and checksums for your installation.
Do not assume a workflow artifact or the same version will remain available.
Resolve missing media or an unfamiliar deployment before proceeding.

GNOME has its own registry package, installer, boot chain and first-boot
provisioning. The `stable` tag on `ghcr.io/closure-labs/finite-gnome`
does not indicate that a migration from either legacy family is supported.
Do not use `bootc switch`, an OSTree rebase, the Native Dev channel switch or
the disk-specific [Native workstation runbook](workstation-native-migration-runbook.md)
to move to GNOME. The [Home Manager migration helper](configuration.md#migrate-the-former-copied-template)
updates a user configuration only.

## Prove you can restore your work

1. Check that your trusted rescue media boots and you have the original disk
   recovery key, backup passphrase and independent access to your accounts.
   Keep them off both computers and out of support reports.
2. Back up each user's documents, unsynced changes, repositories, app data,
   credentials and personal Home Manager files to encrypted storage. Include
   local Flatpak data and any VM disks you need. On either Dev channel,
   export databases with their own tools, preserve container volumes and
   record tool versions, build steps and project-specific settings.
3. Restore a sample from the independent copy to an empty private directory
   on a trusted system. Open a document, compare it with the original using
   `cmp`, and recover access to a test credential without displaying it.
   Restore a development database into an isolated instance and build a
   representative project from the restored files if you use those tools.
   Check ownership and private file permissions. Resolve any failure first.

### Optional configuration backup

The [recovery helper](../scripts/workstation/recovery-backup.py) handles up to
512 MiB of selected configuration and credentials. It omits general documents,
projects and installed software. The separate `backup-local.sh` wrapper
expects one workstation's disk identifiers. Leave it alone on other systems.

From the Finite checkout, use a private Bash terminal as the desktop user.
You need Python 3.11 or newer, GNU tar, `age`, GnuPG, `jq`, `mountpoint` and
`pass` if you use a password store. Mount your writable encrypted backup
disk and confirm its identity first. The helper has a workstation-specific
default destination, so supply the exact mount point explicitly.

```bash
(
  set -euo pipefail
  umask 077
  read -r -p 'Encrypted backup disk mount point? ' disk
  [[ $disk == /* && $disk != / && -w $disk ]]
  mountpoint -q -- "$disk"
  work=$(mktemp -d "$HOME/.finite-recovery.XXXXXXXX")
  helper=scripts/workstation/recovery-backup.py
  python3 "$helper" inventory --work "$work" --destination "$disk"
  python3 "$helper" check-inventory --inventory "$work/inventory.json"
  jq '{include, exclude}' "$work/inventory.json"
  read -r -p 'Type BACKUP if the listed paths are correct ' answer
  [[ $answer == BACKUP ]]
  mountpoint -q -- "$disk"
  python3 "$helper" create --work "$work" --inventory "$work/inventory.json"
  python3 "$helper" verify --work "$work"
  jq '{archiveSha256, restoredCredentialMetadata, passwordStoreDecrypted}' "$work/verified.json"
)
```

Keep the work directory private. If the helper rejects a symlink or misses
a required file, back up the real data separately and test that restore.
The helper labels the destination copy `nextcloudFile` even for a mounted
disk. It copies ciphertext and checks the local copy. Verify any remote
copy independently. Record the SHA-256 separately from the archive.

`verify` decrypts the copy into temporary storage, checks credential modes
and numeric ownership, then removes the temporary restore. Expect
`restoredCredentialMetadata` to be true. If you use `pass`, also require
`passwordStoreDecrypted` to be true. A false value means no entry was tested.
Eject the backup disk before starting the installer.

For an actual recovery, compare the archive's SHA-256 with your independent
record. On a trusted machine, use `age` to decrypt your own verified archive
in an empty private directory on encrypted storage. Inspect the compressed
tar archive and extract there as an ordinary user. The files sit under the
original home path with its leading slash removed. Check permissions and
restore selected files individually. Never extract over a live home or
system root.

## Rehearse on the spare computer

1. Follow the [physical pilot requirements](dakota-physical-pilot.md) and
   [verify the ISO and receipts](dakota-physical-pilot.md#download-verify-and-install-dakota)
   for the same available prerelease. Disconnect backup and data disks.
2. Choose Determinate or community Nix in the live session. Switching
   providers afterwards is blocked. Install only to the blank test disk.
   Keep encryption and Secure Boot enabled. Save the spare's recovery key
   separately and label it so you can distinguish the two machines.
   Connect to the internet for [first login](dakota-physical-pilot.md#first-desktop-login)
   and wait for activation before importing any settings.
3. [Verify the daemon and active generation](dakota-physical-pilot.md#verify-nix-after-installation).
   Start with the new `bluefin-gnomeos` profile. Select roles with
   `finite-configure` and port reviewed settings from `customize.nix` and
   `modules/local.nix` in small steps. Run `foundation home check` before
   `foundation home apply`. Keep the freshly seeded flake, lock and account
   identity. Never overlay the old Nix store, database, boot files or `/etc`.
4. Test copies of non-sensitive files first. Check networking, display,
   camera, suspend and resume, sign-out and another login. Dev users should
   confirm their editors, toolchains, containers and builds work with the new
   profile. Keep production credentials and live sync off the spare.
5. [Record physical checks](dakota-physical-pilot.md#record-the-result) for
   the exact release and hardware, including Secure Boot and both unlock
   methods. Hosted VM results cannot establish hardware compatibility.

## Return to your working system

If any check fails, save new work from the spare separately, power it down
and resume on the original machine. Check the original booted digest, login,
files and applications. Reconcile newer files individually before enabling
sync. Preserve both copies if there is a conflict.

A previous deployment on the spare can help with a failed **GNOME update**
only when it is present and compatible. Follow the
[pilot update and recovery procedure](dakota-physical-pilot.md#update-a-native-pilot)
and [Nix recovery checks](troubleshooting.md#finite-gnome-nix-recovery).
A deployment rollback cannot recreate an erased installation or restore
personal data. Keep the original system, verified media and backups until
you have separately tested recovery and decided the pilot meets your needs.
