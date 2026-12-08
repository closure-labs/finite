#!/usr/bin/env bash
# Exercise generation changes while the ordinary test user is logged in to GNOME.
set -euo pipefail
[[ $(id -un) == finite-test && $(getenforce) == Enforcing ]]
XDG_RUNTIME_DIR="/run/user/$(id -u)"
export XDG_RUNTIME_DIR
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
export FOUNDATION_TIMINGS=0
NIX_CONFIG="${NIX_CONFIG:-}
$(python3 /var/lib/finite-vm/nix-resources.py --config)"
export NIX_CONFIG
configuration=${XDG_CONFIG_HOME:-$HOME/.config}/home-manager
root=${XDG_STATE_HOME:-$HOME/.local/state}/home-manager/gcroots/current-home
original=$configuration/finite-vm-original-customize.nix
[[ ! -e $original ]]
cp -- "$configuration/customize.nix" "$original"
immutable_files=("$configuration/profile.json" "$configuration/flake.lock" "$original")
before=$(sha256sum -- "${immutable_files[@]}")

apply_theme() {
    local theme=$1
    cat >"$configuration/customize.nix" <<NIX
{ foundationThemes, ... }: {
  imports = [ ./finite-vm-original-customize.nix foundationThemes.$theme ];
}
NIX
    env -u DBUS_SESSION_BUS_ADDRESS "$root/home-path/bin/foundation" home apply </dev/null >&2
}

assert_theme() {
    local key=$1 value=$2 actual deadline=$((SECONDS + 15))
    while ((SECONDS < deadline)); do
        actual=$(timeout 5s systemd-run --user --wait --pipe --collect --quiet -- \
            /usr/bin/gsettings get org.gnome.desktop.interface "$key")
        if [[ $actual == "'$value'" ]]; then return 0; fi
        sleep 1
    done
    printf 'Expected GNOME %s=%s after Home Manager activation; got %s\n' "$key" "$value" "$actual" >&2
    return 1
}

apply_theme foundation-slate
previous=$(realpath -e -- "$root")
assert_theme color-scheme prefer-dark
assert_theme accent-color teal
apply_theme vates-dark
candidate=$(realpath -e -- "$root")
[[ $candidate != "$previous" ]]
assert_theme color-scheme prefer-dark
assert_theme accent-color purple

# Use the documented generation activation entry point from the same user's
# SSH shell while GNOME's original bus stays live. Preserve the previous source.
sed -i 's/foundationThemes\.vates-dark/foundationThemes.foundation-slate/' "$configuration/customize.nix"
env -u DBUS_SESSION_BUS_ADDRESS "$previous/activate" </dev/null >&2
[[ $(realpath -e -- "$root") == "$previous" ]]
[[ $(sha256sum -- "${immutable_files[@]}") == "$before" ]]
assert_theme color-scheme prefer-dark
assert_theme accent-color teal

checked_paths=("$(realpath -e -- "$HOME")" "$(realpath -e -- "$configuration")"
               "$(realpath -e -- "${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user")"
               "$(realpath -e -- "${XDG_DATA_HOME:-$HOME/.local/share}/applications")")
if ! label_checks=$(sudo -n matchpathcon -V "${checked_paths[@]}" 2>&1); then
    printf '%s\n' "$label_checks" >&2
    exit 1
fi

ghostty=$root/home-path/bin/ghostty
[[ -x $ghostty ]]
trace=$(mktemp "$XDG_RUNTIME_DIR/finite-vm-ghostty.XXXXXXXX")
trap 'rm -f -- "$trace"' EXIT
if ! timeout 35s systemd-run --user --wait --pipe --collect --quiet \
    --property=RuntimeMaxSec=30s --setenv=WAYLAND_DEBUG=client -- \
    "$ghostty" --gtk-single-instance=false -e /usr/bin/sleep 5 >"$trace" 2>&1; then
    tail -c 8192 "$trace" >&2
    exit 1
fi
if ! grep -Eq 'xdg_surface[@#][0-9]+\.configure\(' "$trace" ||
   ! grep -Eq 'wl_surface[@#][0-9]+\.attach\(wl_buffer[@#][0-9]+' "$trace"; then
    tail -c 8192 "$trace" >&2
    echo 'Ghostty did not configure a Wayland surface and attach a window buffer.' >&2
    exit 1
fi
jq -n --arg previous "$previous" --arg candidate "$candidate" --arg contexts "$label_checks" \
    '{schema:1,status:"pass",previous:{generation:$previous,accent:"teal"},
      candidate:{generation:$candidate,accent:"purple"},rolledBack:{generation:$previous,accent:"teal"},
      colorScheme:"prefer-dark",profileAndLockUnchanged:true,originalCustomizationRetained:true,
      labels:($contexts | split("\n")),application:{name:"Ghostty",waylandWindowBuffer:true}}'
