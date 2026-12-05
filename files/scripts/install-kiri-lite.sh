#!/usr/bin/env bash
set -euo pipefail

scripts=${CONFIG_DIRECTORY:?}/scripts
version=0.3.0
release=1
arch=x86_64
package="kiri-lite-$version-$release.$arch.rpm"
package_sha=4bb20f225728f676f22bdddf6cfb8f7239a57d3b2de38ceb5aa405b7f435ba45
key="$scripts/kiri-lite/release-key.asc"
public_certificate_sha256=25a6f7cb83504c202ae40279c7650e4f0c2d9543e07bcca3eb63c82ba901c388

[[ $(rpm --eval '%{_arch}') == "$arch" ]]
printf '%s  %s\n' "$public_certificate_sha256" "$key" | sha256sum --check --strict
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
rpm_path="$work/$package"
curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' \
    --connect-timeout 15 --max-time 120 --retry 2 --retry-max-time 300 --max-filesize 16777216 \
    --output "$rpm_path" "https://github.com/libracoder/kiri/releases/download/v$version/$package"
printf '%s  %s\n' "$package_sha" "$rpm_path" | sha256sum --check --strict

# Use the pinned Kiri key for this transaction through a temporary keyring.
mkdir "$work/keys"
verify=(--define '_keyring fs' --define "_keyringpath $work/keys" \
    --define "_keyring_lockpath $work/keyring.lock" --define '_pkgverify_level all')
rpmkeys --dbpath "$work/rpmdb" "${verify[@]}" --import "$key"
rpmkeys --dbpath "$work/rpmdb" "${verify[@]}" --checksig --verbose "$rpm_path"
[[ $(rpm --dbpath "$work/rpmdb" "${verify[@]}" -qp --qf '%{NAME} %{EPOCHNUM}:%{VERSION}-%{RELEASE} %{ARCH}' "$rpm_path") \
    == "kiri-lite 0:$version-$release $arch" ]]

# Keep the vendor engine and unit, with image-owned activation and group setup.
rpm "${verify[@]}" --install --noscripts --notriggers \
    --excludepath /usr/share/polkit-1/actions/dev.kiri.host-access.policy "$rpm_path"
install -Dm644 "$scripts/kiri-lite/socket.conf" /usr/lib/systemd/system/kiri.service.d/10-finite.conf
install -Dm644 "$scripts/kiri-lite/disabled.preset" /usr/lib/systemd/system-preset/00-finite-kiri.preset
install -Dm644 "$scripts/kiri-lite/group.conf" /usr/lib/sysusers.d/finite-kiri.conf
