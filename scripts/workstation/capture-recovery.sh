#!/usr/bin/env bash
# Read the selected disk; write recovery files only to a new private directory.
set -euo pipefail

find_recovery_esp() {
  local disk_name=$1 candidate source filesystem type parent parttype esp=
  for candidate in /efi /boot/efi; do
    if ! source=$(findmnt -nro SOURCE --mountpoint "$candidate"); then
      continue
    fi
    filesystem=$(findmnt -nro FSTYPE --mountpoint "$candidate")
    read -r type parent parttype <<<"$(lsblk -dnro TYPE,PKNAME,PARTTYPE "$source")"
    if [[ $filesystem != vfat || $type != part || $parent != "$disk_name" ||
      ${parttype,,} != c12a7328-f81f-11d2-ba4b-00a0c93ec93b ]]; then
      echo "Expected a mounted VFAT EFI system partition on $disk_name at $candidate" >&2
      return 1
    fi
    if [[ -n $esp ]]; then
      echo 'Multiple EFI system partition mounts found' >&2
      return 1
    fi
    esp=$candidate
  done
  if [[ -z $esp ]]; then
    echo 'No mounted EFI system partition found at /efi or /boot/efi' >&2
    return 1
  fi
  printf '%s\n' "$esp"
}

capture_recovery() {
  local disk=${1:?whole disk device required}
  local luks=${2:?LUKS partition device required}
  local output=${3:?new private output directory required}
  local disk_name esp entry
  local -a selected_etc=(passwd group shadow gshadow hostname) recovery_files
  [[ $EUID == 0 && -b $disk && -b $luks && ! -e $output ]]
  [[ $(lsblk -dnro TYPE "$disk") == disk ]]
  disk_name=$(basename "$(readlink -f "$disk")")
  [[ $(lsblk -dnro PKNAME "$luks") == "$disk_name" ]]
  cryptsetup isLuks "$luks"
  esp=$(find_recovery_esp "$disk_name")
  umask 077
  mkdir -m 0700 -- "$output"
  lsblk --json --bytes --output NAME,PATH,TYPE,SIZE,FSTYPE,UUID,PARTUUID,MOUNTPOINTS >"$output/lsblk.json"
  sfdisk --dump "$disk" >"$output/partition-table.sfdisk"
  cryptsetup luksHeaderBackup "$luks" --header-backup-file "$output/luks-header.bin"
  efibootmgr --verbose >"$output/firmware-entries.txt"
  cat /proc/cmdline >"$output/cmdline.txt"
  findmnt --json >"$output/mounts.json"
  cp --preserve=all /etc/fstab "$output/fstab"
  if [[ $esp == /boot/efi || -e /etc/crypttab ]]; then
    cp --preserve=all /etc/crypttab "$output/crypttab"
  fi
  find "$esp" -type f \( -iname '*.conf' -o -iname '*.csv' -o -iname '*.der' -o -iname '*.cer' \) -printf '%P\0' |
    tar --create --file="$output/efi-configuration.tar" --directory="$esp" --null --files-from=-
  # Preserve unique keys/configuration; kernels, UKIs and EFI binaries are rebuildable.
  if [[ -d /var/lib/finite-boot-trial ]]; then
    tar --create --file="$output/boot-signing.tar" --directory=/var/lib/finite-boot-trial/output MOK.key MOK.pem MOK.der certificate.txt
  fi
  for entry in NetworkManager/system-connections ssh; do
    if [[ -e /etc/$entry ]]; then selected_etc+=("$entry"); fi
  done
  tar --create --acls --xattrs --numeric-owner --file="$output/selected-etc.tar" --directory=/etc -- "${selected_etc[@]}"
  (
    cd "$output"
    mapfile -d '' recovery_files < <(find . -type f -print0 | sort -z)
    sha256sum -- "${recovery_files[@]}" >SHA256SUMS
  )
  echo 'Recovery files captured. Include this entire private directory in the encrypted backup.'
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
  capture_recovery "$@"
fi
