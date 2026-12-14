#!/usr/bin/env bash
set -euo pipefail

here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
pin=$here/../../sources/dakota-determinate-successor.json
context=$(mktemp -d)
trap 'rm -r -- "$context"' EXIT
cp "$here"/selinux/* "$context/"

# Evaluate the same patched outputs as the kit without realizing either
# closure. The clean installer trial has a different, unmodified Nix executable.
community_pin=$here/../../sources/dakota-community-nix.json
paths=$(nix eval --impure --json --no-write-lock-file --no-update-lock-file \
    --file "$here/../../scripts/dakota/provisioning-payload.nix" \
    --apply 'p: { determinate = p.runtime.outPath; community = p.communityRuntime.outPath; }')
determinate=$(jq -er .determinate <<<"$paths")
community=$(jq -er --slurpfile pin "$community_pin" \
    '.community | select(. == $pin[0].runtime and . != $pin[0].installer.runtime)' <<<"$paths")
[[ $determinate =~ ^/nix/store/[0-9a-z]{32}-determinate-nix-([0-9]+\.[0-9]+\.[0-9]+)$ ]]
[[ ${BASH_REMATCH[1]} == "$(jq -er .version "$pin")" ]]
[[ $community =~ ^/nix/store/[0-9a-z]{32}-nix-([0-9]+\.[0-9]+\.[0-9]+)$ ]]
[[ ${BASH_REMATCH[1]} == "$(jq -er .version "$community_pin")" ]]
printf '%s %s\n' "$determinate" finite_nix_runtime_exec_t \
    "$community" finite_nix_community_exec_t > "$context/runtimes"

for input in 'selinuxPolicy determinate-nix.pp' 'selinuxFileContexts nix.fc'; do
    read -r field name <<< "$input"
    url=$(jq -er --arg field "$field" '.[$field].url' "$pin")
    digest=$(jq -er --arg field "$field" '.[$field].sha256' "$pin")
    curl --fail --silent --show-error --location "$url" --output "$context/$name"
    printf '%s  %s\n' "$digest" "$context/$name" | sha256sum --check
done

podman build --tag localhost/finite-dakota-foundation-selinux:permissive "$context"
