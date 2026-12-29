#!/usr/bin/env bash
# An optional built home-tools root exercises the pinned Nix profile generator.
set -euo pipefail
cd "$(dirname -- "${BASH_SOURCE[0]}")/../.."
# Only the VM can qualify installed packages. Exercise the observer's
# command contracts and failure paths here without running host services.
(
  source scripts/dakota/qualify-iso-home.sh
  scratch=$(mktemp -d)
  trap 'rm -rf "$scratch"' EXIT
  mkdir -p "$scratch"/{prefix/bin,profile/bin,other/bin}
  cat > "$scratch/profile/bin/nvim" <<'SH'
#!/usr/bin/env bash
[[ $* == '--headless -u NONE -i NONE -n +qa!' && -z ${nvim_fail:-} ]]
SH
  chmod +x "$scratch/profile/bin/nvim"
  cp "$scratch/profile/bin/nvim" "$scratch/other/bin/"
  PATH="$scratch/profile/bin:$PATH" check_nixpkgs_app "$scratch/profile"
  if PATH="$scratch/other/bin:$PATH" check_nixpkgs_app "$scratch/profile" ||
     PATH="$scratch/profile/bin:$PATH" nvim_fail=1 check_nixpkgs_app "$scratch/profile"; then exit 1; fi

  # shellcheck disable=SC2329 # Invoked by check_flatpak_sandbox.
  flatpak_fixture() {
    [[ $* == 'list --system --app' || $* == 'list --user --app' ]] || return 1
    printf '%s\n' "$2" >> "$scratch/inventory"
    [[ $2 != "${failed_scope:-}" ]]
  }
  # shellcheck disable=SC2329 # Invoked by check_flatpak_sandbox.
  sandbox_fixture() {
    [[ $* == *'--unshare-net --unshare-pid'* && $* == *'--ro-bind /usr /usr'* &&
       $* == *'/proc/self/ns/net'* && ${!#} == "$(readlink /proc/self/ns/net)" && -z ${sandbox_fail:-} ]]
  }
  check_flatpak_sandbox flatpak_fixture sandbox_fixture
  [[ $(< "$scratch/inventory") == $'--system\n--user' ]]
  if failed_scope=--user check_flatpak_sandbox flatpak_fixture sandbox_fixture ||
     failed_scope=--system check_flatpak_sandbox flatpak_fixture sandbox_fixture ||
     sandbox_fail=1 check_flatpak_sandbox flatpak_fixture sandbox_fixture; then exit 1; fi

  systemctl() {
    [[ $1 == show && $2 == -P && $4 == brew-setup.service ]] || return 1
    case $3 in
      ActiveState) echo "$unit_state" ;;
      LoadState) echo "${load:-loaded}" ;;
      Result) echo "${unit_result:-success}" ;;
      *) return 1 ;;
    esac
  }
  unit_state=activating
  sleep() { [[ $1 == 1 ]] && unit_state=inactive; }
  touch "$scratch/marker"
  cat > "$scratch/prefix/brew" <<'SH'
#!/usr/bin/env bash
[[ $HOMEBREW_NO_ANALYTICS == 1 && $HOMEBREW_NO_AUTO_UPDATE == 1 && $HOMEBREW_NO_INSTALL_FROM_API == 1 ]] || exit 1
case "$*" in
  --prefix) echo "${wrong_prefix:-${0%/bin/brew}}" ;;
  --version) echo "${version_output:-Homebrew 5.0.0}"; exit "${brew_status:-0}" ;;
  *) exit 1 ;;
esac
SH
  chmod +x "$scratch/prefix/brew"
  brew=$scratch/prefix/bin/brew
  ln -s ../brew "$brew"
  wait_for_homebrew "$scratch/marker" "$brew"
  [[ $unit_state == inactive ]]
  if wait_for_homebrew "$scratch/missing" "$brew" ||
     wait_for_homebrew "$scratch/marker" "$scratch/missing" ||
     load=not-found wait_for_homebrew "$scratch/marker" "$brew" ||
     unit_result=exit-code wait_for_homebrew "$scratch/marker" "$brew" ||
     unit_state=failed wait_for_homebrew "$scratch/marker" "$brew"; then exit 1; fi
  check_homebrew "$scratch/prefix"
  if wrong_prefix="$scratch/./prefix" check_homebrew "$scratch/prefix" ||
     brew_status=1 check_homebrew "$scratch/prefix" ||
     version_output=unexpected check_homebrew "$scratch/prefix"; then exit 1; fi
)
python3 -I - "$@" <<'PY'
import errno
import json
import os
from pathlib import Path
import runpy
import socket
import subprocess
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

