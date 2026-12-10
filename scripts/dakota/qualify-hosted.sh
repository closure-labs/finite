#!/usr/bin/env bash
set -euo pipefail
trap 'printf "Dakota qualification stopped at line %s (%s)\n" "$LINENO" "$BASH_COMMAND" >&2' ERR
[[ ${GITHUB_ACTIONS:-} == true && ${GITHUB_REPOSITORY:-} == closure-labs/finite ]]
[[ $(git rev-parse HEAD) == "$GITHUB_SHA" ]]
case "${GITHUB_REF:-}:${GITHUB_EVENT_NAME:-}" in
refs/heads/feat/finite-gnome-promotion:push | refs/heads/feat/finite-gnome-promotion:workflow_dispatch | \
refs/heads/feat/finite-gnome-kiri-lite:push | refs/heads/feat/finite-gnome-kiri-lite:workflow_dispatch | \
refs/heads/main:workflow_dispatch) ;;
*) printf 'Finite GNOME qualification requires its same-repository hosted workflow.\n' >&2; exit 2 ;;
esac

umask 077
work=$(mktemp -d "$RUNNER_TEMP/finite-dakota.XXXXXXXX")
trap 'rm -rf --one-file-system -- "$work"' EXIT
evidence="$RUNNER_TEMP/finite-dakota-evidence"
mkdir "$evidence"

scope=${FINITE_DAKOTA_SCOPE:-fresh}
if [[ $GITHUB_REF:$GITHUB_EVENT_NAME == refs/heads/feat/finite-gnome-kiri-lite:push ]]; then
	[[ $scope == kiri ]]
fi
nix_args=(--no-link --print-out-paths --max-jobs 1 --cores 2)
preview_args=(--argstr dakotaRuntime successor)
case "$scope" in
	fresh) payload_args=("${preview_args[@]}"); fixture=(--gnome) ;;
	version-transition) payload_args=(); fixture=(--extended) ;;
	kiri) payload_args=("${preview_args[@]}"); fixture=(--kiri "$work/kiri") ;;
	*) printf 'Unknown Dakota qualification scope: %s\n' "$scope" >&2; exit 2 ;;
esac

# Quay retires old Fedora fixture digests when it publishes the next build.
# Pull the official amd64 bootstrap once and retain its exact bytes locally
# before building the payload.
bootstrap_channel=quay.io/fedora/fedora-bootc:44-x86_64
docker pull --platform linux/amd64 "$bootstrap_channel"
docker image inspect "$bootstrap_channel" | jq -ce --arg channel "$bootstrap_channel" '
  .[0]
  | select(.Os == "linux" and .Architecture == "amd64"
      and .Config.Labels["containers.bootc"] == "1")
  | {channel: $channel, imageId: .Id, version: .Config.Labels["org.opencontainers.image.version"],
     manifests: [.RepoDigests[] | select(test("^quay\\.io/fedora/fedora-bootc@sha256:[0-9a-f]{64}$"))]}
  | select((.imageId | test("^sha256:[0-9a-f]{64}$")) and (.manifests | length == 1)
      and (.version | test("^44\\.[0-9]{8}\\.[0-9]+$")))' >"$evidence/installer-base.json"
