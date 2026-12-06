#!/usr/bin/env bash
# Seal consumption, ISO assembly and VM qualification use no signing secrets.
set -euo pipefail
[[ ${GITHUB_ACTIONS:-} == true && ${GITHUB_REPOSITORY:-} == closure-labs/finite ]]
[[ ${GITHUB_WORKFLOW_REF:-} == closure-labs/finite/.github/workflows/build.yml@refs/heads/main ]]
[[ ${GITHUB_REF:-} == refs/heads/main && $SOURCE_REVISION == "$GITHUB_SHA" && $(git rev-parse HEAD) == "$GITHUB_SHA" ]]
[[ $PROFILE == finite-native || $PROFILE == finite-native-dev ]]
[[ $DIGEST =~ ^sha256:[0-9a-f]{64}$ ]]
python3 scripts/native-installer/artifact-attempt.py "$SEAL_ARTIFACT" "image-$PROFILE" >/dev/null
graphical_args=()
case ${GRAPHICAL_UNLOCK:-false} in
  true) graphical_args+=(--graphical-unlock) ;;
  false) ;;
  *) exit 2 ;;
esac
umask 077
work=$(mktemp -d "$RUNNER_TEMP/native-production.XXXXXXXX")
evidence="$PWD/.bluebuild/native-production-evidence"
output="$PWD/.bluebuild/native-iso"
repository=ghcr.io/closure-labs/finite
container=''
cleanup() {
  if [[ -n $container ]]; then sudo podman rm "$container" || true; fi
  sudo podman image rm --ignore "localhost/finite-native-installer:$PROFILE" "$repository:$PROFILE" || true
  rm -rf -- "$work"
}
trap cleanup EXIT
mkdir -p "$evidence"
tools=$(nix build --max-jobs 1 --cores 2 --file lib/ci-tools.nix native-boot-tools --no-link --print-out-paths)
importer_bin=$(bash scripts/native-installer/shared-importer.sh stage "$RUNNER_TEMP/importer")
ocr=$(nix build --max-jobs 1 --cores 2 --file lib/ci-tools.nix native-console-ocr --no-link --print-out-paths)
# Keep the VM tool Python (with PyYAML) in front of the plain signing interpreter.
vm_tools=$(dirname "$(command -v python3)")
export PATH="$vm_tools:$importer_bin:$tools/bin:$ocr/bin:$PATH"
python3 scripts/bluebuild/qualification-preflight.py --revision "$GITHUB_SHA"
gh run download "$GITHUB_RUN_ID" --repo "$GITHUB_REPOSITORY" --name "$SEAL_ARTIFACT" --dir "$work"
printf '%s' "$GH_TOKEN" | skopeo login --authfile "$work/auth.json" --username "$GITHUB_ACTOR" --password-stdin ghcr.io
artifact_token=$GH_TOKEN
unset GH_TOKEN
image="$repository@$DIGEST"
skopeo inspect --authfile "$work/auth.json" --no-tags "docker://$image" > "$work/registry-image.json"
skopeo copy --preserve-digests --authfile "$work/auth.json" "docker://$image" "oci-archive:$work/production.oci.tar"
[[ $(skopeo inspect --raw "oci-archive:$work/production.oci.tar" | sha256sum | cut -d' ' -f1) == "${DIGEST#sha256:}" ]]
certificate="$PWD/$(jq -er .certificate sources/boot-signing.json)"
python3 scripts/bluebuild/verify-native-oci.py --archive "$work/production.oci.tar" \
  --certificate "$certificate" --certificate-sha256 "$(jq -er .certificateDerSha256 sources/boot-signing.json)" \
  --output "$work/registry-integrity.json" --temporary-root "$work"
python3 scripts/native-installer/production-input.py "$work" "$PROFILE" "$DIGEST" > "$work/production-input.json"
cp -- "$work/production-input.json" "$work/registry-integrity.json" "$work/$PROFILE-native-seal.json" "$evidence/"

lifecycle_args=()
previous=${PREVIOUS_DIGEST:-}
[[ $previous == "$(jq -er .publishedDigest "$work/$PROFILE-publication.json")" ]]
if [[ $PROFILE == finite-native ]]; then
  previous=$(python3 scripts/native-installer/native_predecessor.py "$previous" "$DIGEST")
