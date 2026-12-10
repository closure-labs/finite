#!/usr/bin/env bash
# This overlay is exclusively for an isolated disposable VM candidate.
set -euo pipefail
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
output=${1:?usage: qualify-prepare.sh <new-overlay-directory> <bash-store-path> <second-store-path> [--home | --gnome | --extended]}
bash_path=${2:?signed Bash cache path required}
second_path=${3:?second signed cache path required}
[[ ( $# == 3 || ( $# == 4 && ( $4 == --home || $4 == --gnome || $4 == --extended ) ) ) && ! -e $output && ! -L $output ]]
timeout=35min
if [[ $# == 4 ]]; then timeout=150min; fi
if [[ ! $bash_path =~ ^/nix/store/[0-9a-z]{32}-bash-[A-Za-z0-9+._-]+$ ||
      ! $second_path =~ ^/nix/store/[0-9a-z]{32}-[A-Za-z0-9+._-]+$ ||
      $second_path == "$bash_path" ]]; then
  echo 'The Dakota fixture needs two distinct Nix store paths, with Bash first.' >&2
  exit 2
fi
mkdir -m 0700 -- "$output"
install -D -m 0755 "$root/qualify-guest.sh" "$output/usr/libexec/finite/dakota-qualify"
install -d "$output/usr/lib/bootc/kargs.d" "$output/usr/lib/sysusers.d" \
  "$output/usr/lib/systemd/system/multi-user.target.wants" "$output/usr/lib/finite/dakota-qualification"
if [[ ${4:-} == --gnome || ${4:-} == --extended ]]; then
  install -m 0755 "$root/qualify-gnome.sh" "$output/usr/libexec/finite/dakota-qualify-gnome"
  install -m 0644 "$root/qualify-gnome.py" \
    "$root/../bluebuild/"{check-gnome-session.py,check-gnome-portals.py,gnome_portal_dialog.py} \
    "$output/usr/lib/finite/dakota-qualification/"
fi
if [[ ${4:-} == --extended ]]; then
  install -m 0755 "$root/qualify-lifecycle.sh" "$output/usr/libexec/finite/dakota-qualify-lifecycle"
fi
cat > "$output/usr/lib/bootc/kargs.d/99-finite-dakota-qualification.toml" <<'CONFIG'
kargs = ["console=ttyS0,115200n8", "finite.dakota.qualify=1", "rd.plymouth=0", "plymouth.enable=0", "systemd.unit=multi-user.target", "systemd.mask=dakota-secure-boot-update.service"]
CONFIG
cat > "$output/usr/lib/sysusers.d/finite-dakota-qualification.conf" <<'CONFIG'
u finite-qa-a 39901 "Disposable Finite qualification user A" /var/home/finite-qa-a /usr/bin/bash
u finite-qa-b 39902 "Disposable Finite qualification user B" /var/home/finite-qa-b /usr/bin/bash
CONFIG
cat > "$output/usr/lib/systemd/system/finite-dakota-qualification.service" <<UNIT
[Unit]
Description=Collect disposable Dakota qualification evidence
ConditionVirtualization=vm
ConditionKernelCommandLine=finite.dakota.qualify=1
Wants=nix-daemon.socket network-online.target
After=nix-daemon.socket network-online.target systemd-sysusers.service

[Service]
Type=oneshot
ExecStart=/usr/libexec/finite/dakota-qualify
TimeoutStartSec=$timeout
StandardOutput=journal+console
StandardError=journal+console
UNIT
ln -s ../finite-dakota-qualification.service \
  "$output/usr/lib/systemd/system/multi-user.target.wants/finite-dakota-qualification.service"
printf '%s\n%s\n' "$bash_path" "$second_path" > "$output/usr/lib/finite/dakota-qualification/cache-paths"
