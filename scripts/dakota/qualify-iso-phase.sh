#!/usr/bin/bash
# Run only in the disposable ISO qualification VM, from a QEMU credential.
set -Eeuo pipefail
umask 077
phase=${1:?expected installed Dakota qualification phase}
[[ $# == 1 && $phase =~ ^(begin|tpm|recovery|stage|updated|rolled-back)$ ]]
[[ $(systemd-detect-virt --vm) =~ ^(qemu|kvm)$ ]]
[[ $(< /sys/class/dmi/id/product_name) == 'Finite Dakota Qualification' ]]
[[ $(< /sys/class/dmi/id/product_serial) == "finite-dakota-iso-$phase" ]]
trap 'printf "Dakota ISO boot phase %s failed at line %s\n" "$phase" "$LINENO" >&2' ERR

observed=$(bash "${CREDENTIALS_DIRECTORY:?}/finite-dakota-observer" "$phase")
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
    systemctl is-enabled --quiet dakota-secure-boot-update.service
    [[ $(systemctl show -P Result dakota-secure-boot-update.service) == success ]]
    [[ $(systemctl show -P ExecMainStartTimestampMonotonic dakota-secure-boot-update.service) -gt 0 ]]
    timeout 180 bootc rollback >&2
    bootc status --json | jq -e '.status.rollbackQueued == true' >&2
    rollback_queued=true
  fi
fi

jq -cn --arg phase "$phase" --arg staged "$staged_manifest" --arg verity "$staged_verity" \
  --arg rollback "$rollback_verity" --argjson queued "$rollback_queued" --argjson boot "$observed" '
  {marker:"FINITE_DAKOTA_ISO_BOOT",value:($boot + {
    phase:$phase, stagedManifestDigest:$staged,stagedRootVerity:$verity,
    rollbackRootVerity:$rollback,rollbackQueued:$queued
  })}' > /dev/virtio-ports/org.finite.qualification
sync
systemctl poweroff
