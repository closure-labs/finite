#!/usr/bin/bash
# Run only in the disposable ISO qualification VM, from a QEMU credential.
set -Eeuo pipefail
umask 077
phase=${1:?expected installed Dakota qualification phase}
provider=${2:?expected Nix provider}
[[ $# == 3 && $provider =~ ^(community|determinate)$ ]]
[[ $phase =~ ^(begin|tpm|recovery|stage|updated|rolled-back|forward-stage|forward-boot|forward-rollback)$ ]]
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
observed=$(bash "${CREDENTIALS_DIRECTORY:?}/finite-dakota-observer" "$phase" "$3")
boot_stage observer-passed
# Only the claimed store may be writable at the native mount point.
[[ /nix -ef /var/home/nix && ! -L /nix && ! -L /var/home/nix ]]
[[ ,$(findmnt -n -o OPTIONS --mountpoint /), == *,ro,* ]]
# The host verified the exact attached images via QMP. The observer checked
# the ESP and encrypted root against the install target's virtio serial.
[[ ! -e /dev/disk/by-id/virtio-finite-dakota-nix && ! -e /dev/disk/by-label/DAKOTANIX ]]
control=/var/lib/finite-nix/control
[[ ! -e /etc/sudoers.d/zz-finite-nix && ! -L /etc/sudoers.d/zz-finite-nix ]]
for payload in /var/lib/finite-installer/{nix-provisioning.tar.gz,foundation.export.gz}; do
  [[ ! -e $payload && ! -L $payload ]]
done
[[ -f $control/payload.sha256 && ! -L $control/payload.sha256 ]]
IFS= read -r payload_sha256 < "$control/payload.sha256"
[[ $payload_sha256 =~ ^[0-9a-f]{64}$ && $(stat -c %s "$control/payload.sha256") == 65 ]]
# Observe automatic provisioning. A skipped oneshot can also report
# Result=success, so require a real execution on the first boot only.
first_boot=finite-nix-first-boot.service
started=$(systemctl show -P ExecMainStartTimestampMonotonic "$first_boot")
if [[ $phase == begin ]]; then
  systemctl is-active --quiet "$first_boot"
  [[ $(systemctl show -P Result "$first_boot") == success && $started =~ ^[1-9][0-9]*$ ]]
else
  [[ $started == 0 ]]
fi
boot_stage nix-first-boot-verified
# Both providers must install the complete kit. The generic qualification VM
# must neither enroll a camera key nor enable the hardware-specific service.
if [[ $phase == begin ]]; then
  camera=/var/lib/finite-nix/xps9350-webcam
  cmp -- "$camera/finite-ipu7.der" /etc/finite-nix/finite-ipu7.der
  [[ $(modinfo -F name "$camera/intel_cvs.ko") == intel_cvs &&
     $(modinfo -F signer "$camera/intel_cvs.ko") == 'Finite IPU7 camera '* &&
     ! -e /etc/systemd/system/finite-xps9350-webcam.service ]]
  [[ $(LD_LIBRARY_PATH="$camera" /usr/bin/cam --version) == 'libcamera version v0.8.0+finite-stop29065' ]]
  camera_trust=$(LC_ALL=C mokutil --ignore-keyring --test-key "$camera/finite-ipu7.der" 2>&1 || true)
  [[ $camera_trust == *'is not enrolled'* ]]
fi
# Verify the account created by the real installer before adding test accounts.
# Check the complete compressed credential before executing the script.
home_probe=$(/usr/bin/gzip -dc -- "$CREDENTIALS_DIRECTORY/finite-dakota-home.gz")
[[ -n $home_probe ]]
foundation=$(/usr/bin/bash /dev/fd/3 "$phase" 3<<<"$home_probe")
state=/var/lib/finite-dakota-qa
# Ordinary accounts need ordinary homes for the production login policy.
# Keep the root-owned receipts and witness separate from those homes.
homes=/var/home
accounts=(finite-nix-a finite-nix-b)
if [[ $phase == begin ]]; then
  # Keep the first receipt in the disposable guest for the rollback check.
  install -d -m 0755 "$state"
  install -m 0400 "$control/runtime.json" "$state/runtime.json"
  printf '%s
' 'Finite Dakota provisioning and rollback witness' > "$state/witness"
  chmod 0644 "$state/witness"
  for account in "${accounts[@]}"; do
    [[ ! -e $homes/$account && ! -L $homes/$account ]]
    useradd --create-home --home-dir "$homes/$account" --user-group --shell /usr/bin/bash "$account"
  done
  boot_stage nix-accounts-ready
fi

nix_as() {
  local account=$1 tool=$2
  shift 2
  systemd-run --quiet --wait --pipe --collect --expand-environment=no --uid="$account" \
    --setenv="HOME=$homes/$account" "/var/lib/finite-nix/bin/$tool" "$@"
}

for account in "${accounts[@]}"; do
  uid=$(id -u "$account")
  [[ $uid -ne 0 && $(nix_as "$account" finite-nix namespace /usr/bin/id -u) == "$uid" ]]
  [[ $(nix_as "$account" finite-nix namespace /usr/bin/findmnt -n -o TARGET --mountpoint /nix) == /nix ]]
  # A regular login must discover the native client without the test
  # harness supplying its location or setting a Nix configuration.
  # shellcheck disable=SC2016 # Resolve paths and variables inside the account's shell.
  systemd-run --quiet --wait --pipe --collect --expand-environment=no --uid="$account" \
    --setenv="HOME=$homes/$account" --setenv=PATH=/usr/bin /usr/bin/bash --login -c \
    '[[ $(type -P nix) -ef /var/lib/finite-nix/runtime-bin/nix &&
        $NIX_REMOTE == daemon && $NIX_CONF_DIR == /var/lib/finite-nix/control/config ]] &&
      exec nix store ping --store daemon' >&2
