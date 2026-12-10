#!/usr/bin/env bash
set -euo pipefail

if (($# != 1)); then
	printf '%s\n' 'usage: kiri-overlay.sh STAGED_ROOTFS' >&2
	exit 2
fi

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
stage=$(realpath -e -- "$1")
[[ -d $stage && $stage != / ]]

version=0.3.0
package="kiri-lite_${version}_amd64.deb"
package_sha=fe65b5fedbe368a5c050054e40f1186c51f4f39f2ca6ddec570d9abfb81d664e
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT

curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' \
	--connect-timeout 15 --max-time 120 --retry 2 --retry-max-time 300 --max-filesize 16777216 \
	--output "$work/$package" "https://github.com/libracoder/kiri/releases/download/v$version/$package"
printf '%s  %s\n' "$package_sha" "$work/$package" | sha256sum --check --strict

expected=$(printf 'Package: kiri-lite\nVersion: %s\nArchitecture: amd64' "$version")
[[ $(dpkg-deb --field "$work/$package" Package Version Architecture) == "$expected" ]]

# The release contains static host tools. Extract data only and stage the files
# we use at Dakota's native paths without invoking Debian maintainer scripts.
source=$work/package
dpkg-deb --extract "$work/$package" "$source"
for binary in kiri kiri-init kiri-forge; do
	install -Dm755 -- "$source/usr/bin/$binary" "$stage/usr/bin/$binary"
done
ln -s -- kiri-forge "$stage/usr/bin/kfg"
install -Dm644 -- "$source/lib/systemd/system/kiri.service" "$stage/usr/lib/systemd/system/kiri.service"
install -Dm644 -- "$source/usr/lib/NetworkManager/conf.d/kiri.conf" "$stage/usr/lib/NetworkManager/conf.d/kiri.conf"
for document in LICENSE NOTICE copyright; do
	install -Dm644 -- "$source/usr/share/doc/kiri-lite/$document" "$stage/usr/share/doc/kiri-lite/$document"
done

overlay=$root/files/scripts/kiri-lite
install -Dm644 -- "$overlay/socket.conf" "$stage/usr/lib/systemd/system/kiri.service.d/10-finite.conf"
install -Dm644 -- "$overlay/disabled.preset" "$stage/usr/lib/systemd/system-preset/00-finite-kiri.preset"
install -Dm644 -- "$overlay/group.conf" "$stage/usr/lib/sysusers.d/finite-kiri.conf"
