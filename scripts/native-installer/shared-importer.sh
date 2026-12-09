#!/usr/bin/env bash
# Carry only the reviewed importer executable between hosted runners. Its
# linked libraries always come from the runner's trusted Nix substituters.
set -euo pipefail
operation=${1:?expected create, check, or stage}
directory=${2:?expected artifact directory}
pin=sources/native-composefs-verifier.json
verify_binary() {
  local hash
  hash=$(sha256sum -- "$1" | cut -d' ' -f1) || return 1
  jq -e --arg hash "$hash" '([.bootcSha256] + (.additionalBootcSha256 // [])) | index($hash) != null' "$pin" >/dev/null
}
verify_version() {
  local actual expected
  actual=$("$1" --version) || return 1
  expected=$(jq -er .bootcVersion "$pin") || return 1
  [[ $actual == "$expected" ]]
}
read_artifact() {
  local directory=$1 path size
  [[ -d $directory && ! -L $directory &&
     -f $directory/bootc && ! -L $directory/bootc &&
     -f $directory/references && ! -L $directory/references ]] || return 1
  size=$(wc -c < "$directory/references") || return 1
  (( size <= 16384 )) || return 1
  size=$(wc -c < "$directory/bootc") || return 1
  (( size <= 128 * 1024 * 1024 )) || return 1
  verify_binary "$directory/bootc" || return 1
  mapfile -t references < "$directory/references" || return 1
  (( ${#references[@]} > 0 && ${#references[@]} <= 100 )) || return 1
  for path in "${references[@]}"; do
    [[ $path =~ ^/nix/store/[0-9a-z]{32}-[A-Za-z0-9+._?=-]+$ && $path != *.drv ]] || return 1
  done
}
case $operation in
  create)
    importer=$(nix build --max-jobs 1 --cores 2 --file lib/ci-tools.nix native-bootc --no-link --print-out-paths)
    mkdir -- "$directory"
    cp -- "$importer/bin/bootc" "$directory/bootc"
    nix-store --query --references "$importer" | awk -v own="$importer" '$0 != own' > "$directory/references"
    read_artifact "$directory"
    ;;
  check)
    read_artifact "$directory"
    ;;
  stage)
    # Authenticate the binary before executing it. Do not import a Nix store
    # or library supplied by an artifact into a signing runner.
    read_artifact "$directory"
    # Fall back to the independently pinned derivation when the trusted
    # substituters cannot provide a working runtime for the transferred binary.
    if nix-store --realise --max-jobs 0 "${references[@]}" >&2; then
      importer="$RUNNER_TEMP/finite-native-importer"
      install -m 0755 -D -- "$directory/bootc" "$importer/bin/bootc"
      if verify_version "$importer/bin/bootc"; then
        printf '%s\n' "$importer/bin"
        exit 0
      fi
    fi
    importer=$(nix build --max-jobs 1 --cores 2 --file lib/ci-tools.nix native-bootc --no-link --print-out-paths)
    verify_binary "$importer/bin/bootc"
    verify_version "$importer/bin/bootc"
    printf '%s\n' "$importer/bin"
    ;;
  *) exit 2 ;;
esac
