#!/usr/bin/env bash
# Install into the unsigned image before composefs sealing and UKI signing.
set -euo pipefail
export LC_ALL=C
libdir=/usr/lib/x86_64-linux-gnu
inputs=/run/finite-camera-inputs
pin=$inputs/dakota-uki-verifier.json
kver=$(jq -er '.kernelRelease | select(test("^[0-9]+[.][0-9]+[.][0-9]+$"))' "$pin")
kernel_sha=$(jq -er --arg file "usr/lib/modules/$kver/vmlinuz" \
    '.bootFiles[$file] | select(test("^[0-9a-f]{64}$"))' "$pin")
module=$inputs/intel_cvs.ko
library=$inputs/libcamera.so.0.8

# Bind the overlay to the exact kernel binary and native userspace used for
# the hardware trial, including Dakota's libcamera-base and IPA worker ABI.
sha256sum --check <<EOF
$kernel_sha  /usr/lib/modules/$kver/vmlinuz
9afb50fe1a932cba63357807a3f334e290d02387e1df9118135c91b61f3279de  $libdir/libcamera.so.0.8
91a44e54c2187412d8f348f5ba1590b9055ea0108c1d57f76e2adfe549ec54ff  $libdir/libcamera-base.so.0.8
EOF
[[ $(modinfo -F name "$module") == intel_cvs &&
   $(modinfo -F vermagic "$module") == "$(modinfo -k "$kver" -F vermagic ov02c10)" &&
   $(modinfo -F sig_id "$module") == 'PKCS#7' && -n $(modinfo -F signer "$module") ]] || {
	echo 'Expected a signed intel_cvs module for the pinned kernel' >&2
	exit 1
}
dynamic=$(readelf -dW "$library")
[[ $dynamic == *'Library soname: [libcamera.so.0.8]'* && $dynamic != *'(RPATH)'* && $dynamic != *'(RUNPATH)'* ]]
needed() { readelf -dW "$1" | sed -n '/(NEEDED)/s/.*\[\([^]]*\)\].*/\1/p' | sort; }
diff -u <(needed "$libdir/libcamera.so.0.8") <(needed "$library")
install -m 0755 "$library" "$libdir/libcamera.so.0.8.0"
install -Dm 0644 "$inputs/ov02c10.yaml" /usr/share/libcamera/ipa/softisp/ov02c10.yaml
install -Dm 0644 "$module" "/usr/lib/modules/$kver/updates/intel_cvs.ko"
depmod -a "$kver"
[[ $(cam --version) == 'libcamera version v0.8.0+finite-stop29065' ]]
[[ $(modprobe -S "$kver" --resolve-alias 'acpi:INTC10DE:') == intel_cvs ]]
cmp -- "$module" "$(modinfo -k "$kver" -n intel_cvs)"
