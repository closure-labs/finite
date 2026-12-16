#!/usr/bin/bash
# QEMU credential. Only the observer can write to the qualification port.
set -Eeuo pipefail
# Also used by the local consumer corruption tests.
check_consumer() {
  local config=$1 finite=$2 revision=$3 expected_home=$4 file
  [[ $expected_home == /home/finite-desktop || $expected_home == /var/home/finite-desktop ]]
  [[ -d $config && ! -L $config && -O $config ]]
  for file in flake.nix flake.lock foundation.json finite-template.json profile.json customize.nix modules/local.nix; do
    [[ -f $config/$file && -s $config/$file && ! -L $config/$file && -O $config/$file && -w $config/$file ]]
  done
  jq -se --arg home "$expected_home" 'length == 1 and (.[0] | .schema == 4 and .foundation == "bluefin-gnomeos" and
    .identity.username == "finite-desktop" and .identity.homeDirectory == $home)' \
    "$config/profile.json"
  jq -se --arg rev "$revision" --slurpfile pin "$finite/foundation-source.json" \
    --slurpfile info "$config/foundation.json" '
    .[0] as $lock | $lock.nodes[$lock.nodes[$lock.root].inputs.foundation].locked as $locked |
    length == 1 and ($pin | length == 1) and ($info | length == 1) and
    $locked.owner == "closure-labs" and $locked.repo == "foundation" and
    $locked.rev == $rev and $pin[0].rev == $rev and $info[0].rev == $rev and
    ($locked.narHash | type == "string") and $locked.narHash == $pin[0].narHash and
    $locked.narHash == $info[0].narHash' "$config/flake.lock"
  for file in flake.nix flake.lock finite-template.json foundation.json modules/local.nix; do
    cmp "$config/$file" "$finite/home-manager-template/$file"
  done
}

# Nix builders are locked service identities in the regular UID range.
# Refuse a pre-created desktop account before the host drives Initial Setup.
no_desktop_users() {
  awk -F: '$1 == "finite-desktop" {exit 1}
    $3 >= 1000 && $3 < 60000 && !($1 == "nixbld-" ($3 - 30000) &&
      $3 >= 30001 && $3 <= 30010 && $4 == 30000 &&
      $6 == "/var/empty" && $7 == "/usr/bin/false") {exit 1}'
}

active_wayland() {
  local sid properties field
  sid=$(loginctl show-seat seat0 -P ActiveSession) || return
  [[ $sid =~ ^[[:alnum:]]+$ ]] || return
  properties=$(loginctl show-session "$sid" -p Active -p Remote -p Seat -p Type -p Class -p Name -p User -p Service) || return
  for field in Active=yes Remote=no Seat=seat0 Type=wayland; do
    grep -Fxq "$field" <<< "$properties" || return
  done
  printf '%s\n' "$properties"
}

owned_executable() {
  local pid=$1 owner=$2 executable=$3
  [[ $pid =~ ^[1-9][0-9]*$ && $owner =~ ^[1-9][0-9]*$ && /proc/$pid/exe -ef $executable ]] || return
  grep -qxE "Uid:[[:space:]]+$owner([[:space:]]+$owner){3}" "/proc/$pid/status"
}

setup_running() {
  local properties owner dir
  properties=$(active_wayland) || return
  grep -Fxq Class=greeter <<< "$properties" || return
  grep -Fxq Service=gdm-launch-environment <<< "$properties" || return
  owner=$(sed -n 's/^User=//p' <<< "$properties")
  for dir in /proc/[0-9]*; do
    if owned_executable "${dir##*/}" "$owner" /usr/libexec/gnome-initial-setup; then return 0; fi
  done
  return 1
}

desktop_running() {
  local properties field result
  properties=$(active_wayland) || return
  for field in Class=user Name=finite-desktop "User=$uid"; do
    grep -Fxq "$field" <<< "$properties" || return
  done
  # Initial Setup may hand off via GDM autologin. On the connected boot
  # the host must actually log in to the existing account with its password.
  if ! grep -Fxq Service=gdm-password <<< "$properties"; then
    [[ $phase == begin ]] || return
    grep -Fxq Service=gdm-autologin <<< "$properties" || return
  fi
  session systemctl --user is-active --quiet graphical-session.target || return
  session systemctl --user is-active --quiet gnome-session.target || return
  result=$(session busctl --user call org.freedesktop.DBus /org/freedesktop/DBus \
    org.freedesktop.DBus GetConnectionUnixProcessID s org.gnome.Shell) || return
  [[ $result =~ ^u\ ([1-9][0-9]*)$ ]] || return
  owned_executable "${BASH_REMATCH[1]}" "$uid" /usr/bin/gnome-shell
}

