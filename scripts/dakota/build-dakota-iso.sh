#!/usr/bin/env bash
set -euo pipefail

usage() {
    printf '%s\n' 'Usage: build-dakota-iso.sh --archive DAKOTA_BASE_OCI_TAR --integrity TYPE1_JSON --output NEW_DIRECTORY [--nix-payload TAR_GZ | --xps9350-webcam SIGNED_INTEL_CVS.ko PATCHED_LIBCAMERA.so.0.8]'
}

die() {
    printf 'Dakota live ISO: %s\n' "$*" >&2
    exit 1
}

hash_file() {
    local digest
    digest=$(sha256sum <"$1") || return
    printf '%s\n' "${digest%% *}"
}

check_hash() {
    local actual
    [[ -f $1 && ! -L $1 ]] || die "Expected regular file: $1"
    actual=$(hash_file "$1")
    [[ $actual == "$2" ]] || die "SHA-256 differs for $1"
}

camera=()
archive='' integrity='' origin='' output='' payload=''
while (($#)); do
    case "$1" in
        --archive) archive=${2:?}; shift 2 ;;
        --integrity) integrity=${2:?}; shift 2 ;;
        --nix-payload) payload=${2:?}; shift 2 ;;
        --xps9350-webcam) camera=("${2:?}" "${3:?}"); shift 3 ;;
        --origin) origin=${2:?}; shift 2 ;;
        --output) output=${2:?}; shift 2 ;;
        --help) usage; exit 0 ;;
        *) usage >&2; exit 2 ;;
    esac
