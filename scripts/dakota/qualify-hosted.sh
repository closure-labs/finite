#!/usr/bin/env bash
set -euo pipefail
trap 'printf "Dakota qualification stopped at line %s (%s)\n" "$LINENO" "$BASH_COMMAND" >&2' ERR
[[ ${GITHUB_ACTIONS:-} == true && ${GITHUB_REPOSITORY:-} == closure-labs/finite ]]
[[ $(git rev-parse HEAD) == "$GITHUB_SHA" ]]
case "${GITHUB_REF:-}:${GITHUB_EVENT_NAME:-}" in
refs/heads/feat/finite-gnome-promotion:push | refs/heads/feat/finite-gnome-promotion:workflow_dispatch | \
refs/heads/feat/finite-gnome-dakota-type1:push | refs/heads/feat/finite-gnome-dakota-type1:workflow_dispatch | \
refs/heads/main:workflow_dispatch) ;;
*) printf 'Finite GNOME qualification requires its same-repository hosted workflow.\n' >&2; exit 2 ;;
esac

umask 077
work=$(mktemp -d "$RUNNER_TEMP/finite-dakota.XXXXXXXX")
trap 'rm -rf --one-file-system -- "$work"' EXIT
evidence="$RUNNER_TEMP/finite-dakota-evidence"
mkdir "$evidence"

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

nix_args=(--no-link --print-out-paths --max-jobs 1 --cores 2)
preview_args=(--argstr dakotaRuntime successor)
fixture=--gnome
scope=${FINITE_DAKOTA_SCOPE:-fresh}
case "$scope" in
	fresh) payload_args=("${preview_args[@]}") ;;
	version-transition) payload_args=(); fixture=--extended ;;
	*) printf 'Unknown Dakota qualification scope: %s\n' "$scope" >&2; exit 2 ;;
esac
payload=$(nix build "${nix_args[@]}" --impure --no-update-lock-file --no-write-lock-file \
	--file lib/ci-payload.nix "${payload_args[@]}" payload)

jq -e '.foundations | has("bluefin-gnomeos")' "$payload/home-profile-catalog.json" >/dev/null
home_tools=$(nix build "${nix_args[@]}" --impure --no-update-lock-file --no-write-lock-file --file scripts/dakota/home-tools.nix)
jq -n --arg revision "$GITHUB_SHA" --arg scope "$scope" \
	--slurpfile foundation "$payload/foundation-source.json" \
	'{schema: 1, scope: $scope, sourceRevision: $revision, foundation: $foundation[0]}' >"$evidence/inputs.json"
