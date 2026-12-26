#!/usr/bin/env bash
# Check the rebuilt library against the same authenticated Dakota deployment
# that will run WirePlumber. Never expose the rest of the kit to the container.
set -euo pipefail

[[ $# == 2 ]] || { echo "Usage: $0 DAKOTA_BASE_OCI_TAR_OR_ROOTFS OUTPUT_DIRECTORY" >&2; exit 2; }
here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
image=$(realpath -e -- "$1")
out=$(realpath -m -- "$2")
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
soname=libcamera.so.0.8

if [[ -d $image ]]; then
    [[ $image == "$1" && ! -L $1 ]]
    target=(--rootfs "$image" /usr/bin/bash)
else
    id=$(podman pull --quiet "oci-archive:$image")
    [[ $id =~ ^[0-9a-f]{64}$ ]]
    target=(--pull=never --entrypoint /usr/bin/bash "$id")
fi

built=$(nix build --impure --no-link --print-out-paths --max-jobs 1 --cores 2 \
    --no-update-lock-file --no-write-lock-file --file "$here/ci-libcamera.nix")
install -m 0755 "$built/$soname" "$work/$soname"
podman run --rm --network=none --http-proxy=false --read-only --cap-drop=all \
    --security-opt=no-new-privileges -i -v "$work:/candidate:ro" \
    "${target[@]}" -s -- /candidate < "$here/ci-libcamera-check.sh"
install -Dm0755 -- "$work/$soname" "$out/$soname"
