#!/usr/bin/env bash
# Carry only the reviewed importer executable between hosted runners. Its
# linked libraries always come from the runner's trusted Nix substituters.
set -euo pipefail
operation=${1:?expected create or stage}
directory=${2:?expected artifact directory}
pin=sources/native-composefs-verifier.json
verify_binary() {
  local hash
  hash=$(sha256sum -- "$1" | cut -d' ' -f1)
  jq -e --arg hash "$hash" '([.bootcSha256] + (.additionalBootcSha256 // [])) | index($hash) != null' "$pin" >/dev/null
}
case $operation in
  create)
    importer=$(nix build --max-jobs 1 --cores 2 --file lib/ci-tools.nix native-bootc --no-link --print-out-paths)
    verify_binary "$importer/bin/bootc"
    mkdir -- "$directory"
    cp -- "$importer/bin/bootc" "$directory/bootc"
    nix-store --query --references "$importer" | awk -v own="$importer" '$0 != own' > "$directory/references"
    ;;
  stage)
    [[ -f $directory/bootc && ! -L $directory/bootc && -f $directory/references && ! -L $directory/references ]]
    # Authenticate the binary before executing it. Do not import a Nix store
    # or library supplied by an artifact into a signing runner.
    verify_binary "$directory/bootc"
    mapfile -t references < "$directory/references"
    (( ${#references[@]} > 0 && ${#references[@]} <= 100 ))
    for path in "${references[@]}"; do
      [[ $path =~ ^/nix/store/[0-9a-z]{32}-[A-Za-z0-9+._?=-]+$ && $path != *.drv ]]
    done
    # Fall back to the independently pinned derivation on a substituter miss.
    if nix-store --realise --max-jobs 0 "${references[@]}" >&2; then
      install -m 0755 -D -- "$directory/bootc" "$RUNNER_TEMP/finite-native-importer/bin/bootc"
      importer="$RUNNER_TEMP/finite-native-importer"
    else
      importer=$(nix build --max-jobs 1 --cores 2 --file lib/ci-tools.nix native-bootc --no-link --print-out-paths)
      verify_binary "$importer/bin/bootc"
    fi
    [[ $("$importer/bin/bootc" --version) == "$(jq -er .bootcVersion "$pin")" ]]
    printf '%s\n' "$importer/bin"
    ;;
  *) exit 2 ;;
esac
