#!/usr/bin/bash
# Install the browser aspect alongside a sealed Finite GNOME pilot deployment.
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin LC_ALL=C
unset LD_LIBRARY_PATH LD_PRELOAD
(( EUID == 0 && $# == 0 )) || { echo 'Run sudo bash ipu-browser/install.sh' >&2; exit 1; }
here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
state=/var/lib/finite-ipu-browser
pref=/etc/firefox/defaults/pref/finite-ipu-camera.js
target=$(readlink -- "$here${pref}")
[[ $target == /run/finite-ipu-camera/firefox.js ]]
if [[ ( -e $pref || -L $pref ) && $(readlink -- "$pref" || :) != "$target" ]]; then
    echo "Preserving existing Firefox preference at $pref" >&2
    exit 1
fi

install -d -m 0755 "$state"
exec 9<"$state"
flock -x 9
stage=$(mktemp -d -- "$state/.install.XXXXXXXX")
trap 'rm -rf -- "$stage"' EXIT
for file in has-ipu-camera configure-ipu-chromium ipu-camera.js; do
    install -m 0644 -- "$here/usr/libexec/finite/$file" "$stage/$file"
done
chmod 0755 "$stage/has-ipu-camera"
# The signed pilot has a read-only /usr. Keep the same unit ordering and
# conditions as the image, pointing the two units at the installed helpers.
for spec in system/finite-ipu-camera.service user/finite-ipu-chromium.service; do
    sed "s|/usr/libexec/finite/|$state/|g" "$here/usr/lib/systemd/$spec" >"$stage/${spec##*/}"
done
for file in has-ipu-camera configure-ipu-chromium ipu-camera.js; do
    mv -fT -- "$stage/$file" "$state/$file"
done
install -d -m 0755 "$(dirname -- "$pref")"
if [[ ! -L $pref ]]; then ln -s -- "$target" "$pref"; fi
for spec in system/finite-ipu-camera.service user/finite-ipu-chromium.service; do
    install -Dm 0644 -- "$stage/${spec##*/}" "/etc/systemd/$spec"
done
if command -v restorecon >/dev/null; then
    restorecon -R -- "$state" "$pref" /etc/systemd/{system/finite-ipu-camera.service,user/finite-ipu-chromium.service}
fi
systemctl daemon-reload
systemctl enable --now finite-ipu-camera.service
systemctl --global enable finite-ipu-chromium.service
