#!/usr/bin/env bash
# Functional checks run in a separate process so recording failure cannot disable
# errexit in a remote command or skip the remaining OS lifecycle assertions.
set -euo pipefail
operation=${1:?}; state=${2:?}; profile=${3:?}; phase_name=${4:?}; key=${5:?}
shift 5
ssh_args=("$@")
secrets=$(dirname "$key")
if [[ $operation == updated || ($operation == initialize && $phase_name != upgrade) ]]; then
  # This controlled network/substitution test is required functional evidence;
  # it must not turn a dependency failure into an OS boot failure.
  ssh "${ssh_args[@]}" sudo tee /var/lib/finite-vm/check-native-nix-nars.py \
    <scripts/bluebuild/check-native-nix-nars.py >/dev/null
  # With the native backport retired the image has no runtime manifest, and
  # the same signed-NAR controls (including complete-body/416) must pass
  # against the installer-provided Nix selected by the default profile.
  # check-native-nix-guest.py has already bound which of the two is expected.
  # shellcheck disable=SC2016 # Expanded by the guest shell.
  runtime=$(ssh "${ssh_args[@]}" 'if [[ -e /usr/lib/finite/nix-runtime ]]; then
    jq -er .runtime /usr/lib/finite/nix-runtime/runtime.json
  else
    binary=$(readlink -f /nix/var/nix/profiles/default/bin/nix) && printf "%s\n" "${binary%/bin/nix}"
  fi')
  [[ $runtime =~ ^/nix/store/[a-z0-9]{32}-determinate-nix-[^/]+$ ]]
  ssh "${ssh_args[@]}" sudo python3 /var/lib/finite-vm/check-native-nix-nars.py \
    --runtime "$runtime" >"$state/native-nars-$operation.json"
fi
case "$operation" in
initialize)
selection=base
home_timings=1
if [[ $phase_name == upgrade ]]; then
  # The published predecessor's Nix internal JSON saturated the capture budget.
  # Keep its ordinary Nix output and the guest stage timings.
  home_timings=0
elif [[ $profile == finite-dev ]]; then
  selection=developer
  # Keep the bounded capture of guest stages and ordinary Nix output. The cold
  # developer build can fill the capture with internal progress events alone.
  if [[ ${FINITE_LOCAL_VM_VALIDATION:-false} == true && ${GITHUB_EVENT_NAME:-} == workflow_dispatch ]]; then
    home_timings=0
  fi
fi
ssh "${ssh_args[@]}" bash -s -- "$profile" "$phase_name" "$selection" "$home_timings" \
    "${FINITE_GNOME_VALIDATION:-false}" <<'GUEST' 2>&1 | python3 scripts/bluebuild/guest-timings.py "$state/guest-timings.json" --log "$state/home-init.log.gz" --secret "$secrets/luks-key"
