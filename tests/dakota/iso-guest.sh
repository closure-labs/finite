#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."
source scripts/dakota/qualify-dakota-iso-guest.sh

scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT

/usr/bin/python3 - "$scratch" <<'PY'
from pathlib import Path
import sys

directory = Path(sys.argv[1])
guid = '4a67b082-0a4c-41cf-b6c7-440b29bb8c4f'
attributes = b'\x06\x00\x00\x00'
fixtures = {
    'LoaderDevicePartUUID': '301bcc10-cc0b-48e8-a454-db5bcc593020\0',
    'LoaderImageIdentifier': '\\EFI\\BOOT\\grubx64.efi\0',
    'LoaderEntrySelected': 'bootc_dakota-20261208-0.conf\0',
    'MissingTerminator': 'must stay private',
    'EmbeddedTerminator': 'must\0stay private\0',
    'RepeatedTerminator': 'must stay private\0\0',
    'ControlCharacter': 'must stay private\n\0',
    'Oversized': 'x' * 4096 + '\0',
}
for name, text in fixtures.items():
    (directory / f'{name}-{guid}').write_bytes(attributes + text.encode('utf-16-le'))
(directory / f'Short-{guid}').write_bytes(attributes)
(directory / f'OddByteCount-{guid}').write_bytes(attributes + b'\x41\x00\x00\x00\x00')
(directory / f'MalformedUnicode-{guid}').write_bytes(attributes + b'\x00\xd8\x00\x00')
PY

[[ $(efi_string LoaderDevicePartUUID "$scratch") == '301bcc10-cc0b-48e8-a454-db5bcc593020' ]]
[[ $(efi_string LoaderImageIdentifier "$scratch") == '\EFI\BOOT\grubx64.efi' ]]
[[ $(efi_string LoaderEntrySelected "$scratch") == 'bootc_dakota-20261208-0.conf' ]]
for invalid in MissingTerminator EmbeddedTerminator RepeatedTerminator ControlCharacter Oversized Short OddByteCount MalformedUnicode; do
  if efi_string "$invalid" "$scratch" >"$scratch/out" 2>"$scratch/err"; then
    printf 'Accepted malformed EFI value in %s\n' "$invalid" >&2
    exit 1
  fi
  [[ ! -s $scratch/out && $(<"$scratch/err") == 'FINITE_DAKOTA_BOOT_EFI malformed' ]]
done
if efi_string Missing "$scratch" >"$scratch/out" 2>"$scratch/err"; then
  exit 1
fi
[[ ! -s $scratch/out && $(<"$scratch/err") == 'FINITE_DAKOTA_BOOT_EFI unavailable' ]]

# vfat can be mounted over a systemd autofs at the same path.
touch "$scratch/esp" "$scratch/other"
ln -s esp "$scratch/esp-alias"
printf '%s\n' \
  '28 23 0:26 / /efi rw,relatime - autofs systemd-1 rw' \
  "29 28 254:1 / /efi rw,nosuid,nodev,noexec - vfat $scratch/esp-alias rw" \
  "31 23 254:2 / /other rw - ext4 $scratch/other rw" >"$scratch/mountinfo"
findmnt() { command findmnt --tab-file "$scratch/mountinfo" "$@"; }
check_esp_mount "$scratch/esp" /efi
if check_esp_mount "$scratch/other" /efi || check_esp_mount "$scratch/other" /other ||
  check_esp_mount "$scratch/esp" /missing; then
  printf 'Accepted a wrong device, non-VFAT filesystem or missing ESP mount\n' >&2
  exit 1
fi
unset -f findmnt

# Dakota uses a plain key-file slot for recovery and a distinct PCR 7 token.
header='{"keyslots":{"0":{"type":"luks2"},"1":{"type":"luks2"}},
         "tokens":{"0":{"type":"systemd-tpm2","tpm2-pcrs":[7],"keyslots":["1"]}}}'
expected='{"tpmToken":"0","tpmKeyslot":"1","tpmPCRs":[7],"recoveryKeyslot":"0"}'
[[ $(luks_slots <<< "$header") == "$expected" ]]

for invalid in \
  'del(.tokens)' \
  '.tokens["0"]["tpm2-pcrs"] = []' \
  '.tokens["0"]["tpm2-pcrs"] = [0]' \
  '.tokens["0"]["tpm2-pin"] = true' \
  '.tokens["1"] = {"type":"systemd-recovery","keyslots":["0"]}' \
  '.tokens["0"].keyslots = ["1","0"]' \
  'del(.keyslots["1"])' \
  'del(.keyslots["0"])'; do
  if jq -c "$invalid" <<< "$header" | luks_slots; then
    printf 'Accepted unexpected Dakota LUKS metadata after %s\n' "$invalid" >&2
    exit 1
  fi
done
