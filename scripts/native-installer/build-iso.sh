#!/usr/bin/env bash
# Build the Finite native installer ISO for one verified native image digest.
# Usage: build-iso.sh REPOSITORY TAG DIGEST --production-candidate DIRECTORY
# Runs on the ephemeral hosted ISO runner (root podman); never on a workstation.
set -euo pipefail
[[ ${GITHUB_ACTIONS:-} == true && ${GITHUB_REPOSITORY:-} == closure-labs/finite ]] || {
  echo 'Build native installer media only on the ephemeral Finite ISO runner.' >&2
  exit 2
}
# Only the protected job has the independently verified, same-run production input.
[[ ${GITHUB_REF:-} == refs/heads/main && ${GITHUB_JOB:-} == native-exact-media ]]
[[ ${GITHUB_WORKFLOW_REF:-} == closure-labs/finite/.github/workflows/build.yml@refs/heads/main ]]
[[ $# == 5 && ${4:-} == --production-candidate ]]
work=$5
[[ $work == "${RUNNER_TEMP:?}"/native-production.???????? ]]
repository=${1:?repository}
tag=${2:?tag}
digest=${3:?digest}
[[ $repository =~ ^ghcr\.io/closure-labs/finite$ ]] || { echo "Unexpected repository $repository" >&2; exit 2; }
[[ $tag == finite-native || $tag == finite-native-dev ]] || { echo 'Invalid tag' >&2; exit 2; }
[[ $digest =~ ^sha256:[0-9a-f]{64}$ ]] || { echo 'Digest must be immutable' >&2; exit 2; }
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
root=$(cd "$here/../.." && pwd)
lock="$root/sources/native-installer.json"
builder="$(jq -er '.imageBuilder.image' "$lock")@$(jq -er '.imageBuilder.digest' "$lock")"
[[ $builder =~ ^ghcr\.io/osbuild/image-builder-cli@sha256:[0-9a-f]{64}$ ]]
[[ $(jq -er .imageBuilder.imageType "$lock") == generic-iso ]]
output=${ISO_OUTPUT_DIR:-$root/.bluebuild/native-iso}
installer="localhost/finite-native-installer:$tag"
payload="$repository:$tag"
revision=${GITHUB_SHA:?}
[[ $revision =~ ^[0-9a-f]{40}$ ]]
[[ ! -e $output ]] || { echo 'Use a fresh ISO output directory.' >&2; exit 2; }
payload_archive="$work/production.oci.tar"
[[ -f $payload_archive && $(realpath -- "$payload_archive") == "$payload_archive" ]]
archive_hash=$(sha256sum -- "$payload_archive" | cut -d' ' -f1)
jq -e --arg image "$repository@$digest" --arg sha "$archive_hash" --arg profile "$tag" \
  --arg revision "$revision" --arg run "$GITHUB_RUN_ID" --arg attempt "$GITHUB_RUN_ATTEMPT" '
  .schema == 1 and .image == $image and .profile == $profile and .sourceRevision == $revision and
  .archiveSha256 == $sha and .producerRun == $run and .producerAttempt == $attempt
' "$work/production-input.json" >/dev/null

cache=$(mktemp -d "${RUNNER_TEMP:?}/native-osbuild.XXXXXXXX")
trap 'sudo rm -rf -- "$cache"' EXIT

sudo skopeo copy --preserve-digests "oci-archive:$payload_archive" "containers-storage:$payload"
[[ $(sudo podman image inspect --format '{{.Digest}}' "$payload") == "$digest" ]]
profile=$(sudo podman image inspect --format '{{index .Labels "io.finite.profile"}}' "$payload")
architecture=$(sudo podman image inspect --format '{{index .Labels "io.finite.boot-architecture"}}' "$payload")
[[ $profile == "$tag" && $architecture == native-composefs ]] || {
  echo 'Payload must be the matching native profile, authenticated by digest.' >&2; exit 2;
}
sudo podman build --pull=never \
  --build-arg "PAYLOAD=$payload" --build-arg "PAYLOAD_REF=$payload" --build-arg "PAYLOAD_DIGEST=$digest" \
  --volume "$payload_archive:/run/finite-payload.oci.tar:ro" \
  --label "io.finite.native-installer.payload=$repository@$digest" \
  --tag "$installer" "$here"
rm -- "$payload_archive"
sudo podman pull "$builder"

mkdir -p "$output"
df -h -- "$cache" "$output"
sudo podman run --rm --privileged --security-opt label=disable \
  -v /var/lib/containers/storage:/var/lib/containers/storage \
  -v "$output":/output \
  -v "$cache":/osbuild-cache \
  "$builder" build --output-dir /output --cache /osbuild-cache \
  --bootc-ref "$installer" --bootc-default-fs ext4 \
  generic-iso
sudo chown -R "$(id -u):$(id -g)" "$output"

mapfile -t isos < <(find "$output" -type f -name '*.iso')
[[ ${#isos[@]} == 1 ]] || { echo "Expected one ISO, found ${#isos[@]}" >&2; exit 1; }
final="$output/finite-native-installer-$tag.iso"
[[ ${isos[0]} == "$final" ]] || mv "${isos[0]}" "$final"
installer_id=$(sudo podman image inspect --format '{{.Id}}' "$installer")
jq -n --arg payload "$repository@$digest" --arg tag "$payload" --arg installer "$installer_id" \
  --arg builder "$builder" --arg revision "$revision" \
  '{schema: 1, payload: $payload, payloadTag: $tag, installerImageId: $installer,
    imageBuilder: $builder, finiteRevision: $revision, validationOnly: false}' >"$output/installation.json"
(cd "$output" && sha256sum -- "$(basename "$final")" installation.json >SHA256SUMS)
echo "Native installer ISO: $final"
