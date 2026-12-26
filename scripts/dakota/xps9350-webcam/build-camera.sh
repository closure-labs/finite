#!/usr/bin/env bash
# The verified base and the destination in the common offline kit.
set -euo pipefail
umask 077
if [[ ${1:-} == --verified-root ]]; then
    shift
    [[ $# == 2 && -d $1 && ! -L $1 && $(realpath -e -- "$1") == "$1" ]]
else
    [[ $# == 2 && -f $1 ]]
fi
[[ -d $2 ]]
here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
bash "$here/ci-kernel.sh" "$1" "$work"
bash "$here/ci-libcamera.sh" "$1" "$work"
python3 -IB "$here/camera-signing.py" sign "$work"
[[ $(modinfo -F name "$work/intel_cvs.ko") == intel_cvs &&
   $(modinfo -F sig_hashalgo "$work/intel_cvs.ko") == sha512 &&
   $(modinfo -F signer "$work/intel_cvs.ko") == 'Finite IPU7 camera '* ]]
# An explicit allowlist keeps compilers and signing tools out of the payload.
install -m 0644 -- "$work"/{intel_cvs.ko,libcamera.so.0.8,finite-ipu7.der} "$2/"
sha256sum "$2"/{intel_cvs.ko,libcamera.so.0.8,finite-ipu7.der}
