#!/usr/bin/env bash
# Read-only provider and socket probe for a disposable pilot guest.
set -euo pipefail
export PATH=/usr/sbin:/usr/bin
user=${1:?Supply the guest test account}
((EUID == 0))
uid=$(id -u "$user")
((uid != 0))
[[ $(cat /usr/share/finite/build-profile) == finite-native-fedora-nix-pilot ]]
[[ $(getenforce) == Enforcing ]]
grep -qx 'SecureBoot enabled' < <(mokutil --sb-state)
bootc status --json | jq -e '.status.booted.composefs |
  .bootType == "Uki" and .missingVerityAllowed == false' >/dev/null
[[ $(getent group nixbld | cut -d: -f3) == 30000 ]]
for number in {1..10}; do
  [[ $(id -u "nixbld-$number") == $((30000 + number)) ]]
  [[ $(id -g "nixbld-$number") == 30000 ]]
done
[[ /nix/store -ef /var/home/nix/store ]]
systemctl is-active --quiet nix.mount
systemctl is-active --quiet nix-daemon.socket
if systemctl is-active --quiet determinate-nixd.socket; then
  echo 'The Determinate socket is active in the Fedora pilot' >&2
  exit 1
fi

policy=/usr/lib/finite/fedora-nix-pilot
runuser -u "$user" -- env -i NIX_CONF_DIR="$policy" NIX_USER_CONF_FILES= \
  /usr/bin/nix --store daemon store ping
pid=$(systemctl show --value --property=MainPID nix-daemon.service)
[[ $pid =~ ^[1-9][0-9]*$ && /proc/$pid/exe -ef /usr/bin/nix-daemon ]]
grep -zFx "NIX_CONF_DIR=$policy" "/proc/$pid/environ" >/dev/null
rpm -q nix-core nix-daemon
printf '%s\n' 'The Fedora RPM daemon reached the persistent store with SELinux enforcing.'
