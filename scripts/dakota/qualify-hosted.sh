#!/usr/bin/env bash
set -euo pipefail
trap 'printf "Dakota qualification stopped at line %s (%s)\n" "$LINENO" "$BASH_COMMAND" >&2' ERR
[[ ${GITHUB_ACTIONS:-} == true && ${GITHUB_REPOSITORY:-} == closure-labs/finite ]]
[[ $(git rev-parse HEAD) == "$GITHUB_SHA" ]]
case "${GITHUB_REF:-}:${GITHUB_EVENT_NAME:-}" in
refs/heads/fix/dakota-qualification/*:push | refs/heads/main:workflow_dispatch) ;;
*) printf 'Finite GNOME qualification requires its same-repository hosted workflow.\n' >&2; exit 2 ;;
esac
case "${1:-}:${2:-}:$#" in
prepare::1 | package::1 | qualify:determinate:2 | qualify:community:2) ;;
*) printf 'Usage: qualify-hosted.sh {prepare|qualify {determinate|community}|package}\n' >&2; exit 2 ;;
esac

umask 077
work=$(mktemp -d "$RUNNER_TEMP/finite-dakota.XXXXXXXX")
cleanup() {
	# Staged Nix store directories retain their read-only modes.
	find "$work" -type d -exec chmod u+w -- {} +
	rm -rf --one-file-system -- "$work"
}
trap cleanup EXIT
evidence="$RUNNER_TEMP/finite-dakota-evidence"
prepared="$RUNNER_TEMP/finite-dakota-prepared"
physical="$RUNNER_TEMP/finite-dakota-pilot"
nix_args=(--no-link --print-out-paths --max-jobs 1 --cores 2)

if [[ $1 != prepare ]]; then
	[[ ! -e $physical && ! -L $physical ]]
	python3 scripts/dakota/prepared-inputs.py verify "$prepared"
	mkdir -- "$evidence"
	pilot="$prepared/pilot"
	if [[ $1 == package ]]; then
		cp -- "$prepared/iso-update-integrity.json" "$pilot/inputs.json" "$prepared/prepared-inputs.json" "$evidence/"
		python3 scripts/ci/dakota_provider_evidence.py "$prepared" "$RUNNER_TEMP/finite-dakota-receipts" \
			"$evidence/dakota-iso-qualification.json"
		cp -- "$evidence/dakota-iso-qualification.json" "$pilot/"
		cp -- docs/dakota-physical-pilot.md "$pilot/README.md"
		mv -nT -- "$pilot" "$physical"
		[[ ! -e $pilot ]]
		exit 0
	fi
	# The verified archive was made by this workflow run's preparation job.
	tar --extract --gzip --same-permissions --no-same-owner \
		--file "$prepared/pilot/nix-provisioning.tar.gz" --directory "$work"
	filesystem_tools=$(nix build "${nix_args[@]}" --file scripts/dakota/provisioning-payload.nix filesystem-tools)
	export PATH="$filesystem_tools/bin:$PATH"
	python3 scripts/dakota/qualify-dakota-iso.py --provider "$2" --iso "$pilot/iso/dakota-live.iso" \
		--iso-integrity "$pilot/iso/iso-integrity.json" \
		--integrity "$pilot/integrity.json" --update "$prepared/update.oci.tar" \
		--update-integrity "$prepared/iso-update-integrity.json" --provisioning-kit "$work/nix-provisioning" \
		--scratch "$work" --output "$work/stock.json"
	jq -n --arg provider "$2" --arg revision "$GITHUB_SHA" --arg run "$GITHUB_RUN_ID" --arg attempt "$GITHUB_RUN_ATTEMPT" \
		--slurpfile checkpoint "$prepared/prepared-inputs.json" --slurpfile result "$work/stock.json" \
		'{schema:1, provider:$provider, sourceRevision:$revision, runId:$run, runAttempt:$attempt,
		  kitSha256:$checkpoint[0].files["pilot/nix-provisioning.tar.gz"].sha256, result:$result[0]}' \
		>"$evidence/stock-qualification.json"
	exit 0
fi

[[ ! -e $prepared && ! -L $prepared ]]
mkdir -- "$evidence"
# The installation and update archives are the exact vendor-published
# images. Nix is distributed independently as a post-install provisioning kit.
tools=$(nix build "${nix_args[@]}" --file lib/ci-tools.nix native-boot-tools)
importer=$(nix build "${nix_args[@]}" --file lib/ci-tools.nix native-bootc)
export PATH="$importer/bin:$tools/bin:$PATH"
bundle="$work/prepared"
pilot="$bundle/pilot"
mkdir -p -- "$pilot"
bash scripts/dakota/upstream.sh base --archive "$work/base.oci.tar"
bash scripts/dakota/upstream.sh update --archive "$bundle/update.oci.tar"
python3 scripts/dakota/type1-evidence.py --variant base --archive "$work/base.oci.tar" \
	--receipt "$pilot/integrity.json" --certificate "$pilot/pilot.pem" --scratch "$work"
python3 scripts/dakota/type1-evidence.py --variant update --archive "$bundle/update.oci.tar" \
	--receipt "$evidence/iso-update-integrity.json" --certificate "$work/update.pem" --scratch "$work"
cp -- "$evidence/iso-update-integrity.json" "$bundle/"
cmp -- "$pilot/pilot.pem" "$work/update.pem"
openssl x509 -in "$pilot/pilot.pem" -outform DER -out "$pilot/pilot.cer"
bash scripts/dakota/build-dakota-iso.sh --archive "$work/base.oci.tar" \
	--integrity "$pilot/integrity.json" --output "$pilot/iso"
rm -- "$work/base.oci.tar"

kit="$work/nix-provisioning"
bash scripts/dakota/prepare-kit.sh "$kit"

jq -n --arg revision "$GITHUB_SHA" --arg run "$GITHUB_RUN_ID" --arg attempt "$GITHUB_RUN_ATTEMPT" \
	--slurpfile base "$pilot/integrity.json" --slurpfile update "$evidence/iso-update-integrity.json" \
	'{schema: 1, sourceRevision:$revision, runId:$run, runAttempt:$attempt,
	  baseManifest:$base[0].manifestDigest, updateManifest:$update[0].manifestDigest}' >"$evidence/inputs.json"
cp -- "$evidence/inputs.json" "$pilot/"

# Package with original modes and symlinks. GitHub artifact transport does
# not preserve either when uploading a directory directly.
tar -C "$work" -czf "$pilot/nix-provisioning.tar.gz" nix-provisioning
sha256sum <"$pilot/nix-provisioning.tar.gz" | awk '{print $1 "  nix-provisioning.tar.gz"}' \
	>"$pilot/nix-provisioning.sha256"
python3 scripts/dakota/prepared-inputs.py seal "$bundle"
mv -nT -- "$bundle" "$prepared"
[[ ! -e $bundle ]]
cp -- "$prepared/prepared-inputs.json" "$evidence/"
