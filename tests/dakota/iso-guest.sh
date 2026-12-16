#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."
source scripts/dakota/qualify-dakota-iso-guest.sh

scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT

/usr/bin/python3 - "$scratch" <<'PY'
from pathlib import Path
import sys

directory = Path(sys.argv[1])
guid = '4a67b082-0a4c-41cf-b6c7-440b29bb8c4f'
attributes = b'\x06\x00\x00\x00'
fixtures = {
    'LoaderDevicePartUUID': '301bcc10-cc0b-48e8-a454-db5bcc593020\0',
    'LoaderImageIdentifier': '\\EFI\\BOOT\\grubx64.efi\0',
    'LoaderEntrySelected': 'bootc_dakota-20261208-0.conf\0',
    'MissingTerminator': 'must stay private',
    'EmbeddedTerminator': 'must\0stay private\0',
    'RepeatedTerminator': 'must stay private\0\0',
    'ControlCharacter': 'must stay private\n\0',
    'Oversized': 'x' * 4096 + '\0',
}
for name, text in fixtures.items():
    (directory / f'{name}-{guid}').write_bytes(attributes + text.encode('utf-16-le'))
(directory / f'Short-{guid}').write_bytes(attributes)
(directory / f'OddByteCount-{guid}').write_bytes(attributes + b'\x41\x00\x00\x00\x00')
(directory / f'MalformedUnicode-{guid}').write_bytes(attributes + b'\x00\xd8\x00\x00')
PY

[[ $(efi_string LoaderDevicePartUUID "$scratch") == '301bcc10-cc0b-48e8-a454-db5bcc593020' ]]
[[ $(efi_string LoaderImageIdentifier "$scratch") == '\EFI\BOOT\grubx64.efi' ]]
[[ $(efi_string LoaderEntrySelected "$scratch") == 'bootc_dakota-20261208-0.conf' ]]
for invalid in MissingTerminator EmbeddedTerminator RepeatedTerminator ControlCharacter Oversized Short OddByteCount MalformedUnicode; do
  if efi_string "$invalid" "$scratch" >"$scratch/out" 2>"$scratch/err"; then
    printf 'Accepted malformed EFI value in %s\n' "$invalid" >&2
    exit 1
  fi
  [[ ! -s $scratch/out && $(<"$scratch/err") == 'FINITE_DAKOTA_BOOT_EFI malformed' ]]
done
if efi_string Missing "$scratch" >"$scratch/out" 2>"$scratch/err"; then
  exit 1
fi
[[ ! -s $scratch/out && $(<"$scratch/err") == 'FINITE_DAKOTA_BOOT_EFI unavailable' ]]

# vfat can be mounted over a systemd autofs at the same path.
touch "$scratch/esp" "$scratch/other"
ln -s esp "$scratch/esp-alias"
printf '%s\n' \
  '28 23 0:26 / /efi rw,relatime - autofs systemd-1 rw' \
  "29 28 254:1 / /efi rw,nosuid,nodev,noexec - vfat $scratch/esp-alias rw" \
  "31 23 254:2 / /other rw - ext4 $scratch/other rw" >"$scratch/mountinfo"
findmnt() { command findmnt --tab-file "$scratch/mountinfo" "$@"; }
check_esp_mount "$scratch/esp" /efi
if check_esp_mount "$scratch/other" /efi || check_esp_mount "$scratch/other" /other ||
  check_esp_mount "$scratch/esp" /missing; then
  printf 'Accepted a wrong device, non-VFAT filesystem or missing ESP mount\n' >&2
  exit 1
fi
unset -f findmnt

# Model the kernel's /sys/dev/block links, partition parents and dm slaves.
sysfs="$scratch/sys/dev/block"
nodes="$scratch/dev"
mapper="$scratch/sys/devices/virtual/block/dm-0"
disk="$scratch/sys/devices/pci/virtio0/block/vda"
other="$scratch/sys/devices/pci/virtio1/block/vdb"
mkdir -p "$sysfs" "$nodes" "$mapper/dm" "$mapper/slaves" "$disk/vda1" "$disk/vda2" "$other/vdb2"
ln -s "$mapper" "$sysfs/253:0"
ln -s "$disk/vda1" "$sysfs/254:1"
printf '%s\n' CRYPT-LUKS2-301bcc10cc0b48e8a454db5bcc593020-root >"$mapper/dm/uuid"
printf '1\n' >"$disk/vda1/partition"
printf '2\n' >"$disk/vda2/partition"
printf '2\n' >"$other/vdb2/partition"
printf '254:2\n' >"$disk/vda2/dev"
printf '254:18\n' >"$other/vdb2/dev"
if block_device_number /dev/null || block_device_number "$scratch/missing"; then
  printf 'Accepted a non-block device\n' >&2
  exit 1
