#!/usr/bin/env bash
set -euo pipefail

state=${1:-/var/lib/finite-vm}
[[ ! -e "$state/predecessor-labels-prepared" ]] || exit 0
echo 'Preparing historical predecessor Nix and home policy before Nix startup'
FINITE_HOME_CONTEXTS_COMMAND="$state/fix-home-contexts" \
  bash "$state/install-nix-policy"

# The signed stable predecessor predates #431. Upstream deleted its Compass
# formula, so an otherwise healthy fresh test user cannot initialize it.
# Supply the same stock Brewfiles minus that single retired fragment to this
# disposable boot. The bind mount goes away before the candidate or rollback
# boots, and the published predecessor's immutable files are left intact.
if [[ -f $state/predecessor-image ]] &&
   [[ $(<"$state/predecessor-image") == ghcr.io/closure-labs/finite@sha256:feeaed707b57f131ab980cd191631779732638be255549cfa07921b59f572b71 ]]; then
  preinstall=${FINITE_VM_BREW_PREINSTALL_DIR:-/usr/share/ublue-os/homebrew/preinstall.d}
  [[ -f $preinstall/compass.Brewfile && ! -L $preinstall/compass.Brewfile ]]
  fixture=$(mktemp -d "$state/predecessor-preinstall.XXXXXXXX")
  cp -a -- "$preinstall/." "$fixture/"
  rm -- "$fixture/compass.Brewfile"
  mount --options bind,ro -- "$fixture" "$preinstall"
  echo 'Using historical stable Brewfiles without the retired Compass formula for this boot'
fi
touch "$state/predecessor-labels-prepared"
