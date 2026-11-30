# Workstation native migration runbook

The operator carries out this parallel installation from verified rescue media.
It keeps the existing OSTree `/root`, ext4 `/boot`, EFI files and firmware boot
order, and stages `finite-native` in a second Btrfs root. The procedure
applies only to the recorded 512,110,190,592-byte workstation disk and runs
through `scripts/workstation/migrate-native.py`, one verified phase at a time.

## Rehearsal evidence

Run `46292016943` passed on source `e526c1678a7f031858ac5f904284f168f8802340`
with one 2-vCPU, 3072 MiB guest at a time and a 3072 MiB host reserve. Its
raw records verify that the original root booted after an interruption before
the GPT write, an interruption after the first EFI write, and a BootNext that
pointed to a missing loader. The last fork booted the sealed native root once
using a second LUKS keyslot and then booted the original default. All six disk
boots retained the shared home data, `/nix` and numeric ownership. Secure Boot
and SELinux stayed enabled and enforcing. The native boot also passed full
preflight and enforced fs-verity. [Rehearsal evidence](https://github.com/closure-labs/finite/actions/runs/46292016943/artifacts/15327273342)

The rehearsal guest and `scripts/workstation/migrate-native.py` share
`scripts/native-installer/migration_steps.py` for the shrink, GPT write,
staging, EFI and firmware steps, so that run exercised the code the operator
command calls.

**Open problem: intermittent fs-verity read failures while staging.**
Runs `46227767455`, `46236816475` and `46306165449` failed while bootc
was writing the UKI. Run `46321492356` got past bootc and failed during
the cold readback in the EFI interruption fork. It reported an I/O error
for one of 118,196 objects, and the diagnostic rescan read all objects
successfully. That makes four failures in ten staging attempts across
five runs. Earlier failures were concentrated in the 266 MB UKI object,
including block reads that appeared as zeros without Btrfs checksum
errors. [Failed run and retained evidence](https://github.com/closure-labs/finite/actions/runs/46321492356/artifacts/15338712126)

The regular native installer formats its root as ext4, so only the migration
puts the composefs store on Btrfs. The direct stress probe in run
`46321492356` completed 24 rounds with clean readbacks for both verity
and control files. It also counted ten corruption messages across the
guest's kernel log. Future probes count new messages since the probe
started and retain the result as `verity-stress.json`.

Fedora's `7.3.6-300.fc45` backports an upstream fix for Btrfs verifying
bytes beyond the completed read range. This is a candidate explanation
for the intermittent failures. The upstream report describes successful
userspace reads, while the rehearsal also saw an I/O error. The hosted
rehearsal now uses the committed, authenticated Bluefin foundation pins
for its OSTree fixture and the native rescue ISO and payload. It records
the native upstream kernel label and checks it against the seal and the
actual boot kernels. The rehearsal image is validation media. Before a
parallel hardware install, qualify the production image and rescue ISO
containing the fixed kernel on the same layout.
[Upstream Btrfs fix](https://linux.googlesource.com/linux/kernel/git/torvalds/linux/+/254e15591ee4590064e0c55285cdcb4f4519133c)
[Fedora kernel changelog](https://packages.fedoraproject.org/pkgs/kernel/kernel-core/fedora-45-updates.html)

Staging reads every installed object back from disk and stops on a corrupt
one, so the fault cannot pass silently in the image. A `stage` failure of this
kind on hardware is possible: follow "Partial native staging" in the recovery
table. Do not treat one passing run as proof the fault is gone.

The operator command's own prompts, identity checks and account carry-over
have unit tests only.

The fixture used a disposable signing key, synthetic LUKS passphrases and
OVMF with Fedora shim and GRUB. It has two subvolumes, no FIDO2 token and no
older loader entries on the ESP. Production signing, interactive MOK
enrollment, the workstation's rEFInd and firmware path, its data and FIDO2
unlock need their own checks. [Rollout record](native-rollout-progress.md)

## What is and is not carried over

The native root shares the `home` subvolume, so `/var/home`, `/nix` and
Homebrew are the same data under both systems. The `stage` phase recreates
the account with its UID, GID, shell, password hash, subordinate ID ranges and
every recorded group the native image also has. It applies the hostname, time
zone, NetworkManager profiles, WireGuard configuration and SSH host keys.

The workstation also has a `var` subvolume mounted at the legacy `/var`. It
stays with the old system. The native root starts with an empty `/var`: system
Flatpaks, Docker, Incus and libvirt state, Tailscale, Bluetooth pairings and
fingerprints must be set up again. `etc-review.tar` in the records holds the
legacy sudoers, udev, modprobe, sysctl, CUPS, Nix and container configuration
for manual review after the first boot. Nothing from it is applied.

## Prepare on the existing installation

1. Wait for the reviewed production seal and VM qualification for the exact
   immutable `finite-native` digest. Obtain the ISO, `installation.json` and
   `SHA256SUMS` from the corresponding trusted main workflow. In the artifact
   directory run `sha256sum --check SHA256SUMS` and
   `jq -e '.validationOnly == false and (.migrationRehearsal // false) == false' installation.json`.
   Verify the manifest with
   `cosign verify --key "$repo/cosign.pub" "$(jq -er .payload installation.json)"`.
   `repo` is the reviewed Finite checkout. Compare the payload, ISO and signing
   identities to the production qualification evidence. Test-boot this media
   before starting the migration.
2. Remove the FIDO2 keyslot before the backup. The rehearsal unlocked with
   passphrase keyslots only, and the sealed native boot carries no
   `rd.luks.options`, so its handling of an enrolled token is untested. First
   confirm that the passphrase and the recovery key each open the volume by
   running `sudo cryptsetup open --test-passphrase /dev/nvme0n1p8` twice.
   Then run `sudo systemd-cryptenroll --wipe-slot=fido2 /dev/nvme0n1p8` and
   check that `sudo systemd-cryptenroll /dev/nvme0n1p8` lists only the
   password and recovery slots. Reboot through GRUB once: it must ask for the
   passphrase. If it waits for a key instead, remove `rd.luks.options=` from
   the entry with `e` for that boot and then drop it with `rpm-ostree kargs`.
   The capture script and every rescue phase refuse a header that still holds
   a FIDO2, TPM2 or PKCS#11 token.
3. From the checkout run `bash scripts/workstation/backup-local.sh` as the
   workstation user. It captures GPT, LUKS header, firmware, credential and
   selected configuration and runs `recovery-backup.py verify`. Confirm the
   resulting `verified.json` records the restore and password-store check, and
   that the encrypted archive is available independently of the workstation.
   A LUKS header backup taken before the wipe still contains the FIDO2 slot;
   keep this newer one as the reference.
   Verify your separate documents backup too. The configuration inventory
   excludes documents. Keep the recovery data and its passphrase separately.
4. Check that the production MOK is enrolled. The check prints
   `is already enrolled` when it is.

   ```bash
   cert=$(mktemp --suffix=.der)
   openssl x509 -in files/system/usr/share/finite/secure-boot/finite-boot.pem -outform DER -out "$cert"
   printf '%s  %s\n' "$(jq -er .certificateDerSha256 sources/boot-signing.json)" "$cert" | sha256sum -c
   mokutil --test-key "$cert"
   ```

   If it is not enrolled, run `sudo mokutil --import "$cert"` and reboot into
   MokManager. The previously enrolled trial certificate is a different key.
   Keep the existing module-signing MOK and keep Secure Boot enabled.
5. Compare shim generations before the new shim ever runs. Booting a newer
   shim can raise the firmware's SBAT level and revoke older copies.
   `mokutil --list-sbat-revocations` shows the current level. The shim and
   GRUB under `EFI/fedora` and `EFI/refind` must already meet the level the
   image's shim carries. If the image's shim is newer, update the legacy
   bootloader first and boot it once.
6. Boot the legacy default through rEFInd and GRUB, with no deployment staged.
   The systemd-boot trial entry does not count: its command line carries
   `finite.boot-trial=1`. The GRUB entry must select the old root explicitly.
   `rootflags=subvol=root` and `rootflags=subvol=/root` are equivalent and
   both are accepted. If there is no `rootflags=` at all, add one with
   `sudo rpm-ostree kargs --append-if-missing=rootflags=subvol=root`, reboot
   the same path and check again. The legacy entry keeps working after the
   Btrfs default changes only because of this argument.
7. Mount the encrypted external recovery volume and capture the identity:

   ```bash
   sudo python3 scripts/workstation/capture-migration-identity.py --output /run/media/$USER/recovery/migration --sample ~/Documents/some-file
   ```

   It refuses the trial boot, a pending BootNext and an unexpected mount
   layout. It records the account, groups, password hash, BootOrder, root
   filesystem UUID, home mount options, disk ID, subvolumes and SBAT level in
   `identity.json`, and writes `etc-apply.tar` and `etc-review.tar`. The
   directory holds secrets. Keep it only on the encrypted volume. Review
   `identity.json` and record the active Home Manager generation beside it.
8. Save the qualified payload digest in the records so it is not typed on the
   rescue console: `jq -er .payload installation.json | grep -o 'sha256:[0-9a-f]\{64\}' > "$records/payload-digest.txt"`.
   Copy the reviewed checkout to the same volume.
9. Optional, and reversible with `btrfs filesystem resize max /sysroot`:
   shrink Btrfs online now with
   `sudo btrfs filesystem resize 504953307136 /sysroot`. Relocating data is
   the slow part of the migration and this moves it out of the rescue session.
   The `shrink` phase still runs and verifies the result.

## Run the phases from rescue media

Select the production media through Dell's F12 menu. Use a root rescue console
on the live system with the whole-disk installer masked: edit the live GRUB
entry, append `systemd.mask=finite-native-installer.service systemd.debug_shell=1`
and open the debug shell on tty9. Keep `finite.native-installer=1` on the
command line. Use this console only during the physically attended session.
Stop if the production media do not provide this path.

Mount the external volume, then run one phase at a time. `records` is the
directory from step 7 and `repo` the checkout beside it.

```bash
m="python3 $repo/scripts/workstation/migrate-native.py"
$m check --records "$records"
$m shrink --records "$records"
$m partition --records "$records"
$m stage --records "$records" --retire-esp-entries
$m arm --records "$records"
```

Every phase first proves it is on masked rescue media with Secure Boot on,
that `/dev/nvme0n1` is the recorded 512,110,190,592-byte disk with the
recorded ESP and LUKS UUIDs, that nothing on it is mounted or mapped, that
the records are on another device and that BootOrder is the recorded one with
no BootNext. Each phase that writes asks for one LUKS secret and a typed
confirmation. A phase that stops leaves its mounts for inspection; run
`$m release --records "$records"` before trying again. `$m status` shows the
layout and the recorded progress.

| Phase | Writes | Result to verify |
| --- | --- | --- |
| `check` | Nothing | Media payload equals the saved digest, boot certificate equals the reviewed pin and is enrolled, both LUKS secrets open the root, at least 40 GiB free, ESP has room. Lists every existing EFI directory and any older loader entries. |
| `shrink` | Btrfs size, open mapping | Btrfs is 504,953,307,136 bytes and the mapping 986,368,000 sectors. The GPT is unchanged and the old system boots. Repeatable. |
| `partition` | GPT once, new p9 | Saves the original table, refuses unless Btrfs is already shrunk, writes the table below, rechecks Btrfs read-only and formats only p9. If it stopped after the GPT write, running it again completes the rest. |
| `stage` | `root-native`, p9, `EFI/finite` | Saves the whole ESP to `esp-before.tar`, installs the image, reads every installed object back from disk and stops on any corrupt one, restores the original fallback loader, proves every pre-existing EFI directory is byte-identical, carries over the account and configuration, removes scratch space and makes `root-native` the Btrfs default. |
| `arm` | One firmware entry, BootNext | `Finite native` exists outside BootOrder, points at `\EFI\finite\shimx64.efi` on the recorded ESP and is selected for one boot. BootOrder is unchanged. |

End sectors in this table are exclusive. The new Btrfs size leaves 64 MiB
unused inside the mapping.

| Partition | Start | Old end | New end | New GPT type |
| --- | ---: | ---: | ---: | --- |
| p1 | 2048 | 1230848 | 1230848 | ESP |
| p7 | 1230848 | 5425152 | 5425152 | Linux filesystem |
| p8 | 5425152 | 1000214528 | 991825920 | x86-64 root |
| p9 | 991825920 | | 1000214528 | XBOOTLDR |

The earlier boot trial left `loader/entries/finite-trial.conf` and
`default finite-trial.conf` on the ESP. The native systemd-boot reads the
ESP's `loader/` as well as XBOOTLDR, so that default would boot the old root
through the trial UKI. `stage` stops when it finds such entries unless
`--retire-esp-entries` is given, which removes them after the ESP is saved.
The trial's firmware entry then no longer boots the old root. GRUB and rEFInd
are not affected.

The native root mounts `/var/home` with the legacy compression option. The
root itself is found by its GPT type and unlocked without kernel arguments,
so it mounts with defaults and without `discard` unless the LUKS header
carries a persistent flag.

## Accept the one-time boot and the original default

Remove the rescue media and reboot. Unlock with the first secret from
`check` and keep the other available. The FIDO2 keyslot was removed during
preparation. Re-enroll it with
`sudo systemd-cryptenroll --fido2-device=auto /dev/nvme0n1p8` only after a
sealed-UKI VM test proves token unlock without kernel arguments, not merely
after this boot is accepted.

From the native desktop, with the external volume mounted:

```bash
sudo python3 "$repo/scripts/workstation/migrate-native.py" accept --records "$records"
```

It checks systemd-boot from `\EFI\finite\grubx64.efi` with no preflight
blockers, a sealed UKI with no `ostree=`, `root=` or `rd.luks.` arguments,
kernel lockdown, composefs with enforced fs-verity, `/sysroot` on
`/root-native`, `/boot` on VFAT and `/efi` on the recorded ESP, the shared
`/var/home` and `/nix`, Secure Boot and SELinux, the account's IDs and groups,
that BootCurrent is the armed entry with BootNext consumed, the original
BootOrder and the sample document. The result is saved in `progress.json`.
Confirm by hand that the signed `composefs.digest` on `/proc/cmdline` is the
qualified production digest and that the same Home Manager generations are
available. Check desktop login, credentials, networking, graphics and
suspend/resume.

Reboot normally with no BootNext. Verify the original rEFInd/GRUB path, the
same BootOrder, explicit OSTree `/root`, ext4 `/boot`, the shared data and
`/nix` again. Keep the legacy default through a real native update and rollback
and the remaining hardware acceptance checks. Switching BootOrder, retiring
the `root` and `var` subvolumes, p7 and the trial's `EFI/finite-systemd`
files, firmware entry and MOK are later steps with no procedure yet.

## Recover at the last verified checkpoint

| Interruption | Recovery |
| --- | --- |
| Before GPT write | Leave the original table in place. Open the legacy firmware path and verify the original root and data. The smaller Btrfs filesystem can remain inside the unchanged partition. |
| After GPT write, before p9 is formatted | Run `release`, then `partition` again. It verifies the native table against the saved original and completes the remaining checks and the format. |
| Partial native staging | Run `release`. Compare `EFI/BOOT`, `EFI/fedora` and `EFI/refind` on the ESP to `esp-before.tar` and restore any file that differs before choosing the old firmware path. `stage` refuses to run over an existing `root-native`. After inspecting it, open the root, mount it with `-o subvolid=5` and remove the partial subvolume with `btrfs subvolume delete`, then run `stage` again. If a geometry or integrity check failed, stop writes and inspect the saved table and header from rescue. |
| EFI updater stopped with a prepared journal | Run `release`, then `recover-efi`. It mounts the native root and deployment, recovers the one prepared journal with the image's updater and reports the result. The manual equivalent is below. Verify the saved Fedora, rEFInd and fallback files before entering the old system. |
| Native entry failed or boot hung after firmware handed off | Reboot via F12 into the proved original path. If BootNext remains armed, clear only that variable with `efibootmgr --delete-bootnext` from rescue and recheck the original BootOrder. |

To recover the EFI journal by hand, verify the disk, partitions, LUKS UUID
and rescue media again and compare the current GPT to `native.gpt.json`.
Leave the old root and ext4 `/boot` unmounted.

```bash
disk=/dev/nvme0n1
esp=${disk}p1
encrypted=${disk}p8
xbootldr=${disk}p9
mapper=finite-migration
mapped=/dev/mapper/$mapper
work=$(mktemp -d /run/finite-efi-recovery.XXXXXXXX)
target=$work/target
deployment=$work/deployment
mkdir "$target" "$deployment"
cryptsetup open --type luks2 "$encrypted" "$mapper"
mount -o subvol=/root-native "$mapped" "$target"
mount --mkdir "$esp" "$target/efi"
mount --mkdir -o ro "$xbootldr" "$target/boot"
bootc install mount --sysroot "$target" --latest "$deployment"
state=$deployment/var/lib/finite/efi-updates
```

Use the saved generation whose `journal.json` says `prepared` and whose ESP
UUID matches the mounted p1. The updater validates the whole recovery set
before restoring files.

```bash
find "$state" -mindepth 2 -maxdepth 2 -name journal.json -print
read -r -p 'Prepared EFI journal generation: ' generation
jq -e '.phase == "prepared"' "$state/$generation/journal.json"
python3 /usr/libexec/finite/update-efi --esp "$target/efi" --state "$state" --recover "$generation"
jq -e '.phase == "recovered"' "$state/$generation/journal.json"
```

Return to the original system before deciding whether to resume. The old GRUB
entry explicitly selects `/root` even if the Btrfs default is `root-native`.
If restoring the original Btrfs default is necessary, use the recorded
subvolume ID from `btrfsDefaultBefore` in `progress.json` with
`btrfs subvolume set-default "$original_id" "$top"` from rescue. Keep both
roots, p9, the original EFI directories and all recovery records until
acceptance. Restoring an original GPT over a changed filesystem layout or
rewriting a LUKS header requires diagnosis of the current disk and the saved
backup before either write.
