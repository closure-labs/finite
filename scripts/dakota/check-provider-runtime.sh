#!/usr/bin/env bash
# Exercise the exact CLI that will be staged or published. Keep the loopback
# fixture's keys, trust settings and downloaded paths in disposable stores.
set -euo pipefail
cd "$(dirname -- "${BASH_SOURCE[0]}")/../.."
[[ $# == 1 || $# == 2 || ( $# == 3 && $1 == determinate ) ]]
case "$1" in
    community)
        pin=sources/dakota-community-nix.json
        runtime=$(jq -er .runtime "$pin")
        [[ $runtime =~ ^/nix/store/[0-9a-z]{32}-nix-[0-9.]+$ ]]
        fixture=tests/nix/community-resume-416.py ;;
    determinate)
        pin=${3:-${FINITE_DETERMINATE_RELEASE:?}}
        runtime=$(nix eval --raw --impure --no-update-lock-file --no-write-lock-file \
            --file scripts/dakota/provisioning-payload.nix runtime.outPath)
        version=$(jq -er .version "$pin")
        [[ $runtime =~ ^/nix/store/[0-9a-z]{32}-determinate-nix-[0-9.]+$ && $runtime == *"-$version" ]]
        fixture=tests/nix/completed-resume-416.py ;;
    *) exit 2 ;;
esac
[[ -x $runtime/bin/nix ]]
work=$(mktemp -d)
trap 'chmod -R u+w "$work"; rm -rf -- "$work"' EXIT
nix-store --query --requisites "$runtime" >"$work/closure"
grep -Fxq "$runtime" "$work/closure"
if [[ $# -ge 2 ]]; then
    # An input-addressed store path alone cannot prove that a separately
    # realized CLI and library match the bytes embedded in the kit.
    # shellcheck source=scripts/dakota/provision-nix.sh
    source scripts/dakota/provision-nix.sh
    jq -se 'length == 1' "$2" >/dev/null
    verify_runtime_receipt "$1" "$runtime" "$pin" "$2"
    grep -Fxq -- "$(jq -er '.library | split("/lib/")[0]' "$2")" "$work/closure"
    verify_runtime_files /nix/store "$2"
fi
features=$(NIX_CONFIG="" NIX_CONF_DIR="$work" NIX_USER_CONF_FILES=/dev/null FINITE_DAKOTA_NO_KVM=1 \
    "$runtime/bin/nix" --extra-experimental-features nix-command config show system-features)
[[ -n $features && " $features " != *" kvm "* ]]
# Exercise the UKI-only rejection path without a daemon or a real builder.
# A broken sandbox must never fall back to a build outside the namespace.
for unsafe in "false false" "relaxed false" "true true"; do
    read -r mode fallback <<<"$unsafe"
    if FINITE_DAKOTA_REQUIRE_USERNS=1 FINITE_DAKOTA_NO_KVM=1 NIX_CONF_DIR="$work" NIX_CONFIG="" NIX_USER_CONF_FILES=/dev/null \
        "$runtime/bin/nix" --extra-experimental-features nix-command build --store "local?root=$work/isolated" \
        --no-link --offline --option build-users-group "" --option sandbox "$mode" --option sandbox-fallback "$fallback" \
        --expr 'derivation { name = "finite-unsafe"; system = "x86_64-linux"; builder = "/no-builder"; }' 2>"$work/error"; then
        echo "$1 Nix accepted unsafe UKI sandbox settings." >&2
        exit 1
    fi
    grep -Fq 'the Dakota service requires sandbox = true and sandbox-fallback = false' "$work/error" || {
        cat "$work/error" >&2
        exit 1
    }
done
# A correct digest alone cannot tell us whether the probing allocator is back.
if grep -Eq '^/nix/store/[0-9a-z]{32}-onetbb-' "$work/closure"; then
    echo "The $1 Nix runtime unexpectedly depends on oneTBB." >&2
    exit 1
fi
# Exercise BLAKE3 beyond the size at which Nix can request oneTBB.
python3 -I -c 'import sys; sys.stdout.buffer.write((b"abc" * 349526)[:1048576])' >"$work/vector"
digest=$("$runtime/bin/nix" --extra-experimental-features 'nix-command blake3-hashes' \
    hash file --type blake3 --base16 "$work/vector")
[[ $digest == bafb1dfa52877517f57082bdf387ff591715fdf2fc7ed21478efebc5b0e1bbc1 ]]
python3 -I "$fixture" "$runtime/bin/nix-prefetch-url"
python3 -I scripts/bluebuild/check-native-nix-nars.py --runtime "$runtime" --check-rejection --isolated-selftest "$work/store"
