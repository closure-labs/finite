#!/usr/bin/bash
# Install a persistent multi-user Nix service beside the unmodified Dakota OS.

die() { printf 'Finite Nix provisioning: %s\n' "$*" >&2; exit 1; }

verify_seed_ownership() {
  local payload=$1 data=$2 source destination foreign
  local -a installed=()
  for source in "$payload/store/"*; do
    destination="$data/store/${source##*/}"
    if [[ -e $destination || -L $destination ]]; then
      installed+=("$destination")
    fi
  done
  if (( ${#installed[@]} == 0 )); then return; fi
  foreign=$(find -P "${installed[@]}" \( ! -uid 0 -o ! -gid 0 \) -print -quit) ||
    die 'could not audit the ownership of the installed Nix runtime closure'
  [[ -z $foreign ]] ||
    die 'the installed Nix runtime closure contains non-root-owned files; rebuild or restore the private store from a trusted source'
}

# Check the resolved source and patched store library for this kit.
# Determinate also runs the companion from the same stable release.
verify_runtime_receipt() {
  local provider=$1 runtime=$2 pin=$3 receipt=$4 package version library
  case $provider in
    determinate) package=determinate-nix ;;
    community) package=nix ;;
    *) die 'unknown Nix provider' ;;
  esac
  [[ $runtime =~ ^/nix/store/[0-9a-z]{32}-$package-([0-9]+\.[0-9]+\.[0-9]+)$ ]] ||
    die 'invalid provider runtime path'
  version=${BASH_REMATCH[1]}
  library=$(jq -er '.library | strings' "$receipt") || die 'missing Nix store library'
  [[ $library =~ ^/nix/store/[0-9a-z]{32}-$package-store-[0-9.]+/lib/libnixstore\.so$ &&
     $library == *"-$package-store-$version/lib/libnixstore.so" ]] ||
    die 'invalid provider library path'
  jq -e --slurpfile pin "$pin" --arg provider "$provider" --arg runtime "$runtime" --arg version "$version" '
    def sha256: type == "string" and test("^[0-9a-f]{64}$");
    ($pin | length) == 1 and $pin[0].schema == 1 and $pin[0].architecture == "x86_64-linux" and
    .schema == 1 and .provider == $provider and .runtime == $runtime and
    .version == $version and .version == $pin[0].version and
    (.sourceRevision | type == "string" and test("^[0-9a-f]{40}$")) and
    .sourceRevision == $pin[0].nativeBackport.revision and
    .patchSha256 == $pin[0].nativeBackport.patchSha256 and
    .patchedSourceSha256 == $pin[0].nativeBackport.patchedSourceSha256 and
    ([.patchSha256, .patchedSourceSha256, .binarySha256, .librarySha256] | all(.[]; sha256)) and
    (if $provider == "determinate" then
       .version == $pin[0].determinateNixd.version and (.companionSha256 | sha256) and
       .companionSha256 == $pin[0].determinateNixd.sha256
     else
       .runtime == $pin[0].runtime and .runtime != $pin[0].installer.runtime and
       (has("companionSha256") | not)
     end)
  ' "$receipt" >/dev/null || die 'the Nix payload differs from the provider or source receipt'
}