fi
block_device_number() {
  case "$1" in
    "$nodes/mapper/root") printf '253:0\n' ;;
    "$nodes/vda1") printf '254:1\n' ;;
    "$nodes/vda2") printf '%s\n' "${root_node_devno:-254:2}" ;;
    "$nodes/vdb2") printf '254:18\n' ;;
    *) return 1 ;;
  esac
}
check_crypt_root() {
  crypt_root_partition "$nodes/mapper/root" "$nodes/vda1" "$sysfs" "$nodes"
}
expect_bad_crypt_root() {
  if check_crypt_root; then
    printf 'Accepted a malformed or mismatched encrypted root topology\n' >&2
    exit 1
  fi
}
expect_bad_crypt_root
ln -s "$disk/vda2" "$mapper/slaves/vda2"
printf '0\n' >"$disk/ro"
printf 'finite-dakota-update' >"$disk/serial"
expect_bad_crypt_root
printf 'finite-dakota-target' >"$disk/serial"
[[ $(check_crypt_root) == "$nodes/vda2" ]]
printf '1\n' >"$disk/ro"
expect_bad_crypt_root
printf '0\n' >"$disk/ro"
printf 'finite-dakota-target\n' >"$disk/serial"
[[ $(check_crypt_root) == "$nodes/vda2" ]]
ln -s "$other/vdb2" "$mapper/slaves/vdb2"
expect_bad_crypt_root
rm "$mapper/slaves/vda2"
expect_bad_crypt_root
rm "$mapper/slaves/vdb2"
ln -s "$disk/vda1" "$mapper/slaves/vda1"
expect_bad_crypt_root
rm "$mapper/slaves/vda1"
ln -s "$disk/vda2" "$mapper/slaves/vda2"
root_node_devno=254:3 expect_bad_crypt_root
printf '%s\n' LVM-301bcc10cc0b48e8a454db5bcc593020 >"$mapper/dm/uuid"
expect_bad_crypt_root
unset -f block_device_number

# Dakota uses a plain key-file slot for recovery and a distinct PCR 7 token.
header='{"keyslots":{"0":{"type":"luks2"},"1":{"type":"luks2"}},
         "tokens":{"0":{"type":"systemd-tpm2","tpm2-pcrs":[7],"keyslots":["1"]}}}'
expected='{"tpmToken":"0","tpmKeyslot":"1","tpmPCRs":[7],"recoveryKeyslot":"0"}'
[[ $(luks_slots <<< "$header") == "$expected" ]]

for invalid in \
  'del(.tokens)' \
  '.tokens["0"]["tpm2-pcrs"] = []' \
  '.tokens["0"]["tpm2-pcrs"] = [0]' \
  '.tokens["0"]["tpm2-pin"] = true' \
  '.tokens["1"] = {"type":"systemd-recovery","keyslots":["0"]}' \
  '.tokens["0"].keyslots = ["1","0"]' \
  'del(.keyslots["1"])' \
  'del(.keyslots["0"])'; do
  if jq -c "$invalid" <<< "$header" | luks_slots; then
    printf 'Accepted unexpected Dakota LUKS metadata after %s\n' "$invalid" >&2
    exit 1
  fi
done

