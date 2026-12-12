#!/usr/bin/env bash
# Build on x86_64 in the matching Dakota/Freedesktop SDK with libcamera's
# native development dependencies, including static libyuv, EGL and GLESv2.
# The host supplies libcamera-base, the SPA plugin, the IPA and its worker.
set -euo pipefail

if (( $# < 1 || $# > 2 )); then
	echo "Usage: $0 OUTPUT_DIRECTORY [LIBCAMERA_SOURCE_TAR_GZ]" >&2
	exit 2
fi
here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
out=$(realpath -m -- "$1")
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT

# Freedesktop SDK 26.08.6 pins v0.8.0, df8e348d64b4932a0676256ed24f0da3ee9438bc.
# Denys Pasishnyi's "Complete pending requests on stop" is the only source
# change: https://patchwork.libcamera.org/patch/29065/
archive=${2:-"$work/libcamera-0.8.0.tar.gz"}
if (( $# == 1 )); then
	curl --fail --location --silent --show-error --output "$archive" \
		https://codeload.github.com/libcamera-org/libcamera/tar.gz/refs/tags/v0.8.0
fi
source_sha=5ecea748d40d531ba1c977f56aab7180ce81871f6267e672968c7ace2a8dfdfd
actual=$(sha256sum < "$archive")
[[ ${actual%% *} == "$source_sha" ]] || { echo 'Unexpected libcamera source archive' >&2; exit 1; }
tar -xzf "$archive" -C "$work"
src=$work/libcamera-0.8.0
version=0.8.0+finite-stop29065
patch --batch --fuzz=0 -p1 -d "$src" < "$here/patches/libcamera-0.8.0-stop.patch"
printf '%s\n' "$version" > "$src/.tarball-version"

libdir=lib/x86_64-linux-gnu
soname=libcamera.so.0.8
stock=/usr/$libdir/$soname
[[ $(uname -m) == x86_64 && -r $stock ]] || {
	echo "Build in the x86_64 Dakota/Freedesktop SDK with $stock installed" >&2
	exit 1
}
meson setup "$work/build" "$src" --prefix=/usr --libdir="$libdir" \
	--libexecdir=libexec --sysconfdir=/etc --buildtype=release --wrap-mode=nodownload \
	-Dauto_features=disabled -Dpipelines=auto -Dipas=ipu3,softisp \
	-Dudev=enabled -Dsoftisp-gpu=enabled -Dlibdw=disabled
ninja -C "$work/build" src/libcamera/libcamera.so.0.8.0

mkdir "$work/lib"
candidate=$work/lib/$soname
install -m 0755 "$work/build/src/libcamera/libcamera.so.0.8.0" "$candidate"
patchelf --remove-rpath "$candidate"
[[ $(patchelf --print-soname "$candidate") == "$soname" ]]
diff -u <(patchelf --print-needed "$stock" | sort) <(patchelf --print-needed "$candidate" | sort)
LD_LIBRARY_PATH="$work/lib" ldd -r "$candidate" > "$work/dependencies"
if grep -Eq 'not found|undefined symbol:' "$work/dependencies"; then
	cat "$work/dependencies" >&2
	exit 1
fi
if [[ -x /usr/bin/cam ]]; then
	[[ $(LD_LIBRARY_PATH="$work/lib" /usr/bin/cam --version) == "libcamera version v$version" ]]
fi

mkdir -p -- "$out"
staged=$(mktemp -- "$out/.libcamera.so.0.8-XXXXXXXX")
trap 'rm -rf -- "$work"; rm -f -- "$staged"' EXIT
install -m 0755 "$candidate" "$staged"
mv -fT -- "$staged" "$out/$soname"
