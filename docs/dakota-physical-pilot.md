# Finite GNOME OS physical pilot

The hosted workflow prepares the pilot kit after live GNOME and an offline
reboot pass on a fresh Determinate Nix 3.24.5 install. Download the
`dakota-physical-pilot` artifact from that successful run. The kit contains the
fixture-free OCI archive, its integrity receipt, the public pilot certificate,
and the hosted qualification receipt. The pilot uses a 30-day certificate dedicated to the selected test
machine. Use a spare x86-64 UEFI machine or a blank removable test disk, and
prepare trusted rescue media before starting.

## Verify the kit and identify the disk

From the extracted kit, verify the image and certificate against the hosted
receipt. Compare the manifest against `pilot.json`. The source revision in
`inputs.json` must match the successful workflow's checkout, and the runtime and
Foundation pin must match its successful VM receipt.

```bash
set -euo pipefail
archive=$(realpath finite-gnomeos.oci.tar)
printf '%s  %s\n' "$(jq -er .archiveSha256 integrity.json)" "$archive" | sha256sum --check
printf '%s  %s\n' "$(jq -er .certificateDerSha256 integrity.json)" pilot.cer | sha256sum --check
openssl x509 -in pilot.pem -noout -checkend 0 -subject -dates
[[ $(skopeo inspect --format '{{.Digest}}' "oci-archive:$archive") == $(jq -er .manifestDigest pilot.json) ]]
```

Append `pilot.cer` to the pilot machine's firmware Secure Boot allowed-signature
database using its supported enrollment interface. Preserve the existing PK,
KEK, db, and dbx entries. If the firmware cannot append a certificate while
preserving those entries, use a different pilot machine. Confirm the trusted
rescue media still boots with Secure Boot enabled.

Use a UEFI-booted Fedora bootc installation environment with a version that
supports `bootc install to-disk --composefs-backend`. Disconnect other data
disks if practical. Identify the authorized blank test disk by model and serial,
and confirm it and its partitions have no mounts before issuing the write.
The command below erases the selected disk and creates an ext4 pilot install.

```bash
disk=/dev/disk/by-id/REPLACE_WITH_APPROVED_WHOLE_TEST_DISK
lsblk -o PATH,TYPE,TRAN,MODEL,SERIAL,SIZE,FSTYPE,MOUNTPOINTS -- "$disk"
sudo wipefs --no-act -- "$disk"
```

After the operator confirms the serial and authorizes erasing that disk, run
the installation from the directory containing the verified archive.

```bash
sudo bootc install to-disk --wipe --filesystem ext4 --bootloader systemd \
  --composefs-backend --skip-fetch-check \
  --source-imgref "oci-archive:$archive" \
  --target-transport oci-archive --target-imgref "$archive" "$disk"
```

## Acceptance on hardware

Boot the installed disk with Secure Boot enabled and record the machine model,
UEFI version, GPU, and target disk serial. From the installed system record
`bootctl status`, `bootc status --json`, `findmnt --mountpoint /nix`, and
`/sys/kernel/security/lockdown`. Match the booted composefs verity digest to
`integrity.json` and verify that the `/nix` bind mount uses
`/var/lib/finite/nix`. Use wired networking for the first login if available.

Create two ordinary accounts in GNOME. Exercise the graphical first-login
picker with the minimal profile on one account and the developer profile on the
other. In stock Ghostty and a serial or virtual terminal, verify
`command -v nix`, `nix --version`, and `nix store ping --store daemon` as each
user. Record the Foundation pin, active Home Manager generations, a native file
chooser result, a screen sharing test, and a representative graphics workload
using the physical GPU. Reboot once with networking disconnected and verify
that both user profiles and the local daemon survive. Keep usernames and device
serials out of any public evidence.

Return to the existing OS or rescue media on a failure. Record the failing
phase and the relevant current-boot journal from the pilot disk. At the end of
the pilot, remove the dedicated certificate from the firmware db using the
same interface used to add it and verify the normal rescue or installed boot
path again. The hosted kit's receipt has `validationOnly: true` and supports
this isolated enrollment and pilot.
