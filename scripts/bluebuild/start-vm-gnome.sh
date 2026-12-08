#!/usr/bin/env bash
# Run as the ordinary test account over SSH in the private validation guest.
set -euo pipefail
[[ $(id -un) == finite-test && $(id -u) == 1000 ]]
[[ $(cat /usr/share/finite/build-profile) == finite-dev && $(getenforce) == Enforcing ]]
[[ ! -e ${XDG_CONFIG_HOME:-$HOME/.config}/home-manager ]]

sudo -n python3 - <<'FIXTURE'
import configparser
import json
from pathlib import Path

gdm = Path('/etc/gdm/custom.conf')
configuration = configparser.ConfigParser(interpolation=None)
configuration.optionxform = str
with gdm.open() as stream:
    configuration.read_file(stream)
if not configuration.has_section('daemon'):
    configuration.add_section('daemon')
configuration['daemon'].update(AutomaticLoginEnable='True', AutomaticLogin='finite-test')
with gdm.open('w') as stream:
    configuration.write(stream)

# The image's first-login service supports a provisioned profile. Keep its
# actual service, initializer and graphical environment in the test path.
profile = Path('/etc/finite/home-profiles/finite-test.yaml')
profile.parent.mkdir(parents=True, exist_ok=True)
with profile.open('x') as stream:
    json.dump({'schema': 3, 'foundation': 'finite', 'hardware': 'generic-x86_64',
               'roles': ['developer'], 'packages': [], 'capabilities': [], 'identity': {}}, stream)
FIXTURE
sudo -n restorecon -F /etc/gdm/custom.conf /etc/finite/home-profiles /etc/finite/home-profiles/finite-test.yaml
# AccountsService can reject a locked account at GDM. Use an undisclosed
# random password and continue to access the VM with the existing SSH key.
openssl rand -hex 32 | sed 's/^/finite-test:/' | sudo -n chpasswd
systemctl --user set-environment "NIX_CONFIG=${NIX_CONFIG:-}" "FOUNDATION_TIMINGS=${FOUNDATION_TIMINGS:-0}"
sudo -n systemctl set-default graphical.target
sudo -n systemctl restart --no-block gdm.service

unit=finite-home-first-login.service
# shellcheck disable=SC2329 # Called by the EXIT trap.
report() {
    timeout 5s loginctl list-sessions --no-pager >&2 || true
    timeout 8s journalctl --user -b --unit="$unit" --lines=120 --no-pager --output=cat >&2 || true
    timeout 8s sudo -n journalctl -b -u gdm.service --lines=60 --no-pager --output=cat >&2 || true
}
trap 'report' EXIT
startup_deadline=$((SECONDS + 180))
deadline=$((SECONDS + 3000))
while ((SECONDS < deadline)); do
    result=$(timeout 5s systemctl --user show "$unit" --property=ActiveState \
        --property=Result --property=ExecMainStartTimestampMonotonic \
        --property=ExecMainExitTimestampMonotonic --property=ExecMainStatus)
    if grep -Fxq 'ActiveState=failed' <<<"$result"; then
        echo 'The graphical first-login service failed.' >&2
        exit 1
    fi
    if ((SECONDS >= startup_deadline)) && ! grep -Eq '^ExecMainStartTimestampMonotonic=[1-9][0-9]*$' <<<"$result"; then
        echo 'GDM did not start the graphical first-login service within three minutes.' >&2
        exit 1
    fi
    if grep -Eq '^ExecMainExitTimestampMonotonic=[1-9][0-9]*$' <<<"$result"; then
        grep -Eq '^ExecMainStartTimestampMonotonic=[1-9][0-9]*$' <<<"$result"
        grep -Fxq 'Result=success' <<<"$result"
        grep -Fxq 'ExecMainStatus=0' <<<"$result"
        printf '%s\n' "$result"
        exit 0
    fi
    sleep 5
done
echo 'The graphical first-login service did not finish within 50 minutes.' >&2
exit 1
