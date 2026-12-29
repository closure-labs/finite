#!/usr/bin/env bash
# Run as a regular user on Linux with unprivileged user namespaces enabled.
# Pass the result of nix build --file scripts/dakota/home-tools.nix --impure --print-out-paths.
set -euo pipefail
[[ $# == 1 && $EUID != 0 ]]
tools=$(realpath -e -- "$1")
seed=$tools/bin/seed-nami-catalog
nami=$tools/bin/nami
rev=$(<"$tools/share/finite/nami-catalog/index-vendor-version")
[[ -x $seed && -x $nami && $rev =~ ^[0-9a-f]{12}$ ]]
scratch=$(mktemp -d)
daemon=
stop_daemon() {
  if [[ -n $daemon ]]; then
    kill "$daemon" 2>/dev/null || :
    wait "$daemon" || :
    daemon=
  fi
}
trap 'stop_daemon; rm -rf -- "$scratch"' EXIT
export HOME=$scratch/home
export XDG_CONFIG_HOME=$HOME/.config XDG_STATE_HOME=$HOME/.local/state
export XDG_DATA_HOME=$HOME/.local/share XDG_CACHE_HOME=$HOME/.cache
unset NAMI_NO_MIGRATE
mkdir "$HOME"

# Only the seeder and daemon see UID 0. Both those commands and the
# desktop client have no network and keep their state under NAMI_ROOT.
for location in nix/var/nami nami; do
  export NAMI_ROOT=$scratch/$location
  mkdir -p "$NAMI_ROOT/nix" "$NAMI_ROOT/$location"
  catalog=$NAMI_ROOT/$location/state/catalog
  unshare --user --map-root-user --net "$seed" "$nami"
  [[ -s $catalog/index.json && -s $catalog/catalog-seen.json ]]
  [[ $(<"$catalog/index-source") == https://namios.dev/menu/nixos-unstable ]]
  [[ $(<"$catalog/index-resolved") == "https://namios.dev/menu/$rev/index-x86_64-linux.json.xz" ]]
  for source in drvs versions; do
    [[ $(<"$catalog/$source-source") == "https://namios.dev/menu/$rev/$source" ]]
  done

  # Simulate loss of power after local import and before publishing the
  # refresh channel. A later service restart must preserve the active channel.
  if [[ $location == nami ]]; then
    : > "$catalog/index-source"
  else
    printf '/nix/store/interrupted-finite-nami-catalog-%s/index-x86_64-linux.json.xz' "$rev" > "$catalog/index-source"
  fi
  unshare --user --map-root-user --net "$seed" "$nami"
  [[ $(<"$catalog/index-source") == https://namios.dev/menu/nixos-unstable ]]
  unshare --user --map-root-user --net "$seed" "$(type -P false)"

  unshare --user --map-root-user --net "$nami" daemon &
  daemon=$!
  for ((attempt=0; attempt<100; attempt++)); do
    if [[ -S $NAMI_ROOT/run/nami/daemon.sock ]]; then break; fi
    kill -0 "$daemon"
    sleep 0.1
  done
  [[ -S $NAMI_ROOT/run/nami/daemon.sock ]]
  timeout 30 unshare --user --net "$nami" status --json |
    jq -e '.daemon == true and .catalog.packages > 0' >/dev/null
  timeout 30 unshare --user --net "$nami" info --json ripgrep |
    jq -e 'length == 1 and .[0].attr == "ripgrep" and (.[0].version | strings | length > 0)' >/dev/null
  stop_daemon
  echo "Offline Nami catalog $rev worked with /$location"
done
