#!/usr/bin/env bash
# Build the unsigned root for the Dakota UKI signer.
set -euo pipefail
if ! { [[ $# == 1 ]] || [[ $# == 4 && $2 == --xps9350-webcam ]]; }; then
    echo 'Usage: build-uki-root.sh OUTPUT.oci.tar [--xps9350-webcam SIGNED_INTEL_CVS.ko PATCHED_LIBCAMERA.so.0.8]' >&2
    exit 2
fi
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
browser_manifest=scripts/dakota/ipu-browser-inputs
git -C "$repo" show "$revision:$browser_manifest" > "$context/ipu-browser-inputs"
browser_inputs=()
while IFS= read -r path; do
    [[ -n $path ]]
    browser_inputs+=("files/system/$path")
done < "$context/ipu-browser-inputs"
(( ${#browser_inputs[@]} > 0 ))
camera_inputs=()
if [[ $# == 4 ]]; then
    camera_inputs+=(scripts/dakota/xps9350-webcam/softisp/ov02c10.yaml)
fi
git -C "$repo" diff --quiet HEAD -- experiments/dakota-foundation "$browser_manifest" "${browser_inputs[@]}" "${camera_inputs[@]}" \
    sources/{boot-signing,dakota,dakota-determinate-successor}.json "$certificate" || {
    echo 'Commit the image inputs before building a revision-labeled UKI root.' >&2
    exit 1
}
mkdir "$context/ipu-browsers"
git -C "$repo" -c tar.umask=0022 archive "$revision" -- "${browser_inputs[@]}" |
    tar -x --strip-components=2 -C "$context/ipu-browsers"
cp "$repo/$certificate" "$context/finite-boot.pem"
actual=$(openssl x509 -in "$context/finite-boot.pem" -outform DER | sha256sum)
[[ ${actual%% *} == "$(jq -er .certificateDerSha256 "$identity")" ]]

podman build --tag localhost/finite-dakota-foundation:20261210 "$here/native"
"$here/build-selinux.sh"
tag=localhost/finite-dakota-foundation-uki-root:$revision
podman build --pull=never --network=none --build-arg "REVISION=$revision" \
    --build-arg "DAKOTA_DIGEST=$digest" --tag "$tag" "$context"
if [[ $# == 4 ]]; then
    camera_tag=localhost/finite-dakota-foundation-uki-root:xps9350-$revision
    "$here/build-xps9350-webcam-layer.sh" "$tag" "$camera_tag" "$3" "$4"
    tag=$camera_tag
fi
# Publish the archive only after the complete export succeeded.
staging=$(mktemp -d -- "${output%/*}/.dakota-uki-root.XXXXXXXX")
trap 'rm -r -- "$context" "$staging"' EXIT
podman save --format oci-archive --output "$staging/root.oci.tar" "$tag"
ln -- "$staging/root.oci.tar" "$output"
