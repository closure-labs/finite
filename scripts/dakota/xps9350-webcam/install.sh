#!/usr/bin/bash
# Install the optional Finite GNOME companion on the qualified Dakota deployment.
set -euo pipefail
umask 022
export PATH=/usr/sbin:/usr/bin:/sbin:/bin LC_ALL=C
unset LD_LIBRARY_PATH LD_PRELOAD
die() { echo "Finite XPS webcam: $*" >&2; exit 1; }
source_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
auto=false
if [[ $# == 1 && $1 == --auto ]]; then
    auto=true
    shift
fi
[[ $# == 2 || $auto == true ]] || die "usage: sudo bash install.sh --auto | SIGNED_INTEL_CVS.ko PATCHED_LIBCAMERA.so.0.8"
(( EUID == 0 )) || die "administrator privileges are required"
[[ $(cat /sys/class/dmi/id/sys_vendor) == "Dell Inc." && $(cat /sys/class/dmi/id/product_name) == "XPS 13 9350" &&
   -d /sys/bus/acpi/devices/INTC10DE:00 && -d /sys/bus/acpi/devices/OVTI02C1:00 ]] ||
    die "this companion was qualified on the Dell XPS 13 9350"
state=/var/lib/finite-xps9350-webcam
install -d -m 0755 -- "$state"
exec 9<"$state"
flock -x 9
if $auto && ! modinfo -n intel_cvs >/dev/null 2>&1 && [[ ! -d /sys/module/intel_cvs &&
    -f $source_dir/intel_cvs.ko && -f $source_dir/libcamera.so.0.8 ]]; then
    set -- "$source_dir/intel_cvs.ko" "$source_dir/libcamera.so.0.8"
fi

if (( $# == 2 )); then
    pin=$source_dir/dakota-uki-verifier.json
    if [[ ! -f $pin ]]; then pin=$source_dir/../../../sources/dakota-uki-verifier.json; fi
    btf_sha=$(jq -er --arg running "$(uname -r)" \
        'select(.kernelRelease == $running) | .xps9350.btfSha256 | select(test("^[0-9a-f]{64}$"))' "$pin") ||
        die "no qualified BTF fingerprint for the running Dakota kernel"
    [[ -f $1 && -f $2 ]] || die "supply both the signed kernel module and the patched shared library"

    libdir=/usr/lib/x86_64-linux-gnu
    printf '%s  %s\n' \
        "$btf_sha" /sys/kernel/btf/vmlinux \
        9afb50fe1a932cba63357807a3f334e290d02387e1df9118135c91b61f3279de "$libdir/libcamera.so.0.8" \
        91a44e54c2187412d8f348f5ba1590b9055ea0108c1d57f76e2adfe549ec54ff "$libdir/libcamera-base.so.0.8" |
        sha256sum --check --status || die "running kernel or libcamera differs from the qualified deployment"

    # Validate the copied artifacts before updating any installed files.
    stage=$(mktemp -d -- "$state/.install.XXXXXXXX")
    trap 'rm -rf -- "$stage"' EXIT
    install -m 0644 -- "$1" "$stage/intel_cvs.ko"
    install -m 0555 -- "$2" "$stage/libcamera.so.0.8"
    module_sha=$(sha256sum < "$stage/intel_cvs.ko")
    printf '%s  %s\n' "$btf_sha" /sys/kernel/btf/vmlinux "${module_sha%% *}" "$state/intel_cvs.ko" > "$stage/kernel.sha256"
    [[ $(modinfo -F name "$stage/intel_cvs.ko") == intel_cvs &&
       $(modinfo -F vermagic "$stage/intel_cvs.ko") == "$(modinfo -F vermagic ov02c10)" &&
       $(modinfo -F sig_id "$stage/intel_cvs.ko") == 'PKCS#7' && -n $(modinfo -F signer "$stage/intel_cvs.ko") ]] || die "expected a signed intel_cvs module with the running kernel's vermagic"
    dynamic=$(readelf -dW "$stage/libcamera.so.0.8")
    [[ $dynamic == *'Library soname: [libcamera.so.0.8]'* && $dynamic != *'(RUNPATH)'* && $dynamic != *'(RPATH)'* ]] ||
        die "expected the installed libcamera ABI without a build search path"
    needed() { readelf -dW "$1" | sed -n '/(NEEDED)/s/.*\[\([^]]*\)\].*/\1/p' | sort; }
    [[ $(needed "$stage/libcamera.so.0.8") == "$(needed "$libdir/libcamera.so.0.8")" ]] ||
        die "the supplied camera library has different runtime dependencies"
    # Check the patch without running a supplied shared object as root.
    if ! nm -D --defined-only --demangle "$stage/libcamera.so.0.8" |
        grep -F ' libcamera::SimpleCameraData::completePendingRequests()' >/dev/null; then
        die "the supplied library lacks the qualified pending-request stop fix"
    fi
fi

install_file() {
    local src=$1 dest=$2 mode=$3 tmp
    local parent
    parent=$(dirname -- "$dest")
    [[ -d $parent ]] || install -d -m 0755 -- "$parent"
    tmp=$(mktemp -- "${dest}.XXXXXXXX")
    install -m "$mode" -- "$src" "$tmp"
    mv -fT -- "$tmp" "$dest"
}
policy=/etc/wireplumber/wireplumber.conf.d/50-finite-ipu7.conf
if [[ -L $policy ]] || { [[ -e $policy ]] && ! cmp -s -- "$source_dir/50-finite-ipu7.conf" "$policy"; }; then
    die "preserving local WirePlumber policy at $policy"
fi
profile=/etc/libcamera/ipa/softisp/ov02c10.yaml
if [[ -L $profile ]] || { [[ -e $profile ]] && ! cmp -s -- "$source_dir/softisp/ov02c10.yaml" "$profile"; }; then
    die "a different sensor profile is installed at $profile"
fi
install_file "$source_dir/prepare-webcam" "$state/prepare-webcam" 0755
if (( $# == 2 )); then
    mv -fT -- "$stage/intel_cvs.ko" "$state/intel_cvs.ko"
    mv -fT -- "$stage/libcamera.so.0.8" "$state/libcamera.so.0.8"
    mv -fT -- "$stage/kernel.sha256" "$state/kernel.sha256"
fi
if [[ ! -e ${policy%/*}/50-foundation-ipu7.conf ]]; then
    install_file "$source_dir/50-finite-ipu7.conf" "$policy" 0644
    if command -v restorecon >/dev/null; then
        restorecon -- "$policy"
    fi
fi
install_file "$source_dir/softisp/ov02c10.yaml" "$profile" 0644
install_file "$source_dir/wireplumber.conf" /etc/systemd/user/wireplumber.service.d/71-finite-xps9350-webcam.conf 0644
install_file "$source_dir/finite-xps9350-webcam.service" /etc/systemd/system/finite-xps9350-webcam.service 0644
if command -v restorecon >/dev/null; then
    restorecon -R -- "$state" "$profile" /etc/systemd/{system/finite-xps9350-webcam.service,user/wireplumber.service.d/71-finite-xps9350-webcam.conf}
fi
systemctl daemon-reload
systemctl enable finite-xps9350-webcam.service
# First boot is already ordered before the display manager. Avoid queuing
# a synchronous restart of a unit ordered before the current boot transaction.
if $auto; then
    install -d -m 0755 /run/finite-xps9350-webcam
    /usr/bin/bash "$state/prepare-webcam"
else
    systemctl restart finite-xps9350-webcam.service
fi
echo "Finite webcam provisioning installed. WirePlumber picks up the profile and patched library at its next start."
