#!/usr/bin/env bash
# Produce one stock-ISO-only closure. No release credentials or VM fixtures.
set -euo pipefail
[[ $# == 1 && -d $1 ]]
work=$(realpath -e -- "$1")
cd "$(dirname -- "${BASH_SOURCE[0]}")/../.."
tools=$(nix build --file scripts/dakota/home-tools.nix --impure --no-link --print-out-paths \
    --no-update-lock-file --no-write-lock-file --max-jobs 1 --cores 2)
[[ $tools =~ ^/nix/store/[0-9a-z]{32}-finite-dakota-home-tools$ ]]
share=$tools/share/finite
jq -e --slurpfile pin sources/foundation.json '
    .rev == $pin[0].rev and .narHash == $pin[0].narHash and .version == $pin[0].version
' "$share/foundation-source.json" >/dev/null
jq -e --slurpfile pin sources/foundation.json '
    .nodes.foundation.locked | .rev == $pin[0].rev and .narHash == $pin[0].narHash
' "$share/home-manager-template/flake.lock" >/dev/null
jq -e '.foundations | has("bluefin-gnomeos")' "$share/home-profile-catalog.json" >/dev/null
for program in foundation foundation-configure finite-configure nh yq; do
    [[ -x $tools/bin/$program ]]
done
bash tests/dakota/home-first-login.sh "$tools"
nix-store --query --requisites "$tools" > "$work/foundation.paths"
mapfile -t paths < "$work/foundation.paths"
nix-store --export "${paths[@]}" | gzip -1n > "$work/foundation.export.gz"
printf '%s\n' "$tools" > "$work/foundation.root"