done
[[ -n $archive && -n $integrity && -n $output ]] || { usage >&2; exit 2; }
if (( ${#camera[@]} )); then
    [[ -z $payload ]] || die 'A prepared payload cannot be combined with webcam inputs'
    for input in "${camera[@]}"; do
        [[ -s $input && -f $input && ! -L $input ]] || die "Invalid webcam input: $input"
    done
fi
[[ -f $archive && -f $integrity ]] || die 'The OCI archive and Type #1 receipt are required'
[[ ! -e $output && ! -L $output ]] || die 'The output directory must be new'
archive=$(realpath -e -- "$archive")
integrity=$(realpath -e -- "$integrity")
output=$(realpath -m -- "$output")
output_parent=${output%/*}
[[ -d $output_parent && ! -e $output && ! -L $output ]] ||
    die 'The output parent must exist and the output directory must be new'

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
pin=$root/sources/dakota.json
image=$(jq -er 'select(.schema == 1) | .image | select(. == "ghcr.io/projectbluefin/dakota")' "$pin")
repository=$(jq -er '.repository | select(. == "https://github.com/projectbluefin/dakota")' "$pin")
revision=$(jq -er '.revision | select(test("^[0-9a-f]{40}$"))' "$pin")
base_digest=$(jq -er '.digest | select(test("^sha256:[0-9a-f]{64}$"))' "$pin")
release=$(jq -er '.release | select(test("^stable-[0-9]{8}$"))' "$pin")
workflow_revision=$(jq -er '(.workflowRevision // .revision) | select(test("^[0-9a-f]{40}$"))' "$pin")
certificate_sha=$(jq -er '.bootCertificateDerSha256 | select(test("^[0-9a-f]{64}$"))' "$pin")
native_image=$(jq -er '.nativeImage | select(. == "ghcr.io/closure-labs/finite")' "$pin")
native_digest=$(jq -er '.nativeDigest | select(test("^sha256:[0-9a-f]{64}$"))' "$pin")
installer_revision=$(jq -er '.installerRevision | select(test("^[0-9a-f]{40}$"))' "$pin")
# Dakota records the origin without a registry signature policy. Never
# give automatic updates a moving tag. A new digest requires promotion.
origin=${origin:-$native_image@$native_digest}
[[ $origin == "$native_image@$native_digest" ]] || die 'A vendor-only upgrade would remove the native store mount'

jq -e --arg certificate_sha "$certificate_sha" --arg image "$native_image" --arg digest "$native_digest" --arg vendor "$base_digest" \
    --arg release "$release" --arg revision "$revision" --arg workflow "$workflow_revision" '
    .schema == 1 and .variant == "base" and .bootType == "Bls"
    and .image == $image and .release == $release and .manifestDigest == $digest and .vendorManifestDigest == $vendor
    and .sourceRevision == $revision and .workflowRevision == $workflow
    and (.archiveSha256 | test("^[0-9a-f]{64}$"))
    and (.bootableRootDigest | test("^[0-9a-f]{128}$"))
    and .certificateDerSha256 == $certificate_sha
    and (.bootFiles | type == "object" and length == 3
        and all(.[]; test("^[0-9a-f]{64}$")))
' "$integrity" >/dev/null
archive_sha=$(jq -er .archiveSha256 "$integrity")
manifest=$(jq -er .manifestDigest "$integrity")
verity=$(jq -er .bootableRootDigest "$integrity")
receipt_sha=$(hash_file "$integrity")
loader=usr/lib/systemd/boot/efi/systemd-bootx64.efi.signed
kernel=$(jq -er '.bootFiles | keys
    | map(select(test("^usr/lib/modules/[a-zA-Z0-9_.+-]+/vmlinuz$")))
    | select(length == 1) | .[0]' "$integrity")
initrd=${kernel%/vmlinuz}/initramfs.img
boot_file_sha() {
    jq -er --arg file "$1" '.bootFiles[$file] | select(test("^[0-9a-f]{64}$"))' "$integrity"
}
loader_sha=$(boot_file_sha "$loader")
kernel_sha=$(boot_file_sha "$kernel")
initrd_sha=$(boot_file_sha "$initrd")
check_hash "$archive" "$archive_sha"

# The upstream Justfile defaults to a mutable bst2 tag. Use its official
# Freedesktop SDK image at a reviewed amd64 platform manifest instead.
bst_image=registry.gitlab.com/freedesktop-sdk/infrastructure/freedesktop-sdk-docker-images/bst2@sha256:f41a62e2698e50a6fae082882a58d48c86e297fea6328fb54ae83c2c2b91725d
[[ $(uname -m) == x86_64 ]] || die 'Dakota live ISO assembly requires an amd64 runner'
for tool in git just podman python3; do
    command -v "$tool" >/dev/null || die "$tool is required on the ISO runner"
done
[[ -c /dev/fuse && -r /dev/fuse && -w /dev/fuse ]] ||
    die 'Dakota BuildStream requires a disposable runner with working /dev/fuse'

umask 077
work=$(mktemp -d -- "$output_parent/.finite-dakota-iso.XXXXXXXX")
cleanup() {
    # On input failure, let the tool builder release its checkout before removal.
    wait
    # A locally built payload retains read-only store directory modes.
    if [[ -d $work/nix-provisioning ]]; then
        find "$work/nix-provisioning" -type d -exec chmod u+w -- {} +
    fi
    rm -rf --one-file-system -- "$work"
}
trap cleanup EXIT
# CI reuses the identical tarball for the independent UKI checks. A local
# ISO build needs no separate preparation or manual provider packaging.
if [[ -z $payload ]]; then
    bash "$root/scripts/dakota/prepare-kit.sh" "$work/nix-provisioning"
    if (( ${#camera[@]} )); then
        webcam=$work/nix-provisioning/xps9350-webcam
        install -m 0644 -- "${camera[0]}" "$webcam/intel_cvs.ko"
        install -m 0644 -- "${camera[1]}" "$webcam/libcamera.so.0.8"
    else
        bash "$root/scripts/dakota/xps9350-webcam/build-camera.sh" "$archive" "$work/nix-provisioning/xps9350-webcam"
    fi
    payload=$work/nix-provisioning.tar.gz
    tar -C "$work" -czf "$payload" nix-provisioning
fi
[[ -f $payload && ! -L $payload && -s $payload ]] || die 'Expected a regular offline Nix payload'
payload_sha=$(hash_file "$payload")
source=$work/upstream
git init --quiet --template= "$source"
git -C "$source" fetch --quiet --depth=1 --no-tags "$repository.git" "$installer_revision"
git -C "$source" -c advice.detachedHead=false checkout --quiet --detach FETCH_HEAD
[[ $(git -C "$source" rev-parse HEAD) == "$installer_revision" ]] ||
    die 'Dakota source differs from the pinned commit'

# Dakota's own BuildStream tree controls GTK, account creation, handover
# and recovery. Keep the installer revision independent of the OCI source.
[[ $(git -C "$source" rev-parse HEAD:files/live-iso/installer) == e064f6c3f6ab4100dc77222bd312c00d6f612682 ]] ||
    die 'Review the pinned Dakota vendor handover before updating the installer'
python3 -IB "$root/tests/dakota/installer-transition.py" "$source/files/live-iso/installer"
git -C "$source" diff --exit-code HEAD -- files/live-iso elements/iso
# Patch only the pinned installer. A manual pair uses the owner's already
# enrolled signer. The normal build adds the camera MOK to the existing UI.
python3 -IB "$root/scripts/dakota/installer-branding.py" "$source/files/live-iso/installer"

if (( ${#camera[@]} == 0 )); then
    helper=$root/scripts/dakota/xps9350-webcam
    python3 -IB "$helper/camera-signing.py" extract "$payload" "$work/finite-ipu7.der"
    python3 -IB "$helper/installer-mok.py" "$source/files/live-iso/installer" "$work/finite-ipu7.der"
fi

# BuildStream needs the patched installer above, but not the image or
# Foundation export. Its SDK has a writable mount of the entire checkout.
# Keep the inputs outside that mount until both paths have succeeded.
in_builder() (
    cd -- "$source"
    unset BST_RUNNER BST_FLAGS BST_FLAGS_OVERRIDE BST_PODMAN_EXTRA_ARGS
    export BST2_IMAGE="$bst_image" BUILD_GAMING=false BUILD_SECURE_BOOT_SIGNING=false
    "$@"
)
driver_sha=$(hash_file "$source/scripts/live_iso.py")
start=$SECONDS
(
    in_builder just bst build iso/tools.bst
    printf 'Finite preparation timing iso-tools %ss\n' "$((SECONDS - start))"
) &
tools_pid=$!

build=$work/iso-inputs
mkdir -p -- "$build/work" "$build/out"
install -m 0600 "$payload" "$build/work/nix-provisioning.tar.gz"
install -m 0644 "$root/scripts/dakota/iso-installer.py" "$build/work/iso-installer.py"
mkdir -- "$build/work/finite-assets"
if (( ${#camera[@]} == 0 )); then
    install -m 0644 "$work/finite-ipu7.der" "$build/work/finite-assets/"
fi
bash "$root/scripts/dakota/export-foundation.sh" "$build/work"
foundation_sha=$(hash_file "$build/work/foundation.export.gz")
foundation_rev=$(jq -er '.rev | select(test("^[0-9a-f]{40}$"))' "$root/sources/foundation.json")
install -m 0644 "$root"/files/dakota/iso/{finite-nix-first-boot.service,nami-daemon.service,first-boot.py,select-provider,zz-finite-nix,finite-nix.sh,90-finite-nix} \
    "$root"/files/dakota/iso/{ujust,home-first-login,finite-home-command,finite-home-seed.service,finite-home-first-login.service} \
    "$build/work/finite-assets/"
# This extracts each verified blob once and suppresses outer tar ownership.
# It only changes the OCI index annotation, which does not rebind the manifest.
python3 "$root/scripts/dakota/vendor_oci.py" "$archive" "$build/image" >/dev/null
check_hash "$archive" "$archive_sha"
[[ $(jq -er '.manifests[0].digest' "$build/image/index.json") == "$manifest" ]] ||
    die 'The OCI manifest differs from the Type #1 receipt'
image_config=$(jq -er '.config.digest | select(test("^sha256:[0-9a-f]{64}$"))' \
    "$build/image/blobs/sha256/${manifest#sha256:}")
jq -e --arg repository https://github.com/closure-labs/finite --arg revision "$revision" '
    select(.os == "linux" and .architecture == "amd64") | .config.Labels
    | .["containers.bootc"] == "1"
        and .["org.opencontainers.image.source"] == $repository
        and .["org.opencontainers.image.title"] == "Finite"
        and .["org.opencontainers.image.revision"] == $revision
' "$build/image/blobs/sha256/${image_config#sha256:}" >/dev/null
printf 'Finite preparation timing iso-inputs %ss\n' "$((SECONDS - start))"
wait "$tools_pid"
check_hash "$source/scripts/live_iso.py" "$driver_sha"
mv -nT -- "$build" "$source/.build-iso"
[[ ! -e $build ]] || die 'The ISO staging directory must be fresh'
build=$source/.build-iso

# Only the sandbox invocation gets the checked image and both offline payloads.
in_builder python3 -IB - "$origin" "$payload_sha" "$foundation_sha" "$foundation_rev" <<'PYTHON'
from pathlib import Path
import runpy
import sys

# Load the checked source directly, ignoring packages and cached bytecode
# that the SDK may have left in the checkout.
driver = runpy.run_path(str(Path.cwd() / "scripts/live_iso.py"))
command = driver["sandbox_command"](sys.argv[1])
if command[-5:] != ["python3", "/usr/libexec/dakota-live-iso/build.py", "/image", "/out", sys.argv[1]]:
    raise SystemExit("Unexpected Dakota BuildStream entry point")
# Use the vendor's INSTALLER_TREE extension point inside the sandbox.
command[-4:-4] = ["/build/iso-installer.py", *sys.argv[2:]]
driver["run"](command)
PYTHON

media=$build/out
for name in dakota-live.iso dakota-live.json dakota-live.repart.json; do
    [[ -f $media/$name && ! -L $media/$name && -s $media/$name ]] ||
        die "The upstream builder did not produce $name"
done
jq -e --arg manifest "$manifest" --arg origin "$origin" --arg verity "$verity" '
    .manifest_digest == $manifest and .image_reference == $origin and .image_id == $verity
    and (.esp_mb | type == "number" and . > 0 and . <= 256)
' "$media/dakota-live.json" >/dev/null ||
    die 'The native media does not incorporate the exact qualified OCI manifest and composefs root'
jq -e 'type == "array" and length > 0' "$media/dakota-live.repart.json" >/dev/null

# Dakota's upstream signed-loader branch is shim -> grubx64.efi (systemd-boot).
# An upstream fallback to an unsigned loader must not yield deliverable media.
esp=$build/work/esp
boot_dir=$esp/EFI/Linux/bootc_composefs-$verity
check_hash "$esp/EFI/BOOT/grubx64.efi" "$loader_sha"
check_hash "$esp/Enroll Dakota Secure Boot key.cer" "$certificate_sha"
check_hash "$boot_dir/vmlinuz" "$kernel_sha"
check_hash "$boot_dir/initrd" "$initrd_sha"
check_hash "$boot_dir/initrd" "$(jq -er .nativeInitrdSha256 "$pin")"
normal=$esp/loader/entries/dakota-live.conf
basic=$esp/loader/entries/dakota-live-basic-graphics.conf
grep -Fxq 'title Finite Live' "$normal"
grep -Fxq 'title Finite Live (basic graphics)' "$basic"
# Check the final entries. Dakota's installer carries their kernel selectors
# through to the installed system, including when basic graphics is selected.
python3 -IB - "$root" "$normal" "$basic" <<'PYTHON'
from pathlib import Path
import sys

sys.path.insert(0, str(Path(sys.argv[1]) / "scripts/dakota"))
from native_layer import check_live_entry

for name in sys.argv[2:]:
    check_live_entry(Path(name))
PYTHON
grep -Eq '^options .* nomodeset( |$)' "$basic"
if grep -Eq '^options .* nomodeset( |$)' "$normal"; then
    die 'Basic graphics mode cannot be the default'
fi
for file in "$esp/EFI/BOOT/BOOTX64.EFI" "$esp/EFI/BOOT/mmx64.efi" "$boot_dir/live.cpio"; do
    [[ -f $file && ! -L $file && -s $file ]] || die "Missing live boot component: $file"
done
grep -Fqx -- "linux /EFI/Linux/bootc_composefs-$verity/vmlinuz" "$esp/loader/entries/dakota-live.conf"
grep -Fqx -- "initrd /EFI/Linux/bootc_composefs-$verity/initrd" "$esp/loader/entries/dakota-live.conf"
grep -Fqx -- "initrd /EFI/Linux/bootc_composefs-$verity/live.cpio" "$esp/loader/entries/dakota-live.conf"
check_hash "$integrity" "$receipt_sha"

iso_sha=$(hash_file "$media/dakota-live.iso")
metadata_sha=$(hash_file "$media/dakota-live.json")
repart_sha=$(hash_file "$media/dakota-live.repart.json")
iso_size=$(stat -c %s -- "$media/dakota-live.iso")
jq -n --arg manifest "$manifest" --arg archive_sha "$archive_sha" --arg receipt_sha "$receipt_sha" \
    --arg origin "$origin" --arg verity "$verity" --arg repo "$repository" --arg revision "$revision" \
    --arg installer "$installer_revision" --arg vendor "$base_digest" \
    --arg release "$release" --arg workflow "$workflow_revision" --arg image "$image" --arg bst "$bst_image" \
    --arg certificate_sha "$certificate_sha" --arg iso_sha "$iso_sha" --argjson iso_size "$iso_size" \
    --arg foundation_sha "$foundation_sha" --arg foundation_rev "$foundation_rev" \
    --arg payload_sha "$payload_sha" --arg metadata_sha "$metadata_sha" --arg repart_sha "$repart_sha" '
    {schema: 1, kind: "dakota-type1-live", bootType: "Bls", validationOnly: true,
     sourceRevision: $revision, manifestDigest: $manifest, archiveSha256: $archive_sha,
     type1IntegritySha256: $receipt_sha, bootableRootDigest: $verity, certificateDerSha256: $certificate_sha,
     imageOrigin: $origin, upstream: {image: $image, release: $release, repository: $repo, revision: $revision,
       workflowRevision: $workflow, installerRevision: $installer, baseDigest: $vendor, buildStreamImage: $bst},
     foundationRevision: $foundation_rev, foundationArchiveSha256: $foundation_sha,
     nixPayloadSha256: $payload_sha, isoSha256: $iso_sha, isoBytes: $iso_size, metadataSha256: $metadata_sha, repartSha256: $repart_sha}
' >"$media/iso-integrity.json"
mv -nT -- "$media" "$output"
[[ ! -e $media ]] || die 'The output destination was created during the build'
printf 'Verified Dakota live ISO: %s/dakota-live.iso (%s)\n' "$output" "$iso_sha"
