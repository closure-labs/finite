#!/usr/bin/bash
# Read installed Dakota boot and encryption evidence from the disposable ISO VM.

efi_string() {
  local directory=${2:-/sys/firmware/efi/efivars}
  /usr/bin/python3 - "$directory/$1-4a67b082-0a4c-41cf-b6c7-440b29bb8c4f" <<'PY'
import sys

limit = 4096
try:
    with open(sys.argv[1], 'rb') as variable:
        data = variable.read(limit + 1)
except OSError:
    sys.exit('FINITE_DAKOTA_BOOT_EFI unavailable')

# efivarfs prepends four attribute bytes. systemd-boot writes exactly one
# UTF-16 NUL after the string. Reject control bytes before Bash captures it.
try:
    if not 8 <= len(data) <= limit:
        raise ValueError
    text = data[4:].decode('utf-16-le')
    value = text.removesuffix('\0')
    if value == text or any(not ' ' <= char <= '~' for char in value):
        raise ValueError
except ValueError:
    sys.exit('FINITE_DAKOTA_BOOT_EFI malformed')
print(value)
PY
}

check_esp_mount() {
  local expected=$1 target=$2 source
  source=$(findmnt --noheadings --raw --types vfat -o SOURCE --mountpoint "$target") || return
  [[ $source -ef $expected ]]
}

block_device_number() {
  /usr/bin/python3 - "$1" <<'PY'
import os
import stat
import sys

try:
    device = os.stat(sys.argv[1])
except OSError:
    sys.exit(1)
if not stat.S_ISBLK(device.st_mode):
    sys.exit(1)
print(f'{os.major(device.st_rdev)}:{os.minor(device.st_rdev)}')
PY
}

crypt_root_partition() {
  local mapper=$1 esp=$2 sysfs=${3:-/sys/dev/block} devices=${4:-/dev}
  local mapper_id esp_id mapper_entry esp_entry root_entry root_id root_device
  local -a slaves
  mapper_id=$(block_device_number "$mapper") || return
  esp_id=$(block_device_number "$esp") || return
  mapper_entry=$(readlink -e "$sysfs/$mapper_id") || return
  esp_entry=$(readlink -e "$sysfs/$esp_id") || return
  [[ -f $mapper_entry/dm/uuid && $(<"$mapper_entry/dm/uuid") == CRYPT-LUKS2-* ]] || return 1

  # lsblk --nodeps never traverses dm-crypt's backing device. Linux exposes
  # that edge through the mapper's slaves, independently of udev's database.
  slaves=("$mapper_entry"/slaves/*)
  [[ ${#slaves[@]} == 1 && -L ${slaves[0]} ]] || return 1
  root_entry=$(readlink -e "${slaves[0]}") || return
  [[ -f $root_entry/partition && -f $esp_entry/partition && $root_entry != "$esp_entry" &&
     ${root_entry%/*} == "${esp_entry%/*}" ]] || return 1

  # Both partitions must be on the writable virtio disk selected at install.
  # Read the driver serial directly, independent of udev's lsblk attributes.
  local disk=${root_entry%/*}
  [[ $(<"$disk/serial") == finite-dakota-target && $(<"$disk/ro") == 0 ]] || return 1

  root_device="$devices/${root_entry##*/}"
  read -r root_id < "$root_entry/dev" || return
  [[ $(block_device_number "$root_device") == "$root_id" && $root_id =~ ^[0-9]+:[0-9]+$ ]] || return 1
  printf '%s\n' "$root_device"
}

