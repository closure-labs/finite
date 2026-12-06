# Sourced by hosted-preflight.sh on the dedicated Fedora qualification branch.

export_roundtrip_root() {
  local work=$1 base=$2 archive=$3 phase=$4
  local image="localhost/finite-nix-roundtrip:$phase"
  docker --context default build --pull=false --network=none \
    --file "$work/observer/Roundtrip.Containerfile" --build-arg "NATIVE_ROOT=$base" \
    --tag "$image" "$work/observer"
  (
    container=$(docker --context default create "$image" /unused)
    trap 'docker --context default rm "$container" >/dev/null' EXIT
    docker --context default cp "$container:/etc/pki/akmods/certs/akmods-ublue.der" "$work/$phase-module.der"
  )
  openssl x509 -inform DER -in "$work/$phase-module.der" -out "$work/$phase-module.pem"
  skopeo copy "docker-daemon:$image" "oci-archive:$archive"
  docker --context default image rm "$image"
}

qualify_hosted_roundtrip() (
  set -euo pipefail
  umask 077
  work=$1
  evidence=$2
  revision=$3
  pilot_archive=$4
  preflight_hash=$(cat "$evidence/root-archive.sha256")
  [[ $preflight_hash =~ ^[0-9a-f]{64}$ ]]
  printf '%s  %s\n' "$preflight_hash" "$pilot_archive" | sha256sum --check
  manifest=$(tar -xOf "$pilot_archive" index.json | jq -er '.manifests | select(length == 1) | .[0].digest')
  [[ $manifest =~ ^sha256:[0-9a-f]{64}$ ]]
  backport=$(PYTHONPATH="$PWD/experiments/native-nix" python3 -c 'from prepare import BACKPORT; print(BACKPORT)')
  jq -e --arg revision "$revision" --arg manifest "$manifest" --arg backport "$backport" '
    .sourceRevision == $revision and .status == "pass" and
    .manifestDigest == $manifest and .fedoraNixBackport == $backport and
    .downloadResume.status == "pass" and .downloadResume.delivered == true and
    .signedNar.status == "pass" and
    .signedNar.requireSignatures == true and .signedNar.persistentTrustChanged == false
  ' "$evidence/nix-preflight.json" >/dev/null

  # Both images use the same pinned importer and disposable boot trust.
  tools=$(nix build --accept-flake-config --max-jobs 1 --cores 2 --file lib/ci-tools.nix \
    native-boot-tools --no-link --print-out-paths)
  importer=$(nix build --accept-flake-config --max-jobs 1 --cores 2 --file lib/ci-tools.nix \
    native-bootc --no-link --print-out-paths)
  export PATH="$importer/bin:$PATH"
  openssl req -new -newkey rsa:3072 -nodes -x509 -sha256 -days 7 -subj '/CN=Finite Fedora Nix qualification/' \
    -keyout "$work/vm.key" -out "$work/vm.pem" 2>"$work/keygen.log"
  seal() {
    python3 scripts/bluebuild/seal-native.py --source "$1" --output "$2" --work "$3" \
      --tools "$tools" --profile finite-native --revision "$revision" --epoch "$(date +%s)" \
      --validation-only --validation-key "$work/vm.key" --validation-certificate "$work/vm.pem"
  }
  seal "$pilot_archive" "$work/pilot-sealed.oci.tar" "$work/pilot-seal"
  jq -e --arg expected "$preflight_hash" '.sourceArchiveSha256 == $expected' \
    "$work/pilot-seal/sealed.json" >/dev/null
  cp -- "$work/pilot-seal/sealed.json" "$evidence/pilot-seal.json"
  rm -- "$pilot_archive"

  bluebuild validate recipes/finite-native.yml
  bluebuild build --build-driver docker --run-driver docker \
    --registry localhost --registry-namespace finite-validation --no-sign recipes/finite-native.yml
  image_id=$(docker --context default image ls --filter 'label=io.finite.profile=finite-native' \
    --no-trunc --format '{{.ID}}' | sort -u)
  [[ $image_id =~ ^sha256:[0-9a-f]{64}$ ]]
  baseline_image=localhost/finite-validation/finite-native:local-validation
  docker --context default tag "$image_id" "$baseline_image"
  export_roundtrip_root "$work" "$baseline_image" "$work/baseline.oci.tar" baseline
  docker --context default image rm --force "$image_id"
  docker --context default buildx prune --builder bluebuild --all --force
  docker --context default builder prune --all --force

  seal "$work/baseline.oci.tar" "$work/sealed.oci.tar" "$work/baseline-seal"
  cp -- "$work/baseline-seal/sealed.json" "$evidence/baseline-seal.json"
  rm -- "$work/baseline.oci.tar" "$work/vm.key"
  cp -- "$work/vm.pem" "$evidence/boot-certificate.pem"
  digest=$(tar -xOf "$work/sealed.oci.tar" index.json | jq -er '.manifests[0].digest')
  ISO_OUTPUT_DIR="$work/iso" bash scripts/native-installer/build-iso.sh ghcr.io/closure-labs/finite finite-native "$digest" \
    "$work/sealed.oci.tar" "$work/baseline-seal/sealed.json"
  (cd "$work/iso" && sha256sum --check SHA256SUMS)
  cp -- "$work/iso/installation.json" "$work/iso/SHA256SUMS" "$evidence/"
  sudo podman image rm --ignore localhost/finite-native-installer:finite-native ghcr.io/closure-labs/finite:finite-native

  module_args=(--module-certificate "$work/baseline-module.pem")
  if ! cmp -s "$work/baseline-module.der" "$work/pilot-module.der"; then
    module_args+=(--pilot-module-certificate "$work/pilot-module.pem")
  fi
  python3 experiments/native-nix/qualify-roundtrip.py run \
    --iso "$work/iso/finite-native-installer-finite-native.iso" --baseline-seal "$work/baseline-seal/sealed.json" \
    --pilot-archive "$work/pilot-sealed.oci.tar" --pilot-seal "$work/pilot-seal/sealed.json" \
    --certificate "$work/vm.pem" "${module_args[@]}" --state "$work/guest" --evidence "$evidence/roundtrip"
)
