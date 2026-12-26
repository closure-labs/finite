#!/usr/bin/env bash
# Read the build inputs from the same verified deployment as the stock ISO.
# Keep the signing key out of the image, build sandbox and Nix store.
set -euo pipefail
[[ $# == 2 ]] || { echo "Usage: $0 DAKOTA_BASE_OCI_TAR_OR_ROOTFS OUTPUT_DIRECTORY" >&2; exit 2; }
here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
image=$(realpath -e -- "$1")
output=$(realpath -m -- "$2")
work=$(mktemp -d)
container=
cleanup() {
    if [[ -n $container ]]; then podman rm "$container" >/dev/null; fi
    rm -rf -- "$work"
}
trap cleanup EXIT

if [[ -d $image ]]; then
    [[ $image == "$1" && ! -L $1 ]]
else
    id=$(podman pull --quiet "oci-archive:$image")
    [[ $id =~ ^[0-9a-f]{64}$ ]]
    container=$(podman create --pull=never --network=none --entrypoint /usr/bin/true "$id")
    [[ $container =~ ^[0-9a-f]{64}$ ]]
fi
kver=$(jq -er '.kernelRelease | select(test("^[0-9]+[.][0-9]+[.][0-9]+$"))' \
    "$here/../../../sources/dakota-uki-verifier.json")
for path in config vmlinuz kernel/drivers/media/pci/intel/ipu-bridge.ko.zst; do
    if [[ -n $container ]]; then
        podman cp "$container:/usr/lib/modules/$kver/$path" "$work/"
    else
        # Never follow image links on the host. Nix checks all three pinned
        # digests again before adding these inputs to the build sandbox.
        input=$image/usr/lib/modules/$kver/$path
        [[ -f $input && $(realpath -e -- "$input") == "$input" ]]
        cp --no-dereference -- "$input" "$work/"
    fi
    [[ -f $work/${path##*/} && ! -L $work/${path##*/} ]]
done
# Keep the Nix runtime of sign-file reachable until the signing step finishes.
mkdir -p -- "$output"
built=$(nix build --impure --out-link "$output/.kernel-build" --print-out-paths \
    --max-jobs 1 --cores 2 --no-update-lock-file --no-write-lock-file \
    --file "$here/ci-kernel.nix" --argstr image "$work")
install -Dm0644 -- "$built/intel_cvs.ko" "$output/intel_cvs.ko"
install -Dm0755 -- "$built/sign-file" "$output/sign-file"