done
boot_stage nix-users-verified
if [[ $phase == begin ]]; then
  witness=$(nix_as "${accounts[0]}" nix-store --add "$state/witness")
  [[ $witness =~ ^/nix/store/[0-9a-z]{32}-witness$ ]]
  root_link="$homes/${accounts[0]}/store-witness"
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
jq -e --arg provider "$provider" '.provider == $provider' "$control/runtime.json" >/dev/null
if [[ $provider == community ]]; then
  [[ ! -e /etc/systemd/system/finite-nix-companion.socket && ! -e $control/determinate-nixd ]]
  [[ ! -e /var/lib/finite-nix/bin/determinate-nixd ]]
else
  systemctl is-active --quiet finite-nix-companion.socket
  [[ $(/var/lib/finite-nix/bin/determinate-nixd version) == "Determinate Nix $(jq -er .version "$control/runtime.json")" ]]
  if [[ $phase == begin ]]; then
    # Exercise both real socket restarts offline in this disposable guest.
    # Reuse the authenticated generation, even on the day it was released.
    (
      exec 9>/var/lib/finite-nix/.provision.lock
      flock -n 9
      umask 022
      python3 -I - <<'PY'
import sys
sys.path.insert(0, '/var/lib/finite-nix/upgrader/scripts/dakota')
import determinate_activate as transaction
control = transaction.STATE / 'control'
transaction.activate(control / 'runtime.json', control / 'determinate-nixd')
PY
    ) >&2
    /var/lib/finite-nix/bin/determinate-nixd rollback >&2
    nix_as "${accounts[0]}" nix-store --check-validity "$witness" >&2
  fi
fi
systemctl is-active --quiet finite-nix-daemon.service
cmp "$state/runtime.json" "$control/runtime.json"
source "$control/provision-nix.sh"
boot_stage nix-runtime-check
# A helper can call die (exit 1). Run it in a subshell so the phase ERR trap
# reports the failure immediately without exposing guest output to the host.
daemon_pid=$(systemctl show --property=MainPID --value finite-nix-daemon.service)
(check_provider_runtime "$daemon_pid" "$state/runtime.json")
# The service and its workers must retain their private root and mount
# namespace while sharing the real store and all live process references.
verified_workers=0
runtime=$(jq -er .runtime "$state/runtime.json")
while read -r pid; do
  proc=/proc/$pid
  if [[ $pid == "$daemon_pid" || $proc/exe -ef $proc/root$runtime/bin/nix ]]; then
    [[ $proc/root -ef /var/lib/finite-nix/rootfs && $proc/root/nix -ef /nix &&
       $proc/ns/pid -ef /proc/self/ns/pid &&
       -e $proc/ns/mnt && ! $proc/ns/mnt -ef /proc/self/ns/mnt ]]
    if [[ $proc/exe -ef $proc/root$runtime/bin/nix ]]; then ((++verified_workers)); fi
  fi
done < /sys/fs/cgroup/system.slice/finite-nix-daemon.service/cgroup.procs
[[ $verified_workers -gt 0 && /proc/$daemon_pid/root/nix -ef /var/home/nix ]]
boot_stage nix-daemon-verified
boot_manifest=$(bootc status --json | jq -er .status.booted.image.imageDigest)
[[ $boot_manifest == "$(jq -er .manifestDigest <<< "$observed")" ]]

