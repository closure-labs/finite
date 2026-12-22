# Retained Native media and shared VM helpers

Native Stable and Native Dev production has ended. Use the [media verification
and withdrawal guide](../../docs/native-stable-promotion.md) for existing
downloads. Moving to Finite GNOME requires a [clean ISO installation](../../docs/gnome-transition.md).

The [GNOME guest harness](../dakota/qualify-dakota-iso.py) uses
[QEMU and serial helpers](qualify-iso.py) and the [console unlock
checks](qualify-production.py). Hosted jobs also use the [memory
monitor](watch-memory.py). The [Native evidence checker](../bluebuild/native-publication.py)
still verifies the exact signed predecessor and the [archived Btrfs
rehearsal](migration_result.py) for Native Stable. An absent or mismatched
receipt fails verification.

The [former production job](https://github.com/closure-labs/finite/blob/0f97b09c5dc0ba010f96e96187815b5935583686/.github/workflows/build.yml)
bound the ISO to the sealed UKI and OCI root from the same run. Use the
original producer revision when investigating historical evidence.
[Rollout record and VM evidence](../../docs/native-rollout-progress.md#hosted-native-iso-qualification)

## Inspect an existing Native installer

**The installer erases the selected disk.** Verify the media before booting.
Boot the media in UEFI mode and run the read-only preview from its rescue console.

```sh
/usr/libexec/finite/finite-native-install plan
```

The preview uses the same disk-selection and typed-ID prompts as the
installer. It only prints commands. `install` additionally
asks for a LUKS passphrase and repeats disk identity/eligibility checks just before
partitioning. It refuses mounted disks, swap, active block-device holders,
read-only disks, disks smaller than 64 GiB and disks without a stable by-id name.
The layout is a 600 MiB ESP, a 4 GiB VFAT XBOOTLDR and an ext4/fs-verity root
inside LUKS2. No automatic OSTree conversion or manual partitioning is supported.

Record the recovery key shown on the local console privately.
Keep the passphrase and recovery key. FIDO2 enrollment remains unqualified
with the sealed command line. The installer never passes machine-specific
`--karg` options to the sealed UKI.

After bootc finalizes the root and boot filesystems, the installer reopens the
encrypted backing filesystem for scratch cleanup and persistent configuration.
`bootc install mount --sysroot ... --latest ...` exposes the read-only composefs
deployment and its writable `/etc` and `/var`. The installer records the GPT
partition UUIDs in the new `/etc/fstab` for `/efi` and read-only `/boot`. The
initrd discovers the encrypted root through its GPT type. The EFI updater reads its signed
payload and certificate, stores its journal in that deployment's persistent
`/var/lib/finite/efi-updates`, and enables maintained fallback files in
`/etc/finite/bootloader.json`. The installer remounts the backing filesystem
read-only after releasing the deployment. Offline mode requires the native-media
kernel argument, a mounted native deployment and explicit ESP and state paths.
The ordinary runtime guard still requires a strict native composefs boot.

The installed `/usr/libexec/finite/bootloader-aspect` reports the active boot
path. The native EFI service requires a sealed composefs digest and the EFI
variables from systemd-boot and systemd-stub. The inherited GRUB services run
only on the legacy OSTree/GRUB path. Detection uses the EFI variables even
when shim loads systemd-boot from `grubx64.efi`.

On first boot, complete the queued MokManager enrollment using the one-time
password entered on the installer console. Retain the production boot certificate
and existing module-signing certificate. Missing enrollment prevents shim from
starting the signed systemd-boot loader.

If a step fails, leave the console open and inspect `findmnt`, `lsblk` and the
printed failing step. The prototype does not automatically unwind partial mounts,
close LUKS, retry partitioning or reboot. Scratch may remain mounted at
`/var/tmp` and `/run/finite-install/target/.finite-install-scratch`. The deployment
may remain at `/run/finite-install/deployment`. Release only mounts and mappings
created by this run before attempting another fresh installation. Preserve an EFI
journal for recovery. Never erase it to bypass an interrupted update.
