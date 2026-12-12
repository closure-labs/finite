#!/usr/bin/bash
# Build only the driver already present in the corresponding Dakota kernel source.
set -euo pipefail
if [[ $# != 3 ]]; then
    echo 'Usage: source-build-intel-cvs.sh KERNEL_SOURCE MATCHING_KERNEL_BUILD OUTPUT.ko' >&2
    exit 2
fi
src=$(realpath -e -- "$1")
build=$(realpath -e -- "$2")
out=$(realpath -m -- "$3")
[[ -s $build/Module.symvers && $(cat "$build/include/config/kernel.release") == 7.3.8 ]] || {
    echo 'Use the prepared Dakota 7.3.8 build tree with its matching symbol versions.' >&2
    exit 1
}
[[ ! -e $out && ! -L $out ]] || { echo "Output already exists: $out" >&2; exit 1; }
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
driver=$src/drivers/media/i2c/cvs
cp -- "$driver"/{Makefile,core.c,v4l2.c,icvs.h} "$work/"
make -C "$src" O="$build" M="$work" CONFIG_VIDEO_INTEL_CVS=m modules
# Use the existing kernel module signing process after the final link.
install -m 0644 -- "$work/intel_cvs.ko" "$out"
