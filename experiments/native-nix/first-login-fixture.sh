#!/usr/bin/env bash
set -euo pipefail

if [[ ${1:-} == --capabilities ]]; then
  exec /usr/libexec/finite/home-init "$@"
fi
[[ $# == 2 && $1 == --profile && $2 == "${0%/*}/first-login-profile.json" ]]
[[ $UID != 0 && $FINITE_NIX_COMMAND == /usr/bin/nix && $(command -v nix) == "$FINITE_NIX_COMMAND" ]]
[[ $(rpm -qf --qf '%{NAME}' "$FINITE_NIX_COMMAND") == nix-core ]]
[[ $NIX_REMOTE == daemon && $NIX_CONF_DIR == /usr/lib/finite/fedora-nix-pilot ]]
[[ -v NIX_USER_CONF_FILES && -z $NIX_USER_CONF_FILES && ! -v NIX_CONFIG ]]
jq -e '.schema == 3 and .foundation == "finite" and .hardware == "generic-x86_64"' "$2" >/dev/null

nix store ping >/dev/null
fixture=$(readlink -e /nix/var/nix/gcroots/finite-roundtrip)
registered_hash=$(nix-store --query --hash "$fixture")
jq -n --arg hash "$registered_hash" --arg client "$FINITE_NIX_COMMAND" --arg store "$NIX_REMOTE" \
  '{scope: "offline-profile", client: $client, store: $store, registeredNarHash: $hash}' \
  >"$XDG_RUNTIME_DIR/finite-first-login.json"
