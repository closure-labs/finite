#!/usr/bin/env bash
# Build the unsigned root for the Dakota UKI signer.
set -euo pipefail
if ! { [[ $# == 1 ]] || [[ $# == 2 && $2 == --community-installer ]] ||
    [[ $# == 4 && $2 == --xps9350-webcam ]]; }; then
    echo 'Usage: build-uki-root.sh OUTPUT.oci.tar [--community-installer | --xps9350-webcam SIGNED_INTEL_CVS.ko PATCHED_LIBCAMERA.so.0.8]' >&2
    exit 2
fi
output=$(realpath -m -- "$1")
[[ ! -e $output && ! -L $output ]]
here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
repo=$(git -C "$here" rev-parse --show-toplevel)
revision=$(git -C "$repo" rev-parse HEAD)
upstream=$(jq -er '.image' "$repo/sources/dakota.json")
digest=$(jq -er '.digest' "$repo/sources/dakota.json")
[[ $digest =~ ^sha256:[0-9a-f]{64}$ ]]
native_tag="localhost/finite-dakota-foundation:${digest#sha256:}"
grep -Fxq "FROM $upstream@$digest" "$here/native/Containerfile"

context=$(mktemp -d)
trap 'rm -r -- "$context"' EXIT
cp "$here/uki/"{Containerfile,10-dakota-uki.toml} "$context/"
identity=$repo/sources/boot-signing.json
certificate=$(jq -er .certificate "$identity")
camera_inputs=()
if [[ $# == 4 ]]; then
    camera_inputs+=(scripts/dakota/xps9350-webcam/softisp/ov02c10.yaml sources/dakota-uki-verifier.json)
fi
git -C "$repo" diff --quiet HEAD -- experiments/dakota-foundation "${camera_inputs[@]}" \
    scripts/dakota/branding.py scripts/dakota/dakota_apparmor.py files/dakota/apparmor/ files/dakota/branding/ files/system/usr/share/finite/finite-logo.png \
    .tack/ lib/project-policy.nix sources/{foundation,boot-signing,dakota,dakota-community-nix}.json \
    scripts/dakota/{determinate-runtime.nix,determinate_stable.py} \
    flake.nix flake.lock scripts/dakota/provisioning-payload.nix lib/{native,community}-nix-backport.nix \
    patches/nix/ "$certificate" || {
    echo 'Commit the image inputs before building a revision-labeled UKI root.' >&2
    exit 1
}
# Both UKI roots use the same display identity as the installed pilot. A
# caller may use umask 077 for its signing key, so stage public paths separately.
(umask 022 && python3 "$repo/scripts/dakota/branding.py" stage "$context/branding")
# Add the missing policy without the obsolete Snap loader dependency.
(umask 022 && python3 "$repo/scripts/dakota/dakota_apparmor.py" "$context/policy")
overlay=$(nix build --impure --no-update-lock-file --no-write-lock-file --no-link --print-out-paths \
    --file "$here/uki/apparmor.nix" overlay)
[[ $overlay =~ ^/nix/store/[a-z0-9]{32}-foundation-dakota-apparmor$ ]]
file="$overlay/usr/lib/bootc/kargs.d/20-foundation-apparmor.toml"
[[ -f $file && -s $file && ! -L $file ]]
install -m 0644 "$file" "$context/"
cp "$repo/$certificate" "$context/finite-boot.pem"
actual=$(openssl x509 -in "$context/finite-boot.pem" -outform DER | sha256sum)
[[ ${actual%% *} == "$(jq -er .certificateDerSha256 "$identity")" ]]

tag=localhost/finite-dakota-foundation-uki-root:$revision
variant=()
if [[ ${2:-} == --community-installer ]]; then
    # The upstream installer must own its mount and all Nix units on a clean
    # Dakota root. Keep this disposable validation image out of the kit path.
    podman pull "$upstream@$digest"
    variant=(--build-arg "ROOT_IMAGE=$upstream@$digest" --build-arg NIX_MODE=community-installer)
    tag=localhost/finite-dakota-foundation-uki-root:community-installer-$revision
else
    # Hosted UKI trials reuse the release already authenticated in the offline kit.
    if [[ -z ${FINITE_DETERMINATE_RELEASE:-} ]]; then
        python3 -I "$repo/scripts/dakota/determinate_stable.py" "$context"
        export FINITE_DETERMINATE_RELEASE="$context/stable.json"
    fi
    pin=$FINITE_DETERMINATE_RELEASE
    # Evaluate the same patched outputs as the kit without realizing either
    # closure. The clean installer trial has a different, unmodified Nix executable.
    community_pin=$repo/sources/dakota-community-nix.json
    paths=$(nix eval --impure --json --no-write-lock-file --no-update-lock-file \
        --file "$repo/scripts/dakota/provisioning-payload.nix" \
        --apply 'p: { determinate = p.runtime.outPath; community = p.communityRuntime.outPath; }')
    determinate=$(jq -er .determinate <<<"$paths")
    community=$(jq -er --slurpfile pin "$community_pin" \
        '.community | select(. == $pin[0].runtime and . != $pin[0].installer.runtime)' <<<"$paths")
    [[ $determinate =~ ^/nix/store/[0-9a-z]{32}-determinate-nix-([0-9]+\.[0-9]+\.[0-9]+)$ ]]
    [[ ${BASH_REMATCH[1]} == "$(jq -er .version "$pin")" ]]
    [[ $community =~ ^/nix/store/[0-9a-z]{32}-nix-([0-9]+\.[0-9]+\.[0-9]+)$ ]]
    [[ ${BASH_REMATCH[1]} == "$(jq -er .version "$community_pin")" ]]
    podman build --tag "$native_tag" "$here/native"
    variant=(--build-arg "ROOT_IMAGE=$native_tag")
fi
podman build --pull=never --network=none --build-arg "REVISION=$revision" \
    --build-arg "DAKOTA_DIGEST=$digest" "${variant[@]}" --tag "$tag" "$context"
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
