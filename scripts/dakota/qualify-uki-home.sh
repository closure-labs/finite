#!/usr/bin/env bash
# The extra media is built on the same runner for a single disposable VM.
set -Eeuo pipefail
kit=${1:?expected read-only kit}
[[ $(< /sys/class/dmi/id/product_name) == 'Finite Dakota UKI Test' ]]
[[ $kit == /run/finite-qa-kit && -s $kit/home.export ]]
state=/var/lib/finite-uki-qa
read -r runtime < /var/lib/finite-nix/control/runtime
read -r home < "$kit/home"
[[ $home =~ ^/nix/store/[0-9a-z]{32}-home-manager-generation$ ]]
install -d -m 0700 "$state"
# Host-exported generation belongs to the test fixture. Do not add any signing
# key, change trusted-users, or open the guest to a network substituter.
NIX_REMOTE=local "$runtime/bin/nix-store" --import < "$kit/home.export" > "$state/imported"
grep -Fxq "$home" "$state/imported"
"$runtime/bin/nix-store" --verify-path "$home"
useradd --create-home --home-dir /var/home/finite-qa --user-group --shell /usr/bin/bash finite-qa
# Dakota's useradd can leave the replacement passwd inode labeled shadow_t.
# Restore only the public account file before the next daemon bind mount.
bundle=/usr/libexec/finite-selinux
[[ -f /etc/passwd && ! -L /etc/passwd && $(stat -c '%u:%h' /etc/passwd) == 0:1 ]]
[[ $(matchpathcon -n /etc/passwd) == system_u:object_r:passwd_file_t:s0 ]]
"$bundle/lib/ld-linux-x86-64.so.2" --library-path "$bundle/lib" "$bundle/bin/restorecon" /etc/passwd
matchpathcon -V /etc/passwd
uid=$(id -u finite-qa)
[[ $uid -gt 0 && $(stat -c %u /var/home/finite-qa) == "$uid" ]]
systemctl start "user@$uid.service"
session() {
    setpriv --reuid="$uid" --regid="$(id -g finite-qa)" --init-groups \
        env -i USER=finite-qa HOME=/var/home/finite-qa PATH=/usr/bin:/bin \
        XDG_RUNTIME_DIR="/run/user/$uid" DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$uid/bus" "$@"
}
for ((attempt=0; attempt<30; attempt++)); do
    if session systemctl --user show-environment >/dev/null 2>&1; then break; fi
    sleep 1
done
session systemctl --user show-environment >/dev/null
as_user() {
    session \
        systemd-run --user --quiet --wait --pipe --collect --expand-environment=no \
        --working-directory=/var/home/finite-qa \
        --setenv=HOME=/var/home/finite-qa --setenv=USER=finite-qa \
        --setenv=NIX_REMOTE=daemon --setenv=NIX_CONF_DIR=/var/lib/finite-nix/control/config \
        --setenv="PATH=$runtime/bin:/usr/bin:/bin" "$@"
}
as_user /usr/bin/nix store info --store daemon --json | jq -e '.trusted == false'
as_user "$home/activate"
[[ -L /var/home/finite-qa/.finite-qa && $(< /var/home/finite-qa/.finite-qa) == foundation ]]
printf '%s\n' "$home" > "$state/home"
echo FINITE_UKI_VM_FOUNDATION_ACTIVATED