luks_slots() {
  jq -ce '
    . as $luks
    | [(.tokens // {}) | to_entries[]] as $tokens
    | select(($tokens | length) == 1 and $tokens[0].value.type == "systemd-tpm2")
    | $tokens[0] as $token
    | select($token.key | test("^[0-9]+$"))
    | select($token.value["tpm2-pcrs"] == [7]
        and ($token.value["tpm2-pin"] // false) == false
        and ($token.value.keyslots | length) == 1)
    | $token.value.keyslots[0] as $tpm
    | select($tpm | strings | test("^[0-9]+$"))
    | select($luks.keyslots | has($tpm))
    | [$luks.keyslots | keys[] | select(. != $tpm)] as $recovery
    | select(($recovery | length) == 1 and ($recovery[0] | test("^[0-9]+$")))
    | {tpmToken: $token.key, tpmKeyslot: $tpm, tpmPCRs: [7], recoveryKeyslot: $recovery[0]}'
}

sha256() {
  sha256sum -- "$1" | cut -d ' ' -f1
}

check_secure_boot() {
  local state=$1 lockdown=$2
  [[ ${state%%$'\n'*} == 'SecureBoot enabled' && $state != *'validation is disabled'* ]] &&
    grep -Eq '\[(integrity|confidentiality)\]' "$lockdown"
}

type1_boot_identity() {
  jq -ce '
  .status.booted
  | select(.composefs.bootloader == "systemd" and .composefs.bootType == "Bls"
      and .composefs.missingVerityAllowed == false)
  | select(.composefs.verity | strings | test("^[0-9a-f]{128}$"))
  | select(.image.imageDigest | strings | test("^sha256:[0-9a-f]{64}$"))
  | {bootType: .composefs.bootType, bootloader: .composefs.bootloader,
     missingVerityAllowed: .composefs.missingVerityAllowed,
     rootVerity: .composefs.verity, manifestDigest: .image.imageDigest}' <<< "$1"
}

check_native_origin() {
  # Base boots and the original rollback must retain the precise
  # registry reference installed by the ISO, even after the offline trial.
  jq -e --arg image "$2" '
    .status.booted.image
    | .image.transport == "registry"
      and (.imageDigest | strings | test("^sha256:[0-9a-f]{64}$"))
      and .image.image == ($image + "@" + .imageDigest)
  ' <<< "$1" >/dev/null
}

check_root_args() {
  local expected=$1 args=$2 arg seen=false
  local -a words=()
  read -r -a words <<< "$args"
  for arg in "${words[@]}"; do
    [[ $arg != dakota.live ]] || return 1
    [[ $arg == composefs.digest=* ]] || continue
    [[ $seen == false && $arg == "$expected" ]] || return 1
    seen=true
  done
  [[ $seen == true ]]
}

# Check the selected BLS entry too. An override supplied at boot could
# otherwise hide a missing selector in the deployment about to be reused.
check_apparmor_entry() {
  local arg selected=false
  local -a words
  read -r -a words <<< "$1"
  for arg in "${words[@]}"; do
    case "$arg" in
      security=apparmor)
        [[ $selected == false ]] || return 1
        selected=true ;;
      security|security=*|lsm|lsm=*|apparmor|apparmor=*|apparmor.*|--|*\"*|\
      audit=0|enforcing=0|selinux=0|systemd.mask=apparmor|systemd.mask=apparmor.service)
        return 1 ;;
    esac
  done
  [[ $selected == true ]]
}

check_finite_identity() {
  local release=$1 entry=$2
  [[ $(grep '^NAME=' "$release") == 'NAME="Finite"' &&
     $(grep '^PRETTY_NAME=' "$release") == 'PRETTY_NAME="Finite"' &&
     $(grep '^IMAGE_NAME=' "$release") == 'IMAGE_NAME="finite"' ]] || return 1
  # bootc can append version information to the primary title on switch.
  awk '$1 == "title" { count++; if ($2 != "Finite") exit 1 } END { if (count != 1) exit 1 }' "$entry"
}

# Local fixtures source these predicates without touching any device.
if [[ ${BASH_SOURCE[0]} != "$0" ]]; then
  return
fi

set -Eeuo pipefail
export LC_ALL=C
umask 077

phase=${1:?expected begin, tpm, recovery, or a lifecycle phase}
image=${2:?expected installed image}
[[ $# == 2 && $image =~ ^ghcr\.io/closure-labs/finite(-gnome)?$ ]]
[[ $(systemd-detect-virt --vm) =~ ^(qemu|kvm)$ ]]
[[ $(< /sys/class/dmi/id/product_name) == 'Finite Dakota Qualification' ]]
serial=$(< /sys/class/dmi/id/product_serial)
case "$phase" in
  begin|tpm|recovery|stage|updated|rolled-back|forward-stage|forward-boot|forward-rollback)
    [[ $serial == "finite-dakota-iso-$phase" ]]
    ;;
  *) exit 2 ;;
esac
trap 'printf "Dakota ISO guest failed at line %s\n" "$LINENO" >&2' ERR

boot_stage() {
  printf 'FINITE_DAKOTA_BOOT_STAGE %s\n' "$1" >&2
}

boot_stage observer-started
# Require UEFI enforcement, shim validation, and the enrolled Dakota MOK.
secure_boot=$(mokutil --sb-state)
check_secure_boot "$secure_boot" /sys/kernel/security/lockdown
# Check the on-demand shim source before enrollment can populate the ESP.
[[ /usr/libexec/fwupd/efi/shimx64.efi.signed -ef /usr/lib/dakota/secure-boot/shimx64.efi ]]
cert=/usr/lib/dakota/secure-boot/dakota-secure-boot.der
enrollment=$(mokutil --ignore-keyring --test-key "$cert" 2>&1 || true)
[[ $enrollment == *'already enrolled'* ]]
boot_stage secure-boot-verified
deadline=$((SECONDS + 90))
while [[ -e /etc/dakota-tpm-reseal-pending || -e /etc/dakota-live-cleanup-pending ]]; do
  if ((SECONDS >= deadline)); then
    echo 'Dakota first-boot cleanup or TPM reseal did not complete' >&2
    exit 1
  fi
  sleep 1
done
boot_stage first-boot-services-verified
if [[ $phase == begin ]]; then
  # Use the vendor's normal console flow after the MOK and PCR reseal.
  # Only confirmation goes in. Keep the pseudoterminal transcript private.
  printf 'y\n' | timeout 90 script --quiet --return \
    --command '/usr/libexec/dakota-secure-boot enroll' /dev/null >/dev/null 2>&1
fi

status=$(bootc status --json)
boot=$(type1_boot_identity "$status")
case "$phase" in
  updated|forward-stage|forward-boot|forward-rollback) ;;
  *) check_native_origin "$status" "$image" ;;
