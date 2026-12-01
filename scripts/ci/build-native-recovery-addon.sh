#!/usr/bin/env bash
# Reproduce the exact reviewed 7.3.6 root-unlock recovery add-on.
set -euo pipefail
export LC_ALL=C

output="${1:?usage: build-native-recovery-addon.sh OUTPUT}"
[[ ! -e "$output" ]]
work="$(mktemp -d)"
trap 'rm -rf -- "$work"' EXIT

dropin='usr/lib/systemd/system/dev-gpt\x2dauto\x2droot.device.d/90-finite-unlock.conf'
(
  umask 022
  cd "$work"
  mkdir -p "${dropin%/*}"
  printf '%s\n' '[Unit]' 'JobRunningTimeoutSec=2min' > "$dropin"
  find usr -exec touch -h -d @0 {} +
  find usr -print0 | sort -z | cpio --quiet --null --create --format=newc --owner=0:0 --reproducible
) > "$work/root-timeout.cpio"

ukify --config=/dev/null build \
  --uname=7.3.6-300.fc45.x86_64 \
  --cmdline='rd.systemd.mask=plymouth-start.service' \
  --initrd="$work/root-timeout.cpio" \
  --output="$work/recovery.unsigned.efi"
printf '%s  %s\n' \
  03422d6aad86af12d735cc34e8942b4aec2db2722385a0e94361442b237453d9 \
  "$work/recovery.unsigned.efi" | sha256sum --check --strict
install -m 0600 -- "$work/recovery.unsigned.efi" "$output"
