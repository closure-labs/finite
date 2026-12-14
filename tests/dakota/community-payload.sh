#!/usr/bin/env bash
# Exercise both packaging paths offline without a Nix installation or privileges.
set -euo pipefail
umask 022
cd "$(dirname -- "${BASH_SOURCE[0]}")/../.."
work=$(mktemp -d)
trap 'chmod -R u+w "$work"; rm -rf -- "$work"' EXIT
pin=sources/dakota-community-nix.json
runtime=$(jq -er .runtime "$pin")
version=$(jq -er .version "$pin")
stage=$work/scripts/dakota/community-payload.sh
trial=$work/scripts/dakota/community-installer-trial.sh
mkdir -p "$work/scripts/dakota" "$work/sources" "$work/bin"
cp scripts/dakota/community-{payload,installer-trial}.sh scripts/dakota/provision-nix.sh "$work/scripts/dakota/"
bash -n "$trial"
digest() { sha256sum <"$1" | cut -d' ' -f1; }
[[ $(digest patches/nix/community-completed-resume-416.patch) == "$(jq -er .nativeBackport.patchSha256 "$pin")" ]]
[[ $(digest patches/nix/community-required-userns.patch) == "$(jq -er .ukiUserNamespace.patchSha256 "$pin")" ]]

# The offline payload contains the patched runtime and store library. Only
# the clean installer VM should perform an HTTP download.
payload=$work/payload
fixture=$payload/nix-runtime
library=/nix/store/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-nix-store-$version
bin=$fixture/store/${runtime##*/}/bin
lib=$fixture/store/${library##*/}/lib/libnixstore.so
mkdir -p "$bin" "${lib%/*}"
printf 'Nix fixture\n' >"$bin/nix"
printf 'Patched library\n' >"$lib"
chmod +x "$bin/nix"
for tool in nix-daemon nix-store nix-prefetch-url; do ln -s nix "$bin/$tool"; done
printf '%s\n' "$runtime" "$library" >"$fixture/registration"
printf 'installer fixture\n' >"$work/installer"
jq --arg installer "$(digest "$work/installer")" '.installer.sha256 = $installer' "$pin" >"$work/$pin"
cp "$work/$pin" "$payload/community-nix.json"
jq --arg binary "$(digest "$bin/nix")" --arg library "$library/lib/libnixstore.so" --arg hash "$(digest "$lib")" '
	{schema, runtime, binarySha256:$binary, library:$library, librarySha256:$hash,
	 sourceRevision:.nativeBackport.revision, patchSha256:.nativeBackport.patchSha256,
	 patchedSourceSha256:.nativeBackport.patchedSourceSha256}
' "$pin" >"$fixture/runtime.json"
printf '#!%s\n' "$(type -P bash)" >"$work/bin/curl"
cat >>"$work/bin/curl" <<'STUB'
set -eu
while [[ $1 != --output ]]; do shift; done
[[ $3 == https://releases.nixos.org/nix/nix-*/nix-installer-x86_64-linux ]]
touch "$FIXTURE/download"
cp "$FIXTURE/installer" "$2"
STUB
chmod +x "$work/bin/curl"
export PATH="$work/bin:$PATH" FIXTURE=$work
umask 077
kit=$work/kit
mkdir -p "$kit/usr/lib/finite/dakota-nix/payload" "$work/trial" "$work/reject"
bash "$stage" "$kit" "$payload"
seed=$kit/usr/lib/finite/dakota-nix/payload-community
cmp "$work/$pin" "$kit/community-nix.json"
cmp "$fixture/registration" "$seed/registration"
cmp "$lib" "$seed/store/${library##*/}/lib/libnixstore.so"
[[ $(<"$seed/provider") == community && $(<"$seed/runtime") == "$runtime" ]]
installed=$seed/store/${runtime##*/}/bin/nix
[[ -x $installed && $installed -ef $installed-store && $installed -ef $installed-daemon ]]
[[ ! -e $work/download && ! -e $kit/nix-installer ]]
jq -e --slurpfile receipt "$fixture/runtime.json" --arg version "$version" '
	. == ($receipt[0] + {provider:"community", version:$version})
' "$seed/runtime.json" >/dev/null
bash "$stage" "$work/trial" --installer-only
cmp "$work/installer" "$work/trial/nix-installer"
cmp "$trial" "$work/trial/community-installer-trial.sh"
[[ ! -e $work/trial/usr && -x $work/trial/nix-installer && -f $work/download ]]

reject() {
	if bash "$stage" "$@" >"$work/failure" 2>&1; then
		printf 'Unexpected success staging %s\n' "$*" >&2
		exit 1
	fi
	[[ -z $(find "$work/reject" -mindepth 1 -print -quit) ]]
}
reject "$kit" "$payload"
reject "$work/reject"
reject "$work/reject" --unknown
printf 'invalid\n' >>"$work/installer"
reject "$work/reject" --installer-only
printf '%s\n' "$runtime" >"$fixture/registration"
reject "$work/reject" "$payload"
printf '%s\n' "$library" >>"$fixture/registration"
printf 'invalid\n' >>"$lib"
reject "$work/reject" "$payload"
grep -Fq 'patched Nix store library' "$work/failure"
cp "$seed/store/${library##*/}/lib/libnixstore.so" "$lib"
printf 'invalid\n' >>"$bin/nix"
reject "$work/reject" "$payload"
grep -Fq 'Nix executable' "$work/failure"
