#!/usr/bin/env bash
set -euo pipefail
export PATH=/usr/sbin:/usr/bin
[[ ${IMAGE_NAME:-} == finite-native-fedora-nix-pilot ]]

# Upgrade the matching Fedora RPMs together while BlueBuild is still installing
# packages. Later modules install Finite's units, identities and SELinux policy.
cd "${CONFIG_DIRECTORY:?}/fedora-nix-pilot-rpms"
native=(nix nix-core nix-libs)
noarch=(nix-daemon nix-filesystem nix-legacy nix-system)
packages=("${native[@]}" "${noarch[@]}")
format='%{NAME} %{EPOCHNUM}:%{VERSION}-%{RELEASE}.%{ARCH}\n'
version=2.35.6
stock=1.fc45
backport=1.fc45.finite.1
expected() {
  local package
  for package in "${native[@]}"; do printf '%s 0:%s-%s.x86_64\n' "$package" "$version" "$1"; done
  for package in "${noarch[@]}"; do printf '%s 0:%s-%s.noarch\n' "$package" "$version" "$1"; done
}

diff -u <(expected "$stock") <(rpm -q --qf "$format" "${packages[@]}")
rpms=()
for package in "${native[@]}"; do
  rpms+=("$package-$version-$backport.x86_64.rpm")
done
for package in "${noarch[@]}"; do
  rpms+=("$package-$version-$backport.noarch.rpm")
done
sha256sum --check --strict SHA256SUMS
diff -u <(expected "$backport") <(rpm --define '_pkgverify_level digest' -qp --qf "$format" "${rpms[@]}")
# The reviewed SRPM is Fedora-signed. The locally built outputs are bound by
# the staged manifest and checked again by RPM in this one offline transaction.
rpm --define '_pkgverify_level digest' -U -- "${rpms[@]}"
diff -u <(expected "$backport") <(rpm -q --qf "$format" "${packages[@]}")