fi
if [[ -n $previous && $previous != "$DIGEST" ]]; then
  [[ $previous =~ ^sha256:[0-9a-f]{64}$ ]]
  baseline="$repository@$previous"
  cosign verify --new-bundle-format=false --key cosign.pub "$baseline" >/dev/null
  skopeo inspect --authfile "$work/auth.json" --no-tags "docker://$baseline" > "$work/predecessor-registry.json"
  jq -e \
    --arg profile "$PROFILE" --arg digest "$previous" '
      .Digest == $digest and .Architecture == "amd64" and .Os == "linux" and
      .Labels["io.finite.profile"] == $profile and .Labels["io.finite.boot-architecture"] == "native-composefs"
    ' "$work/predecessor-registry.json" >/dev/null
  skopeo copy --preserve-digests --authfile "$work/auth.json" \
    "docker://$baseline" "oci-archive:$work/predecessor.oci.tar"
  [[ $(skopeo inspect --raw "oci-archive:$work/predecessor.oci.tar" | sha256sum | cut -d' ' -f1) == "${previous#sha256:}" ]]
  revision=$(jq -r '.Labels["org.opencontainers.image.revision"] // empty' "$work/predecessor-registry.json")
  if [[ $PROFILE == finite-native-dev ]] && \
      GH_TOKEN="$artifact_token" timeout 150s python3 scripts/native-installer/predecessor-integrity.py \
      "$revision" "$previous" "$work/predecessor.oci.tar" "$work/retained-integrity.json"; then
    mv -- "$work/retained-integrity.json" "$work/predecessor-integrity.json"
  else
    python3 scripts/bluebuild/verify-native-oci.py --archive "$work/predecessor.oci.tar" \
      --certificate "$certificate" --certificate-sha256 "$(jq -er .certificateDerSha256 sources/boot-signing.json)" \
      --output "$work/predecessor-integrity.json" --temporary-root "$work"
  fi
  jq -e --arg image "$baseline" --arg profile "$PROFILE" '
    select(.strictVerity == true and .validationOnly == false) |
    {profile: $profile, image: $image, archiveSha256, bootableRootDigest, ukis,
     bootCertificateDerSha256: .certificateDerSha256}
  ' "$work/predecessor-integrity.json" > "$work/predecessor-proof.json"
  # ISO assembly removes its input path. Keep the same bytes for the VM switch.
  ln -- "$work/production.oci.tar" "$work/lifecycle-candidate.oci.tar"
  lifecycle_args=(--candidate-archive "$work/lifecycle-candidate.oci.tar"
                  --predecessor-archive "$work/predecessor.oci.tar"
                  --predecessor-proof "$work/predecessor-proof.json")
fi
unset artifact_token
rm -- "$work/auth.json"

bash scripts/native-installer/build-iso.sh "$repository" "$PROFILE" "$DIGEST" --production-candidate "$work"
cp -- "$output/installation.json" "$output/SHA256SUMS" "$evidence/"
container=$(sudo podman create "$repository:$PROFILE" /unused)
sudo podman cp "$container:/etc/pki/akmods/certs/akmods-ublue.der" "$work/module.der"
sudo podman rm "$container"
container=''
openssl x509 -inform DER -in "$work/module.der" -out "$work/module.pem"
sudo podman image rm "localhost/finite-native-installer:$PROFILE" "$repository:$PROFILE"
python3 scripts/native-installer/qualify-production.py --iso "$output/finite-native-installer-$PROFILE.iso" \
  --production-input "$work/production-input.json" --certificate "$certificate" --module-certificate "$work/module.pem" \
  --state "$work/guest" --evidence "$evidence" "${graphical_args[@]}" "${lifecycle_args[@]}"
if [[ $PROFILE == finite-native ]]; then
  rm -rf -- "$work/guest"
  rm -- "$work/lifecycle-candidate.oci.tar" "$work/predecessor.oci.tar"
  bash scripts/native-installer/hosted-production-migration.sh "$output/finite-native-installer-$PROFILE.iso" \
    "$work/production-input.json" "$work/$PROFILE-native-seal.json" "$certificate" "$work/module.pem" \
    "$work/migration" "$evidence"
fi
# Older evidence and runners without a complete context remain ineligible for reuse.
if ! python3 scripts/native-installer/production-context.py "$evidence" "$work/$PROFILE-publication.json" "$previous"; then
  echo '::warning::Native qualification completed without a context for future reuse.'
fi
