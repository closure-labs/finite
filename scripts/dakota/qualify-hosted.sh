#!/usr/bin/env bash
set -euo pipefail
trap 'printf "Dakota qualification stopped at line %s (%s)\n" "$LINENO" "$BASH_COMMAND" >&2' ERR
[[ ${GITHUB_ACTIONS:-} == true && ${GITHUB_REPOSITORY:-} == closure-labs/finite ]]
[[ ${GITHUB_REF:-} == refs/heads/qualification/dakota && $(git rev-parse HEAD) == "$GITHUB_SHA" ]]

# Detect a retired bootstrap manifest before building the Nix payload or sealing.
bootstrap=$(sed -n 's/^ARG BASE_IMAGE=//p' scripts/vm-composefs/Containerfile)
[[ $bootstrap =~ ^quay\.io/fedora/fedora-bootc@sha256:[0-9a-f]{64}$ ]]
skopeo inspect --raw "docker://$bootstrap" > /dev/null

umask 077
work=$(mktemp -d "$RUNNER_TEMP/finite-dakota.XXXXXXXX")
trap 'rm -rf --one-file-system -- "$work"' EXIT
evidence="$RUNNER_TEMP/finite-dakota-evidence"
mkdir "$evidence"

nix_args=(--no-link --print-out-paths --max-jobs 1 --cores 2)
payload=$(nix build "${nix_args[@]}" --impure --no-update-lock-file --no-write-lock-file --file lib/ci-payload.nix payload)

home_flags=(--storage-only)
fixture_flags=()
qualification_flags=()
home_tools="$work/no-home-tools"
mkdir -p "$home_tools/store"
scope=storage
if jq -e '.foundations | has("bluefin-gnomeos")' "$payload/home-profile-catalog.json" >/dev/null; then
	home_tools=$(nix build "${nix_args[@]}" --impure --no-update-lock-file --no-write-lock-file --file scripts/dakota/home-tools.nix)
	home_flags=(--home-tools "$home_tools")
	fixture_flags=(--home)
	qualification_flags=(--home "$payload/foundation-source.json")
	scope=preview
fi
jq -n --arg scope "$scope" --arg revision "$GITHUB_SHA" \
	--slurpfile foundation "$payload/foundation-source.json" \
	'{schema: 1, scope: $scope, sourceRevision: $revision, foundation: $foundation[0]}' >"$evidence/inputs.json"
samples=$(bash scripts/dakota/qualify-cache-samples.sh "$payload" "$home_tools")
mapfile -t cache_paths <<<"$samples"
[[ ${#cache_paths[@]} == 2 ]]
printf 'Selected signed Dakota cache samples: %s\n' "${cache_paths[@]}"
bash scripts/dakota/qualify-prepare.sh "$work/overlay" "${cache_paths[@]}" "${fixture_flags[@]}"

bash scripts/dakota/build.sh --home-payload "$payload" "${home_flags[@]}" \
	--qualification-overlay "$work/overlay" --output "$work/raw.oci.tar"
tools=$(nix build "${nix_args[@]}" --file lib/ci-tools.nix native-boot-tools)
importer=$(nix build "${nix_args[@]}" --file lib/ci-tools.nix native-bootc)
filesystem_tools=$(nix build "${nix_args[@]}" --file lib/ci-tools.nix dakota-filesystem-tools)
export PATH="$filesystem_tools/bin:$importer/bin:$PATH"
openssl req -new -newkey rsa:3072 -nodes -x509 -sha256 -days 7 \
	-subj '/CN=Finite Dakota hosted qualification/' -keyout "$work/vm.key" -out "$work/vm.pem" \
	2>"$work/keygen.log"
importer_sha=$(sha256sum "$importer/bin/bootc" | cut -d' ' -f1)
bash scripts/dakota/seal.sh --source "$work/raw.oci.tar" --output "$work/sealed.oci.tar" \
	--work "$work/seal" --tools "$tools" --certificate "$work/vm.pem" --key "$work/vm.key" \
	--validation-importer-sha256 "$importer_sha"
cp -- "$work/seal/integrity.json" "$evidence/"
rm -- "$work/raw.oci.tar"
python3 scripts/dakota/qualify.py --archive "$work/sealed.oci.tar" \
	--integrity "$evidence/integrity.json" --certificate "$work/vm.pem" --key "$work/vm.key" \
	--state "$work/vm" --evidence "$evidence/vm" "${qualification_flags[@]}"
