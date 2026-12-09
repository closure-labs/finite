#!/usr/bin/env bash
# Select two signed, cold cache samples from the hosted build's exact nixpkgs.
set -euo pipefail
image_payload=$(realpath -e "${1:?Finite image payload required}")
home_tools=$(realpath -e "${2:?Dakota home tools required}")
[[ $# == 2 && -d $image_payload/nix-runtime/store && -d $home_tools/store ]]
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.."

candidates=$(nix eval --impure --json --expr '
  let
    inputs = (builtins.getFlake (toString ./.)).inputs;
    pkgs = import ./lib/mk-pkgs.nix { inherit (inputs) nixpkgs; } "x86_64-linux";
  in {
    shell = map toString [ pkgs.bashInteractive pkgs.pkgsStatic.bash pkgs.bash ];
    sample = map toString [ pkgs.hello pkgs.tree pkgs.nano pkgs.which pkgs.bc pkgs.ed ];
    caches = map (cache: cache.url) (import ./lib/project-policy.nix).caches;
  }
')
mapfile -t caches < <(jq -er '.caches[]' <<< "$candidates")

select_sample() {
  local kind=$1 candidate hash path cache narinfo
  while IFS= read -r candidate; do
    [[ $candidate =~ ^/nix/store/[0-9a-z]{32}-[A-Za-z0-9+._-]+$ ]]
    path=${candidate##*/}
    [[ ! -e $image_payload/nix-runtime/store/$path && ! -e $home_tools/store/$path ]] || continue
    hash=${path%%-*}
    for cache in https://cache.nixos.org "${caches[@]}"; do
      if narinfo=$(curl --silent --show-error --fail --location --proto '=https' --proto-redir '=https' \
        --connect-timeout 5 --max-time 10 "$cache/$hash.narinfo") \
        && grep -Fxq "StorePath: $candidate" <<< "$narinfo" \
        && grep -q '^Sig: ' <<< "$narinfo"; then
        printf '%s\n' "$candidate"
        return
      fi
    done
  done < <(jq -er --arg kind "$kind" '.[$kind][]' <<< "$candidates")
  echo "No signed cold Dakota cache sample for $kind" >&2
  return 1
}

select_sample shell
select_sample sample
