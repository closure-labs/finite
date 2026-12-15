#!/usr/bin/env bash
# Exercise the guest receipt and read-only DB checks without provisioning a machine.
set -Eeuo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."
source scripts/dakota/test-provider-switch.sh
source scripts/dakota/provision-nix.sh

scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT
if bash scripts/dakota/test-provider-switch.sh "$scratch" determinate 2>"$scratch/guard"; then
    echo 'Provider switching must require the disposable UKI guest.' >&2
    exit 1
fi

# Model /proc and both bind mounts. Check the worker separately from its
# companion so a wrong root, namespace or sandbox setting is not overlooked.
worker=$scratch/worker
mkdir -p "$worker/ns" "$scratch/state/rootfs" "$scratch/state/control" "$scratch/store"
ln -s "$scratch/state/rootfs" "$worker/root"
ln -s "$scratch/state/control" "$worker/root/.finite-nix"
ln -s "$scratch/store" "$worker/root/nix"
ln -s /proc/self/ns/pid "$worker/ns/pid"
touch "$worker/ns/mnt"
printf 'Uid:\t0\t0\t0\t0\nNoNewPrivs:\t1\n' >"$worker/status"
echo '0::/system.slice/finite-nix-daemon.service' >"$worker/cgroup"
check_worker() { check_uki_daemon "$worker" "$scratch/state" "$scratch/store"; }
for bad in 0 10 '' 1; do
    printf '%s\0' FINITE_DAKOTA_NO_KVM=1 "FINITE_DAKOTA_REQUIRE_USERNS=$bad" >"$worker/environ"
    if [[ $bad == 1 ]]; then
        check_worker
    elif check_worker; then
        exit 1
    fi
done
for path in root/nix root/.finite-nix ns/pid ns/mnt; do
    mv "$worker/$path" "$worker/$path.saved"
    if [[ $path == ns/mnt ]]; then
        ln -s /proc/self/ns/mnt "$worker/$path"
    else
        touch "$worker/$path"
    fi
    if check_worker; then exit 1; fi
    mv -T "$worker/$path.saved" "$worker/$path"
done
for field in cgroup status environ; do
    mv "$worker/$field" "$worker/$field.saved"
    case $field in
        cgroup) echo '0::/system.slice/other.service' >"$worker/cgroup" ;;
        status)
            printf 'Uid:\t0\t0\t0\t0\nNoNewPrivs:\t0\n' >"$worker/status"
            if check_worker; then exit 1; fi
            printf 'Uid:\t0\t1000\t0\t0\nNoNewPrivs:\t1\n' >"$worker/status" ;;
        environ) printf '%s\0' FINITE_DAKOTA_REQUIRE_USERNS=1 >"$worker/environ" ;;
    esac
    if check_worker; then exit 1; fi
    mv "$worker/$field.saved" "$worker/$field"
done
check_worker

# Simulate the guest's root ownership while exercising real socket inodes.
(
    owner=0
    stat() {
        if [[ $2 == %u ]]; then echo "$owner"; else command stat "$@"; fi
    }
    dir=$scratch/gc-socket
    mkdir -m 0755 "$dir" "$scratch/other"
    (cd "$dir" && python3 -I -c 'import socket; socket.socket(socket.AF_UNIX).bind("socket")')
    check_gc_socket "$dir" "$dir/."
    if (owner=1000 check_gc_socket "$dir" "$dir/.") 2>/dev/null; then exit 1; fi
    if check_gc_socket "$dir" "$scratch/other"; then exit 1; fi
    chmod 0777 "$dir"
    if (check_gc_socket "$dir" "$dir/.") 2>/dev/null; then exit 1; fi
    chmod 0755 "$dir"
    mv "$dir/socket" "$dir/target"
    ln -s target "$dir/socket"
    if check_gc_socket "$dir" "$dir/."; then exit 1; fi
)

# Private daemon paths can differ from the host bind mount. A copied
# library or a read-only data mapping must not pass the executable check.
touch "$scratch/library"
ln -s library "$scratch/libnixstore.so"
read -r major minor inode < <(stat -Lc '%Hd %Ld %i' "$scratch/libnixstore.so")
printf '0000-1000 r-xp 00000000 %02x:%02x %s /nix/store/different/path\n' \
    "$major" "$minor" "$inode" >"$scratch/maps"
