#!/usr/bin/env bash
# Assemble the exact offline kit used by both ISO and UKI qualification.
set -euo pipefail
[[ $# == 1 ]]
kit=$(realpath -m -- "$1")
cd "$(dirname -- "${BASH_SOURCE[0]}")/../.."
revision=$(git rev-parse HEAD)
[[ $revision == "${GITHUB_SHA:-$revision}" ]]
umask 022
mkdir -m 0755 -- "$kit"
release=$(mktemp -d)
trap 'rm -rf -- "$release"' EXIT
python3 -I scripts/dakota/determinate_stable.py "$release"
export FINITE_DETERMINATE_RELEASE="$release/stable.json"
payload=$(nix build --no-link --print-out-paths --max-jobs 1 --cores 2 --impure \
    --no-update-lock-file --no-write-lock-file --file scripts/dakota/provisioning-payload.nix payload)
bash scripts/dakota/runtime-payload.sh "$kit" "$payload"
community=$(nix build --no-link --print-out-paths --max-jobs 1 --cores 2 --impure \
    --no-update-lock-file --no-write-lock-file --file scripts/dakota/provisioning-payload.nix communityPayload)
[[ $community =~ ^/nix/store/[0-9a-z]{32}-finite-dakota-community-nix-payload$ ]]
# Substituting a prebuilt payload does not necessarily realize its embedded CLI.
nix build --no-link --max-jobs 1 --cores 2 --impure --no-update-lock-file --no-write-lock-file \
    --file scripts/dakota/provisioning-payload.nix 'runtime^out' 'communityRuntime^out'
bash scripts/dakota/community-payload.sh "$kit" "$community"
payloads=$kit/usr/lib/finite/dakota-nix
bash scripts/dakota/check-provider-runtime.sh determinate "$payloads/payload/runtime.json" "$kit/determinate-nix.json"
bash scripts/dakota/check-provider-runtime.sh community "$payloads/payload-community/runtime.json"
install -m 0644 scripts/dakota/provision-nix*.sh "$kit/"
install -m 0644 files/dakota/common/usr/lib/sysusers.d/finite-dakota-nix.conf "$kit/nix-sysusers.conf"
install -m 0644 files/dakota/common/usr/lib/finite/dakota-nix/host.conf "$kit/host.conf"
install -m 0644 files/dakota/common/usr/libexec/finite/dakota-nix-runtime "$kit/nix-seed.sh"
bash scripts/dakota/install-determinate-upgrader.sh --stage "$kit/upgrader"
git -c tar.umask=0022 archive "$revision" scripts/dakota/xps9350-webcam |
    tar --extract --strip-components=2 --same-permissions --no-same-owner --directory "$kit"
git show "$revision:sources/dakota-uki-verifier.json" > "$kit/xps9350-webcam/dakota-uki-verifier.json"
