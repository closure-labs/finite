#!/usr/bin/env bash
# Exercise the exact CLI that will be staged or published. Keep the loopback
# fixture's keys, trust settings and downloaded paths in disposable stores.
set -euo pipefail
cd "$(dirname -- "${BASH_SOURCE[0]}")/../.."
runtime=$(jq -er .runtime sources/dakota-community-nix.json)
[[ $runtime =~ ^/nix/store/[0-9a-z]{32}-nix-[0-9.]+$ && -x $runtime/bin/nix ]]
work=$(mktemp -d)
trap 'chmod -R u+w "$work"; rm -rf -- "$work"' EXIT
features=$(NIX_CONFIG="" NIX_CONF_DIR="$work" NIX_USER_CONF_FILES=/dev/null FINITE_DAKOTA_NO_KVM=1 \
    "$runtime/bin/nix" --extra-experimental-features nix-command config show system-features)
[[ -n $features && " $features " != *" kvm "* ]]
python3 -I tests/nix/community-resume-416.py "$runtime/bin/nix-prefetch-url"
python3 -I scripts/bluebuild/check-native-nix-nars.py --runtime "$runtime" --isolated-selftest "$work/store"
