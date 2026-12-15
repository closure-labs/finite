#!/usr/bin/env bash
set -euo pipefail

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
pin=$root/sources/dakota.json
variant=${1:-base}
case "$variant" in
  base | update) if (($#)); then shift; fi ;;
  *) printf 'Usage: upstream.sh [base|update] [--archive NEW_OCI_TAR]\n' >&2; exit 2 ;;
esac
archive=
if (($#)); then
  [[ $# == 2 && $1 == --archive && -n $2 ]] || exit 2
  [[ ! -e $2 && ! -L $2 ]] || exit 2
  archive=$(realpath -m -- "$2")
  [[ $archive != *:* && -d ${archive%/*} && ! -e $archive && ! -L $archive ]] || exit 2
fi

image=$(jq -er 'select(.schema == 1) | .image | select(. == "ghcr.io/projectbluefin/dakota")' "$pin")
repository=$(jq -er '.repository | select(. == "https://github.com/projectbluefin/dakota")' "$pin")
workflow_ref=refs/heads/testing
signer="$repository/.github/workflows/publish.yml@$workflow_ref"
issuer=https://token.actions.githubusercontent.com
# Stock media and Foundation both use the newer stable release. Only the
# disposable bootc switch uses the previous release as its offline archive.
jq -e --arg signer "$signer" --arg issuer "$issuer" '
  .certificateIdentity == $signer and .issuer == $issuer
  and ([.release, .update.release] | all(test("^stable-[0-9]{8}$")))
  and .release > .update.release and .digest != .update.digest
' "$pin" >/dev/null
selected=$(jq -ec --arg variant "$variant" 'if $variant == "base" then . else .update end' "$pin")
digest=$(jq -er .digest <<<"$selected")
release=$(jq -er .release <<<"$selected")
revision=$(jq -er .revision <<<"$selected")
# A release dispatch can build a specific hotfix source from a workflow commit
# on testing. The signed image binds the source and the SLSA binds the workflow.
workflow_revision=$(jq -er '.workflowRevision // .revision' <<<"$selected")
[[ $digest =~ ^sha256:[0-9a-f]{64}$ && $revision =~ ^[0-9a-f]{40}$ &&
   $workflow_revision =~ ^[0-9a-f]{40}$ && $release =~ ^stable-[0-9]{8}$ ]]
reference=$image@$digest
identity=(--certificate-identity "$signer" --certificate-oidc-issuer "$issuer")

# Dakota publishes the image signature under the legacy .sig tag and SLSA as an OCI referrer.
cosign verify --new-bundle-format=false "${identity[@]}" "$reference" > /dev/null
cosign verify-attestation --type slsaprovenance1 "${identity[@]}" "$reference" |
  jq -es --arg name "$image" --arg digest "${digest#sha256:}" \
    --arg repo "$repository" --arg ref "$workflow_ref" --arg revision "$workflow_revision" '
      any(.[].payload | @base64d | fromjson;
        .predicateType == "https://slsa.dev/provenance/v1" and
        any(.subject[]; .name == $name and .digest.sha256 == $digest) and
        .predicate.buildDefinition.externalParameters.workflow.repository == $repo and
        .predicate.buildDefinition.externalParameters.workflow.path == ".github/workflows/publish.yml" and
        .predicate.buildDefinition.externalParameters.workflow.ref == $ref and
        any(.predicate.buildDefinition.resolvedDependencies[];
          .uri == ("git+" + $repo + "@" + $ref) and .digest.gitCommit == $revision))' > /dev/null
skopeo inspect --config "docker://$reference" |
  jq -e --arg repo "$repository" --arg revision "$revision" '
    .os == "linux" and .architecture == "amd64" and
    .config.Labels["containers.bootc"] == "1" and
    .config.Labels["org.opencontainers.image.source"] == $repo and
    .config.Labels["org.opencontainers.image.revision"] == $revision' > /dev/null

if [[ -n $archive ]]; then
  umask 077
  work=$(mktemp -d -- "${archive%/*}/.finite-dakota-archive.XXXXXXXX")
  trap 'rm -rf -- "$work"' EXIT
  staged=$work/image.oci.tar
  skopeo --tmpdir "$work" copy --retry-times 2 --preserve-digests \
    "docker://$reference" "oci-archive:$staged:candidate" >&2
  python3 - "$root/scripts/dakota" "$staged" "$digest" <<'PYTHON'
import sys

sys.path.insert(0, sys.argv[1])
from vendor_oci import Image

image = Image(sys.argv[2])
try:
    if image.index["manifests"][0]["digest"] != sys.argv[3]:
        raise ValueError("Dakota archive manifest differs from the verified registry digest")
finally:
    image.close()
PYTHON
  mv -nT -- "$staged" "$archive"
  [[ ! -e $staged ]] || { printf 'Dakota archive destination was created during download\n' >&2; exit 1; }
fi
printf '%s\n' "$reference"