esac
root_arg="composefs.digest=v1-sha512-12:$(jq -er .rootVerity <<< "$boot")"
check_root_args "$root_arg" "$(< /proc/cmdline)"

# The installer makes a 2 GiB ESP and a single encrypted Btrfs root. The
# selected systemd-boot entry and both boot files live on that same ESP.
esp_partuuid=$(efi_string LoaderDevicePartUUID)
[[ $esp_partuuid =~ ^[0-9a-fA-F-]{36}$ ]]
esp_device=$(readlink -e "/dev/disk/by-partuuid/${esp_partuuid,,}")
[[ -b $esp_device ]]
[[ $(lsblk -dnro PARTTYPE "$esp_device") == c12a7328-f81f-11d2-ba4b-00a0c93ec93b ]]
[[ $(blockdev --getsize64 "$esp_device") == 2147483648 ]]
esp=$(findmnt --first-only --noheadings --raw --types vfat -o TARGET --source "$esp_device" || true)
if [[ -z $esp ]]; then
  esp=$(mktemp -d /run/dakota-iso-esp.XXXXXXXX)
  trap 'umount "$esp" && rmdir "$esp"' EXIT
  mount -t vfat -o ro,nodev,nosuid,noexec "$esp_device" "$esp"
fi
# An active systemd automount reports both autofs and the actual ESP.
check_esp_mount "$esp_device" "$esp"
cmp --silent "$esp/EFI/dakota/shimx64.efi" /usr/lib/dakota/secure-boot/shimx64.efi
cmp --silent "$esp/EFI/dakota/grubx64.efi" /usr/lib/systemd/boot/efi/systemd-bootx64.efi.signed

loader_identifier=$(efi_string LoaderImageIdentifier)
case "${loader_identifier,,}" in
  '\efi\dakota\grubx64.efi')
    loader="$esp/EFI/dakota/grubx64.efi"
    shim="$esp/EFI/dakota/shimx64.efi"
    ;;
  '\efi\boot\grubx64.efi')
    loader="$esp/EFI/BOOT/grubx64.efi"
    shim="$esp/EFI/BOOT/BOOTX64.EFI"
    ;;
  *)
    echo 'The installed systemd-boot was not selected through a Dakota shim path' >&2
    exit 1
    ;;
esac
cmp --silent "$shim" /usr/lib/dakota/secure-boot/shimx64.efi
cmp --silent "$loader" /usr/lib/systemd/boot/efi/systemd-bootx64.efi.signed

