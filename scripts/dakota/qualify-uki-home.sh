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
export FINITE_DAKOTA_NO_KVM=1
# Host-exported generation belongs to the test fixture. Do not add any signing
# key, change trusted-users, or open the guest to a network substituter.
NIX_REMOTE=local "$runtime/bin/nix-store" --import < "$kit/home.export" > "$state/imported"
grep -Fxq "$home" "$state/imported"
"$runtime/bin/nix-store" --verify-path "$home"
# The offline import runs after the boot-time relabel. Apply the same
# immutable-output contexts before the user manager executes that generation.
/usr/libexec/finite-nix-relabel
matchpathcon -V "$home/activate"
useradd --create-home --home-dir /var/home/finite-qa --user-group --shell /usr/bin/bash finite-qa
# useradd can leave both new public account files labeled shadow_t.
# Check the replacement inodes and expected labels before the next bind.
bundle=/usr/libexec/finite-selinux
for account_file in /etc/passwd /etc/group; do
    [[ -f $account_file && ! -L $account_file && $(stat -c '%u:%h' "$account_file") == 0:1 ]]
    [[ $(matchpathcon -n "$account_file") == system_u:object_r:passwd_file_t:s0 ]]
done
"$bundle/lib/ld-linux-x86-64.so.2" --library-path "$bundle/lib" "$bundle/bin/restorecon" /etc/passwd /etc/group
matchpathcon -V /etc/passwd /etc/group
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
        --setenv=FINITE_DAKOTA_NO_KVM=1 \
        --setenv=NIX_REMOTE=daemon --setenv=NIX_CONF_DIR=/var/lib/finite-nix/control/config \
        --setenv="PATH=$runtime/bin:/usr/bin:/bin" "$@"
}
as_user /usr/bin/nix store info --store daemon --json | jq -e '.trusted == false'
as_user "$home/activate"
[[ -L /var/home/finite-qa/.finite-qa && $(< /var/home/finite-qa/.finite-qa) == foundation ]]
printf '%s\n' "$home" > "$state/home"
echo FINITE_UKI_VM_FOUNDATION_ACTIVATED