check_mapped_library "$scratch/libnixstore.so" "$scratch/maps"
cp "$scratch/library" "$scratch/copy"
if check_mapped_library "$scratch/copy" "$scratch/maps"; then exit 1; fi
# Btrfs can report a different device in maps. The inode alone cannot
# distinguish different subvolumes, so require the actual mapped file.
mkdir "$scratch/map_files"
printf '0000-1000 r-xp 00000000 ff:ffff %s /nix/store/different/path\n' "$inode" >"$scratch/maps"
if check_mapped_library "$scratch/library" "$scratch/maps"; then exit 1; fi
ln -s ../copy "$scratch/map_files/0000-1000"
if check_mapped_library "$scratch/library" "$scratch/maps"; then exit 1; fi
ln -sfn ../library "$scratch/map_files/0000-1000"
check_mapped_library "$scratch/libnixstore.so" "$scratch/maps"
sed -i 's/r-xp/r--p/' "$scratch/maps"
if check_mapped_library "$scratch/library" "$scratch/maps"; then exit 1; fi

# The second daemon may add registrations and migrations. The reverse
# transition must retain them, not merely restore a copy of the original DB.
database() {
    python3 -I - "$scratch/db.sqlite" "$1" <<'PY'
import sqlite3
import sys

with sqlite3.connect(sys.argv[1]) as store:
    store.executescript(sys.argv[2])
PY
}
db_check() {
    check_database "$scratch" "$scratch/witness.json"
}
expect_rejected() {
    if db_check >"$scratch/rejected" 2>&1; then
        echo 'Accepted an incompatible shared Nix database.' >&2
        exit 1
    fi
}
echo 10 >"$scratch/schema"
database "CREATE TABLE ValidPaths (path text PRIMARY KEY, hash text);
    INSERT INTO ValidPaths VALUES ('/nix/store/original','original-hash');"
db_check
database "CREATE TABLE SchemaMigrations (migration text PRIMARY KEY);
    INSERT INTO SchemaMigrations VALUES ('migration');
    INSERT INTO ValidPaths VALUES ('/nix/store/alternate','alternate-hash');"
db_check
echo 11 >"$scratch/schema"
expect_rejected
echo 10 >"$scratch/schema"
database "DELETE FROM SchemaMigrations;"
expect_rejected
database "INSERT INTO SchemaMigrations VALUES ('migration');
    UPDATE ValidPaths SET hash='changed' WHERE path='/nix/store/original';"
expect_rejected
database "UPDATE ValidPaths SET hash='original-hash' WHERE path='/nix/store/original';"
db_check
cp "$scratch/db.sqlite" "$scratch/replacement"
mv "$scratch/replacement" "$scratch/db.sqlite"
expect_rejected

# Stub all guest access, including both download tests. Failure of one test
# must not skip the other test or the attempt to return to the first provider.
kit=$scratch
observe() { runtime=$1; echo "$1 $2" >>"$scratch/events"; }
change_provider() { echo "$1 to $2" >>"$scratch/events"; }
as_user() { echo "resume $runtime" >>"$scratch/events"; [[ $runtime != "$resume_failure" ]]; }
timeout() {
    [[ ${*: -1} == --check-rejection ]] || return 1
    echo "signed $runtime" >>"$scratch/events"
    [[ $runtime != "$signed_failure" ]]
}
for from in determinate community; do
    via=community
    if [[ $from == community ]]; then via=determinate; fi
    for test in pass resume signed both; do
        resume_failure=
        signed_failure=
        if [[ $test == resume || $test == both ]]; then resume_failure=$from; fi
        if [[ $test == signed || $test == both ]]; then signed_failure=$via; fi
        : >"$scratch/events"
        status=pass
        round_trip "$from" >"$scratch/log" || status=fail
        if [[ $test == pass ]]; then [[ $status == pass ]]; else [[ $status == fail ]]; fi
        diff -u - "$scratch/events" <<EXPECTED
$from initial
resume $from
signed $from
$from to $via
$via alternate
resume $via
signed $via
$via to $from
$from restored
EXPECTED
        diff -u <(printf '%s\n' "$from" "$via") <(awk '/^FINITE_UKI_VM_DOWNLOADS / {print $2}' "$scratch/log")
        grep '^FINITE_UKI_VM_ROUNDTRIP ' "$scratch/log" | cut -d' ' -f2- |
            jq -e --arg from "$from" --arg via "$via" --arg kind "$test" '
                .from == $from and .via == $via and .restored == $from and
                .completedResume == ($kind == "pass" or $kind == "signed") and
                .signedNars == ($kind == "pass" or $kind == "resume")' >/dev/null
    done
done