main = runpy.run_path('files/dakota/iso/home-first-login')['main']
mod = main.__globals__
temp = tempfile.TemporaryDirectory()
base = Path(temp.name)
account = SimpleNamespace(pw_name='finite-desktop', pw_dir=str(base / 'home'))
home = Path(account.pw_dir)
home.mkdir()
config = home / '.config'
seed_dir = base / 'profiles'
seed_dir.mkdir()
seed = seed_dir / 'finite-desktop.yaml'
bin_dir = base / 'bin'
bin_dir.mkdir()
mod['NOTIFY'] = bin_dir / 'notify-send'
mod['SYSTEMD_RUN'] = bin_dir / 'systemd-run'
os.environ.update(HOME=str(home), XDG_CONFIG_HOME=str(config), PATH=f'{bin_dir}:' + os.environ['PATH'])
os.environ.pop('DISPLAY', None)
os.environ.pop('WAYLAND_DISPLAY', None)
run = base / 'run'
(run / 'nami').mkdir(parents=True)
for name in ('opengl-driver', 'opengl-driver-32'):
    (run / name).mkdir()
mod.update(environment=lambda account: None, TOOLS=bin_dir, SEEDS=seed_dir, DMI=base / 'dmi', RUN=run)


def program(name, content):
    path = bin_dir / name
    path.write_text('#!/usr/bin/env bash\nset -eu\n' + content + '\n')
    path.chmod(0o700)


if len(sys.argv) > 1:
    tools = Path(sys.argv[1])
    mod['SHARE'] = tools / 'share/finite'
    (bin_dir / 'yq').symlink_to(tools / 'bin/yq')
else:
    mod['SHARE'] = base / 'share'
    template = mod['SHARE'] / 'home-manager-template'
    (template / 'modules').mkdir(parents=True)
    for name in mod['FILES']:
        (template / name).write_text('pinned')
        (template / name).chmod(0o444)
    program('yq', '[[ $* == "-o=json . -" ]] && cat')
    program('nix-instantiate', """
[[ $* == "--store dummy:// --eval --strict --json "* ]]
[[ $7 == --argstr && $8 == profileFile && ${11} == hostFile ]]
jq -n --slurpfile p "$9" '{profile:$p[0],hardware:{"generic-x86_64":{imageHardware:["generic-x86_64"]}}}'
""")

program('nami', """
[[ $* == 'update --refresh' ]]
echo refresh >> "$HOME/refreshes"
exit 1
""")
program('foundation', """
[[ $* == 'home apply' && $FINITE_HOME_FLAKE_PATH != "$XDG_CONFIG_HOME/home-manager" ]]
[[ -f $XDG_CONFIG_HOME/home-manager/.finite-activation-pending ]]
cmp "$XDG_CONFIG_HOME/home-manager/flake.lock" "$FINITE_HOME_FLAKE_PATH/flake.lock"
echo apply >> "$HOME/events"
[[ ! -f $HOME/fail ]]
if [[ -e $HOME/concurrent-edit ]]; then
    echo edited > "$XDG_CONFIG_HOME/home-manager/customize.nix"
    ! grep -qx edited "$FINITE_HOME_FLAKE_PATH/customize.nix"
fi
mkdir -p "$XDG_CONFIG_HOME/finite"
cp "$FINITE_HOME_FLAKE_PATH/profile.json" "$XDG_CONFIG_HOME/finite/profile.json"
""")
program('notify-send', """
echo "$2" >> "$HOME/notifications"
exit 1
""")
program('systemd-run', """
[[ $* == '--user --quiet --collect --service-type=exec --expand-environment=no --property=PartOf=graphical-session.target '* ]]
[[ $* == *'--property=UnsetEnvironment=FINITE_HOME_FLAKE_PATH '* ]]
[[ $* == *'--setenv=PATH --setenv=XDG_DATA_DIRS '* ]]
[[ $* != *'--wait'* && ${!#} == */foundation-configure ]]
exec "${!#}"
""")
program('foundation-configure', """
[[ ! -e $XDG_CONFIG_HOME/home-manager/.finite-activation-pending ]]
echo configure >> "$HOME/events"
""")


