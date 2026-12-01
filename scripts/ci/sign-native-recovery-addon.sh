#!/usr/bin/env bash
# Sign only the fixed, reviewed PE verified by the preceding workflow step.
set -euo pipefail
umask 077
[[ ${GITHUB_ACTIONS:-} == true && ${GITHUB_REPOSITORY:-} == closure-labs/finite ]]
[[ ${GITHUB_REF:-} == refs/heads/main && ${GITHUB_EVENT_NAME:-} == workflow_dispatch ]]
[[ ${GITHUB_WORKFLOW_REF:-} == closure-labs/finite/.github/workflows/native-console-recovery-addon.yml@refs/heads/main ]]
[[ ${GITHUB_SHA:?} == "$(git rev-parse HEAD)" ]]
input="${RUNNER_TEMP:?}/recovery.unsigned.efi"
unsigned=03422d6aad86af12d735cc34e8942b4aec2db2722385a0e94361442b237453d9
printf '%s  %s\n' "$unsigned" "$input" | sha256sum --check --strict
certificate="$(jq -er .certificate sources/boot-signing.json)"
fingerprint="$(openssl x509 -in "$certificate" -outform DER | sha256sum | cut -d' ' -f1)"
[[ "$fingerprint" == "$(jq -er .certificateDerSha256 sources/boot-signing.json)" ]]
openssl x509 -in "$certificate" -checkend 0 -noout
work="$(mktemp -d "$RUNNER_TEMP/recovery-credentials.XXXXXXXX")"
trap 'rm -rf -- "$work"' EXIT
printf '%s\n' "${FINITE_BOOT_SIGNING_KEY:?Protected production signing key is absent}" > "$work/key.pem"
unset FINITE_BOOT_SIGNING_KEY
output="$RUNNER_TEMP/native-console-recovery-signed"
mkdir "$output"
sbsign --key "$work/key.pem" --cert "$certificate" --output "$output/native-console-recovery.addon.efi" "$input"
rm -f -- "$work/key.pem"
sbverify --cert "$certificate" "$output/native-console-recovery.addon.efi"
for section in .cmdline .uname .initrd .sbat; do
  objcopy --dump-section "$section=$work/unsigned" "$input" "$work/temporary.efi"
  objcopy --dump-section "$section=$work/signed" "$output/native-console-recovery.addon.efi" "$work/temporary.efi"
  cmp "$work/unsigned" "$work/signed"
done
(
  cd "$output"
  sha256sum native-console-recovery.addon.efi > SHA256SUMS
)
jq -n --arg source "$GITHUB_SHA" --arg run "${GITHUB_RUN_ID:?}" --arg unsigned "$unsigned" \
  --arg certificate "$fingerprint" --arg signed "$(sha256sum "$output/native-console-recovery.addon.efi" | cut -d' ' -f1)" \
  --slurpfile qualification automation/github/native-console-recovery-qualification.json \
  '{schema: 1, sourceRevision: $source, run: $run, unsignedAddonSha256: $unsigned, addonSha256: $signed,
    certificateDerSha256: $certificate, qualification: $qualification[0]}' > "$output/provenance.json"
