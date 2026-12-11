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

if [[ ${BASH_SOURCE[0]} != "$0" ]]; then
  return
fi

set -Eeuo pipefail
umask 022
[[ $EUID == 0 && $(id -g) == 0 && $# == 1 ]] ||
  die 'run as root:root with the verified staged payload directory'
kit=$(realpath -e -- "$1")
script_dir=$(dirname -- "$(realpath -e -- "$0")")
namespace=$script_dir/provision-nix-namespace.sh
payload=$kit/usr/lib/finite/dakota-nix/payload
pin=$kit/determinate-nix.json
companion=$kit/usr/bin/determinate-nixd
receipt=$payload/runtime.json
state=/var/lib/finite-nix
data=$state/data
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
[[ $(< "$payload/provider") == determinate && -s $payload/registration && -d $payload/store ]]
[[ -f $namespace && -s $kit/nix-seed.sh && -s $kit/nix-sysusers.conf && -s $kit/host.conf ]]
read -r runtime < "$payload/runtime"
[[ $runtime =~ ^/nix/store/[0-9a-z]{32}-determinate-nix-([0-9]+\.[0-9]+\.[0-9]+)$ ]]
version=${BASH_REMATCH[1]}
library=$(jq -er '.library | strings' "$receipt")
[[ $library =~ ^/nix/store/[0-9a-z]{32}-determinate-nix-store-[0-9.]+/lib/libnixstore.so$ ]]
[[ $library == *"-determinate-nix-store-$version/lib/libnixstore.so" ]]
jq -e --slurpfile pin "$pin" --arg runtime "$runtime" --arg version "$version" '
  .schema == 1 and .runtime == $runtime and .version == $version and
  .version == $pin[0].version and .version == $pin[0].determinateNixd.version and
  .sourceRevision == $pin[0].nativeBackport.revision and .patchSha256 == $pin[0].nativeBackport.patchSha256 and
  .patchedSourceSha256 == $pin[0].nativeBackport.patchedSourceSha256 and
  .companionSha256 == $pin[0].determinateNixd.sha256 and
  ([.binarySha256, .librarySha256, .companionSha256] |
   all(.[]; type == "string" and test("^[0-9a-f]{64}$")))
' "$receipt" >/dev/null || die 'the Nix payload differs from the reviewed source and companion pins'
printf '%s  %s\n' \
  "$(jq -er .binarySha256 "$receipt")" "$payload/store/${runtime##*/}/bin/nix" \
  "$(jq -er .librarySha256 "$receipt")" "$payload/store/${library#/nix/store/}" \
  "$(jq -er .companionSha256 "$receipt")" "$companion" |
  sha256sum --check --status || die 'the staged Nix executable, library, or companion does not match the receipt'

[[ ! -L $state ]] || die 'the persistent state path is a symbolic link'
install -d -o root -g root -m 0755 "$state"
exec 9>"$state/.provision.lock"
flock -n 9 || die 'another provisioning operation is running'
if [[ -e $control/runtime.json ]]; then
  cmp -s "$receipt" "$control/runtime.json" ||
    die 'the installed Nix runtime differs; a runtime migration must be qualified separately'
fi
verify_seed_ownership "$payload" "$data"
# The sealed pilot receives the same browser aspect as a composed image.
# Older kits predate this companion. Composed images already ship the units.
browser_aspect=$script_dir/ipu-browser
if [[ -f $browser_aspect/install.sh && ! -f /usr/lib/systemd/system/finite-ipu-camera.service ]] &&
   /bin/sh "$browser_aspect/usr/libexec/finite/has-ipu-camera"; then
  /usr/bin/bash "$browser_aspect/install.sh"
fi
if [[ -e $control/ready ]]; then
  systemctl start finite-nix-daemon.socket finite-nix-companion.socket
  timeout 60 "$state/bin/nix" store ping --store daemon
  exit 0
fi

if [[ -e $control/runtime.json && -f $units/finite-nix-daemon.service ]]; then
  systemctl stop finite-nix-daemon.service finite-nix-daemon.socket finite-nix-companion.socket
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
install -d -m 0755 "$data" "$control" "$control/config" "$rootfs" "$state/bin"
install -d -m 0755 "$rootfs"/{dev,etc,proc,run,sys,tmp,usr,nix,.finite-nix}
printf '%s\n' determinate > "$data/.finite-provider"
printf '%s\n' "$runtime" > "$control/runtime"
printf '%s\n' "$bwrap" > "$control/bwrap"
install -m 0444 "$receipt" "$control/runtime.json"
install -m 0555 "$companion" "$control/determinate-nixd"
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
cat > "$units/finite-nix-daemon.service" <<UNIT
[Unit]
Description=Finite shared Determinate Nix daemon
Requires=finite-nix-daemon.socket finite-nix-companion.socket
After=finite-nix-daemon.socket finite-nix-companion.socket

[Service]
RootDirectory=$rootfs
MountAPIVFS=yes
BindReadOnlyPaths=/usr /etc/passwd /etc/group -/etc/nsswitch.conf -/etc/hosts -/etc/resolv.conf:/etc/resolv.conf -/etc/ssl -/etc/pki
# Resolve users' indirect GC roots without granting the daemon a writable home tree.
BindReadOnlyPaths=/run /var -/home
BindReadOnlyPaths=$control:/.finite-nix
BindPaths=$data:/nix $control/config:/etc/nix
TemporaryFileSystem=/tmp:mode=1777
ExecStart=/.finite-nix/determinate-nixd --nix-bin $runtime/bin daemon
LimitNOFILE=1048576
LimitSTACK=64M
TasksMax=1048576
UNIT
systemctl daemon-reload
systemctl enable --now finite-nix-daemon.socket finite-nix-companion.socket
timeout 60 "$state/bin/nix" store ping --store daemon
touch "$control/ready"
