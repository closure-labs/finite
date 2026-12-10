# Finite GNOME physical pilot

The hosted workflow prepares the pilot kit after live GNOME and an offline
reboot pass on a fresh Determinate Nix 3.24.5 install. Download the
`finite-gnome-physical-pilot-<run>-<attempt>` artifact from the successful
fresh-install run for the candidate in the promotion PR. The kit contains the
fixture-free OCI archive, the integrity and hosted qualification receipts, and
`pilot.cer`, the public certificate embedded in the pinned Dakota image.
Physical acceptance remains pending until this runbook passes on real hardware.
Use a spare x86-64-v3 UEFI machine with a blank test disk, and prepare trusted
rescue media before starting.

The pilot uses Boot Loader Specification Type #1 entries with the upstream
Dakota-signed systemd-boot and kernel and a separate upstream initramfs. Finite's
installer writes the boot partition and ESP. Dakota's automatic ESP update
service stays disabled. Secure Boot authenticates the loader and kernel
individually. The Type #1 entry, split initramfs, and composefs root digest
remain outside those signatures. The hosted workflow checks the archive,
certificate, boot files, and expected composefs digest before preparing the kit.

The kit contains the runtime, and its verification and disk install require
no workstation Nix build. Hosted runners exercise signed substitution and
sandbox builds. Profile activation during this pilot runs on the spare machine.

## Verify the kit and identify the disk

Use the archived kit from the reviewed workflow and confirm its run ID,
attempt, and source revision match the successful run. Compare the Foundation
revision and content hash against the reviewed candidate, and compare the DER
SHA-256 against `bootCertificateDerSha256` in that revision's
`sources/dakota.json`. Run the remaining checks from the extracted kit in the
installer environment. Skopeo needs temporary space to inspect the archive.

```bash
set -euo pipefail
archive=$(realpath -e -- finite-gnome.oci.tar)
jq -e '
  .schema == 1 and .bootType == "Bls"
  and (.archiveSha256 | test("^[0-9a-f]{64}$"))
  and (.manifestDigest | test("^sha256:[0-9a-f]{64}$"))
  and (.bootableRootDigest | test("^[0-9a-f]{128}$"))
  and (.certificateDerSha256 | test("^[0-9a-f]{64}$"))
' integrity.json
archive_sha=$(jq -er .archiveSha256 integrity.json)
certificate_sha=$(jq -er .certificateDerSha256 integrity.json)
manifest=$(jq -er .manifestDigest integrity.json)
printf '%s  %s\n' "$archive_sha" "$archive" "$certificate_sha" pilot.cer | sha256sum --check
openssl x509 -inform DER -in pilot.cer -noout -checkend 0 -subject -dates
pem_sha=$(openssl x509 -in pilot.pem -outform DER | sha256sum | cut -d ' ' -f 1)
test "$pem_sha" = "$certificate_sha"
archive_manifest=$(sudo skopeo inspect --format '{{.Digest}}' "oci-archive:$archive")
test "$archive_manifest" = "$manifest"

jq -e --arg manifest "$manifest" '
  .schema == 1 and .signing == "dakota-upstream" and .bootType == "Bls"
  and .manifestDigest == $manifest
  and (.runId | test("^[1-9][0-9]*$"))
  and (.runAttempt | test("^[1-9][0-9]*$"))
  and (.runtime | test("^/nix/store/[0-9a-z]{32}-determinate-nix-3\\.24\\.5$"))
' pilot.json
jq -e '
  .schema == 1 and .scope == "fresh"
  and (.sourceRevision | test("^[0-9a-f]{40}$"))
  and (.foundation.rev | test("^[0-9a-f]{40}$"))
  and (.foundation.narHash | test("^sha256-[A-Za-z0-9+/]{43}=$"))
' inputs.json
runtime=$(jq -er .runtime pilot.json)
jq -e --arg runtime "$runtime" --slurpfile inputs inputs.json '
  .schema == 1 and (.boots | length == 2)
  and all(.boots[];
    .runtime == $runtime and .secureBoot == true and .bootType == "Bls"
    and .bootloader == "systemd" and .missingVerityAllowed == false
    and .home.revision == $inputs[0].foundation.rev
    and .home.narHash == $inputs[0].foundation.narHash
  )
' hosted-qualification.json
```

If the verified Dakota certificate is absent from the pilot machine's Secure
Boot db, append `pilot.cer` through the firmware's supported enrollment
interface. This uses Dakota's public certificate and requires no new signing
key. Preserve the existing PK, KEK, db, and dbx entries. If the firmware cannot
append a certificate while preserving those entries, use a different pilot
machine. Confirm the trusted rescue media still boots with Secure Boot enabled.

