#!/usr/bin/bash
# QEMU credential. Only the observer can write to the qualification port.
set -Eeuo pipefail
# Verify the command's filtered store source, not just the full flake
# checkout also included for offline personal profile generation.
check_foundation_bundle() {
  local bundle=$1 source=$2 file
  for file in home.py password_manager_requirements.py password-manager-setup; do
    [[ -f $bundle/scripts/$file && ! -L $bundle/scripts/$file ]] || return 1
    cmp -s "$bundle/scripts/$file" "$source/scripts/$file" || return 1
  done
}

# The qualified Foundation package supplies both the version and executable.
# Check the export and the actual client selected in the installed session.
check_nami_release() {
  local tools=$1 client=$2 number='(0|[1-9][0-9]*)' version reported
  [[ -x $client && $client -ef $tools/bin/nami ]] || return 1
  version=$(<"$tools/share/finite/nami-version") || return 1
  [[ $version =~ ^$number\.$number\.$number$ ]] || return 1
  reported=$("$client" --version) || return 1
  [[ $reported == "nami $version" ]]
}

# Run at export and again on the installed consumer. A correct locked
# revision can still leave a personal update following the wrong branch.
check_foundation_pin() {
  jq -se --arg rev "$3" --slurpfile pin "$2" --slurpfile info "$1/foundation.json" \
    --rawfile flake "$1/flake.nix" '
    .[0] as $lock | $lock.nodes[$lock.nodes[$lock.root].inputs.foundation] as $node |
    $pin[0] as $p | $info[0] as $i |
    ($p.upstreamBranch // $p.releaseTag // "main") as $ref |
    length == 1 and ($pin | length == 1) and ($info | length == 1) and
    ($rev | test("^[0-9a-f]{40}$")) and
    $p.rev == $rev and $i.rev == $rev and $node.locked.rev == $rev and
    ($p.narHash | type == "string") and $i.narHash == $p.narHash and $node.locked.narHash == $p.narHash and
    $i.version == $p.version and $i.upstreamBranch == $p.upstreamBranch and $i.releaseTag == $p.releaseTag and
    ($p.upstreamBranch == null or ($p.releaseTag == null and ($ref | test("^release-[0-9]+[.][0-9]+$")))) and
    $node.locked.type == "github" and $node.locked.owner == "closure-labs" and $node.locked.repo == "foundation" and
    $node.original == {type:"github", owner:"closure-labs", repo:"foundation", ref:$ref} and
    ([$flake | split("\n")[] | select(test("^[ \\t]*foundation[.]url[ \\t]*=")) | sub("^[ \\t]*"; "")] ==
      ["foundation.url = \"github:closure-labs/foundation/\($ref)\";"])' "$1/flake.lock" >/dev/null
}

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
  check_foundation_pin "$config" "$finite/foundation-source.json" "$revision"
  for file in flake.nix flake.lock finite-template.json foundation.json modules/local.nix; do
    cmp "$config/$file" "$finite/home-manager-template/$file"
  done
}