samples=$(bash scripts/dakota/qualify-cache-samples.sh "$payload" "$home_tools")
mapfile -t cache_paths <<<"$samples"
[[ ${#cache_paths[@]} == 2 ]]
printf 'Selected signed Dakota cache samples: %s\n' "${cache_paths[@]}"
bash scripts/dakota/qualify-prepare.sh "$work/overlay" "${cache_paths[@]}" "$fixture"

tools=$(nix build "${nix_args[@]}" --file lib/ci-tools.nix native-boot-tools)
importer=$(nix build "${nix_args[@]}" --file lib/ci-tools.nix native-bootc)
filesystem_tools=$(nix build "${nix_args[@]}" --file lib/ci-tools.nix dakota-filesystem-tools)
export PATH="$filesystem_tools/bin:$importer/bin:$tools/bin:$PATH"

bash scripts/dakota/build.sh --home-payload "$payload" --home-tools "$home_tools" \
	--qualification-overlay "$work/overlay" --output "$work/candidate.oci.tar"
python3 scripts/dakota/type1-evidence.py --archive "$work/candidate.oci.tar" \
	--receipt "$evidence/integrity.json" --certificate "$work/dakota.pem" --scratch "$work"

base_runtime=$(jq -er .runtime "$payload/nix-runtime/runtime.json")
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
		--qualification-overlay "$work/overlay" --output "$work/update.oci.tar"
	python3 scripts/dakota/type1-evidence.py --archive "$work/update.oci.tar" \
		--receipt "$evidence/update-integrity.json" --certificate "$work/update.pem" --scratch "$work"
	cmp -- "$work/dakota.pem" "$work/update.pem"
	update_flags=(--update-archive "$work/update.oci.tar" \
		--update-integrity "$evidence/update-integrity.json" --update-runtime "$update_runtime")
fi
pilot_runtime=$(jq -er .runtime "$pilot_payload/nix-runtime/runtime.json")
[[ $pilot_runtime =~ ^/nix/store/[0-9a-z]{32}-determinate-nix-3\.24\.5$ ]]
python3 scripts/dakota/qualify.py --archive "$work/candidate.oci.tar" \
	--integrity "$evidence/integrity.json" --certificate "$work/dakota.pem" \
	--state "$work/vm" --evidence "$evidence/vm" --bootstrap-image "$bootstrap_image" \
	--home "$payload/foundation-source.json" --live-gnome --base-runtime "$base_runtime" "${update_flags[@]}"

# Assemble the fixture-free pilot only after hosted acceptance. Both images
# retain the verified upstream boot signatures and their separate initramfs.
rm -- "$work/candidate.oci.tar"
if [[ $scope == version-transition ]]; then rm -- "$work/update.oci.tar"; fi
pilot="$work/pilot"
mkdir "$pilot"
bash scripts/dakota/build.sh --home-payload "$pilot_payload" --home-tools "$home_tools" \
	--output "$pilot/finite-gnome.oci.tar"
python3 scripts/dakota/type1-evidence.py --archive "$pilot/finite-gnome.oci.tar" \
	--receipt "$pilot/integrity.json" --certificate "$pilot/pilot.pem" --scratch "$work"
cmp -- "$work/dakota.pem" "$pilot/pilot.pem"
openssl x509 -in "$pilot/pilot.pem" -outform DER -out "$pilot/pilot.cer"
cp -- "$evidence/inputs.json" "$pilot/inputs.json"
cp -- "$evidence/vm/qualification.json" "$pilot/hosted-qualification.json"
cp -- docs/dakota-physical-pilot.md "$pilot/README.md"
manifest=$(jq -er '.manifestDigest | select(test("^sha256:[0-9a-f]{64}$"))' "$pilot/integrity.json")
jq -n --arg runtime "$pilot_runtime" --arg run "$GITHUB_RUN_ID" --arg attempt "$GITHUB_RUN_ATTEMPT" \
	--arg manifest "$manifest" \
	'{schema:1,signing:"dakota-upstream",bootType:"Bls",runtime:$runtime,runId:$run,runAttempt:$attempt,manifestDigest:$manifest}' \
	> "$pilot/pilot.json"
# The ISO is built from the fixture-free image. The only test update adds
# an immutable witness file, leaving Dakota's boot artifacts unchanged.
origin=ghcr.io/closure-labs/finite:finite-gnome-iso-qualification
bash scripts/dakota/build-dakota-iso.sh --archive "$pilot/finite-gnome.oci.tar" \
	--integrity "$pilot/integrity.json" --origin "$origin" --output "$pilot/iso"
python3 - "$pilot/finite-gnome.oci.tar" "$work/iso-update.oci.tar" <<'PYTHON'
import sys
from pathlib import Path

sys.path.insert(0, "scripts/bluebuild")
import native_oci

native_oci.append(Path(sys.argv[1]), Path(sys.argv[2]), [
    native_oci.File("usr/lib/finite/dakota-iso-update", b"Disposable Dakota update witness\n"),
], existing_directories={"usr", "usr/lib", "usr/lib/finite"})
PYTHON
python3 scripts/dakota/type1-evidence.py --archive "$work/iso-update.oci.tar" \
	--receipt "$evidence/iso-update-integrity.json" --certificate "$work/iso-update.pem" --scratch "$work"
cmp -- "$pilot/pilot.pem" "$work/iso-update.pem"
python3 scripts/dakota/qualify-dakota-iso.py --iso "$pilot/iso/dakota-live.iso" \
	--iso-integrity "$pilot/iso/iso-integrity.json" \
	--integrity "$pilot/integrity.json" --update "$work/iso-update.oci.tar" \
	--update-integrity "$evidence/iso-update-integrity.json" --scratch "$work" \
	--output "$evidence/dakota-iso-qualification.json"
cp -- "$evidence/dakota-iso-qualification.json" "$pilot/"
rm -- "$pilot/finite-gnome.oci.tar"
mv -- "$pilot" "$RUNNER_TEMP/finite-dakota-pilot"
