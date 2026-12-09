#!/usr/bin/env bash
set -euo pipefail

provider=${1:?provider required}
stage=${2:?staging root required}
source_payload=${3:-}
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
pin=$root/sources/dakota-nix.json
target=$stage/usr/lib/finite/dakota-nix/payload
[[ -d $stage && ! -e $target ]]
work=$(mktemp -d "${stage%/*}/runtime.XXXXXX")
trap 'rm -rf -- "$work"' EXIT
mkdir -p -- "$target"

fetch() {
  local asset=$1 output=$2 url sha256
  url=$(jq -er --arg asset "$asset" '.[$asset].url' "$pin")
  sha256=$(jq -er --arg asset "$asset" '.[$asset].sha256' "$pin")
  [[ $sha256 =~ ^[0-9a-f]{64}$ ]]
  curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' \
    --retry 3 --max-time 180 --output "$output" "$url"
  printf '%s  %s\n' "$sha256" "$output" | sha256sum --check >&2
}

case $provider in
  community)
    version=$(jq -er .community.version "$pin")
    runtime=$(jq -er .community.runtime "$pin")
    fetch community "$work/nix.tar.xz"
    tar --extract --xz --no-same-owner --file "$work/nix.tar.xz" --directory "$work"
    seed=$work/nix-$version-x86_64-linux
    mv -- "$seed/store" "$target/store"
    install -m 0444 -- "$seed/.reginfo" "$target/registration"
    ;;
  determinate)
    source_pin=$root/sources/determinate-nix.json
    version=$(jq -er .determinateNixd.version "$pin")
    if [[ $(jq -er .version "$source_pin") != "$version" ]]; then
      echo 'Update the Dakota vendor daemon and Finite Determinate installer pins together.' >&2
      exit 1
    fi
    if ! jq -e '.nativeBackport | type == "object"' "$source_pin" > /dev/null; then
      echo 'Dakota requires the pinned Finite Determinate backport closure.' >&2
      exit 1
    fi
    if [[ ! $source_payload =~ ^/nix/store/[0-9a-z]{32}-finite-image-payload-[A-Za-z0-9.+-]+$ ]]; then
      echo 'Determinate requires the locked Finite image-payload store output.' >&2
      exit 1
    fi
    cmp -- "$source_pin" "$source_payload/determinate-nix.json"
    seed=$source_payload/nix-runtime
    jq -e --slurpfile pin "$source_pin" '
      .schema == 1 and .sourceRevision == $pin[0].nativeBackport.revision and
      .patchSha256 == $pin[0].nativeBackport.patchSha256' "$seed/runtime.json" > /dev/null
    runtime=$(jq -er .runtime "$seed/runtime.json")
    library=$(jq -er .library "$seed/runtime.json")
    [[ $runtime =~ ^/nix/store/[0-9a-z]{32}-determinate-nix-[[:alnum:].+-]+$ ]]
    [[ $library =~ ^/nix/store/[0-9a-z]{32}-determinate-nix-store-[[:alnum:].+-]+/lib/libnixstore.so$ ]]
    printf '%s  %s\n' "$(jq -er .binarySha256 "$seed/runtime.json")" "$seed/store/${runtime##*/}/bin/nix" \
      "$(jq -er .librarySha256 "$seed/runtime.json")" "$seed/store/${library#/nix/store/}" |
      sha256sum --check >&2
    cp -a -- "$seed/store" "$target/store"
    install -m 0444 -- "$seed/registration" "$target/registration"
    fetch determinateNixd "$work/determinate-nixd"
    install -D -m 0555 -- "$work/determinate-nixd" "$stage/usr/bin/determinate-nixd"
    ;;
  *) echo "Unknown Nix provider: $provider" >&2; exit 2 ;;
esac

[[ $runtime =~ ^/nix/store/[0-9a-z]{32}-[[:alnum:].+-]+$ && -s $target/registration ]]
for binary in nix nix-store nix-daemon; do
  [[ -x $target/store/${runtime##*/}/bin/$binary ]]
done
printf '%s\n' "$provider" > "$target/provider"
printf '%s\n' "$runtime" > "$target/runtime"
