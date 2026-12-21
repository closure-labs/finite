#!/usr/bin/env bash
# Run `bash tests/integration/gnome-flatpak.sh` as your regular desktop user
# on installed x86_64 Finite GNOME. Requires Flatpak and the host Bash.
# This offline check launches a private command-line app. It does not test
# Flathub downloads, graphical portals or the host's AppArmor policy mode.
set -euo pipefail

fail() {
  printf 'Flatpak smoke test failed. %s\n' "$1" >&2
  exit 1
}

(( $# == 0 )) || fail 'Run without arguments.'
(( UID != 0 && EUID == UID )) || fail 'Run as a regular desktop user.'
loader=/lib64/ld-linux-x86-64.so.2
[[ $(uname -m) == x86_64 && -x $loader && -x /usr/bin/bash ]] ||
  fail 'Expected the x86_64 host loader and Bash.'
flatpak=$(type -P flatpak) || fail 'The Flatpak CLI is missing.'

# Keep the installation, app data, caches and runtime state separate from
# the account's real Flatpaks. Use the existing desktop bus configuration.
umask 077
work=$(mktemp -d /tmp/finite-flatpak.XXXXXXXX)
trap 'rm -rf -- "$work"' EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM
cd "$work"
export LC_ALL=C HOME="$work/home" TMPDIR="$work/tmp"
export XDG_CONFIG_HOME="$work/config" XDG_DATA_HOME="$work/data"
export XDG_CACHE_HOME="$work/cache" XDG_STATE_HOME="$work/state" XDG_RUNTIME_DIR="$work/run"
export FLATPAK_USER_DIR="$work/user" FLATPAK_CONFIG_DIR="$work/config/flatpak"
export FLATPAK_SYSTEM_DIR="$work/system"
mkdir -p "$HOME" "$TMPDIR" "$XDG_RUNTIME_DIR" "$FLATPAK_CONFIG_DIR"

# The runtime provides the ELF interpreter. Flatpak adds /app/lib to the
# library search path, so the app needs only Bash and its host libraries.
app=org.finite.DesktopProbe
runtime=org.finite.Runtime
mkdir -p runtime/{files,export,usr/lib64} app/{files/bin,files/lib,export}
printf '[Runtime]\nname=%s\n' "$runtime" >runtime/metadata
printf '[Application]\nname=%s\nruntime=%s/x86_64/test\ncommand=bash\n' "$app" "$runtime" >app/metadata
cp -L -- "$loader" runtime/usr/lib64/
cp -L -- /usr/bin/bash app/files/bin/
"$loader" --list /usr/bin/bash | while read -r _ arrow library _; do
  if [[ $arrow == '=>' && $library == /* ]]; then
    cp -L -- "$library" app/files/lib/
  fi
done

"$flatpak" build-export --runtime repo runtime test >/dev/null
"$flatpak" build-export repo app test >/dev/null
"$flatpak" install --user --noninteractive --no-related --no-deps "$work/repo" \
  "runtime/$runtime/x86_64/test" "app/$app/x86_64/test" >/dev/null

# Pass a known host file so isolation is checked even on hosts without Nix.
# shellcheck disable=SC2016 # Evaluate these expressions inside the app.
result=$("$flatpak" run --user --sandbox "$app" -euc '
  [[ $FLATPAK_ID == "$1" && -f /.flatpak-info && /proc/self/exe -ef /app/bin/bash ]]
  [[ ! -e "$2" && ! -e /nix/store && ! -e /home/linuxbrew ]]
  printf "%s\n" "$FLATPAK_ID"
' probe "$app" "$work/app/metadata") || fail 'App launch or sandbox checks failed.'
[[ $result == "$app" ]] || fail 'Missing launch confirmation from the sandbox.'
printf 'Launched %s offline and verified sandbox isolation.\n' "$app"