staged_manifest=''
staged_verity=''
rollback_verity=''
rollback_queued=false
if [[ $phase == stage || $phase == forward-stage ]]; then
  media=/dev/disk/by-id/virtio-finite-dakota-update
  [[ -b $media && $media -ef /dev/disk/by-label/DAKOTAUPDATE && $(blockdev --getro "$media") == 1 ]]
  mountpoint=$(mktemp -d /run/dakota-update.XXXXXXXX)
  mount -t ext4 -o ro,noload,nodev,nosuid,noexec "$media" "$mountpoint"
  trap 'umount "$mountpoint"; rmdir "$mountpoint"' EXIT
  archive="$mountpoint/update.oci.tar"
  metadata="$mountpoint/update.json"
  checksum=$(jq -er '.archiveSha256 | select(test("^[0-9a-f]{64}$"))' "$metadata")
  printf '%s  %s\n' "$checksum" "$archive" | sha256sum --check >&2
  boot_stage archive-verified
  if [[ $phase == forward-stage ]]; then
    # The stopped VM snapshot still has the candidate as its rollback.
    # bootc 1.17.6 refuses a switch to an existing composefs root. Only the
    # disposable fork receives this credential from the verified stage boot.
    guard="$CREDENTIALS_DIRECTORY/finite-forward-fork"
    [[ $3 == ghcr.io/closure-labs/finite && -s $guard ]]
    expected=$(jq -er '.candidateRoot | strings | select(test("^[0-9a-f]{128}$"))' "$guard")
    [[ $expected =~ ^[0-9a-f]{128}$ ]]
    check_fork() {
      local status
      status=$(bootc status --json)
      jq -e --slurpfile fork "$guard" --slurpfile media "$metadata" --argjson live "$observed" \
        --arg slot "$1" --arg image "$2" --arg root "$expected" '
        def verified($manifest; $root):
          .pinned == false and .image.imageDigest == $manifest and
          .composefs.verity == $root and .composefs.bootType == "Bls" and
          .composefs.bootloader == "systemd" and .composefs.missingVerityAllowed == false;
        $fork[0] as $f | $media[0] as $m | .status |
        ($fork | length) == 1 and ($media | length) == 1 and
        $m.variant == "base" and $m.image == $image and $m.archiveSha256 == $f.archive and
        $m.manifestDigest == $f.candidate and $m.bootableRootDigest == $f.candidateRoot and
        $root == $f.candidateRoot and
        $f.prior != $f.candidate and $f.priorRoot != $f.candidateRoot and
        $live.manifestDigest == $f.prior and $live.rootVerity == $f.priorRoot and
        (.booted | verified($f.prior; $f.priorRoot)) and
        .rollbackQueued == false and .staged == null and
        ((has("otherDeployments") | not) or .otherDeployments == []) and
        (if $slot == "present" then
           (.rollback | verified($f.candidate; $f.candidateRoot))
         else .rollback == null end)
      ' <<< "$status" >/dev/null
    }
    check_fork present "$3"
    boot_stage forward-slot-verified
    timeout 180 bootc delete-deployment "$expected" >&2
    check_fork absent "$3"
    boot_stage forward-slot-cleared
  fi
  boot_stage switch-started
  timeout 1800 bootc switch --transport oci-archive "$archive" >&2
  status=$(bootc status --json)
  if [[ $phase == forward-stage ]]; then
    jq -e '.status.rollbackQueued == false' <<< "$status" >/dev/null
  fi
  staged_manifest=$(jq -er '.status.staged.image.imageDigest' <<< "$status")
  staged_verity=$(jq -er '.status.staged.composefs |
    select(.bootType == "Bls" and .missingVerityAllowed == false) | .verity' <<< "$status")
  [[ $staged_manifest == "$(jq -er .manifestDigest "$metadata")" ]]
  [[ $staged_verity == "$(jq -er .bootableRootDigest "$metadata")" ]]
  boot_stage switch-staged
  umount "$mountpoint"
  rmdir "$mountpoint"
  trap - EXIT
elif [[ $phase == updated || $phase == rolled-back || $phase == forward-boot || $phase == forward-rollback ]]; then
  status=$(bootc status --json)
  rollback_verity=$(jq -er '.status.rollback.composefs |
    select(.bootType == "Bls" and .missingVerityAllowed == false) | .verity' <<< "$status")
  # Check the vendor dependency and execution on the previous release and
  # again after rollback restores the stable image shipped on the ISO.
  refresh=dakota-secure-boot-update.service
  wants=$(systemctl show -P Wants multi-user.target)
  [[ " $wants " == *" $refresh "* ]]
  [[ $(systemctl show -P Result "$refresh") == success ]]
  [[ $(systemctl show -P ExecMainStartTimestampMonotonic "$refresh") -gt 0 ]]
  if [[ $phase == updated || $phase == forward-boot ]]; then
    timeout 180 bootc rollback >&2
    bootc status --json | jq -e '.status.rollbackQueued == true' >&2
    rollback_queued=true
  fi
fi

# Cover the extra Nix clients and staging operations after the home probe.
(
  # shellcheck disable=SC1091
  source /dev/fd/3 3<<<"$home_probe"
  check_apparmor_audit
)
boot_stage receipt-ready
jq -cn --arg phase "$phase" --arg staged "$staged_manifest" --arg verity "$staged_verity" \
  --arg rollback "$rollback_verity" --argjson queued "$rollback_queued" --argjson boot "$observed" \
  --argjson foundation "$foundation" --arg witness "$witness" --arg provider "$provider" --arg payload "$payload_sha256" '
  {marker:"FINITE_DAKOTA_ISO_BOOT",value:($boot + {
    phase:$phase, stagedManifestDigest:$staged,stagedRootVerity:$verity,
    rollbackRootVerity:$rollback,rollbackQueued:$queued,
    nix:{provider:$provider,payloadSha256:$payload,daemonActive:true,ordinaryUsers:2,nativeNixMount:true,rootReadOnly:true,
         privateNixMount:true,witness:$witness,foundation:$foundation}
  })}' > /dev/virtio-ports/org.finite.qualification
sync
systemctl poweroff
