#!/usr/bin/env bash
set -euo pipefail
update-ca-trust extract
python3 "$CONFIG_DIRECTORY/scripts/check-emsign-distrust.py"
python3 /usr/libexec/finite/desktop-integration image
test -s /usr/share/finite/profile.json
test -s /usr/lib/finite/determinate-nix-seed/receipt.json
test -d /usr/lib/finite/determinate-nix-seed/store
test -s /usr/share/selinux/packages/determinate-nix.pp
test ! -e /usr/lib/udev/rules.d/70-finite-espanso-input.rules
test -x /usr/bin/finite-keyboard-access
test -x /usr/bin/finite-app-status
test -r /usr/libexec/finite/lib/update-shell-env
# For duplicate recipes at the same depth, Just gives the first import precedence.
just_dir=/usr/share/ublue-os/just
sed -i \
  -e "1i import? \"$just_dir/60-custom.just\"" \
  -e '\|^import? "/usr/share/ublue-os/just/60-custom\.just"$|d' \
  "$just_dir/00-entry.just"
selected_update=$(just --justfile "$just_dir/00-entry.just" --show update)
finite_update=$(just --justfile "$just_dir/60-custom.just" --show update)
if [[ -z $finite_update || $selected_update != "$finite_update" ]]; then
  echo 'The Bluefin Just entrypoint must select the Finite update recipe.' >&2
  exit 1
fi
test -s /usr/share/finite/home-manager-template/customize.nix
test -s /usr/share/finite/home-profile-catalog.json
mapfile -t kernels < <(rpm -q --qf '%{VERSION}-%{RELEASE}.%{ARCH}\n' kernel-core)
[[ ${#kernels[@]} == 1 ]]
bash /usr/libexec/finite/check-initramfs "${kernels[0]}"
authselect check
bash /usr/libexec/finite/fix-home-selinux-contexts
find /usr/libexec/finite/firstboot-rpm-ostree.d -maxdepth 1 -type f -exec chmod 0755 {} +
rm -f /boot/symvers-*.xz
rm -rf /run/dnf /var/lib/rpm-state
# This runs before upstream cleanup. CI additionally lints the assembled image.
bootc container lint