def fresh():
    global root, marker, saved
    cfg = Path(tempfile.mkdtemp(dir=home))
    os.environ['XDG_CONFIG_HOME'] = str(cfg)
    root = cfg / 'home-manager'
    marker = root / '.finite-activation-pending'
    saved = cfg / 'finite/profile.json'
    (home / 'events').write_text('')


def rejects(step):
    try:
        main(step)
    except (ValueError, OSError, subprocess.CalledProcessError):
        return
    raise AssertionError(f'{step} unexpectedly succeeded')


def events():
    return (home / 'events').read_text().splitlines()


# Service accounts can have regular UIDs. Never touch their homes or run
# either stage of onboarding. Only then substitute the fixture's /tmp home.
for ignored in ('gdm-greeter-1', 'gnome-initial-setup', 'nixbld-1', 'svc'):
    identity = SimpleNamespace(pw_name=ignored, pw_uid=1001, pw_shell='/bin/bash',
                               pw_dir='/srv/svc' if ignored == 'svc' else '/home/' + ignored)
    with patch('pwd.getpwuid', return_value=identity), patch.object(Path, 'home', side_effect=AssertionError):
        main('seed')
        main('activate')
mod['desktop_account'] = lambda user: user is account

# A disconnected NIC or local VPN interface can exist even in an offline
# guest. Only consult kernel routing, without sending packets or doing DNS.
real_route = mod['has_route']
with patch('socket.socket') as create:
    probe = create.return_value.__enter__.return_value
    unreachable = OSError(errno.ENETUNREACH, 'unreachable')
    probe.connect.side_effect = [unreachable, None]
    assert mod['has_route']()
    assert create.call_args_list == [call(socket.AF_INET, socket.SOCK_DGRAM), call(socket.AF_INET6, socket.SOCK_DGRAM)]
    assert probe.method_calls == [call.connect(('198.51.100.1', 443)), call.connect(('2001:db8::1', 443))]
    create.reset_mock()
    probe.connect.side_effect = None
    assert mod['has_route']()
    create.assert_called_once_with(socket.AF_INET, socket.SOCK_DGRAM)
    create.side_effect = [unreachable, OSError(errno.EAFNOSUPPORT, 'no IPv6')]
    assert not mod['has_route']()
    create.side_effect = PermissionError(errno.EPERM, 'unexpected failure')
    try:
        mod['has_route']()
    except PermissionError:
        pass
    else:
        raise AssertionError('A denied socket must not be reported as offline')

status = mod['failure_status']
for command, code in [('foundation', 20), ('systemd-run', 21), ('yq', 22)]:
    assert status(subprocess.CalledProcessError(1, [bin_dir / command])) == code
assert status(BlockingIOError()) == 23 and status(ValueError()) == 24 and status(OSError()) == 25

