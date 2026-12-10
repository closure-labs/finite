#!/usr/bin/env bash
set -euo pipefail

if (( $# > 1 )) || [[ ${1:-} != '' && ${1:-} != --noexec-payload ]]; then
	printf 'usage: %s [--noexec-payload]\n' "$0" >&2
	exit 2
fi

cd "$(dirname "${BASH_SOURCE[0]}")/../.."
overlay="$PWD/files/dakota/common"
state_command="$overlay/usr/libexec/finite/dakota-nix-state"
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
export TEST_INSTALL="$(command -v install)"
export TEST_CP="$(command -v cp)"
export TEST_CP_LOG="$test_root/cp.log"
if [[ ${1:-} == --noexec-payload ]]; then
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
first=11111111111111111111111111111111-nix-2.36.0
second=22222222222222222222222222222222-nix-2.36.1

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
	for tool in nix-env nix-build; do
		ln -s nix "$payload/store/$name/bin/$tool"
	done
}

expect_failure() {
	if "$@" >"$test_root/failure" 2>&1; then
		printf 'Unexpected success from %s\n' "$*" >&2
		exit 1
	fi
}

# Exercise the actual guest predicates without EFI, bootc, or a VM.
source scripts/dakota/qualify-guest.sh
digest=$(printf 'a%.0s' {1..128})
boot_arg="composefs.digest=v1-sha512-12:$digest"
composefs=$(jq -cn --arg digest "$digest" '
	{bootloader:"systemd",bootType:"Bls",missingVerityAllowed:false,verity:$digest}')
boot_status() {
	jq -cn --argjson composefs "$1" '{status:{booted:{composefs:$composefs}}}'
}
status=$(boot_status "$composefs")
type1_boot_evidence "$status" "rw quiet $boot_arg" | jq -e --arg digest "$digest" '
	. == {bootloader:"systemd",bootType:"Bls",missingVerityAllowed:false,rootVerity:$digest}' >/dev/null
for invalid in '.bootType = "Uki"' '.bootType = "bls"' '.bootloader = "grub"' \
	'.missingVerityAllowed = true' 'del(.missingVerityAllowed)' '.verity = "unverified"'; do
	expect_failure type1_boot_evidence "$(boot_status "$(jq -c "$invalid" <<< "$composefs")")" "$boot_arg"
done
expect_failure type1_boot_evidence "$status" rw
expect_failure type1_boot_evidence "$status" "rw $boot_arg $boot_arg"
expect_failure type1_boot_evidence "$status" "rw ${boot_arg/:/:?}"

secure_boot="$test_root/SecureBoot"
lockdown="$test_root/lockdown"
printf '\007\000\000\000\001' > "$secure_boot"
printf 'none [integrity] confidentiality\n' > "$lockdown"
check_secure_boot "$secure_boot" "$lockdown"
printf '[none] integrity confidentiality\n' > "$lockdown"
expect_failure check_secure_boot "$secure_boot" "$lockdown"
printf 'none [integrity] confidentiality\n' > "$lockdown"
printf '\007\000\000\000\000' > "$secure_boot"
journalctl() { printf '%s\n' 'Secure boot enabled'; }
expect_failure check_secure_boot "$secure_boot" "$lockdown"
check_secure_boot "$test_root/unavailable" "$lockdown"
unset -f journalctl

printf 'community\n' >"$payload/provider"
make_payload "$first"
if [[ $payload_mounted == true ]]; then
	[[ -r "$payload/store/$first/bin/nix" && ! -x "$payload/store/$first/bin/nix" ]]
fi
"$state_command"
cmp "$payload/provider" "$state/.finite-provider"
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
"$state_command"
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

# Updating desktop tools without updating Nix still needs registration and a
# GC root. Older bootc deployments can retain their previously seeded tools.
tools=33333333333333333333333333333333-finite-dakota-home-tools
mkdir "$payload/store/$tools"
printf '/nix/store/%s\n' "$tools" >"$payload/home-tools-root"
printf 'registration\n' >"$payload/home-tools-registration"
"$runtime_command"
[[ "$(readlink "$roots/$tools")" == "/nix/store/$tools" ]]
[[ "$(readlink "$roots/$second")" == "/nix/store/$second" ]]

# Home Manager adds the directory of the resolved nix-env to its activation PATH.
[[ $(dirname "$(readlink -m "$overlay/usr/bin/nix-env")") == "$overlay/usr/bin" ]]
for tool in nix nix-env nix-build nix-store; do
	env -u NIX_REMOTE "$overlay/usr/bin/$tool" --version
done
[[ "$(tail -n 4 "$NIX_TEST_LOG" | sort -u)" == "daemon --version" ]]
NIX_REMOTE=local "$overlay/usr/bin/nix" --version
[[ "$(tail -n 1 "$NIX_TEST_LOG")" == "local --version" ]]

# Decline conversion between provider stores and never delete arbitrary files.
printf 'determinate\n' >"$payload/provider"
expect_failure "$state_command"
[[ "$(cat "$state/.finite-provider")" == community ]]
printf 'community\n' >"$payload/provider"
printf 'unrelated\n' >"$socket"
expect_failure "$runtime_command"
[[ "$(cat "$socket")" == unrelated ]]
rm "$socket"
mv "$state/var/nix/db/db.sqlite" "$test_root/db.sqlite"
expect_failure "$runtime_command"
grep -q 'Missing Nix store database' "$test_root/failure"

# Unit verification uses the host units plus the same overlay paths the image
# assembles, with executables available beneath an isolated root.
if command -v systemd-analyze >/dev/null; then
	for provider in community determinate; do
		system_root="$test_root/system-$provider"
		mkdir -p "$system_root/etc" "$system_root/usr/bin" "$system_root/usr/lib/systemd/system"
		cp /etc/os-release "$system_root/etc/os-release"
		system_units=/usr/lib/systemd/system
		for unit in sysinit.target basic.target local-fs.target local-fs-pre.target sockets.target shutdown.target umount.target multi-user.target systemd-sysusers.service; do
			cp -L "$system_units/$unit" "$system_root/usr/lib/systemd/system/$unit"
		done
		cp -a "$overlay/." "$system_root/"
		cp -a "$PWD/files/dakota/$provider/." "$system_root/"
		touch "$system_root/usr/bin/systemd-sysusers"
		chmod 0755 "$system_root/usr/bin/systemd-sysusers"
		units=(nix-daemon.socket nix-daemon.service nix.mount finite-dakota-nix-runtime.service finite-dakota-nix-state.service)
		if [[ "$provider" == determinate ]]; then units+=(determinate-nixd.socket); fi
		systemd-analyze --root="$system_root" verify "${units[@]}"
	done
fi
