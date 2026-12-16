#!/usr/bin/bash
# QEMU credential. Only the observer can write to the qualification port.
set -Eeuo pipefail
# Also used by the local consumer corruption tests.
check_consumer() {
  local config=$1 finite=$2 revision=$3 file
  [[ -d $config && ! -L $config && -O $config ]]
  for file in flake.nix flake.lock foundation.json finite-template.json profile.json customize.nix modules/local.nix; do
    [[ -f $config/$file && -s $config/$file && ! -L $config/$file && -O $config/$file && -w $config/$file ]]
  done
  jq -se 'length == 1 and (.[0] | .schema == 4 and .foundation == "bluefin-gnomeos" and
    .identity.username == "finite-desktop" and .identity.homeDirectory == "/var/home/finite-desktop")' \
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
home=/var/home/$account
if [[ $phase == begin ]]; then
  [[ ! -e $home && ! -L $home ]]
  useradd --create-home --home-dir "$home" --user-group --shell /usr/bin/bash "$account"
  [[ ! -e $home/.config/home-manager && ! -L $home/.config/home-manager ]]
fi
uid=$(id -u "$account")
gid=$(id -g "$account")
[[ $uid -ge 1000 && $uid -lt 60000 && $gid -ne 0 && $(stat -c %u -- "$home") == "$uid" ]]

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
  local expected_uid=$1 revision=$2 phase=$3
  local finite=/var/lib/finite-nix/home-tools/share/finite
  local config=$HOME/.config/home-manager file generation link
  [[ $UID == "$expected_uid" && $EUID == "$expected_uid" && $USER == finite-desktop ]]
  [[ $HOME == /var/home/finite-desktop && /nix -ef /var/home/nix ]]
  [[ /proc/self/fd/0 -ef /dev/null && -S /proc/self/fd/1 && -S /proc/self/fd/2 ]]
  [[ ! -w /dev/virtio-ports/org.finite.qualification ]]
  for file in nix foundation finite-configure nh; do
    [[ -x $(type -P "$file") ]]
  done
  foundation home --help
  finite-configure --help
  nh --version
  nix store info --store daemon --json | jq -se 'length == 1 and .[0].url == "daemon" and .[0].trusted == false'
  check_consumer "$config" "$finite" "$revision"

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

step=manager
manager=user@$uid.service
systemctl start "$manager"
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
  step=activation
  # Simulate a desktop session's lifetime. The real graphical target refuses
  # manual starts and must pull in the installed login service by itself.
  [[ $(session systemctl --user show -P ActiveState graphical-session.target) == inactive ]]
  [[ $(session systemctl --user show -P ExecMainStartTimestampMonotonic finite-home-first-login.service) == 0 ]]
  session systemd-run --user --quiet --unit=finite-desktop-session.service \
    --property=BindsTo=graphical-session.target --property=After=graphical-session.target \
    --property=StandardInput=null --property=StandardOutput=null --property=StandardError=null \
    /usr/bin/sleep infinity >/dev/null
  session systemctl --user is-active --quiet graphical-session.target
  # The host bounds the entire connected boot. Leave slow downloads time
  # to complete but report failures immediately without streaming the journal.
  while [[ $(session systemctl --user show -P ActiveState finite-home-first-login.service) == activating ]]; do
    sleep 2
  done
  succeeded finite-home-first-login.service
  session systemctl --user is-active --quiet finite-desktop-session.service
  session systemctl --user is-active --quiet graphical-session.target
  activated=true
fi

step=verification
as_user /usr/bin/bash -peuo pipefail -c "$(declare -f check_consumer check_home)"$'\ncheck_home "$@"' check "$uid" "$revision" "$phase"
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
