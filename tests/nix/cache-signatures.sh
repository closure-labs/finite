#!/usr/bin/env bash
# Replay the import-tree signature rejected in Update Nix flake inputs #22.
# The fingerprint covers the path, NAR hash, size and empty reference set.
set -euo pipefail
scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT
export HOME="$scratch" XDG_CACHE_HOME="$scratch/cache" NIX_CONF_DIR="$scratch/etc"
export NIX_CONFIG="experimental-features = nix-command
extra-trusted-public-keys = ${buildKeys:?}"
hash=qmfsk97pj6aczmbna0mqk2465ihkl98x
path=/nix/store/$hash-source
printf 'StoreDir: /nix/store\n' > "$scratch/nix-cache-info"
cat > "$scratch/$hash.narinfo" <<'EOF'
StorePath: /nix/store/qmfsk97pj6aczmbna0mqk2465ihkl98x-source
URL: nar/fixture.nar.zst
Compression: zstd
NarHash: sha256:1fsp7jp98z9p3z21jgfiq4lkl3636gc77wzh78npvb7zfd6hqccn
NarSize: 380408
Sig: nix-community.cachix.org-1:+ZDF9GZyINogTry8KrRZ1kM1Es6tuNmALibI4rTgpAdywTUlYDG9Wl5132ZDTWug2NHhTOeqBvr2pN3jggN6DQ==
EOF

# Check the real signature offline. No payload or network access is needed.
verify=(nix store verify --store "file://$scratch" --no-contents --sigs-needed 1)
"${verify[@]}" "$path"
# Replay the Packer metadata seen by an installed Dakota desktop. Check
# the actual file from the kit, with no new endpoint or extra signer.
hostKeys=$(sed -n 's/^extra-trusted-public-keys = //p' "${dakotaHost:?}")
[[ $hostKeys == "$buildKeys" ]]
[[ $(sed -n 's/^extra-substituters = //p' "$dakotaHost") == "${buildUrls:?}" ]]
packer=s1b2jwwa2454h1qrlxr4lqxhsax49kw5
cat > "$scratch/$packer.narinfo" <<'EOF'
StorePath: /nix/store/s1b2jwwa2454h1qrlxr4lqxhsax49kw5-packer-1.15.3
URL: nar/fixture.nar.zst
Compression: zstd
NarHash: sha256:0g3mpcl3j0i96sgppcsr0m7kv1dijkqra01a17agrwzaldhi3f76
NarSize: 84715472
References: 0kk05fksy78xybp0jvvbnyiindqxz7ag-mailcap-2.1.54 jyxqrqac17bajsr0irn9cbkq0grg733l-tzdata-2026f pagq7gjgxqbi09g0091x2cxwq2kwxyx8-glibc-2.42-103 wrvmw7a3xidvny7n0za9dpxhfrln8c6m-iana-etc-20251215
Sig: nix-community.cachix.org-1:synW7N620P7h4ZGSVlPHfZb6uzZjHDYjkl3N2B4jOsWy1flEzuI9lcqqbD2d4ymST9VxNX5p1gT0/FfTojw1BA==
EOF
"${verify[@]}" --option trusted-public-keys "$hostKeys" "/nix/store/$packer-packer-1.15.3"

# The runtime proof overrides the build keys. Require Nix's specific
# untrusted-path status, so an unreadable fixture cannot pass this test.
status=0
"${verify[@]}" --option trusted-public-keys "${finiteKey:?}" "$path" > "$scratch/runtime.log" 2>&1 || status=$?
if [[ $status != 2 ]]; then
    cat "$scratch/runtime.log" >&2
    echo "Expected the Finite-only key to reject the community signature, got status $status" >&2
    exit 1
fi
