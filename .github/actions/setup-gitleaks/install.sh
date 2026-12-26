#!/usr/bin/env bash
set -euo pipefail
pin="$(dirname "${BASH_SOURCE[0]}")/pin.json"
version=$(jq -er .version "$pin")
url=$(jq -er .url "$pin")
digest=$(jq -er .sha256 "$pin")
[[ $digest =~ ^[0-9a-f]{64}$ ]]
mkdir -p "$RUNNER_TEMP/gitleaks"
curl --fail --silent --show-error --location --proto '=https' --tlsv1.2 \
  --max-time 60 --retry 2 --retry-max-time 120 "$url" -o "$RUNNER_TEMP/gitleaks.tar.gz"
echo "$digest  $RUNNER_TEMP/gitleaks.tar.gz" | sha256sum --check --status
tar -xzf "$RUNNER_TEMP/gitleaks.tar.gz" -C "$RUNNER_TEMP/gitleaks" gitleaks
test "$("$RUNNER_TEMP/gitleaks/gitleaks" version)" = "$version"
