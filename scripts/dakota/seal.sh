#!/usr/bin/env bash
set -euo pipefail

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
source= output= work= tools= certificate= key= importer_sha=
while (($#)); do
	case "$1" in
	--source) source=${2:?} ;;
	--output) output=${2:?} ;;
	--work) work=${2:?} ;;
	--tools) tools=${2:?} ;;
	--certificate) certificate=${2:?} ;;
	--key) key=${2:?} ;;
	--validation-importer-sha256) importer_sha=${2:?} ;;
	*) echo "Unexpected signing argument: $1" >&2; exit 2 ;;
	esac
	shift 2
done

: "${source:?}" "${output:?}" "${work:?}" "${tools:?}" "${certificate:?}" "${key:?}"
[[ -z ${FINITE_BOOT_SIGNING_KEY:-} ]] || {
	echo 'Dakota preview sealing accepts disposable credentials only.' >&2
	exit 1
}
arguments=(--source "$source" --output "$output" --work "$work" --tools "$tools"
	--profile finite-gnomeos --revision "$(git -C "$root" rev-parse HEAD)" --epoch "$(date +%s)"
	--validation-only --validation-certificate "$certificate" --validation-key "$key")
if [[ -n $importer_sha ]]; then arguments+=(--validation-importer-sha256 "$importer_sha"); fi
exec python3 "$root/scripts/bluebuild/seal-native.py" "${arguments[@]}"
