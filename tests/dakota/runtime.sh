#!/usr/bin/env bash
set -euo pipefail

if (( $# > 1 )) || [[ ${1:-} != '' && ${1:-} != --noexec-payload ]]; then
	printf 'usage: %s [--noexec-payload]\n' "$0" >&2
	exit 2
fi

cd "$(dirname "${BASH_SOURCE[0]}")/../.."
overlay="$PWD/files/dakota/common"
runtime_command="$overlay/usr/libexec/finite/dakota-nix-runtime"
test_root=$(mktemp -d)
payload_mounted=false
cleanup() {
	if [[ $payload_mounted == true ]]; then
		sudo -n umount -- "$test_root/payload" || return 1
	fi
	rm -rf -- "$test_root"
}
trap cleanup EXIT

export FINITE_DAKOTA_NIX_ROOT="$test_root/nix"
export FINITE_DAKOTA_NIX_STATE="$FINITE_DAKOTA_NIX_ROOT"
export FINITE_DAKOTA_NIX_PAYLOAD="$test_root/payload"
export NIX_TEST_LOG="$test_root/nix.log"
export TEST_INSTALL TEST_CP
TEST_INSTALL="$(command -v install)"
TEST_CP="$(command -v cp)"
export TEST_CP_LOG="$test_root/cp.log"
if [[ ${1:-} == --noexec-payload ]]; then
	# Rebuilding a protected origin only reads reviewed checkout bytes.
	# Prove those bytes match the pinned Foundation outputs in qualification.
	aspect=(--impure --no-update-lock-file --no-write-lock-file --no-link --print-out-paths
		--file experiments/dakota-foundation/uki/apparmor.nix)
	apparmor=$(nix build "${aspect[@]}" overlay)
	verifier=$(nix build "${aspect[@]}" verifier)
	[[ $apparmor =~ ^/nix/store/[a-z0-9]{32}-foundation-dakota-apparmor$ ]]
	[[ $verifier =~ ^/nix/store/[a-z0-9]{32}-foundation-dakota-apparmor-verify$ ]]
	for file in usr/lib/bootc/kargs.d/20-foundation-apparmor.toml \
		usr/lib/systemd/system/apparmor.service.d/10-snap-confine.conf; do
		cmp -- "$apparmor/$file" "files/dakota/apparmor/${file##*/}"
	done
	# The stock OS has its own Bash before either Nix runtime is provisioned.
	sed '1s|^#!/nix/store/[^/]*/bin/bash$|#!/usr/bin/bash|' \
		"$verifier/bin/foundation-dakota-apparmor-verify" >"$test_root/verifier"
	cmp -- "$test_root/verifier" <(cat files/dakota/apparmor/foundation-dakota-apparmor-verify; echo)

	mkdir "$FINITE_DAKOTA_NIX_PAYLOAD"
	sudo -n mount -t tmpfs -o "noexec,nodev,nosuid,size=8m,uid=$EUID,gid=$(id -g),mode=0755" \
		tmpfs "$FINITE_DAKOTA_NIX_PAYLOAD"
	payload_mounted=true
	[[ ,$(findmnt -nro OPTIONS --mountpoint "$FINITE_DAKOTA_NIX_PAYLOAD"), == *,noexec,* ]]
fi
mkdir -p "$FINITE_DAKOTA_NIX_PAYLOAD/store" "$test_root/bin"
cat > "$test_root/bin/mountpoint" <<'STUB'
#!/usr/bin/env bash
[[ "${TEST_MOUNTED:-true}" == true && "${!#}" == "$FINITE_DAKOTA_NIX_ROOT" ]]
STUB
cat > "$test_root/bin/install" <<'STUB'
#!/usr/bin/env bash
# Tests run without root or the host's nixbld group.
args=()
while (($#)); do
	if [[ "$1" == -g ]]; then shift 2; else args+=("$1"); shift; fi
done
exec "$TEST_INSTALL" "${args[@]}"
STUB
cat > "$test_root/bin/cp" <<'STUB'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "$TEST_CP_LOG"
exec "$TEST_CP" "$@"
STUB
chmod +x "$test_root/bin/"*
export PATH="$test_root/bin:$PATH"

payload="$FINITE_DAKOTA_NIX_PAYLOAD"
state="$FINITE_DAKOTA_NIX_STATE"
roots="$state/var/nix/gcroots/finite-dakota-runtimes"
socket="$state/var/nix/daemon-socket/socket"
first=11111111111111111111111111111111-determinate-nix-3.24.5
second=22222222222222222222222222222222-determinate-nix-3.24.6

make_payload() {
	local name=$1
	printf '/nix/store/%s\n' "$name" >"$payload/runtime"
	printf 'registration\n' >"$payload/registration"
	mkdir -p "$payload/store/$name/bin"
	cat >"$payload/store/$name/bin/nix" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
printf '%s %s\n' "${NIX_REMOTE:-}" "$*" >> "$NIX_TEST_LOG"
if [[ "$1" == --load-db ]]; then
	[[ "$(cat)" == registration ]]
	mkdir -p "$FINITE_DAKOTA_NIX_ROOT/var/nix/db"
	printf 'store database\n' >"$FINITE_DAKOTA_NIX_ROOT/var/nix/db/db.sqlite"
fi
if [[ "$1" == --verify-path && "${TEST_FAIL_VERIFY:-}" == yes ]]; then
	exit 1
fi
STUB
	chmod +x "$payload/store/$name/bin/nix"
	ln -s "$state/store/$name/bin/nix" "$payload/store/$name/bin/nix-store"
}

expect_failure() {
	if "$@" >"$test_root/failure" 2>&1; then
		printf 'Unexpected success from %s\n' "$*" >&2
		exit 1
	fi
}

# Exercise the installed guest predicates without EFI, bootc, or a VM.
source scripts/dakota/qualify-dakota-iso-guest.sh
digest=$(printf 'a%.0s' {1..128})
manifest="sha256:$(printf 'b%.0s' {1..64})"
boot_arg="composefs.digest=v1-sha512-12:$digest"
composefs=$(jq -cn --arg digest "$digest" '
	{bootloader:"systemd",bootType:"Bls",missingVerityAllowed:false,verity:$digest}')
boot_status() {
	jq -cn --argjson composefs "$1" --arg manifest "$manifest" '
		{status:{booted:{composefs:$composefs,image:{imageDigest:$manifest}}}}'
}
status=$(boot_status "$composefs")
type1_boot_identity "$status" | jq -e --arg digest "$digest" --arg manifest "$manifest" '
	. == {bootloader:"systemd",bootType:"Bls",missingVerityAllowed:false,
	      rootVerity:$digest,manifestDigest:$manifest}' >/dev/null
for invalid in '.bootType = "Uki"' '.bootType = "bls"' '.bootloader = "grub"' \
	'.missingVerityAllowed = true' 'del(.missingVerityAllowed)' '.verity = "unverified"'; do
	expect_failure type1_boot_identity "$(boot_status "$(jq -c "$invalid" <<< "$composefs")")"
done
check_root_args "$boot_arg" "rw quiet $boot_arg"
expect_failure check_root_args "$boot_arg" rw
expect_failure check_root_args "$boot_arg" "rw $boot_arg $boot_arg"
expect_failure check_root_args "$boot_arg" "rw ${boot_arg/:/:?}"
expect_failure check_root_args "$boot_arg" "rw dakota.live $boot_arg"

lockdown="$test_root/lockdown"
printf 'none [integrity] confidentiality\n' > "$lockdown"
check_secure_boot 'SecureBoot enabled' "$lockdown"
expect_failure check_secure_boot 'SecureBoot disabled' "$lockdown"
expect_failure check_secure_boot $'SecureBoot enabled\nSecureBoot validation is disabled in shim' "$lockdown"
printf '[none] integrity confidentiality\n' > "$lockdown"
expect_failure check_secure_boot 'SecureBoot enabled' "$lockdown"

mkdir -p "$state"
printf 'determinate\n' > "$payload/provider"
printf 'determinate\n' > "$state/.finite-provider"
make_payload "$first"
if [[ $payload_mounted == true ]]; then
	[[ -r "$payload/store/$first/bin/nix" && ! -x "$payload/store/$first/bin/nix" ]]
fi
expect_failure env TEST_MOUNTED=false "$runtime_command"
chmod a-x "$payload/store/$first/bin/nix"
expect_failure "$runtime_command"
grep -Fq 'Installed Nix store executable is missing, unreadable, or not executable' "$test_root/failure"
[[ ! -e $NIX_TEST_LOG ]]
rm -rf -- "$state/store/$first"
chmod +x "$payload/store/$first/bin/nix"
expect_failure env TEST_FAIL_VERIFY=yes "$runtime_command"
[[ ! -e "$roots/$first" && ! -L "$roots/$first" ]]
"$runtime_command"
[[ "$(readlink "$roots/$first")" == "/nix/store/$first" ]]
[[ -x "$state/store/$first/bin/nix-store" ]]
grep -Fxq "local --verify-path /nix/store/$first" "$NIX_TEST_LOG"
grep -Fq -- "-a --no-preserve=ownership -- $payload/store/$first " "$TEST_CP_LOG"

# The post-install audit must inspect precisely the roots delivered by the kit.
source scripts/dakota/provision-nix.sh
owner_payload="$test_root/owner-payload"
owner_data="$test_root/owner-data"
mkdir -p "$owner_payload/store/$first" "$owner_data/store/$first" "$owner_data/store/$second"
find() {
	[[ $1 == -P && $2 == "$owner_data/store/$first" && $3 == '(' ]] || return 1
	if [[ ${TEST_FOREIGN_OWNER:-} == yes ]]; then
		printf '%s\n' "$owner_data/store/$first/bin/nix"
	fi
}
verify_seed_ownership "$owner_payload" "$owner_data"
if (TEST_FOREIGN_OWNER=yes verify_seed_ownership "$owner_payload" "$owner_data") >"$test_root/failure" 2>&1; then
	printf 'Accepted an installed runtime path with a foreign owner\n' >&2
	exit 1
fi
grep -q 'contains non-root-owned files' "$test_root/failure"
unset -f find

# Crash leftovers are removed before systemd opens the persistent socket.
python3 - "$socket" <<'PYTEST'
import socket
import sys

with socket.socket(socket.AF_UNIX) as listener:
    listener.bind(sys.argv[1])
PYTEST
cp "$NIX_TEST_LOG" "$test_root/first.log"
"$runtime_command"
[[ ! -e "$socket" ]]
cmp "$NIX_TEST_LOG" "$test_root/first.log"

# Runtime upgrades retain each deployment's GC root and existing store paths.
rm -rf "$payload/store/$first"
make_payload "$second"
"$runtime_command"
[[ "$(readlink "$roots/$first")" == "/nix/store/$first" ]]
[[ "$(readlink "$roots/$second")" == "/nix/store/$second" ]]
[[ -x "$state/store/$first/bin/nix-store" ]]

# The store rejects a provider change and leaves unexpected socket paths alone.
printf 'community\n' > "$payload/provider"
expect_failure "$runtime_command"
printf 'determinate\n' > "$payload/provider"
printf 'unrelated\n' > "$socket"
expect_failure "$runtime_command"
[[ $(< "$socket") == unrelated ]]
