#!/usr/bin/env bash
# Run as the regular desktop user on installed x86_64 Finite GNOME.
# With --wayland, briefly draw a blue window using the host Python stdlib.
# This does not test downloads, portals or the host's AppArmor policy mode.
set -euo pipefail

fail() {
  printf 'Flatpak smoke test failed. %s\n' "$1" >&2
  exit 1
}

(( $# == 0 )) || [[ $# == 1 && $1 == --wayland ]] || fail 'Usage: gnome-flatpak.sh [--wayland]'
(( UID != 0 && EUID == UID )) || fail 'Run as a regular desktop user.'
loader=/lib64/ld-linux-x86-64.so.2
[[ $(uname -m) == x86_64 && -x $loader && -x /usr/bin/bash ]] ||
  fail 'Expected the x86_64 host loader and Bash.'
[[ -x /usr/bin/flatpak ]] || fail 'The OS Flatpak CLI is missing.'

# Save the desktop endpoint before switching to a private runtime directory.
if (( $# )); then
  [[ ${XDG_RUNTIME_DIR-} == /* && ${WAYLAND_DISPLAY-} =~ ^wayland-[0-9]+$ ]] ||
    fail 'Run from a local Wayland terminal.'
  display=$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY
  [[ -S $display && -O $display && ! -L $display ]] || fail 'Expected a Wayland socket owned by this user.'
  script=$(realpath -- "${BASH_SOURCE[0]}")
  client=${script%/*}/gnome-flatpak-frame.py
  network=$(readlink /proc/self/ns/net)
  [[ $network =~ ^net:\[[0-9]+\]$ ]] || fail 'Cannot identify the host network namespace.'
fi

# Keep the installation, app data, caches and runtime state separate from
# the account's real Flatpaks. Never forward arbitrary desktop variables.
umask 077
work=$(mktemp -d /tmp/finite-flatpak.XXXXXXXX)
trap 'rm -rf -- "$work"' EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM
cd "$work"
mkdir -p home tmp run config/flatpak
clean=(/usr/bin/env -i PATH=/usr/bin:/bin LC_ALL=C HOME="$work/home" TMPDIR="$work/tmp"
  XDG_CONFIG_HOME="$work/config" XDG_DATA_HOME="$work/data" XDG_CACHE_HOME="$work/cache"
  XDG_STATE_HOME="$work/state" XDG_RUNTIME_DIR="$work/run" FLATPAK_USER_DIR="$work/user"
  FLATPAK_CONFIG_DIR="$work/config/flatpak" FLATPAK_SYSTEM_DIR="$work/system"
  DBUS_SESSION_BUS_ADDRESS="${DBUS_SESSION_BUS_ADDRESS-}")

# The runtime provides the ELF interpreter. Flatpak adds /app/lib to the
# library search path. Include only the host binaries and libraries needed.
app=org.finite.DesktopProbe
runtime=org.finite.Runtime
mkdir -p runtime/{files,export,usr/lib64} app/{files/bin,files/lib,export}
printf '[Runtime]\nname=%s\n' "$runtime" >runtime/metadata
printf '[Application]\nname=%s\nruntime=%s/x86_64/test\ncommand=bash\n' "$app" "$runtime" >app/metadata
cp -L -- "$loader" runtime/usr/lib64/
cp -L -- /usr/bin/bash app/files/bin/
if (( $# )); then
  "${clean[@]}" /usr/bin/python3 -I -S "$client" --stage
fi
shopt -s nullglob
for exe in app/files/bin/* app/files/lib/python*/lib-dynload/*.so; do
  "${clean[@]}" "$loader" --list "$exe" || exit 1
done | while read -r _ arrow library _; do
  if [[ $arrow == '=>' && $library == /* ]]; then
    cp -L -- "$library" app/files/lib/
  fi
done

flatpak=("${clean[@]}" /usr/bin/flatpak)
"${flatpak[@]}" build-export --runtime repo runtime test >/dev/null
"${flatpak[@]}" build-export repo app test >/dev/null
"${flatpak[@]}" install --user --noninteractive --no-related --no-deps "$work/repo" \
  "runtime/$runtime/x86_64/test" "app/$app/x86_64/test" >/dev/null

# Pass a known host file so isolation is checked even on hosts without Nix.
# shellcheck disable=SC2016 # Evaluate these expressions inside the app.
result=$("${flatpak[@]}" run --user --sandbox "$app" -euc '
  [[ $FLATPAK_ID == "$1" && -f /.flatpak-info && /proc/self/exe -ef /app/bin/bash ]]
  [[ ! -e "$2" && ! -e /nix/store && ! -e /var/home/nix && ! -e /home/linuxbrew ]]
  printf "%s\n" "$FLATPAK_ID"
' probe "$app" "$work/app/metadata") || fail 'App launch or sandbox checks failed.'
[[ $result == "$app" ]] || fail 'Missing launch confirmation from the sandbox.'
printf 'Launched %s offline and verified sandbox isolation.\n' "$app"

if (( $# )); then
  # Grant only the Wayland socket, retaining a private home and network.
  result=$(timeout 30s "${clean[@]}" WAYLAND_DISPLAY="$display" /usr/bin/flatpak run \
    --user --sandbox --socket=wayland --command=/app/bin/python3 "$app" -I -S \
    /app/frame.py "$app" "$work/app/metadata" "$network") ||
    fail 'Wayland frame check failed.'
  [[ $result == "$app frame" ]] || fail 'Missing Wayland frame callback.'
  printf 'The compositor acknowledged a frame from %s.\n' "$app"
fi