if [[ ${BASH_SOURCE[0]} != "$0" ]]; then return; fi
umask 077
phase=${1:?expected installed Dakota qualification phase}
[[ $# == 1 && $phase =~ ^(begin|tpm|recovery|stage|updated|rolled-back|desktop)$ ]]
step=identity
trap 'printf "Dakota Foundation %s failed during %s at line %s\n" "$phase" "$step" "$LINENO" >&2' ERR
[[ $EUID == 0 && $(systemd-detect-virt --vm) =~ ^(qemu|kvm)$ ]]
[[ $(< /sys/class/dmi/id/product_name) == 'Finite Dakota Qualification' ]]
[[ $(< /sys/class/dmi/id/product_serial) == "finite-dakota-iso-$phase" ]]
[[ ! -e /nix && ! -L /nix && " $(< /proc/cmdline) " != *" dakota.live "* ]]
revision=$(< "${CREDENTIALS_DIRECTORY:?}/finite-foundation-revision")
provider=$(< /var/home/nix/.finite-provider)
[[ $revision =~ ^[0-9a-f]{40}$ && $provider =~ ^(determinate|community)$ ]]

step=account
account="finite-desktop"
if [[ $phase == begin ]]; then
  step=setup
  no_desktop_users < /etc/passwd
  [[ ! -e /var/home/$account && ! -L /var/home/$account ]]
  for ((attempt=0; attempt<600; attempt++)); do
    if setup_running 2>/dev/null; then break; fi
    sleep 1
  done
  setup_running
  no_desktop_users < /etc/passwd
  # The host sends no setup input until the real wizard is on seat0.
  printf '\nFINITE_DAKOTA_BOOT_STAGE graphical-setup-ready\n' >&2
  for ((attempt=0; attempt<1200; attempt++)); do
    # useradd can publish the passwd record before it finishes the home.
    if [[ -d /var/home/$account ]] && getent passwd "$account" >/dev/null &&
       [[ $(stat -c %u -- "/var/home/$account") == "$(id -u "$account")" ]]; then break; fi
    sleep 1
  done
fi
step=account
uid=$(id -u "$account")
gid=$(id -g "$account")
home=$(getent passwd "$account" | cut -d: -f6)
# Dakota bind mounts /var/home at /home. Require the real passwd spelling
# in both the user manager and the generated Foundation profile.
[[ $uid -ge 1000 && $uid -lt 60000 && $gid -ne 0 ]]
[[ $home == /home/$account || $home == /var/home/$account ]]
[[ $home -ef /var/home/$account && ! -L $home && $(stat -c %u -- "$home") == "$uid" ]]

# The launcher stays outside the manager's mount namespace. Do not pass
# credentials, serial descriptors or the journal stream through to the test.
session() {
  setpriv --reuid="$uid" --regid="$gid" --init-groups \
    env -i USER="$account" HOME="$home" PATH=/usr/bin:/bin XDG_RUNTIME_DIR="/run/user/$uid" \
    DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$uid/bus" "$@" </dev/null 2>/dev/null
}

as_user() {
  session systemd-run --user --quiet --wait --collect --expand-environment=no \
    --property=StandardInput=null --property=StandardOutput=journal --property=StandardError=journal \
    --working-directory="$home" "$@" >/dev/null
}

succeeded() {
  local unit=$1
  session systemctl --user is-active --quiet "$unit"
  [[ $(session systemctl --user show -P Result "$unit") == success ]]
  [[ $(session systemctl --user show -P ExecMainStartTimestampMonotonic "$unit") =~ ^[1-9][0-9]*$ ]]
}

# Run these probes as a genuine child of the installed user manager. No
# test-supplied PATH, store mount, user-manager override or substitute flake.
check_home() {
  local expected_uid=$1 revision=$2 phase=$3 expected_home=$4
  local finite=/var/lib/finite-nix/home-tools/share/finite
  local config=$HOME/.config/home-manager file generation link
  [[ $UID == "$expected_uid" && $EUID == "$expected_uid" && $USER == finite-desktop ]]
  [[ $HOME == "$expected_home" && $HOME -ef /var/home/finite-desktop && /nix -ef /var/home/nix ]]
  [[ /proc/self/fd/0 -ef /dev/null && -S /proc/self/fd/1 && -S /proc/self/fd/2 ]]
  [[ ! -w /dev/virtio-ports/org.finite.qualification ]]
  for file in nix foundation finite-configure nh; do
    [[ -x $(type -P "$file") ]]
  done
  foundation home --help
  finite-configure --help
  nh --version
  nix store info --store daemon --json | jq -se 'length == 1 and .[0].url == "daemon" and .[0].trusted == false'
  check_consumer "$config" "$finite" "$revision" "$expected_home"

  # Exercise a real personal edit on every offline boot. Restore the exact
  # original as the user before the separate online first-login trial.
  local original=$finite/home-manager-template/customize.nix
  local marker='# Finite Dakota persistence test'
  case "$phase" in
    begin)
      cmp "$config/customize.nix" "$original"
      printf '\n%s\n' "$marker" >>"$config/customize.nix"
      ;;
    desktop)
      cmp "$config/customize.nix" "$original"
      [[ ! -e $config/.finite-activation-pending ]]
      link=$HOME/.local/state/home-manager/gcroots/current-home
      [[ -L $link && -x $link/activate && -L $link/home-path && -x $link/home-path/bin/foundation ]]
      generation=$(readlink -e "$link")
      [[ $generation =~ ^/nix/store/[0-9a-z]{32}-home-manager-generation$ ]]
      # A built generation alone would miss a broken profile or PATH.
      [[ -x $link/home-path/bin/home-manager && $(type -P home-manager) -ef $link/home-path/bin/home-manager ]]
      [[ $HOME/.nix-profile/bin/foundation -ef $link/home-path/bin/foundation ]]
      "$link/home-path/bin/foundation" home --help
      ;;
    *)
      cmp "$config/customize.nix" <(cat "$original"; printf '\n%s\n' "$marker")
      if [[ $phase == rolled-back ]]; then
        cat "$original" >"$config/customize.nix"
      fi
      ;;
  esac
  if [[ $phase != desktop ]]; then
    [[ -f $config/.finite-activation-pending && ! -e $HOME/.local/state/home-manager/gcroots/current-home ]]
  fi
}