set -euo pipefail
guest_now() {
  local uptime unused
  read -r uptime unused </proc/uptime
  printf '%s\n' "${uptime%.*}"
}
guest_stage=
guest_started=0
guest_finish() {
  local status=$1
  if [[ -n $guest_stage ]]; then
    printf 'FINITE_GUEST_STAGE %s %s %s\n' "$guest_stage" "$(($(guest_now) - guest_started))" "$status"
    guest_stage=
  fi
}
guest_begin() {
  guest_finish 0
  guest_stage=$1
  guest_started=$(guest_now)
}
guest_disk_snapshot() {
  {
    echo "Guest disk snapshot: $1"
    timeout 5s df -B1 -- / /var/home/nix /var/log "$HOME/.cache" 2>/dev/null || true
    timeout 10s sudo -n du -sx -B1 -- /var/log "$HOME/.cache" /var/home/nix 2>/dev/null || true
  } | head -c 8192 || true
}
guest_exit() {
  local status=$?
  trap - EXIT
  if (( status != 0 )); then
    echo 'Recent Bluefin Homebrew preinstall journal from this guest:'
    timeout 8s journalctl --user --boot --unit=brew-preinstall.service \
      --lines=60 --no-pager --output=cat 2>&1 | tail -c 8192 || true
  fi
  guest_disk_snapshot after-initialize
  guest_finish "$status"
  exit "$status"
}
trap guest_exit EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
guest_begin startup-checks
export XDG_RUNTIME_DIR="/run/user/$(id -u)"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
export FINITE_NIX_COMMAND=/nix/var/nix/profiles/default/bin/nix
export PATH="${FINITE_NIX_COMMAND%/*}:$PATH"
# Budget from the guest's CPUs/RAM, not the host runner. Preserve inherited config.
export NIX_CONFIG="${NIX_CONFIG:-}
$(python3 /var/lib/finite-vm/nix-resources.py --config)"
python3 /var/lib/finite-vm/nix-resources.py --verify --nix "$FINITE_NIX_COMMAND"
guest_begin homebrew-setup
echo 'Checking the desktop user and shared Homebrew initialization'
[[ $(id -u) == 1000 && $(id -g) == 1000 ]]
sudo systemctl start brew-setup.service
stat -c '%u:%g %a %n' /home/linuxbrew/.linuxbrew /home/linuxbrew/.linuxbrew/Homebrew
[[ -w /home/linuxbrew/.linuxbrew/Homebrew && -w /home/linuxbrew/.linuxbrew/Cellar ]]
guest_begin predecessor-preparation
if [[ $2 == upgrade ]]; then
  # Generate the fixture with the predecessor's own writer contract. Its
  # saved profile and lock must survive the upgrade and rollback unchanged.
  capabilities=$(/usr/libexec/finite/home-init --capabilities </dev/null)
  schema=$(jq -er '
    .writeSchema as $s | select(($s == 3 or $s == 4) and
      (.initializeSchemas | index($s) != null)) | $s' <<<"$capabilities")
  jq -n --arg foundation "$(jq -er .foundation /usr/share/finite/profile.json)" --argjson schema "$schema" \
    '{schema:$schema,foundation:$foundation,hardware:"generic-x86_64",packages:[],roles:[],capabilities:[],identity:{}}' >"$HOME/profile.json"
  bash /var/lib/finite-vm/prepare-predecessor-home
fi
guest_begin home-init
guest_disk_snapshot before-initialize
if [[ $5 == true ]]; then
  echo 'Starting the installed first-login service in the GNOME Wayland session'
  FOUNDATION_TIMINGS="$4" bash /var/lib/finite-vm/start-vm-gnome.sh </dev/null
elif [[ $2 == upgrade ]]; then
  echo 'Building and activating the predecessor Home Manager environment'
  FOUNDATION_TIMINGS="$4" /usr/libexec/finite/home-init --profile "$HOME/profile.json" </dev/null 2>&1
else
  # The guest is headless. Supply only the graphical selector's response and
  # run the bundled adapter, catalog, Nix socket checks and initializer.
  (
    selector=$(mktemp -d)
    trap 'rm -f -- "$selector/zenity" "$selector/used"; rmdir -- "$selector"' EXIT
    cat >"$selector/zenity" <<'SELECTOR'
#!/usr/bin/env bash
set -eu
case "${1:-}" in
  --list)
    case "$FINITE_VM_SELECTION" in
      base) ;;
      developer) printf '%s\n' developer ;;
      *) exit 2 ;;
    esac
    touch "${FINITE_VM_SELECTOR_RECEIPT:?}"
    ;;
  --error) exit 0 ;;
  *) exit 2 ;;
esac
SELECTOR
    chmod 700 "$selector/zenity"
    PATH="$selector:$PATH" FINITE_VM_SELECTION="$3" FINITE_VM_SELECTOR_RECEIPT="$selector/used" FOUNDATION_TIMINGS="$4" \
      /usr/libexec/finite/home-first-login </dev/null
    [[ -f "$selector/used" ]] || { echo 'Fresh first login did not reach the role selector' >&2; exit 1; }
  )
fi
if [[ $2 != upgrade && $3 == developer ]] && jq -e '.foundations | has("finite")' /usr/share/finite/home-profile-catalog.json >/dev/null; then
  generation="${XDG_STATE_HOME:-$HOME/.local/state}/home-manager/gcroots/current-home"
  configuration="${XDG_CONFIG_HOME:-$HOME/.config}/home-manager"
  before=$(sha256sum -- "$configuration/profile.json" "$configuration/flake.lock")
  (
    if [[ $5 == true ]]; then unset DBUS_SESSION_BUS_ADDRESS; fi
    FOUNDATION_TIMINGS=0 \
      "$generation/home-path/bin/foundation" home apply </dev/null
  )
  [[ $(sha256sum -- "$configuration/profile.json" "$configuration/flake.lock") == "$before" ]]
fi
GUEST
# A diagnostic storage failure is distinct from the guest process exit. The
# pipeline above preserves a nonzero SSH status; only successful guests reach
# this fail-closed evidence check, after all guest output has been drained.
python3 - "$state/home-init-log.json" <<'CAPTURE'
import json
import sys
with open(sys.argv[1]) as stream:
    receipt = json.load(stream)
if receipt.get('captureComplete') is not True:
    raise SystemExit('VM diagnostic evidence incomplete; guest exit status is recorded separately')
CAPTURE
# Initializers and their children must not consume commands from bash -s stdin.
# Establish the fixture over a separate SSH request, then prove it exists before
# changing deployments so an uncreated marker cannot masquerade as data loss.
ssh "${ssh_args[@]}" python3 - "$phase_name" "$selection" >"$state/initialized-home.json" <<'HOME_INITIALIZED'
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

