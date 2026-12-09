#!/usr/bin/bash
# Run only inside the disposable Dakota qualification guest.
set -euo pipefail
[[ $# == 1 && $1 == initialize && $EUID == 0 ]]
[[ $(systemd-detect-virt --vm) =~ ^(qemu|kvm)$ ]]
[[ $(cat /sys/class/dmi/id/product_name) == 'Finite Dakota Qualification' ]]
grep -qw 'finite.dakota.qualify=1' /proc/cmdline

account=finite-qa-a
uid=39901
home=$(getent passwd "$account" | cut -d: -f6)
[[ $(id -u "$account") == "$uid" && $home == "/var/home/$account" ]]
[[ ! -e $home/.config/home-manager && ! -L $home/.config/home-manager ]]
[[ ! -e /etc/finite/home-profiles/$account.yaml ]]
runtime=/run/user/$uid
first_login=finite-home-first-login.service
helpers=/usr/lib/finite/dakota-qualification
as_user=(setpriv --reuid "$account" --regid "$account" --init-groups -- env -i
  "HOME=$home" "USER=$account" "LOGNAME=$account" PATH=/usr/bin:/bin
  "XDG_RUNTIME_DIR=$runtime" "DBUS_SESSION_BUS_ADDRESS=unix:path=$runtime/bus")
in_desktop=("${as_user[@]}" systemd-run --user --quiet --wait --pipe --collect
  --expand-environment=no --property=RuntimeMaxSec=180s -- /usr/bin/python3 "$helpers/qualify-gnome.py")

report() {
  local status=$?
  if ((status != 0)); then
    timeout 8s loginctl list-sessions --no-pager >&2 || true
    timeout 10s journalctl -b -u gdm.service -n 80 --no-pager -o cat >&2 || true
    timeout 10s journalctl -b "_UID=$uid" "_SYSTEMD_USER_UNIT=$first_login" -n 80 --no-pager -o cat >&2 || true
  fi
}
trap report EXIT

systemctl start "user@$uid.service"
# shellcheck disable=SC2016
timeout 30s bash -c 'until [[ -S $1/bus ]]; do sleep 1; done' -- "$runtime"
"${as_user[@]}" gsettings set org.gnome.desktop.interface toolkit-accessibility true

# Preselect the account in the disposable guest. Finite's real role picker
# still runs in its normal GNOME user service.
python3 - "$account" <<'CONFIG'
import configparser
from pathlib import Path
import sys

path = Path("/etc/gdm/custom.conf")
config = configparser.ConfigParser(interpolation=None)
config.optionxform = str
config.read(path)
if not config.has_section("daemon"):
    config.add_section("daemon")
config["daemon"].update(AutomaticLoginEnable="True", AutomaticLogin=sys.argv[1],
                        InitialSetupEnable="False")
path.parent.mkdir(parents=True, exist_ok=True)
with path.open("w") as stream:
    config.write(stream)
CONFIG
# The sysusers account is locked by default. Give GDM a disposable account
# with an undisclosed random password and exercise its native autologin path.
python3 -c 'import secrets,sys; print(f"{sys.argv[1]}:{secrets.token_hex(32)}")' "$account" | chpasswd
systemctl start --no-block gdm.service
echo 'Waiting for the Dakota GNOME Wayland session and Finite role picker.' >&2

startup_deadline=$((SECONDS + 180))
while ((SECONDS < startup_deadline)); do
  if timeout 5s "${as_user[@]}" systemctl --user is-active --quiet graphical-session.target; then
    break
  fi
  sleep 2
done
timeout 5s "${as_user[@]}" systemctl --user is-active --quiet graphical-session.target
"${in_desktop[@]}" picker
echo 'The live Finite role picker accepted the minimal profile.' >&2

deadline=$((SECONDS + 3900))
while ((SECONDS < deadline)); do
  state=$(timeout 5s "${as_user[@]}" systemctl --user show "$first_login" \
    --property=ActiveState --property=Result --property=ExecMainStartTimestampMonotonic \
    --property=ExecMainExitTimestampMonotonic --property=ExecMainStatus)
  if grep -Fxq 'ActiveState=failed' <<< "$state"; then
    echo 'The graphical Finite first-login service failed.' >&2
    exit 1
  fi
  if grep -Eq '^ExecMainExitTimestampMonotonic=[1-9][0-9]*$' <<< "$state"; then
    grep -Eq '^ExecMainStartTimestampMonotonic=[1-9][0-9]*$' <<< "$state"
    grep -Fxq 'Result=success' <<< "$state"
    grep -Fxq 'ExecMainStatus=0' <<< "$state"
    break
  fi
  sleep 5
done
if ((SECONDS >= deadline)); then
  echo 'The graphical Finite first-login service did not finish within 65 minutes.' >&2
  exit 1
fi

result=$("${in_desktop[@]}" observe)
timeout 45s systemctl stop gdm.service
printf '%s\n' "$result"
