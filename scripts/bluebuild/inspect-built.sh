#!/usr/bin/env bash
set -euo pipefail
profile="${1:?profile required}"
channel="${2:?channel required}"
published="${3:-false}"
repository=ghcr.io/closure-labs/finite
mkdir -p .bluebuild
measure=(python3 "$(dirname "${BASH_SOURCE[0]}")/measure.py")
record=".bluebuild/$profile-publication.json"
jq -e --arg channel "$channel" --arg profile "$profile" \
  '.profile == $profile and (.tags | index($channel) != null)' "$record" >/dev/null
expected_base=$(jq -er .digest "$record")
if [[ $published == true ]]; then
  # Native sealing supplies the digest produced by its digest-preserving copy.
  # BlueBuild supplies the manifest digest produced by its Buildx export.
  candidate_digest=${4:-}
  if (( $# < 4 )); then
    candidate=$(jq -er .candidate "$record")
    candidate_ref="$repository:$candidate"
    if ! candidate_digest=$(jq -ers --arg ref "$candidate_ref" '
      select(length == 1) | .[0] | objects | select(keys == [$ref]) |
      .[$ref] | strings | select(test("^sha256:[0-9a-f]{64}$"))
    ' ".bluebuild/$profile-build-digests.json"); then
      echo "Missing or invalid BlueBuild digest for $candidate_ref" >&2
      exit 1
    fi
    observed=$("${measure[@]}" registry-resolution timeout 150s skopeo --command-timeout 30s inspect --retry-times 3 --no-tags \
      "docker://$candidate_ref" | jq -er .Digest)
    if [[ $observed != "$candidate_digest" ]]; then
      echo "Registry digest for $candidate_ref differs from the BlueBuild digest" >&2
      exit 1
    fi
  fi
  [[ $candidate_digest =~ ^sha256:[0-9a-f]{64}$ ]]
  image="$repository@$candidate_digest"
  for attempt in 1 2 3; do
    echo "Pulling $image (attempt $attempt/3, timeout 15m)"
    if "${measure[@]}" image-pull timeout 15m docker pull "$image"; then
      break
    else
      status=$?
    fi
    if [[ $status == 124 ]]; then
      echo "Image pull timed out after 15m (attempt $attempt/3)" >&2
    else
      echo "Image pull failed with exit code $status (attempt $attempt/3)" >&2
    fi
    if [[ $attempt == 3 ]]; then
      echo "Unable to pull $image after 3 attempts; verification cannot continue" >&2
      exit "$status"
    fi
    echo "Retrying image pull in 10 seconds" >&2
    sleep 10
  done
else
  mapfile -t images < <(docker image ls --filter "label=io.finite.profile=$profile" --format '{{.ID}}' | sort -u)
  [[ ${#images[@]} == 1 ]] || {
    echo "Expected one assembled $profile image, found ${#images[@]}" >&2
    docker image ls
    exit 1
  }
  image=${images[0]}
fi
docker inspect "$image" >".bluebuild/$profile-image.json"
jq -e --arg revision "${GITHUB_SHA:-local}" --arg base "$expected_base" --arg profile "$profile" \
  --arg identity "$(jq -er .buildIdentity "$record")" '
  .[0].Config.Labels |
  .["org.opencontainers.image.revision"] == $revision and
  .["org.opencontainers.image.base.digest"] == $base and
  .["io.finite.profile"] == $profile and
  .["io.finite.build-inputs"] == $identity and
  .["org.opencontainers.image.source"] == "https://github.com/closure-labs/finite"
' ".bluebuild/$profile-image.json" >/dev/null
case "$profile" in
  finite|finite-dev|finite-native|finite-native-dev) ;;
  *) echo "Unsupported image profile" >&2; exit 2 ;;
esac
"${measure[@]}" runtime-checks docker run --rm --privileged --entrypoint /bin/bash \
  -v "$PWD/scripts/bluebuild/verify-image.sh:/run/verify-image.sh:ro" \
  "$image" /run/verify-image.sh "$profile" "$repository"
printf '%s\n' "$image" >".bluebuild/$profile-image-ref.txt"
if [[ -n ${GITHUB_OUTPUT:-} && $published == true ]]; then
  printf 'digest=%s\n' "${image##*@}" >>"$GITHUB_OUTPUT"
fi
