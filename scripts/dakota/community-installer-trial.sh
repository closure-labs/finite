#!/usr/bin/env bash
# Run the unmodified NixOS installer only in the disposable, clean UKI guest.
set -Eeuo pipefail
trap 'printf "Community Nix installer trial failed at line %s\n" "$LINENO" >&2' ERR
[[ $# == 2 && ( $2 == install || $2 == verify ) && $EUID == 0 ]]
[[ $(cat /sys/class/dmi/id/product_name) == 'Finite Dakota UKI Test' ]]
kit=$(realpath -e -- "$1")
pin=$kit/community-nix.json
version=$(jq -er '.version | select(test("^[0-9]+\\.[0-9]+\\.[0-9]+$"))' "$pin")
runtime=$(jq -er '.installer.runtime' "$pin")
[[ $runtime =~ ^/nix/store/[0-9a-z]{32}-nix-[0-9.]+$ && $runtime == *"-nix-$version" ]]
[[ ! -e /var/lib/finite-nix && ! -L /var/lib/finite-nix ]]
[[ -d /nix && ! -L /nix && ! -L /var/home && ! -L /var/home/nix ]]
if [[ $2 == install ]]; then
	# Never ask the OSTree planner to create a top-level directory or adopt a store.
	[[ ! -e /var/home/nix && -z $(find /nix -mindepth 1 -print -quit) ]]
	if mountpoint -q /nix || command -v nix-env || getent passwd nix; then
		printf 'The installer trial requires a fresh Dakota image and unused /var/home/nix.\n' >&2
		exit 1
	fi
	if [[ -e /sys/fs/selinux/enforce ]]; then
		for tool in sestatus semodule restorecon; do command -v "$tool"; done
	fi
	# The read-only QA disk is mounted noexec.
	work=$(mktemp -d /var/tmp/community-installer.XXXXXXXX)
	trap 'rm -rf -- "$work"' EXIT
	install -m 0500 -- "$kit/nix-installer" "$work/nix-installer"
	sha=$(jq -er '.installer.sha256 | select(test("^[0-9a-f]{64}$"))' "$pin")
	printf '%s  %s\n' "$sha" "$work/nix-installer" | sha256sum --check
	"$work/nix-installer" install ostree --no-confirm --enable-flakes \
		--nix-build-user-prefix nixbld- --nix-build-user-count 10
fi

systemctl is-active --quiet nix.mount
systemctl is-active --quiet nix-daemon.socket
mountpoint -q /nix
[[ /var/home/nix -ef /nix && $(stat -c '%u:%g:%a' /var/home/nix) == 0:0:755 ]]
[[ -s /nix/receipt.json && /nix/var/nix/profiles/default/bin/nix -ef $runtime/bin/nix ]]
info=$(setpriv --reuid=nobody --regid="$(id -g nobody)" --clear-groups \
	env HOME=/ "$runtime/bin/nix" store info --store daemon --json)
printf '%s\n' "$info"
jq -e '.url == "daemon" and .trusted == false' <<<"$info" >/dev/null
pid=$(systemctl show --value -p MainPID nix-daemon.service)
[[ $pid =~ ^[1-9][0-9]*$ && /proc/$pid/exe -ef $runtime/bin/nix ]]
printf 'FINITE_COMMUNITY_INSTALLER_%s_OK\n' "${2^^}"