check_live_cleanup() {
  local root=${1%/} path live_status=0 conf wheel
  # Check temporary access independently of Dakota's cleanup manifest.
  for path in /etc/systemd/system/user@.service.d/50-finite-nix.conf /etc/environment.d/90-finite-nix.conf \
    /etc/sudoers.d/zz-dakota-live /etc/polkit-1/rules.d/49-dakota-live.rules /etc/sudoers.d/zz-finite-nix \
    /var/lib/AccountsService/users/live /var/home/live /var/opt/dakota-installer /etc/dakota-live-cleanup-pending \
    /etc/systemd/system/{,multi-user.target.wants/}{dakota-installer,dakota-installer-icon,dakota-live-cleanup}.service \
    /etc/dbus-1/system.d/org.gnome.Installer1.conf /etc/tmpfiles.d/dakota-live.conf \
    /{etc/xdg/autostart,var/usrlocal/share/applications}/org.projectbluefin.Installer.desktop; do
    [[ ! -e $root$path && ! -L $root$path ]] || return 1
  done
  getent passwd live >/dev/null || live_status=$?
  [[ $live_status == 2 ]] || return 1
  wheel=$(getent group wheel) || return
  [[ ,${wheel##*:}, != *,live,* ]] || return 1
  conf=$root/etc/gdm/custom.conf
  if [[ -f $conf ]]; then
    awk '/^[[:space:]]*((AutomaticLogin|TimedLogin)(Enable|Delay)?|InitialSetupEnable)[[:space:]]*=/ {exit 1}' "$conf"
  fi
}

check_native_store() {
  local target=$1 source=$2 options
  [[ -d $target && $target -ef $source && ! -L $target && ! -L $source ]] || return 1
  systemctl is-active --quiet nix.mount || return
  options=,$(findmnt -n -o OPTIONS --mountpoint "$target"), || return
  [[ $options != *$'\n'* && $options == *,rw,* && $options == *,nosuid,* && $options == *,nodev,* &&
     $options != *,ro,* && $options != *,noexec,* ]]
}

# Observe the system services before authorizing a login. The first boot and
# lifecycle reboots have no network, so this also tests the ISO's catalog seed.
check_nami_host() {
  local root=${1%/} pid link target attempt
  local tools=$root/var/lib/finite-nix/home-tools
  for ((attempt=0; attempt<120; attempt++)); do
    if [[ -S $root/run/nami/daemon.sock ]] && systemctl is-active --quiet nami-daemon.service; then break; fi
    sleep 1
  done
  [[ $attempt -lt 120 ]] || return 1
  # A one-time start or a runtime-only enable would disappear on reboot.
  [[ $(systemctl is-enabled nami-daemon.service) == enabled ]] || return 1
  pid=$(systemctl show -P MainPID nami-daemon.service) || return 1
  [[ $pid =~ ^[1-9][0-9]*$ && $root/proc/$pid/exe -ef $tools/bin/nami ]] || return 1
  session /usr/bin/test -w "$root/run/nami/daemon.sock" || return 1
  for link in /run/opengl-driver{,-32}; do
    target=$(readlink -- "$root$link") || return 1
    [[ $target == "$root"/nix/store/* && -s $root$link/lib/dri/swrast_dri.so ]] || return 1
    grep -Fxq "L+ $link - - - - $target" "$tools/share/finite/nix-system-graphics.conf" || return 1
  done
  session /usr/bin/timeout 30 "$tools/bin/nami" info --json ripgrep |
    jq -e 'length == 1 and .[0].attr == "ripgrep" and (.[0].version | strings | length > 0)' >/dev/null
}

# A successful profile may consist entirely of substitutes. Force the
# installed daemon to set up a fresh fixed-output sandbox on each login.
# Read the resolver inside it without querying DNS or disclosing addresses.
check_resolver_build() {
  local expected_uid=$1 cli=/var/lib/finite-nix/runtime-bin/nix-build nonce output
  [[ $UID == "$expected_uid" && $EUID == "$expected_uid" && $UID != 0 ]]
  [[ $NIX_REMOTE == daemon && $NIX_CONF_DIR == /var/lib/finite-nix/control/config ]]
  [[ -x $cli && $(type -P nix-build) -ef $cli ]]
  nonce=$(< /proc/sys/kernel/random/uuid)
  [[ $nonce =~ ^[0-9a-f-]{36}$ ]]
  output=$("$cli" --no-out-link --option substitute false --argstr nonce "$nonce" --expr "$(cat <<'NIX'
{ nonce }: derivation {
  name = "finite-resolver-" + nonce;
  system = builtins.currentSystem;
  inherit nonce;
  outputHashMode = "flat";
  outputHashAlgo = "sha256";
  outputHash = builtins.hashString "sha256" nonce;
  builder = "/bin/sh";
  args = [ "-ec" ''
    test ! -e /.finite-nix
    test ! -e /var/home/nix
    test ! -e /nix/var/nix/db
    ok=no
    while read -r kind addr rest; do
      if [ "$kind" = nameserver ] && [ -n "$addr" ]; then ok=yes; break; fi
    done < /etc/resolv.conf
    test "$ok" = yes
    printf %s "$nonce" > "$out"
  '' ];
}
NIX
)")
  [[ $output =~ ^/nix/store/[0-9a-z]{32}-finite-resolver-$nonce$ && -f $output && $(< "$output") == "$nonce" ]]
}

check_daemon_resolver() {
  local pid resolver
  pid=$(systemctl show -P MainPID finite-nix-daemon.service)
  [[ $pid =~ ^[1-9][0-9]*$ ]]
  resolver=/proc/$pid/root/etc/resolv.conf
  [[ -L $resolver && $(readlink "$resolver") == ../run/systemd/resolve/stub-resolv.conf &&
     -f $resolver && $resolver -ef /etc/resolv.conf ]]
  # A file bind can still match the current inode until resolved replaces it.
  awk '
    $5 == "/run" && $6 ~ /(^|,)ro(,|$)/ { readonly_run = 1 }
    $5 == "/etc/resolv.conf" || $5 == "/run/systemd/resolve/stub-resolv.conf" { pinned = 1 }
    END { exit !(readonly_run && !pinned) }
  ' "/proc/$pid/mountinfo"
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

# GIS already created the user in the live installer. On each interactive
# installed boot wait for a local GDM session before accepting any input.
greeter_running() {
  local properties owner dir
  step=seat
  properties=$(active_wayland) || return
  step=greeter
  grep -Fxq Class=greeter <<< "$properties" || return
  grep -Eq '^Name=gdm-greeter(-[1-9][0-9]*)?$' <<< "$properties" || return
  grep -Fxq Service=gdm-launch-environment <<< "$properties" || return
  owner=$(sed -n 's/^User=//p' <<< "$properties")
  step=shell
  for dir in /proc/[0-9]*; do
    if owned_executable "${dir##*/}" "$owner" /usr/bin/gnome-shell; then return 0; fi
  done
  return 1
}

shell_store() {
  [[ /proc/$1/root/nix -ef /var/home/nix ]]
}

desktop_running() {
  local properties field result
  step=seat
  properties=$(active_wayland) || return
  step=login-account
  for field in Class=user Name=finite-desktop "User=$uid"; do
    grep -Fxq "$field" <<< "$properties" || return
  done
  step=login-service
  grep -Fxq Service=gdm-password <<< "$properties" || return
  step=session-target
  session systemctl --user is-active --quiet graphical-session.target || return
  session systemctl --user is-active --quiet gnome-session.target || return
  step=shell
  result=$(session busctl --user call org.freedesktop.DBus /org/freedesktop/DBus \
    org.freedesktop.DBus GetConnectionUnixProcessID s org.gnome.Shell) || return
  [[ $result =~ ^u\ ([1-9][0-9]*)$ ]] || return
  step=ownership
  shell_pid=${BASH_REMATCH[1]}
  owned_executable "$shell_pid" "$uid" /usr/bin/gnome-shell || return
  step=shell-store
  shell_store "$shell_pid"
}

check_desktop_paths() {
  local base=$1 commands=:$2: data=:$3:
  [[ $commands == *:/var/lib/finite-nix/runtime-bin:* && $commands == *:"$base/.nix-profile/bin":* &&
     $data == *:"$base/.nix-profile/share":* && $commands == *:"$base/.local/state/nami/profile/bin":* &&
     $data == *:"$base/.local/state/nami/profile/share":* ]]
}

# The manager can reload its environment during activation. Check the
# environment inherited by the actual Shell at exec as well. Never source,
# print or export the contents of /proc/*/environ.
check_shell_paths() {
  local entry commands='' data=''
  while IFS= read -r -d '' entry; do
    case "$entry" in
      PATH=*) commands=${entry#PATH=} ;;
      XDG_DATA_DIRS=*) data=${entry#XDG_DATA_DIRS=} ;;
    esac
  done < "$2"
  check_desktop_paths "$1" "$commands" "$data"
}

check_login_shell() {
  local expected_uid=$1 phase=$2 generation=$HOME/.local/state/home-manager/gcroots/current-home
  local profile=$generation/home-path
  [[ $UID == "$expected_uid" && $EUID == "$expected_uid" && $UID != 0 ]]
  shopt -q login_shell
  check_desktop_paths "$HOME" "$PATH" "$XDG_DATA_DIRS"
  [[ $(type -P nix) -ef /var/lib/finite-nix/runtime-bin/nix && $NIX_REMOTE == daemon ]]
  [[ $(type -P nami) -ef /var/lib/finite-nix/home-tools/bin/nami ]]
  nix --version
  if [[ $phase == desktop ]]; then
    [[ $(type -P foundation) -ef $profile/bin/foundation &&
       $(type -P home-manager) -ef $profile/bin/home-manager ]]
    [[ -s $generation/foundation.nami && $(type -P nami-gui) -ef $HOME/.local/state/nami/profile/bin/nami-gui ]]
    home-manager --version
  fi
}

# Read the boot's kernel and audit transports after the probes. Do not
# forward usernames, file names or other journal contents over the UART.
check_apparmor_audit() {
  journalctl --sync || return 1
  journalctl --boot --quiet --no-pager --output=cat _TRANSPORT=kernel + _TRANSPORT=audit |
    awk '
      NF && $0 != "-- No entries --" { seen = 1 }
      /audit(:|\[).*(audit_lost=[1-9]|backlog limit exceeded)/ { bad = 1 }
      /apparmor="(DENIED|KILLED|ERROR)"|avc:[[:space:]]+denied/ &&
        (/\/nix\/|finite[-_]nix|finite-home|\/nami\/|opengl-driver|linuxbrew|[Hh]omebrew|[Ff]latpak|snap-confine/ ||
         /profile="ping"|comm="(nix|determinate-nix|foundation|home-manager|nami|nh"|nvim|bwrap|brew|ruby|gnome-shell|gdm)/) {
        bad = 1
      }
      END { exit (!seen || bad) }
    '
}

# Dakota ships a first-boot seed. The oneshot normally finishes inactive
# and the marker survives the reboot that exercises online activation.
wait_for_homebrew() {
  local marker=$1 brew=$2 state loaded result attempt
  for ((attempt=0; attempt<90; attempt++)); do
    state=$(systemctl show -P ActiveState brew-setup.service) || return 1
    case "$state" in
      inactive)
        if [[ -f $marker && -f $brew && -x $brew ]]; then
          loaded=$(systemctl show -P LoadState brew-setup.service) || return 1
          result=$(systemctl show -P Result brew-setup.service) || return 1
          [[ $loaded == loaded && $result == success ]]
          return
        fi ;;
      activating|deactivating) ;;
      *) return 1 ;;
    esac
    sleep 1
  done
  return 1
}

check_homebrew() {
  local prefix=$1 version actual
  export HOMEBREW_NO_ANALYTICS=1 HOMEBREW_NO_AUTO_UPDATE=1 HOMEBREW_NO_INSTALL_FROM_API=1
  actual=$("$prefix/bin/brew" --prefix) || return 1
  [[ $actual == "$prefix" ]] || return 1
  version=$("$prefix/bin/brew" --version) || return 1
  [[ $version == 'Homebrew '* ]]
}

# Enumerate local installations without refreshing a remote or depending
# on any app download. Exercise Dakota's sandbox helper as the same user.
check_flatpak_sandbox() {
  local flatpak=$1 bwrap=$2 net
  "$flatpak" list --system --app >/dev/null || return 1
  "$flatpak" list --user --app >/dev/null || return 1
  net=$(readlink /proc/self/ns/net) || return 1
  [[ $net =~ ^net:\[[0-9]+\]$ ]] || return 1
  # shellcheck disable=SC2016 # Resolve the namespace inside the sandbox.
  "$bwrap" --die-with-parent --new-session --unshare-net --unshare-pid \
    --ro-bind /usr /usr --ro-bind /lib /lib --ro-bind-try /lib64 /lib64 \
    --proc /proc --dev /dev --chdir / -- /usr/bin/bash -pec '
      test ! -e /nix/store
      inside=$(/usr/bin/readlink /proc/self/ns/net)
      test -n "$inside" && test "$inside" != "$1"
    ' check "$net"
}

check_nixpkgs_app() {
  local profile=$1
  [[ -x $profile/bin/nvim && $(type -P nvim) -ef $profile/bin/nvim ]] || return 1
  "$profile/bin/nvim" --headless -u NONE -i NONE -n '+qa!'
}

check_desktop_tools() {
  [[ $UID == "$1" && $EUID == "$1" && $UID != 0 && $USER == finite-desktop ]]
  check_nixpkgs_app "$HOME/.local/state/nami/profile"
  check_flatpak_sandbox /usr/bin/flatpak /usr/bin/bwrap
  check_homebrew /home/linuxbrew/.linuxbrew
}

# Keep both the launch and its descendants inside a bounded desktop user
# unit. Only its exit status reaches the observer. App output stays private.
run_app_probe() {
  session systemd-run --user --quiet --wait --collect --expand-environment=no \
    --property=StandardInput=null --property=StandardOutput=null --property=StandardError=null \
    --property=RuntimeMaxSec=180 --property=TimeoutStopSec=10 --working-directory="$home" \
    /usr/bin/bash -p "$@" >/dev/null
}

check_desktop_probes() {
  local dir=$1 file
  step=desktop-probes
  # Export only the three public test files, never the credential directory.
  # The observer owns the directory on /run for this disposable boot.
  mkdir -m 0700 -- "$dir" || return 1
  for file in gnome-flatpak.sh gnome-flatpak-frame.py gnome-homebrew.sh; do
    gzip -dc -- "$CREDENTIALS_DIRECTORY/$file.gz" 2>/dev/null > "$dir/$file" || return 1
    [[ -s $dir/$file ]] || return 1
    chmod 0444 -- "$dir/$file" || return 1
  done
  chmod 0755 -- "$dir" || return 1
  step='flatpak-launch'
  run_app_probe "$dir/gnome-flatpak.sh" --wayland || return 1
  step=homebrew-install
  run_app_probe "$dir/gnome-homebrew.sh" || {
    case $? in
      41) step=homebrew-sandbox ;;
      42) step=homebrew-seed ;;
      43) step=homebrew-catalog ;;
      44) step=homebrew-tap ;;
      45) step=homebrew-formula ;;
      46) step=homebrew-receipt ;;
    esac
    return 1
  }
}

