#!/usr/bin/env bash
set -euo pipefail

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
pin=$root/sources/dakota.json
image=$(jq -er .image "$pin")
digest=$(jq -er .digest "$pin")
release=$(jq -er .release "$pin")
repository=$(jq -er .repository "$pin")
revision=$(jq -er .revision "$pin")
[[ $digest =~ ^sha256:[0-9a-f]{64}$ && $revision =~ ^[0-9a-f]{40}$ && $release =~ ^stable-[0-9]{8}$ ]]
reference=$image@$digest
identity=(--certificate-identity "$(jq -er .certificateIdentity "$pin")"
  --certificate-oidc-issuer "$(jq -er .issuer "$pin")")

cosign verify "${identity[@]}" "$reference" > /dev/null
cosign verify-attestation --type slsaprovenance1 "${identity[@]}" "$reference" |
  jq -es --arg name "$image" --arg digest "${digest#sha256:}" \
    --arg repo "$repository" --arg revision "$revision" '
      any(.[].payload | @base64d | fromjson;
        .predicateType == "https://slsa.dev/provenance/v1" and
        any(.subject[]; .name == $name and .digest.sha256 == $digest) and
        .predicate.buildDefinition.externalParameters.workflow.repository == $repo and
        .predicate.buildDefinition.externalParameters.workflow.path == ".github/workflows/publish.yml" and
        any(.predicate.buildDefinition.resolvedDependencies[];
          (.uri | startswith("git+" + $repo + "@")) and .digest.gitCommit == $revision))' > /dev/null
skopeo inspect --config "docker://$reference" |
  jq -e --arg repo "$repository" --arg revision "$revision" '
    .os == "linux" and .architecture == "amd64" and
    .config.Labels["containers.bootc"] == "1" and
    .config.Labels["org.opencontainers.image.source"] == $repo and
    .config.Labels["org.opencontainers.image.revision"] == $revision' > /dev/null
printf '%s\n' "$reference"