# Exercise the real account's generated flake, pin and ownership checks
# separately from the VM. A valid CLI alone cannot qualify a stock desktop.
source scripts/dakota/qualify-iso-home.sh
# A running user manager by itself must not stand in for Initial Setup
# or a login. Drive the real guest predicates with logind and bus fixtures.
(
  no_desktop_users <<< 'nixbld-1:x:30001:30000::/var/empty:/usr/bin/false'
  for invalid in 'nixbld-1:x:30001:30000::/var/empty:/usr/bin/bash' \
    'finite-desktop:x:1000:1000::/home/finite-desktop:/usr/bin/bash' \
    'another:x:1001:1001::/home/another:/usr/bin/bash'; do
    if no_desktop_users <<< "$invalid"; then exit 1; fi
  done
  uid=1000
  phase=begin
  common=$'Seat=seat0\nType=wayland\nActive=yes\nRemote=no\n'
  setup=$common$'Class=greeter\nUser=61142\nService=gdm-launch-environment'
  desktop=$common$'Class=user\nName=finite-desktop\nUser=1000\nService=gdm-password'
  loginctl() {
    case "$*" in
      'show-seat seat0 -P ActiveSession') echo c3 ;;
      'show-session c3 '*) printf '%s\n' "$fixture" ;;
      *) return 1 ;;
    esac
  }
  session() {
    case "$*" in
      'systemctl --user is-active --quiet graphical-session.target') [[ ${missing:-} != graphical ]] ;;
      'systemctl --user is-active --quiet gnome-session.target') [[ ${missing:-} != gnome ]] ;;
      'busctl --user call org.freedesktop.DBus /org/freedesktop/DBus org.freedesktop.DBus GetConnectionUnixProcessID s org.gnome.Shell')
        printf '%s\n' "${bus:-u 7654}" ;;
      *) return 1 ;;
    esac
  }
  owned_executable() {
    case "$*" in
      '7654 1000 /usr/bin/gnome-shell') [[ ${missing:-} != shell ]] ;;
      *' 61142 /usr/libexec/gnome-initial-setup') [[ ${missing:-} != setup ]] ;;
      *) return 1 ;;
    esac
  }
  fixture=$setup setup_running
  if fixture=$setup missing=setup setup_running || fixture=$desktop setup_running; then exit 1; fi
  fixture=$desktop desktop_running
  fixture=${desktop/password/autologin} desktop_running
  phase=desktop
  fixture=$desktop desktop_running
  for fixture in "$setup" "${desktop/Active=yes/Active=no}" "${desktop/seat0/seat1}" \
    "${desktop/Remote=no/Remote=yes}" "${desktop/wayland/tty}" "${desktop/1000/1001}" \
    "${desktop/finite-desktop/another}" "${desktop/password/autologin}" "${desktop/gdm-password/login}"; do
    if desktop_running; then exit 1; fi
  done
  fixture=$desktop
  for missing in graphical gnome shell; do
    if desktop_running; then exit 1; fi
  done
  unset missing
  for bus in 'u 7655' 'u 0' 'u 7654 extra'; do
    if desktop_running; then exit 1; fi
  done
)
share=$scratch/share
template=$share/home-manager-template
consumer=$scratch/home-manager
rev=0123456789abcdef0123456789abcdef01234567
mkdir -p "$template/modules"
for file in flake.nix customize.nix finite-template.json modules/local.nix; do
  echo '{}' > "$template/$file"
done
echo '{"schema":4,"foundation":"bluefin-gnomeos","identity":{"username":"finite-desktop","homeDirectory":"/var/home/finite-desktop"}}' > "$template/profile.json"
jq -cn --arg rev "$rev" '{rev:$rev,narHash:"sha256-example"}' > "$share/foundation-source.json"
cp "$share/foundation-source.json" "$template/foundation.json"
jq '{root:"r",nodes:{r:{inputs:{foundation:"source"}},source:{locked:(. + {owner:"closure-labs",repo:"foundation"})}}}' \
  "$template/foundation.json" > "$template/flake.lock"
cp -r "$template" "$consumer"
verify_consumer() {
  bash -peuo pipefail -c "$(declare -f check_consumer)"$'\ncheck_consumer "$@"' \
    check "$consumer" "$share" "$1" "${2:-/var/home/finite-desktop}" >/dev/null
}
verify_consumer "$rev"
if verify_consumer "$rev" /home/finite-desktop; then exit 1; fi
jq '.identity.homeDirectory = "/home/finite-desktop"' "$template/profile.json" > "$consumer/profile.json"
verify_consumer "$rev" /home/finite-desktop
if verify_consumer "$rev"; then exit 1; fi
cp "$template/profile.json" "$consumer/profile.json"
if verify_consumer "${rev//0/a}"; then exit 1; fi
for invalid in '.identity.username="root"' '.identity.homeDirectory="/root"' '.foundation="wrong"'; do
  jq "$invalid" "$template/profile.json" > "$consumer/profile.json"
  if verify_consumer "$rev"; then exit 1; fi
done
cp "$template/profile.json" "$consumer/profile.json"
for invalid in '.rev="another"' '.narHash="different"' '.owner="different"'; do
  jq ".nodes.source.locked |= ($invalid)" "$template/flake.lock" > "$consumer/flake.lock"
  if verify_consumer "$rev"; then exit 1; fi
done
cp "$template/flake.lock" "$consumer/flake.lock"
ln -sf "$template/modules/local.nix" "$consumer/modules/local.nix"
if verify_consumer "$rev"; then exit 1; fi
