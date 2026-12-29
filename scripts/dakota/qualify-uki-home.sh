#!/usr/bin/env bash
# The extra media is built on the same runner for a single disposable VM.
set -Eeuo pipefail
trap 'printf "Foundation activation failed at line %s\n" "$LINENO" >&2' ERR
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
# This disposable UKI has no desktop installer. Run the generation's own
# Nami against the provisioned Nix store just for the offline activation.
nami=$(readlink -e "$home/home-path/bin/nami")
[[ $nami =~ ^/nix/store/[0-9a-z]{32}-nami-[0-9]+\.[0-9]+\.[0-9]+/bin/nami$ ]]
grep -Fxq "${nami%/bin/nami}" "$state/imported"
"$runtime/bin/nix-store" --verify-path "${nami%/bin/nami}"
[[ -s /nix/var/nix/db/db.sqlite && ! -e /run/nami && ! -L /run/nami ]]
systemd-run --quiet --collect --unit=finite-uki-nami.service --service-type=exec \
    --property=PrivateNetwork=yes --property=RuntimeDirectory=nami \
    --setenv="PATH=$runtime/bin:/usr/bin:/bin" --setenv=NIX_CONF_DIR=/var/lib/finite-nix/control/config \
    "$nami" daemon
trap 'systemctl stop finite-uki-nami.service' EXIT
for ((poll=0; poll<100; poll++)); do
    if [[ -S /run/nami/daemon.sock ]]; then break; fi
    sleep 0.1
done
[[ -S /run/nami/daemon.sock ]]
systemctl is-active --quiet finite-uki-nami.service
useradd --create-home --home-dir /var/home/finite-qa --user-group --shell /usr/bin/bash finite-qa
for account_file in /etc/passwd /etc/group; do
    [[ -f $account_file && ! -L $account_file && $(stat -c '%u:%h' "$account_file") == 0:1 ]]
