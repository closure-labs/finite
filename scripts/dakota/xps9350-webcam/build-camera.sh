#!/usr/bin/env bash
# CI splits compilation and signing so the predecessor can finish verification
# while these tools only read the verified base. Both callers use private scratch.
build_unsigned_camera() {
    local here
    here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
    if [[ ${1:-} == --verified-root ]]; then
        shift
        [[ $# == 2 && -d $1 && ! -L $1 && $(realpath -e -- "$1") == "$1" ]]
    else
        [[ $# == 2 && -f $1 ]]
    fi
    bash "$here/ci-kernel.sh" "$1" "$2"
    bash "$here/ci-libcamera.sh" "$1" "$2"
}

sign_camera_kit() {
    local here
    here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
    [[ $# == 2 && -d $2 ]]
    python3 -IB "$here/camera-signing.py" sign "$1"
    [[ $(modinfo -F name "$1/intel_cvs.ko") == intel_cvs &&
       $(modinfo -F sig_hashalgo "$1/intel_cvs.ko") == sha512 &&
       $(modinfo -F signer "$1/intel_cvs.ko") == 'Finite IPU7 camera '* ]]
    # An explicit allowlist keeps compilers and signing tools out of the payload.
    install -m 0644 -- "$1"/{intel_cvs.ko,libcamera.so.0.8,finite-ipu7.der} "$2/"
    sha256sum "$2"/{intel_cvs.ko,libcamera.so.0.8,finite-ipu7.der}
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
    set -euo pipefail
    umask 077
    source_mode=()
    if [[ ${1:-} == --verified-root ]]; then
        source_mode=(--verified-root)
        shift
    fi
    [[ $# == 2 && -d $2 ]]
    work=$(mktemp -d)
    trap 'rm -rf -- "$work"' EXIT
    build_unsigned_camera "${source_mode[@]}" "$1" "$work"
    sign_camera_kit "$work" "$2"
fi
