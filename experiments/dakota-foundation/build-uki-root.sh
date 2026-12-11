#!/usr/bin/env bash
# Build the unsigned root for the Dakota UKI signer.
set -euo pipefail
[[ $# == 1 ]] || { echo 'Usage: build-uki-root.sh OUTPUT.oci.tar' >&2; exit 2; }
output=$(realpath -m -- "$1")
[[ ! -e $output && ! -L $output ]]
here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
repo=$(git -C "$here" rev-parse --show-toplevel)
revision=$(git -C "$repo" rev-parse HEAD)
upstream=$(jq -er '.image' "$repo/sources/dakota.json")
digest=$(jq -er '.update.digest' "$repo/sources/dakota.json")
grep -Fxq "FROM $upstream@$digest" "$here/native/Containerfile"

context=$(mktemp -d)
trap 'rm -r -- "$context"' EXIT
cp "$here/uki/Containerfile" "$here/uki/10-dakota-uki.toml" "$context/"
identity=$repo/sources/boot-signing.json
certificate=$(jq -er .certificate "$identity")
git -C "$repo" diff --quiet HEAD -- experiments/dakota-foundation \
    sources/{boot-signing,dakota,dakota-determinate-successor}.json "$certificate" || {
    echo 'Commit the image inputs before building a revision-labeled UKI root.' >&2
    exit 1
}
cp "$repo/$certificate" "$context/finite-boot.pem"
actual=$(openssl x509 -in "$context/finite-boot.pem" -outform DER | sha256sum)
[[ ${actual%% *} == "$(jq -er .certificateDerSha256 "$identity")" ]]

podman build --tag localhost/finite-dakota-foundation:20261210 "$here/native"
"$here/build-selinux.sh"
tag=localhost/finite-dakota-foundation-uki-root:$revision
podman build --pull=never --network=none --build-arg "REVISION=$revision" \
    --build-arg "DAKOTA_DIGEST=$digest" --tag "$tag" "$context"
# Publish the archive only after the complete export succeeded.
staging=$(mktemp -d -- "${output%/*}/.dakota-uki-root.XXXXXXXX")
trap 'rm -r -- "$context" "$staging"' EXIT
podman save --format oci-archive --output "$staging/root.oci.tar" "$tag"
ln -- "$staging/root.oci.tar" "$output"
