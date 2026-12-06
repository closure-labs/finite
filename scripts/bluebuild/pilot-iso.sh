#!/usr/bin/env bash
# Assemble disposable bootability media from the verified predecessor bytes.
set -euo pipefail
source=${1:?signed predecessor reference required}
tag=${2:?local archive alias required}
iso_name=${3:?ISO filename required}
[[ $source =~ ^ghcr\.io/closure-labs/finite@sha256:[0-9a-f]{64}$ ]]
[[ $tag =~ ^i[0-9a-f]{16}$ && $iso_name =~ ^finite(-dev)?\.iso$ ]]
script_dir=$(dirname "${BASH_SOURCE[0]}")
work=$(mktemp -d /tmp/finite-pilot-iso.XXXXXXXX)
trap 'rm -rf -- "$work"' EXIT
output=$(realpath "${ISO_OUTPUT_DIR:?}")
installer=$(jq -er .cliAlias sources/bluebuild-installer.json)
version=$(jq -er '.Labels["ostree.linux"] | capture("\\.fc(?<release>[0-9]{2,3})\\.").release' "$output/source.json")
digest=${source##*@}
skopeo inspect --raw "docker://$source" >"$work/source-manifest.json"
[[ "sha256:$(sha256sum "$work/source-manifest.json" | cut -d' ' -f1)" == "$digest" ]]
archive="oci-archive:$work/predecessor.tar:$tag"
python3 "$script_dir/measure.py" image-acquisition skopeo --override-os linux --override-arch amd64 \
  copy --preserve-digests "docker://$source" "$archive"
archived="sha256:$(skopeo inspect --raw "$archive" | sha256sum | cut -d' ' -f1)"
jq -e --arg archived "$archived" --arg digest "$digest" '
  $archived == $digest or any(.manifests[]?; .digest == $archived and .platform.os == "linux" and .platform.architecture == "amd64")
' "$work/source-manifest.json" >/dev/null

# Lorax needs a short IMAGE_TAG for the volume label. The registry origin is
# independent of that local alias and retains the signed immutable reference.
cat >"$work/install_configure_upgrades" <<HOOK
## --interpreter=/usr/bin/bash
set -euo pipefail
bootc switch --mutate-in-place --enforce-container-sigpolicy --transport registry '$source'
HOOK
python3 "$script_dir/measure.py" iso-build sudo docker run --rm --pull=never --privileged \
  -v "$work:/img_src:ro" -v "$output:/build-container-installer/build" \
  -v "$work/install_configure_upgrades:/build-container-installer/lorax_templates/scripts/post/install_configure_upgrades:ro" \
  "$installer" "IMAGE_SRC=oci-archive:/img_src/predecessor.tar:$tag" \
  IMAGE_REPO=ghcr.io/closure-labs IMAGE_NAME=finite "IMAGE_TAG=$tag" IMAGE_SIGNED=true \
  "VERSION=$version" VARIANT=Kinoite "ISO_NAME=build/$iso_name" \
  SECURE_BOOT_KEY_URL=pinned ENROLLMENT_PASSWORD=universalblue
