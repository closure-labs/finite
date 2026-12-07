#!/usr/bin/env bash
set -euo pipefail

ref=${GITHUB_REF:-}
case "$ref" in
  refs/heads/qualification/fedora-nix-pilot|refs/heads/qualification/fedora-nix-first-login)
    qualification_ref=true ;;
  *) qualification_ref=false ;;
esac
if [[ ${GITHUB_ACTIONS:-} != true || ${GITHUB_REPOSITORY:-} != closure-labs/finite ||
  ${GITHUB_EVENT_NAME:-} != workflow_dispatch ||
  ( $ref != refs/heads/main && $qualification_ref != true ) ||
  ${GITHUB_WORKFLOW_REF:-} != "closure-labs/finite/.github/workflows/fedora-nix-pilot.yml@$ref" ||
  ! ${GITHUB_SHA:-} =~ ^[0-9a-f]{40}$ || ${GITHUB_WORKFLOW_SHA:-} != "$GITHUB_SHA" ||
  $GITHUB_SHA != "$(git rev-parse HEAD)" ]]; then
  printf 'Fedora Nix preflight requires the dedicated hosted workflow and exact reviewed revision.\n' >&2
  exit 2
fi

roundtrip=${FINITE_FEDORA_NIX_ROUNDTRIP:-false}
case $roundtrip in
  true)
    if [[ $qualification_ref != true || ${FINITE_FEDORA_NIX_BACKPORT:-false} != true ]]; then
      printf 'Encrypted round trip requires the backport on the dedicated Fedora Nix qualification branch.\n' >&2
      exit 2
    fi
    source experiments/native-nix/hosted-roundtrip.sh
    ;;
  false) ;;
  *) printf 'Expected a Boolean Fedora Nix round-trip selection.\n' >&2; exit 2 ;;
esac

revision=$GITHUB_SHA
evidence=${RUNNER_TEMP:?}/fedora-nix-pilot-evidence
mkdir -- "$evidence"
work=$(mktemp -d "$RUNNER_TEMP/native-iso.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
printf '%s\n' "$revision" >"$evidence/source-revision.txt"

unset DOCKER_HOST DOCKER_CONTEXT
bash scripts/bluebuild/install-cli.sh
python3 scripts/ci/bluefin-upstream.py verify --include-native
python3 scripts/ci/cosign-runtime.py --output "$evidence/cosign-runtime.json"
prepare_options=()
preflight_options=()
case ${FINITE_FEDORA_NIX_BACKPORT:-false} in
  true)
    packages="$evidence/fedora-nix-backport"
    docker --context default buildx build --builder bluebuild --platform linux/amd64 \
      --file experiments/native-nix/backport.Containerfile --output "type=local,dest=$packages" experiments/native-nix
    prepare_options=(--backport-rpms "$packages")
    preflight_options=(--backport)
    ;;
  false) ;;
  *) printf 'Expected a Boolean Fedora Nix backport selection.\n' >&2; exit 2 ;;
esac
recipe=$(python3 experiments/native-nix/prepare.py "$PWD" "${prepare_options[@]}")
bluebuild validate "$recipe"
bash scripts/bluebuild/stage.sh finite-native
cp -- files/bootc-runtime/receipt.json "$evidence/bootc-runtime.json"

unset SOURCE_DATE_EPOCH GH_TOKEN GITHUB_TOKEN BB_USERNAME BB_PASSWORD BB_BUILD_PUSH BB_BUILD_NO_SIGN BB_CACHE_LAYERS
unset BB_BUILD_CHUNKAH BB_BUILD_CHUNKED_OCI BB_BUILD_RECHUNK BB_SQUASH COSIGN_PRIVATE_KEY FINITE_BOOT_SIGNING_KEY
bluebuild build --build-driver docker --run-driver docker \
  --registry localhost --registry-namespace finite-validation --no-sign "$recipe"

profile=finite-native-fedora-nix-pilot
image_id=$(docker --context default image ls --filter "label=io.finite.profile=$profile" \
  --no-trunc --format '{{.ID}}' | sort -u)
[[ $image_id =~ ^sha256:[0-9a-f]{64}$ ]]
image="localhost/finite-validation/$profile:local-validation"
docker --context default tag "$image_id" "$image"
archive=$work/root.oci.tar
if [[ $roundtrip == true ]]; then
  python3 experiments/native-nix/qualify-roundtrip.py context "$work/observer"
  export_roundtrip_root "$work" "$image" "$archive" pilot
else
  skopeo copy "docker-daemon:$image" "oci-archive:$archive"
fi
sha256sum -- "$archive" | cut -d' ' -f1 >"$evidence/root-archive.sha256"
docker --context default image rm --force "$image_id"
docker --context default buildx prune --builder bluebuild --all --force
docker --context default builder prune --all --force

python3 experiments/native-nix/preflight.py "$archive" "$revision" \
  --rootful --rpm-evidence "$evidence/pilot-rpms.txt" "${preflight_options[@]}" | tee "$evidence/nix-preflight.json"

if [[ $roundtrip == true ]]; then
  qualify_hosted_roundtrip "$work" "$evidence" "$revision" "$archive"
fi
