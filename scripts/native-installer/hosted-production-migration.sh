#!/usr/bin/env bash
# Reuse exact verified production media and a signed legacy OCI fixture.
set -euo pipefail
[[ ${GITHUB_ACTIONS:-} == true && ${GITHUB_REPOSITORY:-} == closure-labs/finite ]]
[[ ${GITHUB_REF:-} == refs/heads/qualification/native-production-btrfs ]]
[[ ${GITHUB_SHA:?} == "$(git rev-parse HEAD)" ]]
umask 077
work=$(mktemp -d "$RUNNER_TEMP/native-production-btrfs.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
evidence="$PWD/.bluebuild/native-production-btrfs"
mkdir -p "$evidence"
native=ghcr.io/closure-labs/finite@sha256:325aa3b355aef4c2a58402e0b09352ff2137f04589626372851dd2b06964d7b1
legacy=ghcr.io/closure-labs/finite@sha256:8f8bbf898e8b7564139f0d55a18222e63a08e06d81062872c7036ae8a46f7155

cosign verify --new-bundle-format=false --key cosign.pub "$native" > "$evidence/native-cosign.json"
cosign verify --new-bundle-format=false --key cosign.pub "$legacy" > "$evidence/legacy-cosign.json"
nice -n 19 python3 scripts/native-installer/stage-production-migration.py "$work/media"
cp -- "$work/media"/{installation.json,SHA256SUMS} \
  "$work/media/receipts"/{production-acceptance.json,production-input.json,finite-native-native-seal.json} "$evidence/"

# Preserve the amd64 OCI manifest bytes from the signed legacy index. Using
# the published fixture avoids building either OS while holding the VM cap.
mkdir "$work/legacy"
skopeo inspect --raw "docker://$legacy" > "$work/legacy-index.json"
[[ sha256:$(sha256sum "$work/legacy-index.json" | cut -d' ' -f1) == "${legacy##*@}" ]]
legacy_manifest=$(jq -er '[.manifests[] | select(.platform.os == "linux" and .platform.architecture == "amd64") | .digest] | select(length == 1) | .[0]' "$work/legacy-index.json")
[[ $legacy_manifest =~ ^sha256:[0-9a-f]{64}$ ]]
skopeo copy --preserve-digests "docker://${legacy%@*}@$legacy_manifest" "oci-archive:$work/legacy/legacy.oci.tar"
[[ sha256:$(skopeo inspect --raw "oci-archive:$work/legacy/legacy.oci.tar" | sha256sum | cut -d' ' -f1) == "$legacy_manifest" ]]
skopeo inspect --no-tags "oci-archive:$work/legacy/legacy.oci.tar" |
  jq -e --arg digest "$legacy_manifest" '
    select(.Architecture == "amd64" and .Os == "linux" and .Digest == $digest and
           .Labels["io.finite.profile"] == "finite")
    | {digest: .Digest, profile: .Labels["io.finite.profile"], revision: .Labels["org.opencontainers.image.revision"]}
  ' > "$evidence/legacy-source.json"
sha256sum "$work/legacy/legacy.oci.tar" | cut -d' ' -f1 > "$work/legacy/legacy.sha256"
cp -- "$work/legacy/legacy.sha256" "$evidence/"
unset GH_TOKEN
ocr=$(nix build --max-jobs 1 --cores 2 --file lib/ci-tools.nix native-console-ocr --no-link --print-out-paths)
export PATH="$ocr/bin:$PATH" OMP_THREAD_LIMIT=2
nice -n 19 python3 scripts/native-installer/qualify-migration.py \
  --iso "$work/media/finite-native-installer-finite-native.iso" \
  --seal "$work/media/receipts/finite-native-native-seal.json" \
  --production-input "$work/media/receipts/production-input.json" \
  --certificate "$(jq -er .certificate sources/boot-signing.json)" \
  --legacy-archive "$work/legacy/legacy.oci.tar" --state "$work/guest" --evidence "$evidence"
