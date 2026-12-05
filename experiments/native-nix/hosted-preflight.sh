#!/usr/bin/env bash
set -euo pipefail

if [[ ${GITHUB_ACTIONS:-} != true || ${GITHUB_REPOSITORY:-} != closure-labs/finite ||
  ${GITHUB_EVENT_NAME:-} != workflow_dispatch || ${GITHUB_REF:-} != refs/heads/main ||
  ${GITHUB_WORKFLOW_REF:-} != closure-labs/finite/.github/workflows/fedora-nix-pilot.yml@refs/heads/main ||
  ! ${GITHUB_SHA:-} =~ ^[0-9a-f]{40}$ || $GITHUB_SHA != "$(git rev-parse HEAD)" ]]; then
  printf 'Fedora Nix preflight requires the dedicated hosted workflow and exact main revision.\n' >&2
  exit 2
fi

revision=$GITHUB_SHA
evidence=${RUNNER_TEMP:?}/fedora-nix-pilot-evidence
mkdir -- "$evidence"
work=$(mktemp -d "$RUNNER_TEMP/fedora-nix-pilot.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
printf '%s\n' "$revision" >"$evidence/source-revision.txt"

unset DOCKER_HOST DOCKER_CONTEXT
bash scripts/bluebuild/install-cli.sh
python3 scripts/ci/bluefin-upstream.py verify --include-native
python3 scripts/ci/cosign-runtime.py --output "$evidence/cosign-runtime.json"
recipe=$(python3 experiments/native-nix/prepare.py "$PWD")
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
skopeo copy "docker-daemon:$image" "oci-archive:$archive"
sha256sum -- "$archive" | cut -d' ' -f1 >"$evidence/root-archive.sha256"

docker --context default run --rm --pull=never --network none --read-only --user 0:0 \
  --cap-drop ALL --security-opt no-new-privileges --entrypoint /bin/bash "$image_id" -euo pipefail -c '
    package_format="%{NAME} %{EPOCHNUM}:%{VERSION}-%{RELEASE} %{ARCH} %{SOURCERPM}\n"
    rpm -qf --qf "$package_format" /usr/bin/nix /usr/bin/nix-daemon /usr/bin/nix-prefetch-url
    rpm -q --whatprovides --qf "$package_format" "libcurl.so.4()(64bit)"
    sha256sum -- /usr/bin/nix /usr/bin/nix-daemon /usr/bin/nix-prefetch-url
  ' >"$evidence/pilot-rpms.txt"
python3 experiments/native-nix/preflight.py "$archive" "$revision" | tee "$evidence/nix-preflight.json"
