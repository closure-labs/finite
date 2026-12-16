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
grep -Fxq "FROM $upstream@$digest" "$here/native/Containerfile"

context=$(mktemp -d)
trap 'rm -r -- "$context"' EXIT
cp "$here/uki/"{Containerfile,10-dakota-uki.toml} "$context/"
identity=$repo/sources/boot-signing.json
certificate=$(jq -er .certificate "$identity")
camera_inputs=()
if [[ $# == 4 ]]; then
    camera_inputs+=(scripts/dakota/xps9350-webcam/softisp/ov02c10.yaml)
fi
git -C "$repo" diff --quiet HEAD -- experiments/dakota-foundation "${camera_inputs[@]}" \
    scripts/dakota/branding.py files/dakota/branding/ files/system/usr/share/finite/finite-logo.png \
    files/system/usr/libexec/finite/password-manager-setup files/system/usr/lib/tmpfiles.d/finite-state.conf \
    .tack/ lib/project-policy.nix sources/{foundation,boot-signing,dakota,dakota-determinate-successor,dakota-community-nix}.json \
    flake.nix flake.lock scripts/dakota/provisioning-payload.nix lib/{native,community}-nix-backport.nix \
    patches/nix/ "$certificate" || {
    echo 'Commit the image inputs before building a revision-labeled UKI root.' >&2
    exit 1
}
# Both UKI roots use the same display identity as the installed pilot. A
# caller may use umask 077 for its signing key, so stage public paths separately.
(umask 022 && python3 "$repo/scripts/dakota/branding.py" stage "$context/branding")
# Stage only the two files exported by the pinned Foundation aspect. Keep
# the base image directory modes and do not copy a Nix closure into /usr.
overlay=$(nix build --impure --no-update-lock-file --no-write-lock-file --no-link --print-out-paths \
    --file "$here/uki/apparmor.nix" overlay)
[[ $overlay =~ ^/nix/store/[a-z0-9]{32}-foundation-dakota-apparmor$ ]]
for file in "$overlay/usr/lib/bootc/kargs.d/20-foundation-apparmor.toml" \
    "$overlay/usr/lib/systemd/system/apparmor.service.d/10-snap-confine.conf"; do
    [[ -f $file && -s $file && ! -L $file ]]
    install -m 0644 "$file" "$context/"
done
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
    pin=$repo/sources/dakota-determinate-successor.json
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
    podman build --tag localhost/finite-dakota-foundation:20261215 "$here/native"
    # Keep the standalone upstream installation trial free of Finite's
    # privileged host tooling. Ship the same administrator utility as Type 1.
    (umask 022
     install -Dm0755 "$repo/files/system/usr/libexec/finite/password-manager-setup" \
         "$context/branding/usr/libexec/finite/password-manager-setup"
     install -Dm0644 "$repo/files/system/usr/lib/tmpfiles.d/finite-state.conf" \
         "$context/branding/usr/lib/tmpfiles.d/finite-state.conf")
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
