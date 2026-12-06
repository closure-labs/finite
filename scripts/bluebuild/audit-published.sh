#!/usr/bin/env bash
set -euo pipefail
case "${CHANNEL:?}" in
  finite|finite-dev) ;;
  # The inventory pilot only authenticates the legacy candidate job layout.
  finite-native|finite-native-dev) export FINITE_REUSE_INVENTORY=false ;;
  *) echo 'Unsupported public channel' >&2; exit 2 ;;
esac

repository=ghcr.io/closure-labs/finite
tag="docker://$repository:$CHANNEL"
inspect() {
  skopeo --command-timeout 90s inspect --no-tags --no-creds --format "$1" "$2"
}

digest=$(inspect '{{.Digest}}' "$tag")
[[ $digest =~ ^sha256:[0-9a-f]{64}$ ]] || { echo "Invalid public digest for $CHANNEL" >&2; exit 2; }
image="$repository@$digest"
cosign verify --new-bundle-format=false --key cosign.pub "$image"
profile=$(inspect '{{ index .Labels "io.finite.profile" }}' "docker://$image")
[[ $profile == "$CHANNEL" ]] || { echo "Signed image profile differs from $CHANNEL" >&2; exit 2; }
echo "Auditing $CHANNEL at $digest"
bash scripts/bluebuild/security-run.sh "$image" ".bluebuild/security-$CHANNEL"
[[ $(inspect '{{.Digest}}' "$tag") == "$digest" ]] || {
  echo "$CHANNEL changed during its audit. Rerun the audit for the new public digest." >&2
  exit 2
}
