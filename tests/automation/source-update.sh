#!/usr/bin/env bash
set -euo pipefail

test_root=$(mktemp -d)
trap 'rm -rf "$test_root"' EXIT
mkdir -p "$test_root/sources"
# Start from a retired switch so the routine update path is exercised first;
# the coupled (switch set) behaviour is restored and tested below.
jq -e '.nativeBackport | type == "object" or type == "null"' sources/determinate-nix.json >/dev/null
jq '.nativeBackport = null' sources/determinate-nix.json >"$test_root/sources/determinate-nix.json"
touch "$test_root/flake.nix"
export FINITE_SOURCE_ROOT=$test_root
export GITHUB_ACTIONS=true GH_TOKEN=fixture
export MOCK_VERSION=9.9.9
export MOCK_MODE=valid

python3() {
	if [[ "$*" == *api.github.com* ]]; then
		[[ "$MOCK_MODE" != network ]] || return 1
		if [[ "$MOCK_MODE" == malformed ]]; then
			printf '{}'
			return
		fi
		jq -n --arg version "$MOCK_VERSION" '{draft:false, prerelease:false, tag_name:("v" + $version), assets:[{name:"nix-installer-x86_64-linux", browser_download_url:("https://github.com/DeterminateSystems/nix-installer/releases/download/v" + $version + "/nix-installer-x86_64-linux"), digest:("sha256:" + ("a" * 64))}]}'
	else
		[[ "$MOCK_MODE" != download ]] || return 1
		if [[ "$MOCK_MODE" == empty ]]; then
			: >"$3"
		else
			printf 'policy fixture\n' >"$3"
		fi
	fi
}
export -f python3

for mode in missing-token malformed network download empty; do
	export MOCK_MODE=$mode
	before=$(sha256sum "$test_root/sources/determinate-nix.json")
	if [[ "$mode" == missing-token ]]; then
		if GH_TOKEN='' GITHUB_TOKEN='' finite-source-update determinate-nix "$test_root/output"; then exit 1; fi
	else
		if finite-source-update determinate-nix "$test_root/output"; then exit 1; fi
	fi
	[[ "$(sha256sum "$test_root/sources/determinate-nix.json")" == "$before" ]]
	[[ ! -e "$test_root/output" ]]
done
export MOCK_MODE=valid
finite-source-update determinate-nix "$test_root/output"
grep -qFx 'changed=true' "$test_root/output"
: >"$test_root/output"
finite-source-update determinate-nix "$test_root/output"
grep -qFx 'changed=false' "$test_root/output"

# While the pin's nativeBackport switch is set, a newer installer cannot
# silently replace the pinned native-runtime baseline.
coupled=$(jq '.nativeBackport = {patchSha256: ("b" * 64), revision: ("c" * 40)}' "$test_root/sources/determinate-nix.json")
printf '%s\n' "$coupled" >"$test_root/sources/determinate-nix.json"
rm "$test_root/output"
before=$(sha256sum "$test_root/sources/determinate-nix.json")
export MOCK_VERSION=9.9.10
if finite-source-update determinate-nix "$test_root/output" 2>"$test_root/error"; then
	exit 1
else
	status=$?
fi
[[ "$status" == 5 ]]
grep -qF 'requires a coordinated native runtime update' "$test_root/error"
[[ "$(sha256sum "$test_root/sources/determinate-nix.json")" == "$before" ]]
[[ ! -e "$test_root/output" ]]
# The same version remains idempotent while the backport is present.
export MOCK_VERSION=9.9.9
finite-source-update determinate-nix "$test_root/output"
grep -qFx 'changed=false' "$test_root/output"
# The watcher's proven release retires the switch and bumps the installer in
# one change, but only when it is exactly the latest installer release.
rm "$test_root/output"
before=$(sha256sum "$test_root/sources/determinate-nix.json")
export MOCK_VERSION=9.9.11
if FINITE_RETIRE_NATIVE_BACKPORT=9.9.10 finite-source-update determinate-nix "$test_root/output" 2>"$test_root/error"; then
	exit 1
else
	status=$?
fi
[[ "$status" == 6 ]]
grep -qF 'not retiring the native Nix backport' "$test_root/error"
[[ "$(sha256sum "$test_root/sources/determinate-nix.json")" == "$before" ]]
[[ ! -e "$test_root/output" ]]
cp "$test_root/sources/determinate-nix.json" "$test_root/coupled.json"
FINITE_RETIRE_NATIVE_BACKPORT=9.9.11 finite-source-update determinate-nix "$test_root/output"
grep -qFx 'changed=true' "$test_root/output"
jq -e '.version == "9.9.11" and has("nativeBackport") and .nativeBackport == null and
	(.installer.url | endswith("/v9.9.11/nix-installer-x86_64-linux"))' \
	"$test_root/sources/determinate-nix.json" >/dev/null
# Nothing but the switch and the release fields differs from the coupled pin.
diff <(jq 'del(.nativeBackport, .version, .installer, .selinuxPolicy, .selinuxFileContexts)' "$test_root/coupled.json") \
	<(jq 'del(.nativeBackport, .version, .installer, .selinuxPolicy, .selinuxFileContexts)' "$test_root/sources/determinate-nix.json")
# A retired pin cannot be retired again.
rm "$test_root/output"
if FINITE_RETIRE_NATIVE_BACKPORT=9.9.11 finite-source-update determinate-nix "$test_root/output"; then exit 1; fi
[[ ! -e "$test_root/output" ]]
cp "$test_root/coupled.json" "$test_root/sources/determinate-nix.json"
export MOCK_VERSION=9.9.9
: >"$test_root/output"
# Retiring the switch permits updates again, even while the backport files
# still exist, and an update never turns the switch back on.
mkdir -p "$test_root/lib"
touch "$test_root/lib/native-nix-backport.nix"
retired=$(jq '.nativeBackport = null' "$test_root/sources/determinate-nix.json")
printf '%s\n' "$retired" >"$test_root/sources/determinate-nix.json"
rm "$test_root/output"
export MOCK_VERSION=9.9.10
finite-source-update determinate-nix "$test_root/output"
grep -qFx 'changed=true' "$test_root/output"
jq -e '.version == "9.9.10" and has("nativeBackport") and .nativeBackport == null' \
	"$test_root/sources/determinate-nix.json" >/dev/null
# A pin without the switch is rejected instead of being read as retired.
missing=$(jq 'del(.nativeBackport)' "$test_root/sources/determinate-nix.json")
printf '%s\n' "$missing" >"$test_root/sources/determinate-nix.json"
rm "$test_root/output"
if finite-source-update determinate-nix "$test_root/output"; then exit 1; fi
[[ ! -e "$test_root/output" ]]
