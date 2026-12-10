#!/usr/bin/bash
set -Eeuo pipefail

phase=${1:?lifecycle phase required}
[[ $# == 1 && $phase =~ ^(stage|updated|rolled-back)$ ]]
[[ $(systemd-detect-virt --vm) =~ ^(kvm|qemu)$ ]]
[[ $(cat /sys/class/dmi/id/product_name) == 'Finite Dakota Qualification' ]]
[[ $(cat /sys/class/dmi/id/product_serial) == "finite-dakota-$phase" ]]
grep -qw 'finite.dakota.qualify=1' /proc/cmdline
trap 'printf "Dakota lifecycle phase %s failed at line %s, status %s\n" "$phase" "$LINENO" "$?" >&2' ERR

umask 077
work=/var/lib/finite/dakota-qualification
state=$work/lifecycle.json
payload=/usr/lib/finite/dakota-nix/payload
roots=/nix/var/nix/gcroots/finite-dakota-qualification
runtime_roots=/nix/var/nix/gcroots/finite-dakota-runtimes
store_path='^/nix/store/[0-9a-z]{32}-[A-Za-z0-9+._?=-]+$'
runtime_path='^/nix/store/[0-9a-z]{32}-determinate-nix-[0-9]+\.[0-9]+\.[0-9]+$'
root_digest='^[0-9a-f]{128}$'
manifest_digest='^sha256:[0-9a-f]{64}$'
read -r runtime < "$payload/runtime"
[[ $(cat "$payload/provider") == determinate && $runtime =~ $runtime_path ]]
version=${runtime##*-determinate-nix-}
library=$(jq -er .library "$payload/runtime.json")
[[ $library =~ ^/nix/store/[0-9a-z]{32}-determinate-nix-store-[0-9.]+/lib/libnixstore.so$ ]]
runtime_sha=$(sha256sum "$runtime/bin/nix" | cut -d ' ' -f1)
library_sha=$(sha256sum "$library" | cut -d ' ' -f1)
nixd_sha=$(sha256sum /usr/bin/determinate-nixd | cut -d ' ' -f1)
jq -e --arg runtime "$runtime" --arg version "$version" --arg binary "$runtime_sha" \
  --arg library "$library_sha" --arg companion "$nixd_sha" '
  .runtime == $runtime and .version == $version and .binarySha256 == $binary and
  .librarySha256 == $library and .companionSha256 == $companion
' "$payload/runtime.json" > /dev/null
boot_status() { bootc status --json; }
deployment_verity() {
  jq -er --arg slot "$1" --arg pattern "$root_digest" '
    .status[$slot].composefs
    | select(.bootloader == "systemd" and .bootType == "Bls" and .missingVerityAllowed == false)
    | .verity | strings | select(test($pattern))' <<< "$2"
}
status=$(boot_status)
booted=$(deployment_verity booted "$status")

# A client version is insufficient when the vendor companion launches the
# daemon. Match the running process to the immutable payload's executable.
daemon=$(readlink -e "$runtime/bin/nix-daemon")
cgroup=$(systemctl show nix-daemon.service --property=ControlGroup --value)
[[ $daemon == /nix/store/* && $cgroup == /system.slice/nix-daemon.service ]]
daemon_running=false
while read -r pid; do
  executable=$(readlink -e "/proc/$pid/exe") || continue
  if [[ $executable == "$daemon" ]]; then
    daemon_running=true
    break
  fi
done < "/sys/fs/cgroup$cgroup/cgroup.procs"
[[ $daemon_running == true ]]

mapfile -t protected < /usr/lib/finite/dakota-qualification/cache-paths
[[ ${#protected[@]} == 2 ]]
generations=()
accounts=(finite-qa-a finite-qa-b)
selections=(minimal developer)
for index in "${!accounts[@]}"; do
  user=${accounts[$index]}
  read -r output < "$work/$user.result"
  protected+=("$output")
  generation=$(jq -er .generation "$work/${selections[$index]}.evidence.json")
  generations+=("$generation")
done
for path in "${protected[@]}" "${generations[@]}"; do
  [[ $path =~ $store_path && -e $path ]]
done

validate_store() {
  local user home
  local -a paths=("${runtimes[@]}" "${generations[@]}" "${protected[@]}")
  if [[ -n $witness ]]; then paths+=("$witness"); fi
  for path in "${runtimes[@]}"; do
    [[ $(readlink "$runtime_roots/${path##*/}") == "$path" && -x $path/bin/nix ]]
  done
  # An offline validity query checks the active daemon's SQLite state. It
  # cannot realize missing paths, and both callers lack Nix trust.
  for user in "${accounts[@]}"; do
    home=$(getent passwd "$user" | cut -d: -f6)
    systemd-run --quiet --wait --pipe --collect --expand-environment=no --uid="$user" --gid="$user" \
      /usr/bin/env -i "HOME=$home" "USER=$user" PATH=/usr/bin:/bin NIX_REMOTE=daemon \
      /usr/bin/timeout 120 /usr/bin/nix-store --check-validity "${paths[@]}" >&2
  done
}

staged_verity=''
staged_manifest=''
rollback_verity=''
witness=''
rollback_queued=false
gc=false
if [[ $phase == stage ]]; then
  [[ ! -e $state && ! -L $state ]]
  runtimes=("$runtime")
  install -d -m 0755 "$roots"
  # The original cold cache probes and sandbox build outputs carry no root.
  # Profile generations must survive using Home Manager's own roots.
  for path in "${protected[@]}"; do
    ln -s -- "$path" "$roots/${path##*/}"
  done
  validate_store

  media=/dev/disk/by-id/virtio-FINITEUPDATE
  [[ -b $media && $media -ef /dev/disk/by-label/FINITEUPDATE && $(blockdev --getro "$media") == 1 ]]
  mountpoint=$(mktemp -d /run/finite-dakota-update.XXXXXXXX)
  mount -t ext4 -o ro,noload,nodev,nosuid,noexec "$media" "$mountpoint"
  trap 'umount -- "$mountpoint"; rmdir -- "$mountpoint"' EXIT
  metadata=$mountpoint/update.json
  archive=$mountpoint/update.oci.tar
  update_runtime=$(jq -er --arg pattern "$runtime_path" '.runtimePath | select(test($pattern))' "$metadata")
  update_verity=$(jq -er --arg pattern "$root_digest" '.bootableRootDigest | select(test($pattern))' "$metadata")
  update_manifest=$(jq -er --arg pattern "$manifest_digest" '.manifestDigest | select(test($pattern))' "$metadata")
  archive_digest=$(jq -er '.archiveSha256 | select(test("^[0-9a-f]{64}$"))' "$metadata")
  [[ $update_runtime != "$runtime" && $update_verity != "$booted" ]]
  printf '%s  %s\n' "$archive_digest" "$archive" | sha256sum --check >&2
  timeout 1800 bootc switch --transport oci-archive "$archive" >&2
  status=$(boot_status)
  staged_verity=$(deployment_verity staged "$status")
  staged_manifest=$(jq -er '.status.staged.image.imageDigest' <<< "$status")
  [[ $(deployment_verity booted "$status") == "$booted" ]]
  [[ $staged_verity == "$update_verity" && $staged_manifest == "$update_manifest" ]]
  jq -cn --arg baseRuntime "$runtime" --arg baseVerity "$booted" --arg updateRuntime "$update_runtime" \
    --arg updateVerity "$update_verity" --arg updateManifest "$update_manifest" \
    '{baseRuntime:$baseRuntime,baseVerity:$baseVerity,updateRuntime:$updateRuntime,updateVerity:$updateVerity,
      updateManifest:$updateManifest}' > "$state"
  umount -- "$mountpoint"
  trap - EXIT
  rmdir -- "$mountpoint"
else
  base_runtime=$(jq -er .baseRuntime "$state")
  base_verity=$(jq -er .baseVerity "$state")
  update_runtime=$(jq -er .updateRuntime "$state")
  update_verity=$(jq -er .updateVerity "$state")
  update_manifest=$(jq -er .updateManifest "$state")
  [[ $base_runtime =~ $runtime_path && $update_runtime =~ $runtime_path && $base_runtime != "$update_runtime" ]]
  runtimes=("$base_runtime" "$update_runtime")
  rollback_verity=$(deployment_verity rollback "$status")
  jq -e '.status.staged == null and .status.rollbackQueued == false' <<< "$status" > /dev/null
  if [[ $phase == updated ]]; then
    [[ $runtime == "$update_runtime" && $booted == "$update_verity" && $rollback_verity == "$base_verity" ]]
    [[ $(jq -er '.status.booted.image.imageDigest' <<< "$status") == "$update_manifest" ]]
    validate_store

    # Register new data with the upgraded daemon and root it, then prove a
    # real collection deleted an otherwise unreferenced probe.
    printf '%s\n' "$runtime" > "$work/upgrade-witness"
    witness=$(NIX_REMOTE=daemon timeout 120 nix-store --add "$work/upgrade-witness")
    [[ $witness =~ $store_path && -f $witness ]]
    ln -s -- "$witness" "$roots/${witness##*/}"
    printf '%s\n' "$booted" > "$work/gc-probe"
    garbage=$(NIX_REMOTE=daemon timeout 120 nix-store --add "$work/gc-probe")
    [[ $garbage =~ $store_path && -f $garbage ]]
    if ! NIX_REMOTE=daemon timeout 900 nix-store --gc > "$work/gc.log" 2>&1; then
      tail -n 30 "$work/gc.log" >&2
      exit 1
    fi
    [[ ! -e $garbage ]]
    gc=true
    validate_store
    printf '%s\n' "$witness" > "$work/witness-path"

    timeout 180 bootc rollback >&2
    status=$(boot_status)
    jq -e '.status.rollbackQueued == true' <<< "$status" > /dev/null
    [[ $(deployment_verity booted "$status") == "$update_verity" ]]
    [[ $(deployment_verity rollback "$status") == "$base_verity" ]]
    rollback_queued=true
  else
    [[ $runtime == "$base_runtime" && $booted == "$base_verity" && $rollback_verity == "$update_verity" ]]
    read -r witness < "$work/witness-path"
    [[ $witness =~ $store_path && $(cat "$witness") == "$update_runtime" ]]
    validate_store
  fi
fi

sync
jq -cn --arg phase "$phase" --arg booted "$booted" --arg runtime "$runtime" --arg version "$version" \
  --arg daemon "$daemon" --arg runtimeSha "$runtime_sha" --arg librarySha "$library_sha" --arg nixdSha "$nixd_sha" \
  --arg staged "$staged_verity" --arg manifest "$staged_manifest" --arg rollback "$rollback_verity" \
  --arg witness "$witness" --argjson rollbackQueued "$rollback_queued" --argjson gc "$gc" \
  --argjson runtimes "$(jq -cn '$ARGS.positional' --args "${runtimes[@]}")" \
  --argjson generations "$(jq -cn '$ARGS.positional' --args "${generations[@]}")" \
  --argjson probes "$(jq -cn '$ARGS.positional' --args "${protected[@]}")" '
  {phase:$phase,bootedRootVerity:$booted,runtime:$runtime,version:$version,daemonExecutable:$daemon,
    runtimeSha256:$runtimeSha,librarySha256:$librarySha,nixdSha256:$nixdSha,
    stagedRootVerity:$staged,stagedManifestDigest:$manifest,
    rollbackRootVerity:$rollback,rollbackQueued:$rollbackQueued,garbageCollected:$gc,upgradeWitness:$witness,
    retainedRuntimes:$runtimes,retainedGenerations:$generations,retainedProbePaths:$probes}'
