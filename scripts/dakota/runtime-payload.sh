#!/usr/bin/env bash
set -euo pipefail

stage=${1:?staging root required}
source_payload=${2:?locked Dakota Nix payload required}
[[ $# == 2 && $source_payload =~ ^/nix/store/[0-9a-z]{32}-finite-dakota-nix-payload$ ]]
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
pin=$root/sources/dakota-determinate-successor.json
target=$stage/usr/lib/finite/dakota-nix/payload
[[ -d $stage && ! -e $target ]]
cmp -- "$pin" "$source_payload/determinate-nix.json"
version=$(jq -er '.version | select(. == "3.25.0")' "$pin")
companion_url=$(jq -er '.determinateNixd.url' "$pin")
companion_sha=$(jq -er '.determinateNixd.sha256 | select(test("^[0-9a-f]{64}$"))' "$pin")
[[ $(jq -er '.determinateNixd.version' "$pin") == "$version" ]]

seed=$source_payload/nix-runtime
jq -e --slurpfile pin "$pin" '
  .schema == 1 and .sourceRevision == $pin[0].nativeBackport.revision and
  .patchSha256 == $pin[0].nativeBackport.patchSha256 and
  .patchedSourceSha256 == $pin[0].nativeBackport.patchedSourceSha256 and
  ([.binarySha256, .librarySha256] | all(.[]; strings | test("^[0-9a-f]{64}$")))
' "$seed/runtime.json" > /dev/null
runtime=$(jq -er .runtime "$seed/runtime.json")
library=$(jq -er .library "$seed/runtime.json")
[[ $runtime =~ ^/nix/store/[0-9a-z]{32}-determinate-nix-[0-9.]+$ ]]
[[ $library =~ ^/nix/store/[0-9a-z]{32}-determinate-nix-store-[0-9.]+/lib/libnixstore.so$ ]]
[[ $runtime == *"-determinate-nix-$version" && $library == *"-determinate-nix-store-$version/lib/libnixstore.so" ]]
printf '%s  %s\n' \
  "$(jq -er .binarySha256 "$seed/runtime.json")" "$seed/store/${runtime##*/}/bin/nix" \
  "$(jq -er .librarySha256 "$seed/runtime.json")" "$seed/store/${library#/nix/store/}" |
  sha256sum --check >&2
[[ -s $seed/registration ]]
for binary in nix nix-store nix-daemon; do
  [[ -x $seed/store/${runtime##*/}/bin/$binary ]]
done

work=$(mktemp -d "${stage%/*}/runtime.XXXXXX")
trap 'rm -rf -- "$work"' EXIT
curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' \
  --retry 3 --max-time 180 --output "$work/determinate-nixd" "$companion_url"
printf '%s  %s\n' "$companion_sha" "$work/determinate-nixd" | sha256sum --check >&2
mkdir -p -- "$target"
cp -a -- "$seed/store" "$target/store"
install -m 0444 -- "$seed/registration" "$target/registration"
install -D -m 0555 -- "$work/determinate-nixd" "$stage/usr/bin/determinate-nixd"
jq --arg version "$version" --arg companionHash "$companion_sha" \
  '. + {provider: "determinate", version: $version, companionSha256: $companionHash}' "$seed/runtime.json" >"$target/runtime.json"
printf 'determinate\n' > "$target/provider"
printf '%s\n' "$runtime" > "$target/runtime"