verify_runtime_files() {
  local store=$1 receipt=$2 mode=${3:-complete} runtime library binary path hash
  runtime=$(jq -er .runtime "$receipt")
  library=$(jq -er .library "$receipt")
  binary=$store/${runtime##*/}/bin/nix
  if [[ $mode == complete || -e $store/${runtime##*/} || -L $store/${runtime##*/} ]]; then
    [[ -f $binary && ! -L $binary && $binary -ef $binary-store && $binary -ef $binary-daemon &&
       $binary -ef $binary-prefetch-url ]] ||
      die 'the Nix CLI and daemon must share the verified executable'
    hash=$(jq -er .binarySha256 "$receipt")
    printf '%s  %s\n' "$hash" "$binary" | sha256sum --check --status ||
      die 'the Nix executable does not match the receipt'
  fi
  path=$store/${library#/nix/store/}
  if [[ $mode == complete || -e ${path%/lib/*} || -L ${path%/lib/*} ]]; then
    hash=$(jq -er .librarySha256 "$receipt")
    printf '%s  %s\n' "$hash" "$path" | sha256sum --check --status ||
      die 'the patched Nix store library does not match the receipt'
  fi
}

# A private daemon root and a host bind mount can name the same file differently.
# On Btrfs, maps reports the superblock device but stat reports a subvolume
# device. Compare the kernel's mapping link to the verified file in that case.
check_mapped_library() {
  local library=$1 maps=$2 major minor inode device range mapped_device
  read -r major minor inode < <(stat -Lc '%Hd %Ld %i' -- "$library") || return 1
  printf -v device '%02x:%02x' "$major" "$minor"
  while read -r range mapped_device; do
    [[ $range =~ ^[0-9a-f]+-[0-9a-f]+$ ]] || continue
    if [[ $mapped_device == "$device" || $library -ef ${maps%/*}/map_files/$range ]]; then
      return 0
    fi
  done < <(awk -v ino="$inode" '$2 ~ /x/ && ("i" $5) == ("i" ino) { print $1, $4 }' "$maps")
  return 1
}

# The Foundation UKI prepares a private daemon inode before socket activation.
community_daemon() {
  if [[ -x /usr/libexec/finite-nix-prepare-executables ]]; then
    echo /.finite-nix/build-hook/nix-daemon
  else
    echo "$1/bin/nix-daemon"
  fi
}

check_private_daemon() {
  local running=$1 private=$2 public=$3
  [[ ! -L $private && $running -ef $private && ! $running -ef $public ]] ||
    die 'the private Nix daemon must have a separate inode'
  cmp -s "$running" "$public" || die 'the private Nix daemon differs from the verified executable'
}

# Check the live Foundation service, including the worker behind a companion.
# The daemon needs its own mount namespace, but GC must see host processes.
check_uki_daemon() {
  local proc=$1 state=$2 data=$3
  [[ $proc/root -ef $state/rootfs && $proc/root/nix -ef $data &&
     $proc/root/.finite-nix -ef $state/control &&
     $proc/ns/pid -ef /proc/self/ns/pid &&
     -e $proc/ns/mnt && ! $proc/ns/mnt -ef /proc/self/ns/mnt ]] &&
    grep -Fxq $'Uid:\t0\t0\t0\t0' "$proc/status" &&
    grep -Fxq $'NoNewPrivs:\t1' "$proc/status" &&
    grep -Fxq '0::/system.slice/finite-nix-daemon.service' "$proc/cgroup" &&
    grep -zFxq 'FINITE_DAKOTA_NO_KVM=1' "$proc/environ" &&
    grep -zFxq 'FINITE_DAKOTA_REQUIRE_USERNS=1' "$proc/environ"
}

# Guest checks use the same receipt and file validation as provisioning.
check_provider_runtime() {
  local pid=$1 receipt=$2 runtime library group worker root executable
  local -a workers
  case ${3:-stock} in stock|uki) ;; *) die 'unknown Nix guest environment' ;; esac
  [[ $pid =~ ^[1-9][0-9]*$ ]] || die 'missing Nix service PID'
  runtime=$(jq -er .runtime "$receipt")
  library=$(jq -er .library "$receipt")
  executable=$runtime/bin/nix
  case $(jq -er .provider "$receipt") in
    community)
      workers=("$pid")
      executable=$(community_daemon "$runtime")
      if [[ ${3:-stock} == uki && $executable != /.finite-nix/build-hook/nix-daemon ]]; then
        die 'missing Foundation daemon preparation'
      fi ;;
    determinate)
      printf '%s  %s\n' "$(jq -er .companionSha256 "$receipt")" "/proc/$pid/exe" |
        sha256sum --check --status || die 'unexpected running Determinate companion'
      if [[ ${3:-stock} == uki ]]; then
        check_uki_daemon "/proc/$pid" /var/lib/finite-nix /var/home/nix ||
          die 'incorrect Foundation companion identity, mounts or sandbox settings'
      fi
      group=$(systemctl show --value --property=ControlGroup finite-nix-daemon.service)
      [[ $group == /system.slice/finite-nix-daemon.service ]] || die 'unexpected Nix service cgroup'
      mapfile -t workers < "/sys/fs/cgroup$group/cgroup.procs" ;;
    *) die 'unknown running Nix provider' ;;
  esac
  for worker in "${workers[@]}"; do
    root=/proc/$worker/root
    [[ $worker =~ ^[1-9][0-9]*$ && /proc/$worker/exe -ef $root$executable ]] || continue
    verify_runtime_files "$root/nix/store" "$receipt"
    if [[ $executable == /.finite-nix/* ]]; then
      check_private_daemon "/proc/$worker/exe" "$root$executable" "$root$runtime/bin/nix"
    fi
    if check_mapped_library "$root$library" "/proc/$worker/maps"; then
      if [[ ${3:-stock} == uki ]]; then
        check_uki_daemon "/proc/$worker" /var/lib/finite-nix /var/home/nix ||
          die 'incorrect Foundation daemon identity, mounts or sandbox settings'
      fi
      return 0
    fi
  done
  die 'no active Nix daemon mapped the verified store library'
}

# Never adopt a home directory, an unknown store, or another provider's tree.
validate_data() {
  local data=$1 control=$2 provider=$3 receipt=$4
  [[ ! -L $data && ! -L $control && ! -L $control/runtime.json ]] ||
    die 'unexpected symbolic link in Nix state'
  if [[ -e $data ]]; then
    [[ -d $data && -f $data/.finite-provider && ! -L $data/.finite-provider &&
       $(< "$data/.finite-provider") == "$provider" && -f $control/runtime.json ]] ||
      die 'refusing an unmanaged or different provider store'
  elif [[ -e $control/ready ]]; then
    die 'the installed Nix store is missing'
  fi
  if [[ -e $control/runtime.json ]]; then
    cmp -s "$receipt" "$control/runtime.json" ||
      die 'the installer cannot overwrite an active runtime. For Finite GNOME Determinate use sudo determinate-nixd upgrade'
  fi
}

check_directory() {
  local path=$1
  [[ ! -L $path && -d $path && $(stat -c %u -- "$path") == 0 &&
     $((8#$(stat -c %a -- "$path") & 022)) == 0 ]] ||
    die "unsafe directory: $path"
}

# Dakota's systemd-resolved replaces the stub on network changes. A file
# bind pins the deleted inode, which Nix cannot bind again in a fixed-output
# build. Resolve the name through the daemon's existing read-only /run.
prepare_resolver() {
  local host=$1 target=$2 link stub=run/systemd/resolve/stub-resolv.conf
  if [[ -L $host ]]; then
    IFS= read -r -d '' link < <(readlink -z -- "$host") || die 'cannot read host resolver link'
  fi
  if [[ ${link:-} == "/$stub" || ${link:-} == "../$stub" ]]; then
    if [[ ! -L $target ]]; then
      # A migrated private root can retain systemd's empty bind target.
      if [[ -e $target ]]; then
        [[ -f $target && ! -s $target && $(stat -c %u:%g:%h -- "$target") == 0:0:1 &&
           $((8#$(stat -c %a -- "$target") & 022)) == 0 ]] || die 'unsafe daemon resolver placeholder'
      fi
      ln -sfT "../$stub" "$target" || die 'cannot install daemon resolver link'
    fi
    IFS= read -r -d '' link < <(readlink -z -- "$target") || die 'expected a daemon resolver link'
    [[ $link == "../$stub" && $(stat -c %u:%g:%h -- "$target") == 0:0:1 ]] ||
      die 'unexpected daemon resolver link'
  else
    # Preserve the original read-only mapping on custom installations.
    [[ ! -L $target ]] || die 'unexpected daemon resolver override'
    printf '%s' '-/etc/resolv.conf:/etc/resolv.conf'
  fi
}

check_native_mount() {
  local target=$1 source=$2
  [[ -d $target && ! -L $target && ! -L $source ]] || die 'unsafe native Nix mount'
  if mountpoint -q "$target"; then
    # For an active bind mount systemd can report the backing device in What.
    # Verify the actual directory, not just the device shared by all of /var.
    [[ $target -ef $source ]] || die 'another store is mounted on /nix'
    systemctl is-active --quiet nix.mount || die 'inactive native Nix mount'
  else
    [[ $(systemctl show -p What --value nix.mount) == "$source" ]] ||
      die 'use a matching Foundation UKI with the standard Nix mount'
  fi
}

start_native_mount() {
  systemctl start nix.mount
  mountpoint -q /nix || die 'nix.mount did not mount /nix'
  [[ /nix -ef $1 && ! -L /nix && ! -L $1 ]] || die 'wrong native Nix mount'
}

# The Foundation oneshot remains active after exit. Refresh its checks and
# private executables on the next activation if we have to reseed the store.
stop_native_preparation() {
  if [[ -f /usr/lib/systemd/system/finite-nix-prepare.service ]]; then
    systemctl stop finite-nix-prepare.service
  fi
}

install_upgrader() {
  if $native && [[ $provider == determinate && ! -e /usr/libexec/finite-nix-prepare-executables ]]; then
    bash "$kit/upgrader/scripts/dakota/install-determinate-upgrader.sh" --provision
  fi
}

select_provider() {
  provider=determinate
  migrate=false
  case $# in
    1) ;;
    2) [[ $2 == --migrate-storage ]] || die 'expected --migrate-storage'
       migrate=true ;;
    3) [[ $2 == --provider && ( $3 == determinate || $3 == community ) ]] ||
         die 'expected --provider determinate or --provider community'
       provider=$3 ;;
    *) die 'usage: provision-nix.sh KIT [--provider determinate|community | --migrate-storage]' ;;
  esac
}

if [[ ${BASH_SOURCE[0]} != "$0" ]]; then
  return
fi

set -Eeuo pipefail
umask 022
select_provider "$@"
[[ $EUID == 0 && $(id -g) == 0 ]] ||
  die 'run as root:root with the verified staged payload directory'
kit=$(realpath -e -- "$1")
namespace=$kit/provision-nix-namespace.sh
payload=$kit/usr/lib/finite/dakota-nix/payload
pin=$kit/determinate-nix.json
companion=$kit/usr/bin/determinate-nixd
sockets=(finite-nix-daemon.socket)
if [[ $provider == community ]]; then
  payload+=-community
  pin=$kit/community-nix.json
else
  sockets+=(finite-nix-companion.socket)
fi
receipt=$payload/runtime.json
state=/var/lib/finite-nix
data=/var/home/nix
control=$state/control
rootfs=$state/rootfs
units=/etc/systemd/system

bwrap=
for candidate in /usr/bin/bwrap /usr/libexec/flatpak-bwrap; do
  if [[ -f $candidate && -x $candidate && $(stat -Lc '%u' -- "$candidate") == 0 ]]; then
    resolved=$(realpath -e -- "$candidate")
    [[ $resolved == /usr/* && $((8#$(stat -Lc '%a' -- "$candidate") & 022)) == 0 ]] || continue
    bwrap=$candidate
    break
  fi
done
[[ -n $bwrap ]] || die 'Dakota needs the vendor Bubblewrap executable (/usr/bin/bwrap or /usr/libexec/flatpak-bwrap)'
[[ $(< "$payload/provider") == "$provider" && -s $payload/registration && -d $payload/store ]]
[[ -f $namespace && -s $kit/nix-seed.sh && -s $kit/nix-sysusers.conf && -s $kit/host.conf ]]
read -r runtime < "$payload/runtime"
verify_runtime_receipt "$provider" "$runtime" "$pin" "$receipt"
verify_runtime_files "$payload/store" "$receipt"
if [[ $provider == community ]]; then
  [[ ! -e $units/finite-nix-companion.socket && ! -L $units/finite-nix-companion.socket && ! -e $control/determinate-nixd ]] ||
    die 'refusing to replace an existing Determinate installation'
  daemon=$(community_daemon "$runtime")
else
  printf '%s  %s\n' "$(jq -er .companionSha256 "$receipt")" "$companion" |
    sha256sum --check --status || die 'the staged companion does not match the receipt'
  daemon="/.finite-nix/determinate-nixd --nix-bin $runtime/bin daemon"
fi

for path in "$state" /var/home; do
  if [[ ! -e $path && ! -L $path ]]; then install -d -m 0755 "$path"; fi
  check_directory "$path"
done
# The installer convention must never displace an existing home directory.
homes=$(getent passwd)
while IFS=: read -r _ _ _ _ _ home _; do
  [[ ${home%/} != /home/nix && ${home%/} != "$data" ]] || die 'the Nix directory belongs to a user'
done <<< "$homes"
native=false
if [[ -f /usr/lib/systemd/system/nix.mount ]]; then
  check_native_mount /nix "$data"
  native=true
elif [[ -e /nix || -L /nix ]]; then
  die 'unexpected existing host /nix'
fi
[[ ! -L $state/.provision.lock ]] || die 'invalid lock file'
exec 9>"$state/.provision.lock"
flock -n 9 || die 'another provisioning operation is running'
if $migrate; then
  source "$kit/provision-nix-migrate.sh"
  migrate_storage "$state" "$data" "$units" "$receipt" "$runtime"
elif [[ -e $state/data || -L $state/data ]]; then
  die 'legacy Nix data found; run the verified kit with --migrate-storage offline'
fi
for path in "$data" "$control" "$rootfs" "$state/bin"; do
  if [[ -e $path || -L $path ]]; then check_directory "$path"; fi
done
validate_data "$data" "$control" "$provider" "$receipt"
if mountpoint -q /nix; then
  [[ /nix -ef $data ]] || die 'another store is mounted on /nix'
fi
verify_seed_ownership "$payload" "$data"
# Before running the staged nix-store, check either output already present
# on disk. A partial seed can have one output without the other.
if [[ -f $control/ready ]]; then
  verify_runtime_files "$data/store" "$receipt"
else
  verify_runtime_files "$data/store" "$receipt" partial
fi

systemd-sysusers "$kit/nix-sysusers.conf"
expected_gid=$(awk '$1 == "g" && $2 == "nixbld" {print $3}' "$kit/nix-sysusers.conf")
[[ $expected_gid =~ ^[0-9]+$ ]] || die 'the reviewed build group lacks a numeric ID'
mapfile -t accounts < <(awk '$1 == "u" && $2 ~ /^nixbld-[0-9]+$/ {print $2, $3}' "$kit/nix-sysusers.conf")
group=$(getent group nixbld)
[[ $(cut -d: -f3 <<< "$group") == "$expected_gid" ]] ||
  die 'the configured nixbld group does not use the expected ID'
IFS=, read -r -a group_members <<< "${group##*:}"
(( ${#accounts[@]} > 0 && ${#accounts[@]} == ${#group_members[@]} )) ||
  die 'the nixbld group contains a different set of build accounts'
for specification in "${accounts[@]}"; do
  read -r name ids <<< "$specification"
  [[ $ids =~ ^[0-9]+:[0-9]+$ && ${ids#*:} == "$expected_gid" ]] ||
    die "the reviewed build account $name lacks numeric IDs"
  account=$(getent passwd "$name")
  [[ $(cut -d: -f3-4 <<< "$account") == "$ids" && ,${group##*:}, == *",$name,"* ]] ||
    die "the $name build account differs from the reviewed allocation"
done
if [[ -f $control/ready ]]; then
  [[ -s $data/var/nix/db/db.sqlite && -x $data/${runtime#/nix/}/bin/nix ]] ||
    die 'the installed Nix store is incomplete'
  if $native; then start_native_mount "$data"; fi
  # /etc is deployment-specific. A rollback can lack the other deployment's units.
  if [[ -f $units/finite-nix-daemon.service && -f $units/finite-nix-daemon.socket &&
        ( $provider == community || -f $units/finite-nix-companion.socket ) ]]; then
    install_upgrader
    systemctl enable --now "${sockets[@]}"
    timeout 60 "$state/bin/nix" store ping --store daemon
    exit 0
  fi
fi
if [[ -f $units/finite-nix-daemon.service ]]; then
  systemctl stop finite-nix-daemon.service "${sockets[@]}"
  stop_native_preparation
fi
install -d -m 0755 "$control" "$control/config" "$rootfs" "$state/bin"
if [[ -e $rootfs/etc || -L $rootfs/etc ]]; then check_directory "$rootfs/etc"; fi
install -d -m 0755 "$rootfs"/{dev,etc,proc,run,sys,tmp,usr,nix,.finite-nix}
resolver_bind=$(prepare_resolver /etc/resolv.conf "$rootfs/etc/resolv.conf")
install -m 0444 "$receipt" "$control/runtime.json"
if [[ ! -e $data ]]; then
  mkdir -m 0755 "$data"
  printf '%s\n' "$provider" > "$data/.finite-provider"
fi
printf '%s\n' "$runtime" > "$control/runtime"
printf '%s\n' "$bwrap" > "$control/bwrap"
if [[ $provider == determinate ]]; then
  install -m 0555 "$companion" "$control/determinate-nixd"
fi
install -m 0555 "$namespace" "$control/provision-nix-namespace.sh"
install -m 0444 "$kit/nix-seed.sh" "$control/nix-seed.sh"
install -m 0444 "$kit/host.conf" "$control/config/finite-host.conf"
cat > "$control/config/nix.conf" <<'CONF'
include nix.custom.conf
CONF
cat > "$control/config/nix.custom.conf" <<'CONF'
include finite-host.conf
experimental-features = nix-command flakes
trusted-users = root
allowed-users = *
require-sigs = true
sandbox = true
CONF
for path in /bin /sbin /lib /lib64; do
  if [[ -L $path ]]; then ln -sfn -- "$(readlink -- "$path")" "$rootfs$path"; fi
done

"$control/provision-nix-namespace.sh" seed "$payload"
verify_seed_ownership "$payload" "$data"
verify_runtime_files "$data/store" "$receipt"
for tool in finite-nix nix nix-store nix-build nix-env nix-shell nix-instantiate nix-collect-garbage; do
  ln -sfn -- ../control/provision-nix-namespace.sh "$state/bin/$tool"
done

cat > "$units/finite-nix-daemon.socket" <<UNIT
[Unit]
Description=Finite shared Nix socket
RequiresMountsFor=$data

[Socket]
FileDescriptorName=nix-daemon.socket
ListenStream=$data/var/nix/daemon-socket/socket
SocketMode=0666
RemoveOnStop=true

[Install]
WantedBy=sockets.target
UNIT
if [[ $provider == determinate ]]; then
cat > "$units/finite-nix-companion.socket" <<UNIT
[Unit]
Description=Finite Determinate Nix companion socket
RequiresMountsFor=$data

[Socket]
FileDescriptorName=determinate-nixd.socket
ListenStream=$data/var/determinate/determinate-nixd.socket
Service=finite-nix-daemon.service
RemoveOnStop=true

[Install]
WantedBy=sockets.target
UNIT
fi
cat > "$units/finite-nix-daemon.service" <<UNIT
[Unit]
Description=Finite shared $provider Nix daemon
Requires=${sockets[*]}
After=${sockets[*]}

[Service]
RootDirectory=$rootfs
MountAPIVFS=yes
BindReadOnlyPaths=/usr /etc/passwd /etc/group -/etc/nsswitch.conf -/etc/hosts ${resolver_bind} -/etc/ssl -/etc/pki
# Resolve users' indirect GC roots without granting the daemon a writable home tree.
BindReadOnlyPaths=/run /var -/home
BindReadOnlyPaths=$control:/.finite-nix
BindPaths=$data:/nix $control/config:/etc/nix
TemporaryFileSystem=/tmp:mode=1777
ExecStart=$daemon
LimitNOFILE=1048576
LimitSTACK=64M
TasksMax=1048576
UNIT
systemctl daemon-reload
if $native; then start_native_mount "$data"; fi
if $migrate; then
  "$state/bin/finite-nix" namespace /usr/bin/env NIX_REMOTE=local "$runtime/bin/nix-store" --verify --check-contents
fi
systemctl enable --now "${sockets[@]}"
timeout 60 "$state/bin/nix" store ping --store daemon
install_upgrader
touch "$control/ready"
