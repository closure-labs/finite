#!/usr/bin/env bash
set -euo pipefail
channel="${1:?update channel required}"
digest="${2:?verified image digest required}"
case "$channel" in
finite|latest|finite-dev) ;;
*) echo 'Unsupported update channel' >&2; exit 2 ;;
esac
[[ $digest =~ ^sha256:[0-9a-f]{64}$ ]]
script_dir=$(dirname "${BASH_SOURCE[0]}")
mode=${3:-registry}
case "$mode" in
registry) ;;
pilot-archive)
  python3 "$script_dir/bootability-pilot.py" preflight
  [[ ${FINITE_PREDECESSOR_DIGEST:-} == "$digest" && ${PROFILE:-} == "$channel" ]]
  ;;
*) echo 'Unsupported installation image source' >&2; exit 2 ;;
esac
export ISO_OUTPUT_DIR="${ISO_OUTPUT_DIR:-.bluebuild/iso}"
repository=ghcr.io/closure-labs/finite
source="$repository@$digest"
mkdir -p "$ISO_OUTPUT_DIR"
cosign verify --new-bundle-format=false --key cosign.pub "$source" >"$ISO_OUTPUT_DIR"/signature.json
# Lorax uses finite-x86_64-TAG as the ISO volume ID (at most 32 bytes).
# Keep 64 random bits plus a prefix; reject any existing tag before copying.
tag="i$(printf '%s-%s-%s' "${GITHUB_RUN_ID:?}" "${GITHUB_RUN_ATTEMPT:?}" \
  "$(cat /proc/sys/kernel/random/uuid)" | sha256sum | cut -c1-16)"
volume_id="finite-x86_64-$tag"
[[ ${#volume_id} -le 32 ]]
if [[ $mode == registry ]]; then
  # List must succeed: authentication/transport errors are not proof of absence.
  skopeo list-tags "docker://$repository" >"$ISO_OUTPUT_DIR"/tags.json
  jq -e --arg tag "$tag" '.Tags | index($tag) == null' "$ISO_OUTPUT_DIR"/tags.json >/dev/null
fi
# Inspect the verified digest, not a channel that daily builds may have advanced.
skopeo inspect "docker://$source" >"$ISO_OUTPUT_DIR"/source.json
[[ $(jq -r .Digest "$ISO_OUTPUT_DIR"/source.json) == "$digest" ]]
profile=$(jq -er '.Labels["io.finite.profile"]' "$ISO_OUTPUT_DIR"/source.json)
case "$channel:$profile" in
finite:finite|latest:finite|finite-dev:finite-dev) ;;
finite:bluefin-generic|finite-dev:bluefin-dx-generic)
  # Only the exact published predecessor may retain its historical profile.
  # Keep that value in installation.json; never relabel its signed image.
  [[ ${FINITE_PREDECESSOR_DIGEST:-} == "$digest" && ${PROFILE:-} == "$channel" ]] || {
    echo 'Historical image profiles are permitted only for the exact upgrade predecessor' >&2
    exit 1
  }
  ;;
*) echo 'Image profile does not match the requested channel' >&2; exit 1 ;;
esac
python3 "$script_dir/measure.py" installer-prepare bash "$script_dir/prepare-installer.sh"
iso_started=$SECONDS
iso_name="${channel/latest/finite}.iso"
if [[ $mode == pilot-archive ]]; then
  installation_ref=$source
else
  installation_ref="$repository:$tag"
  python3 "$script_dir/measure.py" image-acquisition skopeo copy --all --preserve-digests "docker://$source" "docker://$installation_ref"
  [[ $(skopeo inspect --format '{{.Digest}}' "docker://$installation_ref") == "$digest" ]]
  cosign verify --new-bundle-format=false --key cosign.pub "$installation_ref" >/dev/null
fi
jq -n --arg image "$source" --arg tag "$installation_ref" \
  --arg channel "$repository:$channel" --arg profile "$profile" \
  --arg mode "$mode" \
  --slurpfile installer "$ISO_OUTPUT_DIR"/installer.json \
  '{image: $image, installationTag: $tag, updateChannel: $channel, profile: $profile,
    installer: $installer[0]} + (if $mode == "pilot-archive" then {pilotOnly:true} else {} end)' \
  >"$ISO_OUTPUT_DIR"/installation.json
if [[ $mode == pilot-archive ]]; then
  bash "$script_dir/pilot-iso.sh" "$source" "$tag" "$iso_name"
else
  # v0.9.37 constructs IMAGE_TAG from a tag; a digest-only reference becomes latest.
  python3 "$script_dir/measure.py" iso-build sudo bluebuild generate-iso --run-driver docker --variant kinoite --output-dir "$ISO_OUTPUT_DIR" \
    --iso-name "$iso_name" image "$installation_ref"
  # Confirm that the install source tag did not change while assembling the ISO.
  [[ $(skopeo inspect --format '{{.Digest}}' "docker://$installation_ref") == "$digest" ]]
fi
(cd "$ISO_OUTPUT_DIR" && sha256sum -- *.iso installation.json >SHA256SUMS)

printf "ISO generation completed in %s seconds\n" "$((SECONDS - iso_started))"
