#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."
source scripts/dakota/qualify-dakota-iso-guest.sh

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
