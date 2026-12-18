#!/usr/bin/bash
# Build only the driver already present in the corresponding Dakota kernel source.
set -euo pipefail
if (( $# < 3 || $# > 4 )); then
    echo 'Usage: source-build-intel-cvs.sh KERNEL_SOURCE MATCHING_KERNEL_BUILD OUTPUT.ko [DAKOTA_VERIFIER.json]' >&2
    exit 2
fi
src=$(realpath -e -- "$1")
build=$(realpath -e -- "$2")
out=$(realpath -m -- "$3")
here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
pin=${4:-$here/dakota-uki-verifier.json}
if [[ $# == 3 && ! -f $pin ]]; then pin=$here/../../../sources/dakota-uki-verifier.json; fi
release=$(jq -er '.kernelRelease | select(test("^[0-9]+[.][0-9]+[.][0-9]+$"))' "$pin")
[[ -s $build/Module.symvers && $(cat "$build/include/config/kernel.release") == "$release" ]] || {
    echo "Use the prepared Dakota $release build tree with its matching symbol versions." >&2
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
