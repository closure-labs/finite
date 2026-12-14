#!/usr/bin/env bash
# Pure selection checks and an offline migration of a disposable fixture.
set -euo pipefail
cd "$(dirname -- "${BASH_SOURCE[0]}")/../.."
source scripts/dakota/provision-nix.sh
source scripts/dakota/provision-nix-migrate.sh
work=$(mktemp -d)
trap 'chmod -R u+w "$work"; rm -rf -- "$work"' EXIT
reject() {
  if ("$@") >"$work/error" 2>&1; then echo "Accepted $*" >&2; exit 1; fi
}
select_provider kit
[[ $provider == determinate && $migrate == false ]]
select_provider kit --provider community
[[ $provider == community && $migrate == false ]]
select_provider kit --migrate-storage
[[ $provider == determinate && $migrate == true ]]
reject select_provider kit --provider other
reject select_provider kit --provider community --migrate-storage
reject select_provider kit --switch
state=$work/state
units=$work/units
data=$work/home/nix
control=$state/control
receipt=$work/runtime.json
runtime=/nix/store/0123456789abcdef0123456789abcdef-determinate-nix-3.25.0
mkdir -p "$control" "$units" "$work/home"
jq -n --arg runtime "$runtime" '{schema:1,runtime:$runtime,provider:"determinate"}' >"$receipt"
validate_data "$data" "$control" determinate "$receipt"
ln -s "$work/missing" "$data"
reject validate_data "$data" "$control" determinate "$receipt"
unlink "$data"
mkdir "$data"
reject validate_data "$data" "$control" determinate "$receipt"
echo determinate >"$data/.finite-provider"
reject validate_data "$data" "$control" determinate "$receipt"
cp "$receipt" "$control/runtime.json"
validate_data "$data" "$control" determinate "$receipt"
reject validate_data "$data" "$control" community "$receipt"
reject validate_data "$data" "$control" determinate /dev/null
touch "$control/ready"
mv "$data" "$state/data"
reject validate_data "$data" "$control" determinate "$receipt"
mkdir -p "$state/data/var/nix/db"
echo database >"$state/data/var/nix/db/db.sqlite"
ln "$state/data/var/nix/db/db.sqlite" "$state/data/hardlink"
ln -s /nix/store/example "$state/data/profile"
touch "$units"/finite-nix-{daemon.service,daemon.socket,companion.socket}
# No system manager, host accounts or real mounts are involved.
check_directory() { [[ -d $1 && ! -L $1 ]]; }
mountpoint() { return 1; }
systemctl() { echo "$*" >>"$work/units.log"; }
migrate() { migrate_storage "$state" "$data" "$units" "$receipt" "$runtime"; }
mkdir "$data"
reject migrate
rmdir "$data"
echo community >"$state/data/.finite-provider"
reject migrate
[[ ! -e $work/units.log ]]
echo determinate >"$state/data/.finite-provider"
migrate
[[ $(< "$work/units.log") == 'stop finite-nix-daemon.socket finite-nix-companion.socket finite-nix-daemon.service' ]]
validate_data "$data" "$control" determinate "$receipt"
[[ -f $state/legacy-storage/control/ready && ! -e $control/ready && ! -e $state/data ]]
[[ $data/var/nix/db/db.sqlite -ef $data/hardlink && $(readlink "$data/profile") == /nix/store/example ]]
echo next >"$data/hardlink"
[[ $(< "$state/legacy-storage/data/hardlink") == database ]]
reject migrate