Boot a trusted UEFI Fedora environment with the Finite installer bootc build
used for the hosted Type #1 qualification. The matching
`finite-gnome-qualification-<run>-<attempt>` artifact records the Fedora image
digest in `installer-base.json`. The installer must support
`bootc install to-disk --composefs-backend` and ext4 fs-verity. Record
`bootc --version`. Disconnect other data disks if practical. Identify the
authorized blank test disk by model and serial, and confirm it and its
partitions have no mounts before issuing the write. The command below erases
the selected disk and creates an ext4 pilot install.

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
UEFI version, GPU, and target disk serial. Copy the verified `integrity.json`
and `pilot.cer` to the installed user's working directory. In `bootctl status`,
confirm `Secure Boot: enabled`, systemd-boot, and a selected Type #1 entry with
separate `linux` and `initrd` paths. Confirm the lockdown mode is integrity or
confidentiality. Check the booted composefs digest and the inode behind the
`/nix` bind mount.

```bash
set -euo pipefail
sudo bootctl status
bootc status --json
cat /sys/kernel/security/lockdown
grep -Eq '\[(integrity|confidentiality)\]' /sys/kernel/security/lockdown
expected_digest=$(jq -er '.bootableRootDigest | select(test("^[0-9a-f]{128}$"))' integrity.json)
booted_digest=$(bootc status --json | jq -er '
  .status.booted.composefs
  | select(.bootloader == "systemd" and .bootType == "Bls" and .missingVerityAllowed == false)
  | .verity')
test "$booted_digest" = "$expected_digest"
boot_argument=$(tr ' ' '\n' < /proc/cmdline | sed -n '/^composefs\.digest=/p')
test "$boot_argument" = "composefs.digest=v1-sha512-12:$expected_digest"
findmnt --mountpoint /nix
nix_mount=$(stat -c '%d:%i' /nix)
nix_store=$(stat -c '%d:%i' /var/lib/finite/nix)
test "$nix_mount" = "$nix_store"
```

In the next block, substitute the three active file paths shown in
`bootctl status`. Get the ESP mount point with `sudo bootctl --print-esp-path`
and use it to turn the current boot loader's EFI file into an absolute path.
Use the selected entry's separate kernel and initrd files. Compare their bytes
and the active loader against the hosted hashes, and check that the system
contains the same public certificate as the kit.

```bash
loader=/REPLACE_WITH_ACTIVE_SYSTEMD_BOOT_PATH_ON_ESP
kernel=/REPLACE_WITH_SELECTED_LINUX_PATH
initrd=/REPLACE_WITH_SELECTED_INITRD_PATH
release=$(uname -r)
verify_boot_file() {
  local expected_hash
  expected_hash=$(jq -er --arg file "$1" '
    .bootFiles[$file] | select(test("^[0-9a-f]{64}$"))
  ' integrity.json)
  printf '%s  %s\n' "$expected_hash" "$2" | sudo sha256sum --check
}
verify_boot_file usr/lib/systemd/boot/efi/systemd-bootx64.efi.signed "$loader"
verify_boot_file "usr/lib/modules/$release/vmlinuz" "$kernel"
verify_boot_file "usr/lib/modules/$release/initramfs.img" "$initrd"
cmp -- pilot.cer /usr/lib/dakota/secure-boot/dakota-secure-boot.der
```

Use wired networking for the first login if available.

Create two ordinary accounts in GNOME. Exercise the graphical first-login
picker with the minimal profile on one account and the developer profile on the
other. In stock Ghostty and a serial or virtual terminal, verify
`command -v nix`, `nix --version`, and `nix store ping --store daemon` as each
user. Record the Foundation pin, active Home Manager generations, a native file
chooser result, a screen sharing test, and a representative graphics workload
using the physical GPU. Reboot once with networking disconnected and verify
that both user profiles and the local daemon survive. On a candidate with the
expanded developer role, record `devcontainer --version`, `podman-compose --version`,
`podman info --format '{{.Host.Security.Rootless}}'`, `just --version`, and
`uv --version` from the developer account. Run the commands from the minimal
account as well and record the source of any tools already provided by the OS.

## Record the result

Copy the following checklist into the promotion PR. Keep usernames, disk serial
numbers, and unrelated journal entries out of public evidence.

| Check | Result or evidence |
| --- | --- |
| Hosted run and attempt, Finite source revision | |
| Foundation source revision and content hash from `inputs.json` | |
| Manifest digest, archive SHA-256, Type #1 root digest and Dakota certificate SHA-256 | |
| Date, machine model, firmware version, GPU and installer bootc version | |
| Fresh ext4 install, Secure Boot, lockdown, Type #1 boot file hashes and strict composefs root match | |
| Persistent `/nix` mount, Determinate Nix 3.24.5 and daemon in GNOME and TTY for both users | |
| Minimal and developer first-login activation and Home Manager generations | |
| Developer CLI and rootless Podman checks | |
| File chooser, screen sharing and accelerated graphics workload | |
| Offline reboot, both profiles and local daemon still working | |
| Pass or fail, failing phase and relevant log excerpt | |

Use the canonical qualified Foundation pin in the final candidate. Keep the
promotion PR in draft until the hosted candidate and this physical checklist
pass for the same Finite revision. Then mark it ready, obtain the required
maintainer approval for that head, and queue the merge.

Return to the existing OS or rescue media on a failure. Record the failing
phase and the relevant current-boot journal from the pilot disk. At the end of
the pilot, remove the Dakota certificate from the firmware db only if you
enrolled it for this pilot. Use the same firmware interface and verify the
normal rescue or installed boot path again.
