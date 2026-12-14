#!/usr/bin/env bash
# Exercise both packaging paths offline without a Nix installation or privileges.
set -euo pipefail
umask 022
cd "$(dirname -- "${BASH_SOURCE[0]}")/../.."
work=$(mktemp -d)
cleanup() {
	find "$work" -type d -exec chmod u+w -- {} +
	rm -rf -- "$work"
}
trap cleanup EXIT
pin=sources/dakota-community-nix.json
runtime=$(jq -er .runtime "$pin")
version=$(jq -er .version "$pin")
name=nix-$version-x86_64-linux
stage=$work/scripts/dakota/community-payload.sh
trial=$work/scripts/dakota/community-installer-trial.sh
mkdir -p "$work/scripts/dakota" "$work/sources" "$work/bin"
cp scripts/dakota/community-{payload,installer-trial}.sh "$work/scripts/dakota/"
bash -n "$trial"

# Use the reviewed layout and substitute only the fixture digests.
bin=$work/$name/store/${runtime##*/}/bin
mkdir -p "$bin"
printf 'Nix fixture\n' >"$bin/nix"
chmod +x "$bin/nix"
ln -s nix "$bin/nix-daemon"
ln -s nix "$bin/nix-store"
printf '%s\n' "$runtime" >"$work/$name/.reginfo"
tar -C "$work" -cJf "$work/tarball" "$name"
printf 'installer fixture\n' >"$work/installer"
digest() { sha256sum <"$1" | cut -d' ' -f1; }
jq --arg tarball "$(digest "$work/tarball")" --arg binary "$(digest "$bin/nix")" \
	--arg installer "$(digest "$work/installer")" \
	'.tarball.sha256 = $tarball | .binarySha256 = $binary | .installer.sha256 = $installer' \
	"$pin" >"$work/$pin"
printf '#!%s\n' "$(type -P bash)" >"$work/bin/curl"
cat >>"$work/bin/curl" <<'STUB'
set -eu
while [[ $1 != --output ]]; do shift; done
case $3 in
	https://releases.nixos.org/nix/nix-*/nix-installer-x86_64-linux) source=installer ;;
	https://releases.nixos.org/nix/nix-*/nix-*-x86_64-linux.tar.xz) source=tarball ;;
	*) exit 1 ;;
esac
cp "$FIXTURE/$source" "$2"
STUB
chmod +x "$work/bin/curl"
export PATH="$work/bin:$PATH" FIXTURE=$work
umask 077
kit=$work/kit
mkdir -p "$kit/usr/lib/finite/dakota-nix/payload" "$work/trial" "$work/reject"
bash "$stage" "$kit"
seed=$kit/usr/lib/finite/dakota-nix/payload-community
cmp "$work/$pin" "$kit/community-nix.json"
cmp "$work/$name/.reginfo" "$seed/registration"
[[ $(<"$seed/provider") == community && $(<"$seed/runtime") == "$runtime" ]]
installed=$seed/store/${runtime##*/}/bin/nix
[[ -x $installed && $installed -ef $installed-store && $installed -ef $installed-daemon ]]
[[ $(stat -c '%a:%Y' "$installed") == 555:1 && ! -e $kit/nix-installer ]]
jq -e --slurpfile pin "$work/$pin" '
	. == ($pin[0] | {schema, version, runtime, binarySha256,
		provider:"community", tarballSha256:.tarball.sha256})
' "$seed/runtime.json" >/dev/null
bash "$stage" "$work/trial" --installer-only
cmp "$work/installer" "$work/trial/nix-installer"
cmp "$trial" "$work/trial/community-installer-trial.sh"
[[ ! -e $work/trial/usr && -x $work/trial/nix-installer ]]

reject() {
	if bash "$stage" "$@" >"$work/failure" 2>&1; then
		printf 'Unexpected success staging %s\n' "$*" >&2
		exit 1
	fi
	[[ -z $(find "$work/reject" -mindepth 1 -print -quit) ]]
}
reject "$kit"
reject "$work/reject" --unknown
printf 'invalid\n' >>"$work/tarball"
reject "$work/reject"
printf 'invalid\n' >>"$work/installer"
reject "$work/reject" --installer-only
# A valid archive with a foreign binary must fail its independent executable check.
printf 'invalid\n' >>"$bin/nix"
tar -C "$work" -cJf "$work/tarball" "$name"
jq --arg hash "$(digest "$work/tarball")" '.tarball.sha256 = $hash' "$work/$pin" >"$work/new-pin"
mv "$work/new-pin" "$work/$pin"
reject "$work/reject"
grep -Fq '/bin/nix: FAILED' "$work/failure"
