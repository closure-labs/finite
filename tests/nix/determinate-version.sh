#!/usr/bin/env bash
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
checker="${repo_root}/files/system/usr/libexec/finite/require-determinate-nix-version"
test_root="$(mktemp -d)"
trap 'rm -rf -- "${test_root}"' EXIT
nix_stub="${test_root}/nix"

{
	printf '#!%s\n' "$(type -P bash)"
	# The generated stub expands this variable when the test invokes it.
	# shellcheck disable=SC2016
	printf '%s\n' 'printf "%s\n" "${FINITE_TEST_NIX_VERSION:?}"'
} >"${nix_stub}"
chmod 0755 "${nix_stub}"

for pin in determinate-nix dakota-determinate-successor; do
	source_pin="${repo_root}/sources/${pin}.json"
	minimum="$(jq -er .minimumRuntimeVersion "${source_pin}")"
	version="$(jq -er .version "${source_pin}")"
	printf '%s\n' 3.25.0 "${minimum}" "${version}" | sort --version-sort --check=silent
	FINITE_TEST_NIX_VERSION="nix (Determinate Nix ${version}) 2.35.6" \
		bash "${checker}" "${minimum}" "${nix_stub}" >/dev/null
done

FINITE_TEST_NIX_VERSION='nix (Determinate Nix 3.25.1) 2.35.6' \
	bash "${checker}" 3.25.0 "${nix_stub}" >/dev/null

if FINITE_TEST_NIX_VERSION='nix (Determinate Nix 3.24.5) 2.35.6' \
	bash "${checker}" 3.25.0 "${nix_stub}" >/dev/null 2>&1; then
	echo 'An outdated Determinate Nix runtime was unexpectedly accepted' >&2
	exit 1
fi

if FINITE_TEST_NIX_VERSION='nix (Nix) 2.34.8' \
	bash "${checker}" 3.25.0 "${nix_stub}" >/dev/null 2>&1; then
	echo 'An upstream Nix runtime was unexpectedly accepted' >&2
	exit 1
fi
