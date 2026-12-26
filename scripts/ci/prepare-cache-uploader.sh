#!/usr/bin/env bash
# Resolve the pinned wrapper and its matching daemon before any upload token is loaded.
set -euo pipefail
devenv=$(nix build --accept-flake-config .#devenv --no-update-lock-file --no-write-lock-file --no-link --print-out-paths)
[[ $devenv =~ ^/nix/store/[a-z0-9]{32}-devenv[^/[:space:]]*$ ]]
cachix=$(nix-store --query --requisites "$devenv" | grep -E '^/nix/store/[a-z0-9]{32}-cachix-[0-9.]+-bin$')
test -x "$devenv/bin/devenv"
test -x "$cachix/bin/cachix"
printf '%s\n' "$devenv/bin" >>"$GITHUB_PATH"