entry_id=$(efi_string LoaderEntrySelected)
[[ $entry_id =~ ^bootc_[a-z0-9._-]+\.conf$ ]]
entry="$esp/loader/entries/$entry_id"
[[ -f $entry && ! -L $entry ]]
check_finite_identity /etc/os-release "$entry"
[[ /etc/os-release -ef /usr/lib/os-release ]]
cmp --silent /usr/share/plymouth/themes/spinner/watermark.png /usr/share/pixmaps/bluefin-boot-logo.png
kernel=$(awk '$1 == "linux" { print $2 }' "$entry")
initrd=$(awk '$1 == "initrd" { print $2 }' "$entry")
options=$(sed -n 's/^options[[:blank:]]\+//p' "$entry")
[[ $kernel =~ ^/EFI/Linux/bootc_composefs-[A-Za-z0-9._-]+/vmlinuz$ ]]
[[ $initrd == "${kernel%/*}/initrd" && -f $esp$kernel && -f $esp$initrd ]]
[[ $options != *$'\n'* ]]
check_root_args "$root_arg" "$options"
boot_stage installed-entry-verified
check_apparmor_entry "$options"
/usr/libexec/foundation-dakota-apparmor-verify --verify >/dev/null
boot_stage apparmor-verified

[[ $(findmnt --noheadings -o FSTYPE --mountpoint /sysroot) == btrfs ]]
mapped=$(findmnt --noheadings --nofsroot -o SOURCE --mountpoint /sysroot)
root=$(crypt_root_partition "$mapped" "$esp_device")
[[ $(lsblk -dnro PARTTYPE "$root") == 4f68bce3-e8cd-4db1-96e7-fbcaf984b709 ]]
cryptsetup isLuks --type luks2 "$root"
luks_uuid=$(cryptsetup luksUUID "$root")
[[ $luks_uuid =~ ^[0-9a-f-]{36}$ ]]
slots=$(cryptsetup luksDump --dump-json-metadata "$root" | luks_slots)
tpm_token=$(jq -er .tpmToken <<< "$slots")
tpm_present=false
if [[ $phase != recovery ]]; then
  [[ -c /dev/tpmrm0 || -c /dev/tpm0 ]]
  # Test only the enrolled token without creating a mapping or asking for input.
  timeout 60 cryptsetup open --type luks2 --test-passphrase --token-only --token-id "$tpm_token" "$root" \
    </dev/null >/dev/null 2>&1
  tpm_present=true
else
  # The host must drive the recovery boot using its privately captured key.
  [[ ! -e /sys/class/tpm/tpm0 && ! -e /dev/tpm0 && ! -e /dev/tpmrm0 ]]
fi
boot_stage encrypted-root-verified

shim_sha=$(sha256 "$shim")
loader_sha=$(sha256 "$loader")
kernel_sha=$(sha256 "$esp$kernel")
initrd_sha=$(sha256 "$esp$initrd")
certificate_sha=$(sha256 "$cert")
jq -cn --arg phase "$phase" --arg bootID "$(< /proc/sys/kernel/random/boot_id)" \
  --argjson boot "$boot" --argjson slots "$slots" --argjson tpmPresent "$tpm_present" \
  --arg espPartUUID "${esp_partuuid,,}" --arg luksUUID "$luks_uuid" \
  --arg shimPath "${shim#"$esp"}" --arg loaderPath "${loader#"$esp"}" --arg entry "$entry_id" \
  --arg shim "$shim_sha" --arg loader "$loader_sha" --arg kernel "$kernel_sha" \
  --arg initrd "$initrd_sha" --arg cert "$certificate_sha" '
    {schema:1, phase:$phase, bootID:$bootID, secureBoot:true, shimValidated:true, mokEnrolled:true,
     espPartUUID:$espPartUUID, luksUUID:$luksUUID, tpmPresent:$tpmPresent, tpmTokenVerified:$tpmPresent,
     bootFiles:{shimPath:$shimPath, loaderPath:$loaderPath, entry:$entry, shimSha256:$shim,
                loaderSha256:$loader, kernelSha256:$kernel, initrdSha256:$initrd, certificateDerSha256:$cert}}
    + $boot + $slots'
