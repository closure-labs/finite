#!/usr/bin/env bash
set -euo pipefail

here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
pin=$here/../../sources/dakota-determinate-successor.json
context=$(mktemp -d)
trap 'rm -r -- "$context"' EXIT
cp "$here"/selinux/* "$context/"

for input in 'selinuxPolicy determinate-nix.pp' 'selinuxFileContexts nix.fc'; do
    read -r field name <<< "$input"
    url=$(jq -er --arg field "$field" '.[$field].url' "$pin")
    digest=$(jq -er --arg field "$field" '.[$field].sha256' "$pin")
    curl --fail --silent --show-error --location "$url" --output "$context/$name"
    printf '%s  %s\n' "$digest" "$context/$name" | sha256sum --check
done

podman build --tag localhost/finite-dakota-foundation-selinux:permissive "$context"
