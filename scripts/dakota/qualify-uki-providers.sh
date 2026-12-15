#!/usr/bin/env bash
# The ISO’s exact embedded payload is tested in a sealed, networkless disposable guest.
set -euo pipefail
[[ $# == 1 && $1 =~ ^(prepare|installer|qualify)$ ]]
provider=${FINITE_NIX_PROVIDER:?}
[[ $provider == determinate || $provider == community ]]
work=${RUNNER_TEMP:?}/provider-qa
kit=$work/nix-provisioning
tools=$RUNNER_TEMP/uki-tools
vm_tools=${FINITE_VM_FIRMWARE_DIR%/share/finite-vm/firmware}
[[ $vm_tools != "$FINITE_VM_FIRMWARE_DIR" && -x $vm_tools/bin/virt-fw-vars ]]
[[ $(git rev-parse HEAD) == "${GITHUB_SHA:?}" ]]
if [[ $1 == prepare ]]; then
    mkdir -m 0700 "$work"
    if [[ -n ${PREPARED_ARTIFACT_ID:-} ]]; then
        prepared=$RUNNER_TEMP/finite-dakota-prepared
        python3 scripts/dakota/prepared-inputs.py verify "$prepared"
        source_kit=$prepared/nix-provisioning.tar.gz
        sha256sum < "$source_kit" | cut -d' ' -f1 > "$work/kit.sha256"
        tar --extract --same-permissions --no-same-owner --gzip --file "$source_kit" --directory "$work"
        # This runner needs only the kit. Reclaim space occupied by the ISO and update.
        rm -f -- "$prepared/pilot/iso/dakota-live.iso" "$prepared/update.oci.tar"
    else
        [[ $GITHUB_EVENT_NAME == workflow_dispatch ]]
        bash scripts/dakota/prepare-kit.sh "$kit"
        tar -C "$work" -czf - nix-provisioning | sha256sum | cut -d' ' -f1 > "$work/kit.sha256"
    fi
    exit 0
fi

# The upstream installer and the two-provider kit run on separate fresh disks.
# Only the lifecycle pair shares its temporary test signing identity.
umask 077
key=$work/$1-key.pem
cert=$work/$1-cert.pem
trap 'rm -f -- "$key"' EXIT
"$tools/bin/openssl" req -x509 -newkey rsa:2048 -noenc -sha256 -days 2 \
    -subj '/CN=Disposable Dakota provider test/' -keyout "$key" -out "$cert"
seal() {
    local name=$1
    "$tools/bin/python3" scripts/bluebuild/seal-native.py --profile finite-dakota-foundation \
        --revision "$GITHUB_SHA" --epoch "$(git show -s --format=%ct HEAD)" --tools "$tools" \
        --source "$work/$name.oci.tar" --work "$work/$name-seal" --output "$work/$name-sealed.oci.tar" \
        --dakota-importer-container --validation-only --validation-key "$key" --validation-certificate "$cert"
    jq -e --arg rev "$GITHUB_SHA" '
        .sourceRevision == $rev and .validationOnly == true and
        .integrity.validationOnly == true and .integrity.strictVerity == true
    ' "$work/$name-seal/sealed.json"
    rm -- "$work/$name.oci.tar"
}
run_vm() {
    local name=$1
    shift
    python3 scripts/dakota/qualify-uki-vm.py \
        --archive "$work/$name-sealed.oci.tar" --receipt "$work/$name-seal/sealed.json" \
        --certificate "$cert" --vm-tools "$vm_tools" --work-dir "$work/$name-vm" "$@"
}

if [[ $1 == installer ]]; then
    [[ $provider == community ]]
    mkdir -m 0755 "$work/installer-kit"
    bash scripts/dakota/community-payload.sh "$work/installer-kit" --installer-only
    bash experiments/dakota-foundation/build-uki-root.sh "$work/installer.oci.tar" --community-installer
    seal installer
    run_vm installer --installer-trial "$work/installer-kit"
    rm -- "$work/installer-sealed.oci.tar"
    exit 0
fi

# Stage only test helpers alongside the extracted kit. They are never included
# in the embedded payload or used by a production signing job.
chmod 0755 "$kit"
install -m 0644 scripts/dakota/{test-provider-switch,qualify-uki-home}.sh \
    tests/nix/completed-resume-416.py \
    scripts/bluebuild/check-native-nix-nars.py "$kit/"
home=$(nix build --file scripts/dakota/qualify-uki-home.nix --no-link --print-out-paths \
    --no-update-lock-file --no-write-lock-file --impure)
[[ $home =~ ^/nix/store/[0-9a-z]{32}-home-manager-generation$ ]]
printf '%s\n' "$home" > "$kit/home"
nix-store --query --requisites "$home" > "$work/requisites"
mapfile -t paths < "$work/requisites"
nix-store --export "${paths[@]}" > "$kit/home.export"

bash experiments/dakota-foundation/build-uki-root.sh "$work/base.oci.tar"
seal base
# Add a harmless, image-owned marker so the second sealed root really differs
# even when no new Dakota release is available.
mkdir "$work/update"
printf 'FROM localhost/finite-dakota-foundation-uki-root:%s\nCOPY marker /usr/share/finite/qa-update\n' \
    "$GITHUB_SHA" > "$work/update/Containerfile"
printf '%s\n' "$GITHUB_SHA" > "$work/update/marker"
podman build --pull=never --network=none -t localhost/finite-uki-qa-update "$work/update"
podman save --format oci-archive --output "$work/update.oci.tar" localhost/finite-uki-qa-update
seal update
run_vm base --update-archive "$work/update-sealed.oci.tar" --update-receipt "$work/update-seal/sealed.json" \
    --provider "$provider" --provisioning-kit "$kit" --provider-roundtrip

jq -e --arg provider "$provider" --arg kit "$(cat "$work/kit.sha256")" --arg revision "$GITHUB_SHA" \
    --arg run "$GITHUB_RUN_ID" --arg attempt "$GITHUB_RUN_ATTEMPT" '
    select(.freshBoot.provider == $provider and .freshBoot.firstProvisioning and
        .lifecycle.rolledBack.provider == $provider and .lifecycle.updated.provider == $provider and
        ([.freshBoot, .lifecycle.original, .lifecycle.updated, .lifecycle.rolledBack, .roundTrip]
            | all(.appArmorEnforcing == true)) and
        .serviceIsolation == true and .roundTrip.liveGc == true and
        .roundTrip.from == $provider and .roundTrip.restored == $provider) |
    {schema:1, provider:$provider, kitSha256:$kit, sourceRevision:$revision, runId:$run,
     runAttempt:$attempt, appArmorEnforcing:.freshBoot.appArmorEnforcing,
     serviceIsolation:.serviceIsolation, liveGc:.roundTrip.liveGc,
     roundTrip:true, transferResume:.roundTrip.completedResume, signedNar:.roundTrip.signedNars}
' "$work/base-vm/qualification.json" > "$work/uki-qualification.json"
