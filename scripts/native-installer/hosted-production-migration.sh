#!/usr/bin/env bash
# Rehearse with the same production ISO and a signed, digest-pinned OSTree fixture.
set -euo pipefail
[[ $# == 7 && ${GITHUB_ACTIONS:-} == true && ${GITHUB_REPOSITORY:-} == closure-labs/finite ]]
[[ ${GITHUB_REF:-} == refs/heads/main && ${GITHUB_JOB:-} == native-exact-media &&
   ${GITHUB_WORKFLOW_REF:-} == closure-labs/finite/.github/workflows/build.yml@refs/heads/main ]]
[[ ${GITHUB_SHA:?} == "$(git rev-parse HEAD)" ]]
umask 077
iso=$1
proof=$2
seal=$3
certificate=$4
module_certificate=$5
state=$6
evidence=$7
mkdir -m 0700 -- "$state"
mkdir -- "$state/legacy"
lock=sources/native-migration-legacy.json
legacy=$(jq -er 'select(.schema == 1).image' "$lock")
legacy_manifest=$(jq -er .amd64Manifest "$lock")
legacy_revision=$(jq -er .sourceRevision "$lock")
[[ $legacy =~ ^ghcr\.io/closure-labs/finite@sha256:[0-9a-f]{64}$ &&
   $legacy_manifest =~ ^sha256:[0-9a-f]{64}$ && $legacy_revision =~ ^[0-9a-f]{40}$ ]]

cosign verify --new-bundle-format=false --key cosign.pub "$legacy" >"$evidence/legacy-cosign.json"
skopeo inspect --raw "docker://$legacy" >"$state/legacy-index.json"
[[ sha256:$(sha256sum "$state/legacy-index.json" | cut -d' ' -f1) == "${legacy##*@}" ]]
jq -e --arg digest "$legacy_manifest" '
  [.manifests[] | select(.platform.os == "linux" and .platform.architecture == "amd64") | .digest] == [$digest]
' "$state/legacy-index.json" >/dev/null

archive="$state/legacy/legacy.oci.tar"
skopeo copy --preserve-digests "docker://${legacy%@*}@$legacy_manifest" "oci-archive:$archive"
[[ sha256:$(skopeo inspect --raw "oci-archive:$archive" | sha256sum | cut -d' ' -f1) == "$legacy_manifest" ]]
skopeo inspect --no-tags "oci-archive:$archive" |
  jq -e --arg digest "$legacy_manifest" --arg revision "$legacy_revision" '
    select(.Architecture == "amd64" and .Os == "linux" and .Digest == $digest and
           .Labels["io.finite.profile"] == "finite" and .Labels["org.opencontainers.image.revision"] == $revision)
    | {digest: .Digest, profile: .Labels["io.finite.profile"], revision: $revision}
  ' >"$evidence/legacy-source.json"
sha256sum "$archive" | cut -d' ' -f1 >"$state/legacy/legacy.sha256"
cp -- "$state/legacy/legacy.sha256" "$evidence/"

export OMP_THREAD_LIMIT=2
nice -n 19 python3 scripts/native-installer/qualify-migration.py \
  --iso "$iso" --seal "$seal" --production-input "$proof" \
  --certificate "$certificate" --module-certificate "$module_certificate" \
  --legacy-archive "$archive" --state "$state/guest" --evidence "$evidence"