with (patch('os.getuid', return_value=1001), patch('pwd.getpwuid', return_value=account),
      patch.dict(mod, has_route=lambda: True)):
    fresh()
    main('seed')
    assert marker.is_file() and not events()
    for name in mod['FILES']:
        assert (root / name).stat().st_mode & 0o777 == 0o600
        if name != 'profile.json':
            assert (root / name).read_bytes() == (mod['SHARE'] / 'home-manager-template' / name).read_bytes()
    profile = json.loads((root / 'profile.json').read_bytes())
    assert profile['schema'] == 4 and profile['foundation'] == 'bluefin-gnomeos'
    assert profile['hardware'] == 'generic-x86_64' and profile['roles'] == []
    assert profile['identity']['username'] == account.pw_name
    assert profile['identity']['homeDirectory'] == account.pw_dir
    assert not (home / 'notifications').exists()
    os.environ['WAYLAND_DISPLAY'] = 'wayland-0'
    with (patch('socket.if_nameindex', return_value=[(1, 'lo'), (2, 'tun0')]),
          patch('socket.socket', side_effect=unreachable),
          patch.dict(mod, has_route=real_route, time=Mock())):
        pending = marker.read_bytes()
        main('activate')
        assert mod['time'].sleep.call_args_list == [call(1)] * 15
        assert marker.read_bytes() == pending and not events()
        assert (home / 'notifications').read_text().splitlines() == ['Finite setup is pending']
        (home / 'notifications').unlink()
    # Seeding and offline activation must work without a system daemon.
    # With a route, preserve the pending snapshot and allow a later retry.
    with patch.dict(mod, time=Mock()):
        rejects('activate')
        assert mod['time'].sleep.call_args_list == [call(1)] * 120
        assert marker.read_bytes() == pending and not events()
        assert (home / 'notifications').read_text().splitlines() == ['Finite setup is pending']
        (home / 'notifications').unlink()
    assert not (home / 'refreshes').exists()
    with socket.socket(socket.AF_UNIX) as daemon:
        daemon.bind(str(run / 'nami/daemon.sock'))
        assert mod['nami_ready']()
        for name in ('opengl-driver', 'opengl-driver-32'):
            (run / name).rmdir()
            assert not mod['nami_ready']()
            (run / name).mkdir()
        (bin_dir / 'nami').chmod(0o600)
        assert not mod['nami_ready']()
        (bin_dir / 'nami').chmod(0o700)
    (home / 'fail').touch()
    rejects('activate')
    assert marker.is_file() and events() == ['apply']
    assert (home / 'notifications').read_text().splitlines() == ['Setting up Finite', 'Finite setup did not finish']
    (home / 'fail').unlink()
    main('seed')
    # The embedded catalog remains usable when metadata refresh fails.
    with patch.dict(mod, has_route=Mock(side_effect=[False, True]),
                    nami_ready=Mock(side_effect=[False, True]), time=Mock()):
        main('activate')
        assert mod['time'].sleep.call_args_list == [call(1)] * 2
    assert (home / 'refreshes').read_text().splitlines() == ['refresh', 'refresh']
    main('activate')
    assert not marker.exists() and events() == ['apply', 'apply', 'configure']
    assert (home / 'notifications').read_text().splitlines()[2:] == [
        'Setting up Finite', 'Your Finite profile is active']
    (root / 'customize.nix').write_text('user settings')
    main('seed')
    assert (root / 'customize.nix').read_text() == 'user settings' and not marker.exists()

    fresh()
    main('seed')
    with patch.dict(mod, has_route=Mock(side_effect=[False, True]), time=Mock()):
        mod['time'].sleep.side_effect = lambda _: (root / 'customize.nix').write_text('review first')
        main('activate')
    assert not events() and marker.is_file()
    fresh()
    main('seed')
    (home / 'concurrent-edit').touch()
    main('activate')
    (home / 'concurrent-edit').unlink()
    assert (root / 'customize.nix').read_text().strip() == 'edited'
    assert events() == ['apply'] and marker.is_file()
    fresh()
    main('seed')
    (root / 'extra').mkdir()
    main('activate')
    assert not events() and marker.is_file()
    fresh()
    root.mkdir()
    (root / 'customize.nix').write_text('partial configuration')
    rejects('seed')
    assert not marker.exists()
    fresh()
    root.symlink_to(home)
    rejects('seed')
    fresh()
    saved.parent.mkdir()
    saved.symlink_to(home / 'events')
    rejects('seed')
    assert not root.exists() and not events()
    fresh()
    saved.parent.mkdir()
    seed.write_text(json.dumps(profile))
    saved.write_text('{"schema":3}')
    rejects('seed')
    assert not root.exists()
    alias = base / 'alias'
    alias.symlink_to(home)
    os.environ['HOME'] = str(alias)
    identity = dict(profile['identity'], homeDirectory=str(alias))
    saved.write_text(json.dumps(dict(profile, roles=['developer'], identity=identity)))
    main('seed')
    selected = json.loads((root / 'profile.json').read_bytes())
    assert selected['roles'] == ['developer'] and selected['identity']['homeDirectory'] == account.pw_dir
    assert os.environ['HOME'] == account.pw_dir
    main('activate')
    assert events() == ['apply']
    fresh()
    main('seed')
    assert json.loads((root / 'profile.json').read_bytes())['roles'] == []
    main('activate')
    assert events() == ['apply']
    fresh()
    seed.write_text(json.dumps(dict(profile, identity={'username': 'another-user'})))
    rejects('seed')
    assert not root.exists()
PY