# Require a visible launcher for this generation. Nami exports a marked
# copy into the user's app directory so GNOME can observe a profile switch.
check_profile_launcher() {
  as_user /usr/bin/python3 -I -c "$(cat <<'PY'
import os
from pathlib import Path
import shutil
import sys
from gi.repository import Gio

profile = Path.home() / ".local/state/nami/profile"
entry = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "applications/nami.desktop"
binary = profile / "bin/nami-gui"
if "X-Nami-Managed=true" not in entry.read_text().splitlines():
    sys.exit(1)
for app in Gio.AppInfo.get_all():
    if app.get_id() != entry.name or not app.should_show() or not entry.samefile(app.get_filename()):
        continue
    command = shutil.which(app.get_executable() or "")
    if command and binary.samefile(command):
        break
else:
    sys.exit(1)
PY
)"
}

# Both units are oneshots with RemainAfterExit. A failed is-active alone
# cannot distinguish a skipped unit, a broken session bus and an apply error.
# Never forward journal entries or arbitrary systemctl values to the host.
check_home_unit() {
  local unit=$1 label=$2 result status started
  step=$label-query
  result=$(session systemctl --user show -P Result "$unit") || return 1
  if [[ $result != success ]]; then
    if [[ $result == exit-code ]]; then
      status=$(session systemctl --user show -P ExecMainStatus "$unit") || return 1
      # Exit statuses from home-first-login's failure_status().
      case "$status" in
        20) step=$label-apply ;;
        21) step=$label-configure ;;
        22) step=$label-command ;;
        23) step=$label-busy ;;
        24) step=$label-invalid ;;
        25) step=$label-io ;;
        *) step=$label-exit ;;
      esac
    else
      step=$label-unit
    fi
    return 1
  fi
  started=$(session systemctl --user show -P ExecMainStartTimestampMonotonic "$unit") || return 1
  step=$label-not-started
  [[ $started =~ ^[1-9][0-9]*$ ]] || return 1
  step=$label-inactive
  session systemctl --user is-active --quiet "$unit" || return 1
  step=$label
}

