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

# Emulate root ownership only for the private target in this unprivileged fixture.
(
  root=$work/private
  mkdir -p "$root/etc" "$root/run/systemd/resolve"
  target=$root/etc/resolv.conf
  host=$work/resolv.conf
  stub=$root/run/systemd/resolve/stub-resolv.conf
  stat() {
    if [[ $* == "-c %u:%g:%h -- $target" ]]; then
      printf '%s:0:%s\n' "${fixture_uid:-0}" "$(command stat -c %h "$target")"
    else
      command stat "$@"
    fi
  }
  touch "$host"
  [[ $(prepare_resolver "$host" "$target") == '-/etc/resolv.conf:/etc/resolv.conf' ]]
  [[ ! -e $target && ! -L $target ]]
  ln -sfT /run/systemd/resolve/stub-resolv.conf "$host"
  bind=$(prepare_resolver "$host" "$target")
  [[ -z $bind && -L $target && ! -e $target ]]
  printf 'first\n' > "$stub"
  [[ $(< "$target") == first ]]
  printf 'second\n' > "$stub.new"
  mv -T "$stub.new" "$stub"
  [[ $target -ef $stub && $(< "$target") == second ]]
  ln -sfT ../run/systemd/resolve/stub-resolv.conf "$host"
  prepare_resolver "$host" "$target"
  ln -P "$target" "$root/alias"
  reject prepare_resolver "$host" "$target"
  ln -sfT /run/other "$target"
  reject prepare_resolver "$host" "$target"
  ln -sfT $'../run/systemd/resolve/stub-resolv.conf\n' "$target"
  reject prepare_resolver "$host" "$target"
  rm "$target"
  printf 'preserve\n' > "$target"
  reject prepare_resolver "$host" "$target"
  [[ $(< "$target") == preserve ]]
  : > "$target"
  chmod 0666 "$target"
  reject prepare_resolver "$host" "$target"
  chmod 0644 "$target"
  fixture_uid=1000 reject prepare_resolver "$host" "$target"
  ln "$target" "$root/other"
  reject prepare_resolver "$host" "$target"
  unlink "$root/other"
  prepare_resolver "$host" "$target"
  [[ -L $target && $target -ef $stub ]]
)

# An inactive unit declares a directory. An active bind can report /dev/vda3
# for both the intended store and a different directory on the same volume.
(
  mkdir "$work/mount" "$work/unrelated"
  ln -s mount "$work/symlink"
  mounted=false
  active=false
  what=$work/mount
  mountpoint() { "$mounted"; }
  systemctl() {
    case "$*" in
      'show -p What --value nix.mount') echo "$what" ;;
      'is-active --quiet nix.mount') "$active" ;;
      *) return 1 ;;
    esac
  }
  check_native_mount "$work/mount" "$work/mount"
  what=/dev/vda3
  reject check_native_mount "$work/mount" "$work/mount"
  mounted=true
  reject check_native_mount "$work/mount" "$work/mount"
  active=true
  check_native_mount "$work/mount" "$work/mount/."
  reject check_native_mount "$work/mount" "$work/unrelated"
  reject check_native_mount "$work/mount" "$work/symlink"
  reject check_native_mount "$work/symlink" "$work/mount"
)

# Exercise both patched closures without executing the staged binaries.
for name in community determinate; do
  package=nix
  version=2.36.1
  if [[ $name == determinate ]]; then package=determinate-nix; version=3.25.0; fi
  runtime=/nix/store/0123456789abcdef0123456789abcdef-$package-$version
  library=/nix/store/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-$package-store-$version/lib/libnixstore.so
  store=$work/$name
  bin=$store/${runtime##*/}/bin
  lib=$store/${library#/nix/store/}
  receipt=$work/runtime.json
  pin=$work/pin.json
  mkdir -p "$bin" "${lib%/*}"
  printf executable > "$bin/nix"
  for tool in nix-store nix-daemon nix-prefetch-url; do ln -s nix "$bin/$tool"; done
  printf library > "$lib.$version"
  ln -s "libnixstore.so.$version" "$lib"
  jq -n --arg runtime "$runtime" --arg version "$version" '
    {schema:1, architecture:"x86_64-linux", version:$version, runtime:$runtime,
     installer:{runtime:"/nix/store/unpatched"}, determinateNixd:{version:$version,sha256:("c"*64)},
     nativeBackport:{revision:("d"*40),patchSha256:("e"*64),patchedSourceSha256:("f"*64)}}' >"$pin"
  jq --arg provider "$name" --arg library "$library" \
    --arg binary "$(sha256sum <"$bin/nix" | cut -d" " -f1)" \
    --arg digest "$(sha256sum <"$lib" | cut -d" " -f1)" '
    {schema, runtime, version, provider:$provider, library:$library, binarySha256:$binary, librarySha256:$digest,
     sourceRevision:.nativeBackport.revision,patchSha256:.nativeBackport.patchSha256,
     patchedSourceSha256:.nativeBackport.patchedSourceSha256} +
    (if $provider == "determinate" then {companionSha256:.determinateNixd.sha256} else {} end)' "$pin" >"$receipt"
  verify_runtime_receipt "$name" "$runtime" "$pin" "$receipt"
  verify_runtime_files "$store" "$receipt"
  for digest in binarySha256 librarySha256; do
    jq --arg field "$digest" '.[$field] = "a"*64' "$receipt" > "$work/mismatch"
    verify_runtime_receipt "$name" "$runtime" "$pin" "$work/mismatch"
    reject verify_runtime_files "$store" "$work/mismatch"
  done
  verify_runtime_files "$work/empty" "$receipt" partial
  reject verify_runtime_files "$work/empty" "$receipt"
  for mutation in '.sourceRevision="a"*40' '.patchSha256="a"*64' '.patchedSourceSha256="a"*64' \
      'del(.librarySha256)' '.library |= sub("store-";"store-other-")' '.provider="other"' \
      '.companionSha256="a"*64' 'del(.library)'; do
    jq "$mutation" "$receipt" > "$work/invalid"
    reject verify_runtime_receipt "$name" "$runtime" "$pin" "$work/invalid"
  done
  if [[ $name == community ]]; then
    private=$work/nix-daemon
    cp "$bin/nix" "$private"
    ln -s "$private" "$work/running"
    check_private_daemon "$work/running" "$private" "$bin/nix"
    reject check_private_daemon "$bin/nix" "$private" "$bin/nix"
    reject check_private_daemon "$work/running" "$work/running" "$bin/nix"
    reject check_private_daemon "$bin/nix" "$bin/nix" "$bin/nix"
    echo tampered > "$private"
    reject check_private_daemon "$work/running" "$private" "$bin/nix"
    for mutation in '.runtime = .installer.runtime' '.installer.runtime = .runtime'; do
      jq "$mutation" "$pin" > "$work/invalid"
      reject verify_runtime_receipt "$name" "$runtime" "$work/invalid" "$receipt"
    done
  fi
  echo tampered >"$lib"
  reject verify_runtime_files "$store" "$receipt"
  reject verify_runtime_files "$store" "$receipt" partial
  printf library >"$lib"
  echo tampered >"$bin/nix"
  reject verify_runtime_files "$store" "$receipt"
  printf executable >"$bin/nix"
  unlink "$bin/nix-daemon"
  cp "$bin/nix" "$bin/nix-daemon"
  reject verify_runtime_files "$store" "$receipt"
done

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