phase, selection = sys.argv[1:]
config_home = Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config')
configuration = config_home / 'home-manager'
customization = configuration / 'customize.nix'
for name in ('flake.nix', 'flake.lock', 'profile.json', 'customize.nix'):
    if not (configuration / name).is_file():
        raise ValueError('Home initialization did not produce the required configuration file: ' + name)
if Path('/var/home/nix/finite-acceptance').read_text().rstrip('\n') != 'persistent-nix-state':
    raise ValueError('Nix persistence fixture was not initialized')

checks = {'nixState': True, 'homeCustomization': True}
evidence = {'schema': 1, 'status': 'pass', 'checks': checks}
if phase != 'upgrade':
    image = Path('/usr/share/finite')
    image_profile = json.loads((image / 'profile.json').read_text())
    catalog = json.loads((image / 'home-profile-catalog.json').read_text())
    installed = json.loads((configuration / 'profile.json').read_text())
    expected_preset = 'finite' if 'finite' in catalog['foundations'] else image_profile['foundation']
    expected_roles = ['developer'] if selection == 'developer' else []
    if (installed.get('foundation'), installed.get('roles')) != (expected_preset, expected_roles):
        raise ValueError('First login did not select the expected preset and roles')
    checks['firstLogin'] = True

    source = json.loads((image / 'foundation-source.json').read_text())
    lock = json.loads((configuration / 'flake.lock').read_text())
    foundation_node = lock['nodes'][lock['root']]['inputs']['foundation']
    locked = lock['nodes'][foundation_node]['locked']
    if not all(source.get(key) and source[key] == locked.get(key) for key in ('rev', 'narHash')):
        raise ValueError('Personal Foundation lock does not match the image source')
    evidence['foundation'] = {'preset': expected_preset, 'roles': expected_roles,
                              'rev': source['rev'], 'narHash': source['narHash']}

    if selection == 'developer':
        ghostty = config_home / 'ghostty/config.ghostty'
        commands = re.findall(r'^command\s*=\s*(\S+)\s*$', ghostty.read_text(), re.MULTILINE)
        if len(commands) != 1 or not re.fullmatch(r'/nix/store/[a-z0-9]{32}-[^/]+/bin/zsh', commands[0]):
            raise ValueError('Ghostty does not select the managed Zsh')
        zsh = commands[0]
        shell_check = '''
          [[ $SHELL == "$1" && $ZDOTDIR == "$2" && -r $ZDOTDIR/.zshrc ]] || exit 1
          [[ $STARSHIP_CONFIG == "$ZDOTDIR/starship.toml" && -s $STARSHIP_CONFIG ]] || exit 2
          (( $+widgets[fzf-history-widget] && $+widgets[_fzf_file_no_hidden] )) || exit 3
          zvm_after_init || exit 4
          [[ $(bindkey '^R') == *fzf-history-widget ]] || exit 5
        '''
        subprocess.run([zsh, '-lic', shell_check, 'finite-vm', zsh, str(config_home / 'zsh')],
                       env={**os.environ, 'TERM': 'xterm-256color'}, stdin=subprocess.DEVNULL,
                       stdout=sys.stderr, check=True, timeout=30)
        checks['developerShell'] = True
        if expected_preset == 'finite':
            checks['developerReapply'] = True

with customization.open('a') as output:
    output.write('\n# VM acceptance customization\n')
content = customization.read_bytes()
if b'VM acceptance customization' not in content:
    raise ValueError('Home customization fixture was not initialized')
evidence['customizationSha256'] = hashlib.sha256(content).hexdigest()
print(json.dumps(evidence))
HOME_INITIALIZED

;;
updated)
ssh "${ssh_args[@]}" python3 - >"$state/updated-home.json" <<'HOME_PERSISTENCE'
import json
from pathlib import Path
import sys

checks = {}
errors = []
for name, path, expected, exact in (
    ('nixState', Path('/var/home/nix/finite-acceptance'), 'persistent-nix-state', True),
    ('homeCustomization', Path.home() / '.config/home-manager/customize.nix', 'VM acceptance customization', False),
):
    try:
        content = path.read_text()
        matched = content.rstrip('\n') == expected if exact else expected in content
        checks[name] = matched
        if not matched:
            errors.append(f'{name}: persisted marker changed at {path}')
    except OSError as error:
        checks[name] = False
        errors.append(f'{name}: cannot read {path}: {error.strerror}')
print(json.dumps({'schema': 1, 'status': 'pass' if all(checks.values()) else 'fail', 'checks': checks, 'errors': errors}))
for error in errors:
    print('Post-upgrade persistence check failed: ' + error, file=sys.stderr)
raise SystemExit(bool(errors))
HOME_PERSISTENCE
;;
*) echo "Unknown VM functional operation" >&2; exit 2 ;;
esac