manager=user@$uid.service
if [[ $phase == begin || $phase == desktop ]]; then
  step=session
  # The desktop boot includes the host's wait for GDM and password entry.
  # Its separate post-login deadline still bounds GNOME startup.
  for ((attempt=0; attempt<960; attempt++)); do
    if desktop_running 2>/dev/null; then break; fi
    sleep 1
  done
  desktop_running
  printf '\nFINITE_DAKOTA_BOOT_STAGE graphical-session-ready\n' >&2
else
  step=manager
  # The five intervening offline boots have no GUI interaction.
  systemctl start "$manager"
fi
step=manager
pid=$(systemctl show -P MainPID "$manager")
[[ $pid =~ ^[1-9][0-9]*$ && /proc/$pid/exe -ef /usr/lib/systemd/systemd ]]
grep -qxE "Uid:[[:space:]]+$uid([[:space:]]+$uid){3}" "/proc/$pid/status"
[[ /proc/$pid/root/nix -ef /var/home/nix && ! /proc/$pid/ns/mnt -ef /proc/1/ns/mnt ]]
step=seed
# Only default.target is responsible for starting the offline seeder.
for ((attempt=0; attempt<120; attempt++)); do
  if session systemctl --user is-active --quiet finite-home-seed.service; then break; fi
  if session systemctl --user is-failed --quiet finite-home-seed.service; then break; fi
  sleep 1
done
succeeded finite-home-seed.service
[[ " $(session systemctl --user show -P Wants default.target) " == *" finite-home-seed.service "* ]]
[[ " $(session systemctl --user show -P Wants graphical-session.target) " == *" finite-home-first-login.service "* ]]

activated=false
if [[ $phase == desktop ]]; then
  step=network
  as_user /usr/bin/curl -q --head --fail --silent --max-time 10 --retry 10 --retry-all-errors \
    --retry-delay 3 --retry-max-time 100 --output /dev/null https://cache.nixos.org/nix-cache-info
fi
if [[ $phase == begin || $phase == desktop ]]; then
  step=activation
  # GNOME must have started the service itself. Let the offline run
  # finish and leave its pending marker before editing the personal flake.
  unit="finite-home-first-login.service"
  for ((attempt=0; attempt<120; attempt++)); do
    if [[ $(session systemctl --user show -P ExecMainStartTimestampMonotonic "$unit") =~ ^[1-9][0-9]*$ ]]; then break; fi
    sleep 1
  done
  while [[ $(session systemctl --user show -P ActiveState "$unit") == activating ]]; do
    sleep 2
  done
  succeeded "$unit"
  desktop_running
  if [[ $phase == desktop ]]; then activated=true; fi
fi

step=verification
as_user /usr/bin/bash -peuo pipefail -c "$(declare -f check_consumer check_home)"$'\ncheck_home "$@"' check "$uid" "$revision" "$phase" "$home"
[[ ! -e /nix && ! -L /nix ]]
receipt=$(jq -cn --arg revision "$revision" --argjson activated "$activated" \
  '{revision:$revision, preset:"bluefin-gnomeos", user:"finite-desktop", seeded:true, sessionStore:true, activated:$activated}')
if [[ $phase == desktop ]]; then
  jq -cn --arg boot "$(< /proc/sys/kernel/random/boot_id)" --arg provider "$provider" --argjson foundation "$receipt" \
    '{marker:"FINITE_DAKOTA_DESKTOP",value:{bootID:$boot,provider:$provider,foundation:$foundation}}' \
    > /dev/virtio-ports/org.finite.qualification
  sync
  systemctl poweroff
else
  printf '%s\n' "$receipt"
fi
