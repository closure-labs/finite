#!/usr/bin/env bash
# Add the qualified webcam stack to a locally available Dakota Foundation root.
set -euo pipefail
[[ $# == 4 ]] || {
	echo "Usage: $0 BASE_IMAGE OUTPUT_TAG SIGNED_INTEL_CVS.ko PATCHED_LIBCAMERA.so.0.8" >&2
	exit 2
}
here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
inputs=$here/../../scripts/dakota/xps9350-webcam
context=$(mktemp -d)
trap 'rm -rf -- "$context"' EXIT

install -m 0644 "$here/uki/Containerfile.xps9350" "$context/Containerfile"
mkdir "$context/inputs"
install -m 0644 -- "$3" "$context/inputs/intel_cvs.ko"
install -m 0755 -- "$4" "$context/inputs/libcamera.so.0.8"
install -m 0644 "$inputs/softisp/ov02c10.yaml" "$context/inputs/ov02c10.yaml"
install -m 0644 "$here/uki/install-xps9350.sh" "$context/inputs/install-xps9350.sh"
install -m 0644 "$here/../../sources/dakota-uki-verifier.json" "$context/inputs/"
module_hash=$(sha256sum < "$context/inputs/intel_cvs.ko")
library_hash=$(sha256sum < "$context/inputs/libcamera.so.0.8")
podman build --pull=never --network=none --no-cache --build-arg "BASE_IMAGE=$1" \
	--build-arg "MODULE_SHA=${module_hash%% *}" --build-arg "LIBCAMERA_SHA=${library_hash%% *}" \
	--tag "$2" "$context"