# Diagnostics only. Restrict the journal to this login's unit and process
# lifetime. Report offsets of observed messages, never paths or journal text.
# The service can fetch and build concurrently. Missing events map to -1.
login_metrics() {
  local start=$1 unit=$2 end
  end=$(session systemctl --user show -P ExecMainExitTimestampMonotonic "$unit") || return 1
  [[ $start =~ ^[1-9][0-9]{0,14}$ && $end =~ ^[1-9][0-9]{0,14}$ && $end -ge $start ]] || return 1
  timeout 10 journalctl --boot --quiet --no-pager --lines=20000 --output=json --output-fields=MESSAGE \
    "_UID=$uid" "_SYSTEMD_USER_UNIT=$unit" _TRANSPORT=stdout |
    jq -nr --argjson start "$start" --argjson end "$end" '
      def ms: (. - $start) / 1000 | floor;
      reduce inputs as $row ({copies:0, builds:0, lastCopy:-1, lastBuild:-1, activation:-1};
        ($row.MESSAGE // "") as $msg |
        ($row.__MONOTONIC_TIMESTAMP | tonumber) as $t |
        if $t < $start or $t > $end or ($msg | type) != "string" then .
        elif ($msg | startswith("copying path ")) then .copies += 1 | .lastCopy = ($t | ms)
        elif ($msg | startswith("building ") and contains(".drv")) then .builds += 1 | .lastBuild = ($t | ms)
        elif .activation == -1 and ($msg | startswith("Starting Home Manager activation") or startswith("Activating "))
          then .activation = ($t | ms)
        else . end)
      | [($end | ms), .copies, .builds, .lastCopy, .lastBuild, .activation] | join(" ")'
}

# Check the installed bytes against the daemon registrations. Local outputs
# may be unsigned. --no-trust scopes this read-only check to content and
# leaves the daemon's signature requirements for substitutions intact.
emit_home_closure() {
  local link=$1/.local/state/home-manager/gcroots/current-home generation
  local -a nix=(/usr/bin/env NIX_CONF_DIR=/var/lib/finite-nix/control/config NIX_USER_CONF_FILES=/dev/null
    /var/lib/finite-nix/runtime-bin/nix)
  generation=$(session /usr/bin/readlink -e -- "$link")
  [[ $generation =~ ^/nix/store/[0-9abcdfghijklmnpqrsvwxyz]{32}-home-manager-generation$ ]]
  session /usr/bin/timeout 900 "${nix[@]}" store verify --store daemon --recursive --no-trust "$generation" >/dev/null
  # Only the observer writes to the port. Cap both input and projection,
  # omit signatures and derivations and keep each record below 64 KiB.
  session /usr/bin/timeout 120 "${nix[@]}" path-info --store daemon --recursive --json --json-format 1 "$generation" |
    python3 -I "$CREDENTIALS_DIRECTORY/finite-home-store" "$generation" > "$2" 2>/dev/null
  [[ $(session /usr/bin/readlink -e -- "$link") == "$generation" ]]
}

if [[ ${BASH_SOURCE[0]} != "$0" ]]; then return; fi
umask 077
phase=${1:?expected installed Dakota qualification phase}
[[ $# == 1 && $phase =~ ^(begin|tpm|recovery|stage|updated|rolled-back|forward-stage|forward-boot|forward-rollback|desktop)$ ]]
step=identity
trap 'printf "Dakota Foundation %s failed during %s at line %s\n" "$phase" "$step" "$LINENO" >&2' ERR
[[ $EUID == 0 && $(systemd-detect-virt --vm) =~ ^(qemu|kvm)$ ]]
[[ $(< /sys/class/dmi/id/product_name) == 'Finite Dakota Qualification' ]]
[[ $(< /sys/class/dmi/id/product_serial) == "finite-dakota-iso-$phase" ]]
[[ " $(< /proc/cmdline) " != *" dakota.live "* ]]
step=cleanup
check_live_cleanup /
[[ ! -e /usr/libexec/finite/password-manager-setup && ! -L /usr/libexec/finite/password-manager-setup ]]
step=identity
generator=/etc/systemd/user-environment-generators/90-finite-nix
[[ -x $generator && $generator -ef /etc/finite-nix/90-finite-nix ]]
check_native_store /nix /var/home/nix
revision=$(< "${CREDENTIALS_DIRECTORY:?}/finite-foundation-revision")
provider=$(< /var/home/nix/.finite-provider)
[[ $revision =~ ^[0-9a-f]{40}$ && $provider =~ ^(determinate|community)$ ]]

step=account
account="finite-desktop"
uid=$(id -u "$account")
gid=$(id -g "$account")
home=$(getent passwd "$account" | cut -d: -f6)
# Dakota bind mounts /var/home at /home. Require the real passwd spelling
# in both the user manager and the generated Foundation profile.
[[ $uid -ge 1000 && $uid -lt 60000 && $gid -ne 0 ]]
[[ $home == /home/$account || $home == /var/home/$account ]]
[[ $home -ef /var/home/$account && ! -L $home && $(stat -c %u -- "$home") == "$uid" ]]

# Use the installed system's native /nix mount everywhere. Do not pass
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
  for file in nix nami foundation finite-configure nh; do
    [[ -x $(type -P "$file") ]]
  done
  [[ $NIX_REMOTE == daemon && $NIX_CONF_DIR == /var/lib/finite-nix/control/config ]]
  [[ $(type -P nix) -ef /var/lib/finite-nix/runtime-bin/nix ]]
  check_nami_release /var/lib/finite-nix/home-tools "$(type -P nami)"
  nami status --json | jq -e '.daemon == true and .catalog.packages > 0' >/dev/null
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
      [[ $HOME/.nix-profile/bin/foundation -ef $link/home-path/bin/foundation &&
         $(type -P foundation) -ef $link/home-path/bin/foundation ]]
      [[ -s $link/foundation.nami && -x $link/home-path/bin/tack &&
         $link/home-path/bin/nami -ef /var/lib/finite-nix/home-tools/bin/nami ]]
      nami show --flat --json "$(nami config --user path)" | jq -e '.packages | index("neovim") != null' >/dev/null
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

step=identity
check_nami_host /
manager=user@$uid.service
if [[ $phase == begin || $phase == desktop ]]; then
  for ((attempt=0; attempt<600; attempt++)); do
    if greeter_running 2>/dev/null; then break; fi
    sleep 1
  done
  greeter_running
  printf '\nFINITE_DAKOTA_BOOT_STAGE gdm-login-ready\n' >&2
  # Each interactive boot includes the host's wait for GDM and password entry.
  # Its separate post-login deadline still bounds GNOME startup.
  last_check=''
  for ((attempt=0; attempt<960; attempt++)); do
    if desktop_running 2>/dev/null; then break; fi
    if [[ $last_check != "$step" ]]; then
      # Only fixed step names, never logind output or the account's data.
      printf '\nFINITE_DAKOTA_BOOT_STAGE login-%s\n' "${step#login-}" >&2
      last_check=$step
    fi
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
[[ /proc/$pid/root/nix -ef /var/home/nix && /proc/$pid/root -ef / ]]
step=seed
# Only default.target is responsible for starting the offline seeder.
for ((attempt=0; attempt<120; attempt++)); do
  if session systemctl --user is-active --quiet finite-home-seed.service; then break; fi
  if session systemctl --user is-failed --quiet finite-home-seed.service; then break; fi
  sleep 1
done
check_home_unit finite-home-seed.service seed
[[ " $(session systemctl --user show -P Wants default.target) " == *" finite-home-seed.service "* ]]
[[ " $(session systemctl --user show -P Wants graphical-session.target) " == *" finite-home-first-login.service "* ]]
printf '\nFINITE_DAKOTA_BOOT_STAGE foundation-seed-ready\n' >&2

activated=false
if [[ $phase == desktop ]]; then
  step=network
  as_user /usr/bin/curl -q --head --fail --silent --max-time 10 --retry 10 --retry-all-errors \
    --retry-delay 3 --retry-max-time 100 --output /dev/null https://cache.nixos.org/nix-cache-info
fi
if [[ $phase == begin || $phase == desktop ]]; then
  step=activation-query
  # GNOME must have started the service itself. Let the offline run
  # finish and leave its pending marker before editing the personal flake.
  unit="finite-home-first-login.service"
  for ((attempt=0; attempt<120; attempt++)); do
    started=$(session systemctl --user show -P ExecMainStartTimestampMonotonic "$unit")
    if [[ $started =~ ^[1-9][0-9]*$ ]]; then
      printf '\nFINITE_DAKOTA_BOOT_STAGE foundation-login-started\n' >&2
      break
    fi
    if session systemctl --user is-failed --quiet "$unit"; then break; fi
    sleep 1
  done
  while :; do
    active=$(session systemctl --user show -P ActiveState "$unit")
    if [[ $active != activating ]]; then break; fi
    sleep 2
  done
  check_home_unit "$unit" activation
  if [[ $phase == desktop ]]; then
    step=activation-pending
    session /usr/bin/test ! -e "$home/.config/home-manager/.finite-activation-pending"
    if metrics=$(login_metrics "$started" "$unit" 2>/dev/null); then
      printf '\nFINITE_DAKOTA_LOGIN_MS %s\n' "$metrics" >&2
    fi
  else
    step=activation-missing-pending
    session /usr/bin/test -f "$home/.config/home-manager/.finite-activation-pending"
  fi
  printf '\nFINITE_DAKOTA_BOOT_STAGE foundation-login-finished\n' >&2
  desktop_running
  step='shell-environment'
  check_shell_paths "$home" "/proc/$shell_pid/environ"
  step='manager-environment'
  as_user /usr/bin/bash -peuo pipefail -c \
    "$(declare -f check_desktop_paths)"$'\ncheck_desktop_paths "$HOME" "$PATH" "$XDG_DATA_DIRS"'
  step='login-shell'
  as_user /usr/bin/bash --login -c \
    "$(declare -f check_desktop_paths check_login_shell)"$'\nset -euo pipefail\ncheck_login_shell "$@"' check "$uid" "$phase"
  printf '\nFINITE_DAKOTA_BOOT_STAGE session-paths-verified\n' >&2
  if [[ $phase == desktop ]]; then
    step='profile-launcher'
    check_profile_launcher
    printf '\nFINITE_DAKOTA_BOOT_STAGE profile-launcher-verified\n' >&2
  fi
  step='resolver-sandbox'
  as_user /usr/bin/bash -peuo pipefail -c "$(declare -f check_resolver_build)"$'\ncheck_resolver_build "$@"' check "$uid"
  step='resolver-mount'
  check_daemon_resolver
  printf '\nFINITE_DAKOTA_BOOT_STAGE resolver-sandbox-verified\n' >&2
  if [[ $phase == desktop ]]; then activated=true; fi
fi

step=verification
as_user /usr/bin/bash -peuo pipefail -c "$(declare -f check_foundation_pin check_nami_release check_consumer check_home)"$'\ncheck_home "$@"' check "$uid" "$revision" "$phase" "$home"
[[ /nix -ef /var/home/nix && ! -L /nix && ! -L /var/home/nix ]]
if [[ $phase == desktop ]]; then
  step=apparmor-enforcement
  /usr/libexec/foundation-dakota-apparmor-verify --verify >/dev/null
  step='brew-setup'
  wait_for_homebrew /etc/.linuxbrew /home/linuxbrew/.linuxbrew/bin/brew
  step=desktop-tools
  as_user /usr/bin/timeout 60 /usr/bin/bash -peuo pipefail -c \
    "$(declare -f check_desktop_tools check_nixpkgs_app check_flatpak_sandbox check_homebrew)"$'\ncheck_desktop_tools "$@"' check "$uid"
  check_desktop_probes /run/finite-desktop-probes
fi
step=apparmor-enforcement
/usr/libexec/foundation-dakota-apparmor-verify --verify >/dev/null
receipt=$(jq -cn --arg revision "$revision" --argjson activated "$activated" \
  '{revision:$revision, preset:"bluefin-gnomeos", user:"finite-desktop", seeded:true, sessionStore:true, activated:$activated,
    apparmor:({enforcing:true,denials:0} + (if $activated then
      {nixpkgs:true,flatpak:true,homebrew:true,flatpakLaunch:true,homebrewInstall:true} else {} end))}')
if [[ $phase == desktop ]]; then
  printf '\nFINITE_DAKOTA_BOOT_STAGE apparmor-compatibility-verified\n' >&2
  step='home-closure'
  printf '\nFINITE_DAKOTA_BOOT_STAGE foundation-closure-started\n' >&2
  emit_home_closure "$home" /dev/virtio-ports/org.finite.qualification
  printf '\nFINITE_DAKOTA_BOOT_STAGE foundation-closure-finished\n' >&2
  step=apparmor-audit
  check_apparmor_audit
  jq -cn --arg boot "$(< /proc/sys/kernel/random/boot_id)" --arg provider "$provider" --argjson foundation "$receipt" \
    '{marker:"FINITE_DAKOTA_DESKTOP",value:{bootID:$boot,provider:$provider,foundation:$foundation}}' \
    > /dev/virtio-ports/org.finite.qualification
  sync
  systemctl poweroff
else
  printf '%s\n' "$receipt"
fi
