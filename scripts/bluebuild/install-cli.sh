#!/usr/bin/env bash
set -euo pipefail
source=$(jq -er '.image + "@" + .digest' sources/bluebuild-cli.json)
version=$(jq -er .version sources/bluebuild-cli.json)
binary=$(jq -er 'if has("binary") then .binary else "/out/bluebuild" end' sources/bluebuild-cli.json)
[[ $source =~ ^ghcr.io/blue-build/cli@sha256:[0-9a-f]{64}$ ]]
[[ $binary == /out/bluebuild || $binary == /usr/bin/bluebuild ]]
cosign verify --new-bundle-format=false --key sources/bluebuild-cli.pub "$source" >/dev/null
directory=$(mktemp -d)
trap 'docker rm finite-bluebuild-cli >/dev/null 2>&1 || true; rm -rf "$directory"' EXIT
docker create --name finite-bluebuild-cli "$source"
docker cp "finite-bluebuild-cli:$binary" "$directory/bluebuild"
actual_version=$("$directory/bluebuild" --version)
printf '%s\n' "$actual_version"
if [[ ${actual_version%%$'\n'*} != "BlueBuild ${version#v}" ]]; then
  printf 'Expected BlueBuild %s from locked installer\n' "${version#v}" >&2
  exit 1
fi
sudo install -m 0755 "$directory/bluebuild" /usr/local/bin/bluebuild