done
uid=$(id -u finite-qa)
[[ $uid -gt 0 && $(stat -c %u /var/home/finite-qa) == "$uid" ]]
# The default PAM stack can grant CAP_WAKE_ALARM to user managers.
# Apply a temporary per-account drop-in, keeping the normal user@ PAM stack.
manager="user@$uid.service"
dropin=/run/systemd/system/$manager.d
[[ ! -e $dropin && ! -L $dropin ]]
for executable in /usr/lib/systemd/{finite-user-manager,systemd} /usr/bin/setpriv; do
    [[ -f $executable && -x $executable && $(stat -Lc %u "$executable") == 0 ]]
    (( (8#$(stat -Lc %a "$executable") & 022) == 0 ))
done
install -d -m 0755 "$dropin"
cat > "$dropin/50-finite.conf" <<'UNIT'
[Service]
ExecStart=
ExecStart=/usr/lib/systemd/finite-user-manager
UNIT
systemctl daemon-reload
systemctl start "$manager"
manager_pid=$(systemctl show --property=MainPID --value "$manager")
[[ $manager_pid =~ ^[1-9][0-9]+$ ]]
[[ /proc/$manager_pid/exe -ef /usr/lib/systemd/systemd ]]
verify_user_status() {
    local subject=$1 status field
    [[ $subject == manager || $subject == child ]]
    status=$(cat)
    grep -qxE "Uid:[[:space:]]+$uid([[:space:]]+$uid){3}" <<< "$status"
    grep -qxE 'NoNewPrivs:[[:space:]]+1' <<< "$status"
    for field in CapInh CapPrm CapEff CapAmb; do
        if ! grep -qxE "$field:[[:space:]]+0+" <<< "$status"; then
            printf 'Foundation %s failed the %s check\n' "$subject" "$field" >&2
            return 1
        fi
    done
}
verify_user_status manager < "/proc/$manager_pid/status"
session() {
    # Keep the launcher itself off the evidence port as well as its child.
    # pipefail propagates systemd-run's status through the diagnostic prefix.
    setpriv --reuid="$uid" --regid="$(id -g finite-qa)" --init-groups \
        env -i USER=finite-qa HOME=/var/home/finite-qa PATH=/usr/bin:/bin \
        XDG_RUNTIME_DIR="/run/user/$uid" DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$uid/bus" "$@" \
        </dev/null 2>&1 | sed 's/^/Foundation launcher | /'
}
for ((attempt=0; attempt<30; attempt++)); do
    if session systemctl --user show-environment >/dev/null 2>&1; then break; fi
    sleep 1
done
session systemctl --user show-environment >/dev/null
# systemd-run --pipe would hand the guest's evidence port to the user
# manager. Let systemd open journal streams in the user session instead.
# Relay diagnostics even on failure. Only the unit exit status proves success.
as_user() {
    local id unit line rc=0
    read -r id < /proc/sys/kernel/random/uuid
    unit="finite-qa-$id.service"
    session \
        systemd-run --user --quiet --wait --collect --expand-environment=no \
        --unit="$unit" --property=StandardInput=null \
        --property=StandardOutput=journal --property=StandardError=journal \
        --working-directory=/var/home/finite-qa \
        --setenv=HOME=/var/home/finite-qa --setenv=USER=finite-qa \
        --setenv=FINITE_DAKOTA_NO_KVM=1 \
        --setenv=NIX_REMOTE=daemon --setenv=NIX_CONF_DIR=/var/lib/finite-nix/control/config \
        --setenv="PATH=$runtime/bin:/usr/bin:/bin" "$@" || rc=$?
    journalctl --sync
    journalctl --boot --quiet --no-pager --output=cat \
        "_UID=$uid" "_SYSTEMD_USER_UNIT=$unit" _TRANSPORT=stdout |
        while IFS= read -r line; do
            printf 'Foundation user output | %s\n' "$line"
        done
    return "$rc"
}
# Check a real child of the user manager before running Nix or Home Manager.
# Read its own status directly. Never parse the journal as test evidence.
verify_activation_child() {
    local uid=$1
    [[ $(/usr/bin/id -u) == "$uid" ]]
    [[ /proc/self/fd/0 -ef /dev/null && -S /proc/self/fd/1 && -S /proc/self/fd/2 ]]
    verify_user_status child < /proc/self/status
}
as_user /usr/bin/bash -peuo pipefail -c \
    "$(declare -f verify_user_status verify_activation_child)"$'\nverify_activation_child "$1"' check "$uid"
echo FINITE_UKI_VM_RESTRICTED_USER_MANAGER
as_user /usr/bin/bash -peuo pipefail -c '
    /usr/bin/nix store info --store daemon --json |
        /usr/bin/jq -se "length == 1 and .[0].url == \"daemon\" and .[0].trusted == false"
'
as_user "$home/activate"
# Require a real user generation. An empty selection exercises the complete
# Foundation hooks without downloading apps or substituting a test catalog.
verify_nami_activation() {
    local cli=$1 generated=$2 user
    "$cli" status --json | /usr/bin/jq -se 'length == 1 and .[0].daemon == true'
    user=$("$cli" config --user path)
    grep -Eq '^[[:space:]]*\./foundation\.nami[[:space:]]*$' "$user"
    tail -n +2 "${user%/*}/foundation.nami" | cmp - "$generated"
    "$cli" history --json | /usr/bin/jq -se '
        length == 1 and (.[0] | length == 1 and .[0].current == true and .[0].packages == 0)'
}
as_user /usr/bin/bash -peuo pipefail -c \
    "$(declare -f verify_nami_activation)"$'\nverify_nami_activation "$1" "$2"' check "$nami" "$home/foundation.nami"
[[ -L /var/home/finite-qa/.finite-qa && $(< /var/home/finite-qa/.finite-qa) == foundation ]]
printf '%s\n' "$home" > "$state/home"
echo FINITE_UKI_VM_FOUNDATION_ACTIVATED
