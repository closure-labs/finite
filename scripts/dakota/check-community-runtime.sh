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
# A correct digest alone cannot tell us whether the probing allocator is back.
nix-store --query --requisites "$runtime" >"$work/closure"
grep -Fxq "$runtime" "$work/closure"
if grep -Eq '^/nix/store/[0-9a-z]{32}-onetbb-' "$work/closure"; then
    echo 'The community Nix runtime unexpectedly depends on oneTBB.' >&2
    exit 1
fi
# Exercise BLAKE3 beyond the size at which Nix can request oneTBB.
python3 -I -c 'import sys; sys.stdout.buffer.write((b"abc" * 349526)[:1048576])' >"$work/vector"
digest=$("$runtime/bin/nix" --extra-experimental-features 'nix-command blake3-hashes' \
    hash file --type blake3 --base16 "$work/vector")
[[ $digest == bafb1dfa52877517f57082bdf387ff591715fdf2fc7ed21478efebc5b0e1bbc1 ]]
python3 -I tests/nix/community-resume-416.py "$runtime/bin/nix-prefetch-url"
python3 -I scripts/bluebuild/check-native-nix-nars.py --runtime "$runtime" --check-rejection --isolated-selftest "$work/store"
