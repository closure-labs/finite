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
			"$evidence/dakota-iso-qualification.json" --verifier sources/dakota-uki-verifier.json
		cp -- "$evidence/dakota-iso-qualification.json" "$pilot/"
		cp -- docs/dakota-physical-pilot.md "$pilot/README.md"
		mv -nT -- "$pilot" "$physical"
		[[ ! -e $pilot ]]
		exit 0
	fi
	filesystem_tools=$(nix build "${nix_args[@]}" --file scripts/dakota/provisioning-payload.nix filesystem-tools)
	export PATH="$filesystem_tools/bin:$PATH"
	python3 scripts/dakota/qualify-dakota-iso.py --provider "$2" --iso "$pilot/iso/dakota-live.iso" \
		--iso-integrity "$pilot/iso/iso-integrity.json" \
		--integrity "$pilot/integrity.json" --update "$prepared/update.oci.tar" \
		--update-integrity "$prepared/iso-update-integrity.json" \
		--scratch "$work" --output "$work/stock.json" --home-closure "$work/home-closure.json"
	jq -n --arg provider "$2" --arg revision "$GITHUB_SHA" --arg run "$GITHUB_RUN_ID" --arg attempt "$GITHUB_RUN_ATTEMPT" \
		--slurpfile checkpoint "$prepared/prepared-inputs.json" --slurpfile result "$work/stock.json" \
		'{schema:1, provider:$provider, sourceRevision:$revision, runId:$run, runAttempt:$attempt,
		  kitSha256:$checkpoint[0].files["nix-provisioning.tar.gz"].sha256, result:$result[0]}' \
		>"$evidence/stock-qualification.json"
	# Keep the inventory outside the strictly validated release receipt.
	stock_sha=$(sha256sum < "$evidence/stock-qualification.json")
	jq -ce --arg sha "${stock_sha%% *}" --slurpfile stock "$evidence/stock-qualification.json" '
		$stock[0] as $s |
		{schema:2, scope:"installed-vm-home-manager-generation", authorizesPublication:false,
		 sourceRevision:$s.sourceRevision, runId:$s.runId, runAttempt:$s.runAttempt, provider:$s.provider,
		 isoSha256:$s.result.isoSha256, bootID:$s.result.desktop.bootID, stockQualificationSha256:$sha,
		 generation, pathCount, paths, store}' "$work/home-closure.json" >"$evidence/home-closure.json"
	exit 0
fi

[[ ! -e $prepared && ! -L $prepared ]]
mkdir -- "$evidence"
# Verify the two signed vendor archives before adding the exact same
# reviewed native mount layer. Never send a derived root to the UKI build.
tools=$(nix build "${nix_args[@]}" --file lib/ci-tools.nix native-boot-tools)
importer=$(nix build "${nix_args[@]}" --file lib/ci-tools.nix native-bootc)
export PATH="$importer/bin:$tools/bin:$PATH"
# Reject a mismatched substitute before retrieving either signed vendor archive.
# Type #1 verification checks the resolved binary again for each import.
python3 scripts/dakota/host_importer.py
bundle="$work/prepared"
pilot="$bundle/pilot"
mkdir -p -- "$pilot"
for variant in base update; do
	bash scripts/dakota/upstream.sh "$variant" --archive "$work/vendor.oci.tar"
	output="$work/base.oci.tar"
	if [[ $variant == update ]]; then output="$bundle/update.oci.tar"; fi
	python3 scripts/dakota/native_layer.py --variant "$variant" --archive "$work/vendor.oci.tar" --output "$output"
	rm -- "$work/vendor.oci.tar"
done
python3 scripts/dakota/type1-evidence.py --variant base --archive "$work/base.oci.tar" \
	--receipt "$pilot/integrity.json" --certificate "$pilot/pilot.pem" --scratch "$work"
python3 scripts/dakota/type1-evidence.py --variant update --archive "$bundle/update.oci.tar" \
	--receipt "$evidence/iso-update-integrity.json" --certificate "$work/update.pem" --scratch "$work"
cp -- "$evidence/iso-update-integrity.json" "$bundle/"
cmp -- "$pilot/pilot.pem" "$work/update.pem"
# Scan the verified, unmodified bootc manifest before committing to the ISO
# build and the four VMs. Keep the scan outside the reusable preparation kit.
case "$(jq -er .nativeImage sources/dakota.json)" in
ghcr.io/closure-labs/finite)
	printf 'security=true\n' >>"$GITHUB_OUTPUT"
	scanner=$(nix build "${nix_args[@]}" --file lib/ci-tools.nix scanner-tools)
	PATH="$scanner/bin:$PATH" python3 scripts/ci/dakota_security.py prepare \
		--archive "$work/base.oci.tar" --output "$RUNNER_TEMP/finite-candidate-security"
	;;
ghcr.io/closure-labs/finite-gnome) ;;
*) printf 'Unknown Finite origin.\n' >&2; exit 1 ;;
esac
openssl x509 -in "$pilot/pilot.pem" -outform DER -out "$pilot/pilot.cer"
# Package once with original modes and links. Only the installed ISO and
# the independent UKI test runner need these bytes, never a second download.
bash scripts/dakota/prepare-kit.sh "$work/nix-provisioning"
# Build only against the verified base, before sealing either provider's inputs.
python3 -IB tests/dakota/webcam-mok.py
python3 -IB tests/dakota/webcam-kernel.py
bash scripts/dakota/xps9350-webcam/build-camera.sh "$work/base.oci.tar" "$work/nix-provisioning/xps9350-webcam"
python3 -IB tests/dakota/webcam-signing.py "$work/nix-provisioning/xps9350-webcam"
tar -C "$work" -czf "$bundle/nix-provisioning.tar.gz" nix-provisioning
bash scripts/dakota/build-dakota-iso.sh --archive "$work/base.oci.tar" \
	--integrity "$pilot/integrity.json" --nix-payload "$bundle/nix-provisioning.tar.gz" --output "$pilot/iso"
# Only Finite qualification needs the exact verified base a second time,
# to exercise a forward switch from the prior deployment in both guests.
if [[ $(jq -er .nativeImage sources/dakota.json) == ghcr.io/closure-labs/finite ]]; then
	mv -- "$work/base.oci.tar" "$bundle/base.oci.tar"
else
	rm -- "$work/base.oci.tar"
fi

jq -n --arg revision "$GITHUB_SHA" --arg run "$GITHUB_RUN_ID" --arg attempt "$GITHUB_RUN_ATTEMPT" \
	--slurpfile base "$pilot/integrity.json" --slurpfile update "$evidence/iso-update-integrity.json" \
	'{schema: 1, sourceRevision:$revision, runId:$run, runAttempt:$attempt,
	  baseManifest:$base[0].manifestDigest, updateManifest:$update[0].manifestDigest}' >"$evidence/inputs.json"
cp -- "$evidence/inputs.json" "$pilot/"

python3 scripts/dakota/prepared-inputs.py seal "$bundle"
mv -nT -- "$bundle" "$prepared"
[[ ! -e $bundle ]]
cp -- "$prepared/prepared-inputs.json" "$evidence/"
