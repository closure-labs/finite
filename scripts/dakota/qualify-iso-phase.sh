#!/usr/bin/bash
# Run only in the disposable ISO qualification VM, from a QEMU credential.
set -Eeuo pipefail
umask 077
phase=${1:?expected installed Dakota qualification phase}
provider=${2:?expected Nix provider}
[[ $# == 2 && $provider =~ ^(community|determinate)$ && $phase =~ ^(begin|tpm|recovery|stage|updated|rolled-back)$ ]]
trap 'printf "Dakota ISO boot phase %s failed at line %s\n" "$phase" "$LINENO" >&2' ERR
# Firmware can leave the UART in the middle of a line. Start the first
# fixed marker on a fresh line so the host can recognize it exactly.
printf '\nFINITE_DAKOTA_BOOT_STAGE checking-vm\n' >&2
[[ $(systemd-detect-virt --vm) =~ ^(qemu|kvm)$ ]]
[[ $(< /sys/class/dmi/id/product_name) == 'Finite Dakota Qualification' ]]
[[ $(< /sys/class/dmi/id/product_serial) == "finite-dakota-iso-$phase" ]]

boot_stage() {
  printf 'FINITE_DAKOTA_BOOT_STAGE %s\n' "$1" >&2
}

boot_stage service-started
observed=$(bash "${CREDENTIALS_DIRECTORY:?}/finite-dakota-observer" "$phase")
boot_stage observer-passed
# The booted Dakota filesystem is still the original read-only image.
# Only the first installed boot receives the separate Nix provisioning kit.
[[ ! -e /nix && ! -L /nix ]]
[[ ,$(findmnt -n -o OPTIONS --mountpoint /), == *,ro,* ]]
state=/var/lib/finite-dakota-qa
accounts=(finite-nix-a finite-nix-b)
if [[ $phase == begin ]]; then
  media=/dev/disk/by-id/virtio-finite-dakota-nix
  [[ -b $media && $media -ef /dev/disk/by-label/DAKOTANIX && $(blockdev --getro "$media") == 1 ]]
  kit=$(mktemp -d /run/dakota-nix.XXXXXXXX)
  mount -t ext4 -o ro,noload,nodev,nosuid,noexec "$media" "$kit"
  trap 'umount "$kit"; rmdir "$kit"' EXIT
  boot_stage nix-kit-mounted
  bash "$kit/provision-nix.sh" "$kit" --provider "$provider" >&2
  boot_stage nix-kit-provisioned
  # Subsequent boots have no provisioning disk. Keep the verified helper
  # and the first receipt in the disposable guest for the rollback check.
  install -d -m 0755 "$state"
  install -m 0400 "$kit/provision-nix.sh" "$state/provision-nix.sh"
  install -m 0400 /var/lib/finite-nix/control/runtime.json "$state/runtime.json"
  umount "$kit"
  rmdir "$kit"
  trap - EXIT
  printf '%s
' 'Finite Dakota provisioning and rollback witness' > "$state/witness"
  chmod 0644 "$state/witness"
  for account in "${accounts[@]}"; do
    useradd --create-home --home-dir "$state/$account" --user-group --shell /usr/bin/bash "$account"
  done
  boot_stage nix-accounts-ready
else
  [[ ! -e /dev/disk/by-id/virtio-finite-dakota-nix ]]
fi

nix_as() {
  local account=$1 tool=$2
  shift 2
  systemd-run --quiet --wait --pipe --collect --expand-environment=no --uid="$account" \
    --setenv="HOME=$state/$account" "/var/lib/finite-nix/bin/$tool" "$@"
}

for account in "${accounts[@]}"; do
  uid=$(id -u "$account")
  [[ $uid -ne 0 && $(nix_as "$account" finite-nix namespace /usr/bin/id -u) == "$uid" ]]
  [[ $(nix_as "$account" finite-nix namespace /usr/bin/findmnt -n -o TARGET --mountpoint /nix) == /nix ]]
  nix_as "$account" nix store ping --store daemon >&2
done
boot_stage nix-users-verified
if [[ $phase == begin ]]; then
  witness=$(nix_as "${accounts[0]}" nix-store --add "$state/witness")
  [[ $witness =~ ^/nix/store/[0-9a-z]{32}-witness$ ]]
  mkdir -p "$state/${accounts[0]}"
  root_link="$state/${accounts[0]}/store-witness"
  nix_as "${accounts[0]}" nix-store --add-root "$root_link" --indirect --realise "$witness" >&2
  printf '%s
' "$witness" > "$state/witness-path"
fi
read -r witness < "$state/witness-path"
[[ $witness =~ ^/nix/store/[0-9a-z]{32}-witness$ ]]
for account in "${accounts[@]}"; do
  nix_as "$account" nix-store --check-validity "$witness" >&2
  [[ $(nix_as "$account" finite-nix namespace /usr/bin/cat "$witness") == "$(< "$state/witness")" ]]
done
boot_stage nix-witness-verified
[[ $(< /var/home/nix/.finite-provider) == "$provider" ]]
jq -e --arg provider "$provider" '.provider == $provider' /var/lib/finite-nix/control/runtime.json >/dev/null
if [[ $provider == community ]]; then
  [[ ! -e /etc/systemd/system/finite-nix-companion.socket && ! -e /var/lib/finite-nix/control/determinate-nixd ]]
else
  systemctl is-active --quiet finite-nix-companion.socket
fi
systemctl is-active --quiet finite-nix-daemon.service
cmp "$state/runtime.json" /var/lib/finite-nix/control/runtime.json
source "$state/provision-nix.sh"
boot_stage nix-runtime-check
# A helper can call die (exit 1). Run it in a subshell so the phase ERR trap
# reports the failure immediately without exposing guest output to the host.
(check_provider_runtime "$(systemctl show --property=MainPID --value finite-nix-daemon.service)" "$state/runtime.json")
[[ ! -e /nix && ! -L /nix ]]
boot_stage nix-daemon-verified
boot_manifest=$(bootc status --json | jq -er .status.booted.image.imageDigest)
[[ $boot_manifest == "$(jq -er .manifestDigest <<< "$observed")" ]]

staged_manifest=''
staged_verity=''
rollback_verity=''
rollback_queued=false
if [[ $phase == stage ]]; then
  media=/dev/disk/by-id/virtio-finite-dakota-update
  [[ -b $media && $media -ef /dev/disk/by-label/DAKOTAUPDATE && $(blockdev --getro "$media") == 1 ]]
  mountpoint=$(mktemp -d /run/dakota-update.XXXXXXXX)
  mount -t ext4 -o ro,noload,nodev,nosuid,noexec "$media" "$mountpoint"
  trap 'umount "$mountpoint"; rmdir "$mountpoint"' EXIT
  archive="$mountpoint/update.oci.tar"
  metadata="$mountpoint/update.json"
  checksum=$(jq -er '.archiveSha256 | select(test("^[0-9a-f]{64}$"))' "$metadata")
  printf '%s  %s\n' "$checksum" "$archive" | sha256sum --check >&2
  timeout 1800 bootc switch --transport oci-archive "$archive" >&2
  status=$(bootc status --json)
  staged_manifest=$(jq -er '.status.staged.image.imageDigest' <<< "$status")
  staged_verity=$(jq -er '.status.staged.composefs |
    select(.bootType == "Bls" and .missingVerityAllowed == false) | .verity' <<< "$status")
  [[ $staged_manifest == "$(jq -er .manifestDigest "$metadata")" ]]
  [[ $staged_verity == "$(jq -er .bootableRootDigest "$metadata")" ]]
  umount "$mountpoint"
  rmdir "$mountpoint"
  trap - EXIT
elif [[ $phase == updated || $phase == rolled-back ]]; then
  status=$(bootc status --json)
  rollback_verity=$(jq -er '.status.rollback.composefs |
    select(.bootType == "Bls" and .missingVerityAllowed == false) | .verity' <<< "$status")
  if [[ $phase == updated ]]; then
    # Dakota adds a vendor Wants link under /usr/lib. Check the loaded
    # target dependency and successful execution during this boot.
    refresh=dakota-secure-boot-update.service
    wants=$(systemctl show -P Wants multi-user.target)
    [[ " $wants " == *" $refresh "* ]]
    [[ $(systemctl show -P Result "$refresh") == success ]]
    [[ $(systemctl show -P ExecMainStartTimestampMonotonic "$refresh") -gt 0 ]]
    timeout 180 bootc rollback >&2
    bootc status --json | jq -e '.status.rollbackQueued == true' >&2
    rollback_queued=true
  fi
fi

boot_stage receipt-ready
jq -cn --arg phase "$phase" --arg staged "$staged_manifest" --arg verity "$staged_verity" \
  --arg rollback "$rollback_verity" --argjson queued "$rollback_queued" --argjson boot "$observed" \
  --arg witness "$witness" --arg provider "$provider" '
  {marker:"FINITE_DAKOTA_ISO_BOOT",value:($boot + {
    phase:$phase, stagedManifestDigest:$staged,stagedRootVerity:$verity,
    rollbackRootVerity:$rollback,rollbackQueued:$queued,
    nix:{provider:$provider,daemonActive:true,ordinaryUsers:2,hostNixAbsent:true,rootReadOnly:true,
         privateNixMount:true,witness:$witness}
  })}' > /dev/virtio-ports/org.finite.qualification
sync
systemctl poweroff
