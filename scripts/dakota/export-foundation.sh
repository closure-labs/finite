#!/usr/bin/env bash
# Produce one stock-ISO-only closure. No release credentials or VM fixtures.
set -euo pipefail
[[ $# == 1 && -d $1 ]]
work=$(realpath -e -- "$1")
cd "$(dirname -- "${BASH_SOURCE[0]}")/../.."
source scripts/dakota/qualify-iso-home.sh
snapshot=()
if [[ -n ${FINITE_NAMI_SNAPSHOT:-} ]]; then
    catalog=$(realpath -e -- "$FINITE_NAMI_SNAPSHOT")
    snapshot=(--argstr namiSnapshot "$catalog")
fi
tools=$(nix build --file scripts/dakota/home-tools.nix --impure "${snapshot[@]}" --no-link --print-out-paths \
    --no-update-lock-file --no-write-lock-file --max-jobs 1 --cores 2)
[[ $tools =~ ^/nix/store/[0-9a-z]{32}-finite-dakota-home-tools$ ]]
share=$tools/share/finite
cmp "$share/foundation-source.json" "$share/home-manager-template/foundation.json"
check_foundation_pin "$share/home-manager-template" sources/foundation.json "$(jq -er .rev sources/foundation.json)"
jq -e '.foundations | has("bluefin-gnomeos")' "$share/home-profile-catalog.json" >/dev/null
# Finite is the image identity. Its installed session still needs the
# GNOME OS preset instead of the older Bluefin compatibility profile.
jq -e '. == {profile:"finite", foundation:"bluefin-gnomeos", hardware:"generic-x86_64"}' "$share/profile.json" >/dev/null
for program in foundation foundation-configure finite-configure nh yq zenity nami seed-nami-catalog; do
    [[ -x $tools/bin/$program ]]
done
bash tests/dakota/home-first-login.sh "$tools"
nix-store --query --requisites "$tools" > "$work/foundation.paths"
# A second copy can reintroduce the old dependency through a direct installer link.
for program in yq zenity nami; do
    package=$program
    if [[ $program == yq ]]; then package=yq-go; fi
    package_root=$(grep -E "^/nix/store/[0-9a-z]{32}-$package-[0-9]" "$work/foundation.paths")
    [[ $(readlink "$tools/bin/$program") == "$package_root/bin/$program" ]]
done
mapfile -t bundles < <(grep -E '^/nix/store/[0-9a-z]{32}-foundation-helper-source$' "$work/foundation.paths")
[[ ${#bundles[@]} == 1 ]]
check_foundation_bundle "${bundles[0]}" "$share/foundation"
# Verify the selected stable Nami binary and both GC-rooted driver paths.
check_nami_release "$tools" "$tools/bin/nami"
printf 'Foundation Nami release: %s\n' "$(<"$share/nami-version")"
[[ -s $share/nami-catalog/index-vendor-version ]]
mapfile -t rules < "$share/nix-system-graphics.conf"
[[ ${#rules[@]} == 2 ]]
for suffix in "" -32; do
    index=0
    if [[ -n $suffix ]]; then index=1; fi
    rule=${rules[$index]}
    driver=${rule##* }
    [[ $rule == "L+ /run/opengl-driver$suffix - - - - $driver" && -s $driver/lib/dri/swrast_dri.so ]]
    grep -Fxq "$driver" "$work/foundation.paths"
done
mapfile -t paths < "$work/foundation.paths"
nix-store --export "${paths[@]}" | gzip -1n > "$work/foundation.export.gz"
printf '%s\n' "$tools" > "$work/foundation.root"
