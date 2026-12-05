#!/usr/bin/env bash
# Build a native initramfs while preserving inherited kernel/module bytes.
set -euo pipefail
mapfile -t kernels < <(rpm -q --qf '%{VERSION}-%{RELEASE}.%{ARCH}\n' kernel-core)
[[ ${#kernels[@]} == 1 ]]
install -d /usr/lib/composefs /usr/lib/bootc/kargs.d /usr/lib/bootc/install/systemd-boot \
  /usr/lib/finite/efi /kernel /boot/EFI/Linux /efi
printf '%s\n' '# Persistent /etc and /var use the native bootc defaults.' > /usr/lib/composefs/setup-root-conf.toml
rm -f /usr/lib/ostree/prepare-root.conf /etc/ostree/prepare-root.conf
install -m0644 "$CONFIG_DIRECTORY/scripts/lib/native-kargs.toml" /usr/lib/bootc/kargs.d/00-finite-native.toml
install -d /etc/plymouth
printf '%s\n' '[Daemon]' 'Theme=spinner' > /etc/plymouth/plymouthd.conf
printf '%s\n' 'timeout 5' 'editor no' 'secure-boot-enroll off' > /usr/lib/bootc/install/systemd-boot/loader.conf
root_timeout=$(mktemp)
trap 'rm -f -- "$root_timeout"' EXIT
# GPT discovery waits for the unlocked root alias. Give the operator time
# to answer the prompt without changing timeouts for other devices.
printf '%s\n' '[Unit]' 'JobRunningTimeoutSec=2min' > "$root_timeout"
chmod 0644 "$root_timeout"
# Plymouth handles the splash and details prompt. Keep the console agent
# in the archive for boots where the Plymouth daemon does not start.
dracut --force --no-hostonly --omit ostree --add 'bootc crypt systemd-cryptsetup systemd-ask-password fido2 drm plymouth' \
  --include "$root_timeout" '/usr/lib/systemd/system/dev-gpt\x2dauto\x2droot.device.d/90-finite-unlock.conf' \
  "/usr/lib/modules/${kernels[0]}/initramfs.img" "${kernels[0]}"
bash /usr/libexec/finite/check-initramfs "${kernels[0]}" /usr/lib/modules native
