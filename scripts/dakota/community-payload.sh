#!/usr/bin/env bash
# Stage the community closure for Finite, or the standalone installer for its own VM.
set -euo pipefail
umask 022
if [[ $# != 1 && ( $# != 2 || ${2:-} != --installer-only ) ]]; then
	printf 'Usage: %s KIT [--installer-only]\n' "$0" >&2
	exit 2
fi
kit=$(realpath -e -- "$1")
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
pin=$root/sources/dakota-community-nix.json
target=$kit/usr/lib/finite/dakota-nix/payload-community
[[ -d $kit && ! -e $kit/community-nix.json && ! -L $kit/community-nix.json ]]
[[ ! -e $target && ! -L $target ]]
version=$(jq -er '.version | select(test("^[0-9]+\\.[0-9]+\\.[0-9]+$"))' "$pin")
name=nix-$version-x86_64-linux
jq -e --arg name "$name" '
	.schema == 1 and .architecture == "x86_64-linux" and
	("https://releases.nixos.org/nix/nix-" + .version + "/") as $base |
	.tarball.url == ($base + $name + ".tar.xz") and
	.installer.url == ($base + "nix-installer-x86_64-linux") and
	([.tarball.sha256, .installer.sha256, .binarySha256] |
		all(.[]; type == "string" and test("^[0-9a-f]{64}$"))) and
	.version as $version | ([.runtime, .installer.runtime] |
		all(.[]; test("^/nix/store/[0-9a-z]{32}-nix-[0-9.]+$") and endswith("-nix-" + $version)))
' "$pin" >/dev/null

work=$(mktemp -d "$kit/.community.XXXXXXXX")
cleanup() {
	find "$work" -type d -exec chmod u+w -- {} +
	rm -rf -- "$work"
}
trap cleanup EXIT
fetch() {
	local url hash
	url=$(jq -er --arg source "$1" '.[$source].url' "$pin")
	hash=$(jq -er --arg source "$1" '.[$source].sha256' "$pin")
	curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' \
		--retry 3 --max-time 180 --output "$work/$1" "$url"
	printf '%s  %s\n' "$hash" "$work/$1" | sha256sum --check >&2
}

if [[ ${2:-} == --installer-only ]]; then
	# The Rust installer embeds a different build of the same Nix release.
	[[ -z $(find "$kit" -mindepth 1 -maxdepth 1 ! -path "$work" -print -quit) ]]
	fetch installer
	install -m 0555 -- "$work/installer" "$kit/nix-installer"
	install -m 0444 -- "$root/scripts/dakota/community-installer-trial.sh" "$kit/"
else
	fetch tarball
	tar --extract --xz --no-same-owner --same-permissions --file "$work/tarball" \
		--directory "$work" "$name/store" "$name/.reginfo"
	seed=$work/$name
	runtime=$(jq -er .runtime "$pin")
	bin=$seed/store/${runtime##*/}/bin
	grep -Fxq -- "$runtime" "$seed/.reginfo"
	for tool in nix nix-store nix-daemon; do
		[[ -x $bin/$tool && $bin/$tool -ef $bin/nix ]]
	done
	printf '%s  %s\n' "$(jq -er .binarySha256 "$pin")" "$bin/nix" | sha256sum --check >&2
	# Mirror the release installer's canonical modes and timestamps before --load-db.
	find "$seed/store" -depth -exec touch -hmd '@1' {} +
	find "$seed/store" -mindepth 1 ! -type l -exec chmod a-w -- {} +
	mv -- "$seed/.reginfo" "$seed/registration"
	printf 'community\n' >"$seed/provider"
	printf '%s\n' "$runtime" >"$seed/runtime"
	jq '{schema, provider: "community", version, runtime, binarySha256,
		tarballSha256: .tarball.sha256}' "$pin" >"$seed/runtime.json"
	mkdir -p -- "${target%/*}"
	mv -T -- "$seed" "$target"
fi
install -m 0444 -- "$pin" "$kit/community-nix.json"
