#!/usr/bin/env bash
# Stage the patched offline closure, or the original installer for a separate VM.
set -euo pipefail
umask 022
if [[ $# != 2 ]]; then
	printf 'Usage: %s KIT PAYLOAD|--installer-only\n' "$0" >&2
	exit 2
fi
kit=$(realpath -e -- "$1")
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
pin=$root/sources/dakota-community-nix.json
target=$kit/usr/lib/finite/dakota-nix/payload-community
[[ -d $kit && ! -e $kit/community-nix.json && ! -L $kit/community-nix.json ]]
[[ ! -e $target && ! -L $target ]]
version=$(jq -er '.version | select(test("^[0-9]+\\.[0-9]+\\.[0-9]+$"))' "$pin")
jq -e '
	.schema == 1 and .architecture == "x86_64-linux" and
	.installer.url == ("https://releases.nixos.org/nix/nix-" + .version + "/nix-installer-x86_64-linux") and
	(.installer.sha256 | test("^[0-9a-f]{64}$")) and
	.runtime != .installer.runtime and
	(.version as $version | [.runtime, .installer.runtime] |
		all(.[]; test("^/nix/store/[0-9a-z]{32}-nix-[0-9.]+$") and endswith("-nix-" + $version)))
' "$pin" >/dev/null

work=$(mktemp -d "$kit/.community.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
if [[ $2 == --installer-only ]]; then
	[[ -z $(find "$kit" -mindepth 1 -maxdepth 1 ! -path "$work" -print -quit) ]]
	curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' \
		--retry 3 --max-time 180 --output "$work/installer" "$(jq -er .installer.url "$pin")"
	printf '%s  %s\n' "$(jq -er .installer.sha256 "$pin")" "$work/installer" | sha256sum --check >&2
	install -m 0555 -- "$work/installer" "$kit/nix-installer"
	install -m 0444 -- "$root/scripts/dakota/community-installer-trial.sh" "$kit/"
else
	# Reuse the installation checks before distributing the payload.
	# shellcheck source=scripts/dakota/provision-nix.sh
	source "$root/scripts/dakota/provision-nix.sh"
	cmp -- "$pin" "$2/community-nix.json"
	seed=$2/nix-runtime
	runtime=$(jq -er .runtime "$pin")
	jq --arg version "$version" '. + {provider:"community", version:$version}' \
		"$seed/runtime.json" >"$work/runtime.json"
	verify_runtime_receipt community "$runtime" "$pin" "$work/runtime.json"
	verify_runtime_files "$seed/store" "$work/runtime.json"
	grep -Fxq -- "$runtime" "$seed/registration"
	grep -Fxq -- "$(jq -er '.library | split("/lib/")[0]' "$work/runtime.json")" "$seed/registration"
	mkdir -p -- "$target"
	cp -a -- "$seed/store" "$target/store"
	install -m 0444 -- "$seed/registration" "$target/registration"
	install -m 0444 -- "$work/runtime.json" "$target/runtime.json"
	printf 'community\n' >"$target/provider"
	printf '%s\n' "$runtime" >"$target/runtime"
fi
install -m 0444 -- "$pin" "$kit/community-nix.json"
