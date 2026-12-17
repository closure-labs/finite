#!/usr/bin/env bash
# Check the rebuilt library against the same authenticated Dakota deployment
# that will run WirePlumber. Never expose the rest of the kit to the container.
set -euo pipefail

[[ $# == 2 ]] || { echo "Usage: $0 DAKOTA_BASE_OCI_TAR OUTPUT_DIRECTORY" >&2; exit 2; }
here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
image=$(realpath -e -- "$1")
out=$(realpath -m -- "$2")
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
soname=libcamera.so.0.8

built=$(nix build --impure --no-link --print-out-paths --max-jobs 1 --cores 2 \
    --no-update-lock-file --no-write-lock-file --file "$here/ci-libcamera.nix")
install -m 0755 "$built/$soname" "$work/$soname"
id=$(podman pull --quiet "oci-archive:$image")
[[ $id =~ ^[0-9a-f]{64}$ ]]
podman run --rm --pull=never --network=none --read-only --cap-drop=all \
    --security-opt=no-new-privileges -i --entrypoint /usr/bin/bash \
    -v "$work:/candidate:ro" "$id" -s -- /candidate < "$here/ci-libcamera-check.sh"
install -Dm0755 -- "$work/$soname" "$out/$soname"