bootstrap_id=$(jq -er .imageId "$evidence/installer-base.json")
bootstrap_image=localhost/finite-dakota-bootstrap-base:${bootstrap_id#sha256:}
docker tag "$bootstrap_id" "$bootstrap_image"

payload=$(nix build "${nix_args[@]}" --impure --no-update-lock-file --no-write-lock-file \
	--file lib/ci-payload.nix "${payload_args[@]}" payload)

jq -e '.foundations | has("bluefin-gnomeos")' "$payload/home-profile-catalog.json" >/dev/null
home_tools=$(nix build "${nix_args[@]}" --impure --no-update-lock-file --no-write-lock-file --file scripts/dakota/home-tools.nix)
jq -n --arg revision "$GITHUB_SHA" --arg scope "$scope" \
	--slurpfile foundation "$payload/foundation-source.json" \
	'{schema: 1, scope: $scope, sourceRevision: $revision, foundation: $foundation[0]}' >"$evidence/inputs.json"
if [[ $scope == kiri ]]; then
	busybox=$(nix build "${nix_args[@]}" --file lib/ci-tools.nix dakota-qualification-busybox)
	bash scripts/dakota/qualify-kiri-fixtures.sh "$work/kiri" "$busybox/bin/busybox" >"$evidence/kiri-inputs.json"
	bash scripts/dakota/qualify-prepare.sh "$work/overlay" "${fixture[@]}"
else
	samples=$(bash scripts/dakota/qualify-cache-samples.sh "$payload" "$home_tools")
	mapfile -t cache_paths <<<"$samples"
	[[ ${#cache_paths[@]} == 2 ]]
	printf 'Selected signed Dakota cache samples: %s\n' "${cache_paths[@]}"
	bash scripts/dakota/qualify-prepare.sh "$work/overlay" "${cache_paths[@]}" "${fixture[@]}"
fi

bash scripts/dakota/build.sh --home-payload "$payload" --home-tools "$home_tools" \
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

base_runtime=$(jq -er .runtime "$payload/nix-runtime/runtime.json")
vm_args=(--archive "$work/sealed.oci.tar" --integrity "$evidence/integrity.json"
	--certificate "$work/vm.pem" --key "$work/vm.key" --state "$work/vm" --evidence "$evidence/vm"
	--bootstrap-image "$bootstrap_image" --base-runtime "$base_runtime")
if [[ $scope == kiri ]]; then
	python3 scripts/dakota/qualify.py "${vm_args[@]}" --kiri
	exit 0
fi

pilot_payload=$payload
update_flags=()
if [[ $scope == version-transition ]]; then
	pilot_payload=$(nix build "${nix_args[@]}" --impure --no-update-lock-file --no-write-lock-file \
		--file lib/ci-payload.nix "${preview_args[@]}" payload)
	cmp -- "$payload/foundation-source.json" "$pilot_payload/foundation-source.json"
	cmp -- "$payload/home-profile-catalog.json" "$pilot_payload/home-profile-catalog.json"
	update_runtime=$(jq -er .runtime "$pilot_payload/nix-runtime/runtime.json")
	[[ $base_runtime != "$update_runtime" ]]
	printf 'Dakota Determinate runtime transition %s -> %s\n' "$base_runtime" "$update_runtime"
	bash scripts/dakota/build.sh --home-payload "$pilot_payload" --home-tools "$home_tools" \
		--qualification-overlay "$work/overlay" --output "$work/update.raw.oci.tar"
	bash scripts/dakota/seal.sh --source "$work/update.raw.oci.tar" --output "$work/update.sealed.oci.tar" \
		--work "$work/update-seal" --tools "$tools" --certificate "$work/vm.pem" --key "$work/vm.key" \
		--validation-importer-sha256 "$importer_sha"
	cp -- "$work/update-seal/integrity.json" "$evidence/update-integrity.json"
	rm -- "$work/update.raw.oci.tar"
	update_flags=(--update-archive "$work/update.sealed.oci.tar" \
		--update-integrity "$evidence/update-integrity.json" --update-runtime "$update_runtime")
fi
pilot_runtime=$(jq -er .runtime "$pilot_payload/nix-runtime/runtime.json")
[[ $pilot_runtime =~ ^/nix/store/[0-9a-z]{32}-determinate-nix-3\.24\.5$ ]]
python3 scripts/dakota/qualify.py "${vm_args[@]}" \
	--home "$payload/foundation-source.json" --live-gnome "${update_flags[@]}"

# Assemble the fixture-free pilot only after hosted acceptance and use a
# dedicated certificate for the pilot machine's own enrollment.
rm -- "$work/sealed.oci.tar"
if [[ $scope == version-transition ]]; then rm -- "$work/update.sealed.oci.tar"; fi
pilot="$work/pilot"
mkdir "$pilot"
openssl req -new -newkey rsa:3072 -nodes -x509 -sha256 -days 30 \
	-subj '/CN=Finite Dakota physical pilot/' -keyout "$work/pilot.key" -out "$pilot/pilot.pem" \
	2>"$work/pilot-keygen.log"
bash scripts/dakota/build.sh --home-payload "$pilot_payload" --home-tools "$home_tools" \
	--output "$work/pilot.raw.oci.tar"
bash scripts/dakota/seal.sh --source "$work/pilot.raw.oci.tar" --output "$pilot/finite-gnome.oci.tar" \
	--work "$work/pilot-seal" --tools "$tools" --certificate "$pilot/pilot.pem" --key "$work/pilot.key" \
	--validation-importer-sha256 "$importer_sha"
rm -- "$work/pilot.key"
openssl x509 -in "$pilot/pilot.pem" -outform DER -out "$pilot/pilot.cer"
cp -- "$work/pilot-seal/integrity.json" "$pilot/integrity.json"
cp -- "$evidence/inputs.json" "$pilot/inputs.json"
cp -- "$evidence/vm/qualification.json" "$pilot/hosted-qualification.json"
cp -- docs/dakota-physical-pilot.md "$pilot/README.md"
jq -n --arg runtime "$pilot_runtime" --arg run "$GITHUB_RUN_ID" --arg attempt "$GITHUB_RUN_ATTEMPT" \
	--arg manifest "$(skopeo inspect --format '{{.Digest}}' "oci-archive:$pilot/finite-gnome.oci.tar")" \
	'{schema:1,signing:"physical-pilot",runtime:$runtime,runId:$run,runAttempt:$attempt,manifestDigest:$manifest}' \
	> "$pilot/pilot.json"
mv -- "$pilot" "$RUNNER_TEMP/finite-dakota-pilot"
