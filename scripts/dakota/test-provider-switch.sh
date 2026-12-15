#!/usr/bin/env bash
# Test-only. The harness boots the *whole disk* with QEMU snapshot=on for this
# phase. No transition code or test credentials belong in the provisioning kit.
set -Eeuo pipefail

# Preserve each prior live NAR and migration, including those added by the
# intervening provider. A schema number alone doesn't describe a compatible DB.
check_database() {
    python3 -I - "$1" "$2" <<'PY'
import json
from pathlib import Path
import sqlite3
import sys

directory, witness = map(Path, sys.argv[1:])
db = directory / "db.sqlite"
assert (directory / "schema").read_text().strip() == "10"
with sqlite3.connect(db.as_uri() + "?mode=ro", uri=True) as store:
    assert store.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    assert not store.execute("PRAGMA foreign_key_check").fetchall()
    paths = dict(store.execute("SELECT path, hash FROM ValidPaths"))
    assert paths and all(paths.values())
    migrations = []
    if store.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='SchemaMigrations'").fetchone():
        migrations = sorted(row[0] for row in store.execute("SELECT migration FROM SchemaMigrations"))
if witness.exists():
    old = json.loads(witness.read_text())
    assert db.stat().st_ino == old["inode"], "Provider replaced the shared database"
    assert old["paths"].items() <= paths.items(), "Live NARs changed or disappeared"
    assert set(old["migrations"]) <= set(migrations), "A database migration disappeared"
witness.write_text(json.dumps(dict(inode=db.stat().st_ino, paths=paths, migrations=migrations)))
print("Checked", len(paths), "live NARs and migrations", migrations)
PY
}

as_user() {
    setpriv --reuid=finite-qa --regid="$(id -g finite-qa)" --init-groups \
        env -i HOME="$home" USER=finite-qa PATH=/usr/bin:/bin "$@"
}

# Hold the socket open to check the actual re-exec, its mounts and mapped
# library using the same checks as the listener.
check_community_worker() {
    python3 -I - "$1" "$kit/provision-nix.sh" "$state/control/runtime.json" <<'PY'
import os
from pathlib import Path
import socket
import subprocess
import sys

listener = Path("/proc") / sys.argv[1] / "exe"
group = Path("/sys/fs/cgroup/system.slice/finite-nix-daemon.service/cgroup.procs")
name = f"nix-daemon.worker-{os.getpid()}".encode()
with socket.socket(socket.AF_UNIX) as connection:
    connection.settimeout(5)
    connection.connect("/nix/var/nix/daemon-socket/socket")
    # Nix worker protocol WORKER_MAGIC_1 and WORKER_MAGIC_2. Wait for the
    # server's greeting so we cannot race its dynamic loader or inspect a fork
    # that has yet to exec. It blocks waiting for the client protocol version.
    connection.sendall((0x6E697863).to_bytes(8, "little"))
    with connection.makefile("rb") as reply:
        assert reply.read(8) == (0x6478696F).to_bytes(8, "little"), "Bad Nix worker greeting"
        assert len(reply.read(8)) == 8, "Missing Nix worker version"
    for pid in group.read_text().split():
        worker = Path("/proc") / pid
        try:
            args = (worker / "cmdline").read_bytes().split(b"\0")
        except FileNotFoundError:
            continue
        if args[0] == name and b"--process-ops" in args:
            assert (worker / "exe").samefile(listener), "Unexpected community worker executable"
            subprocess.run(["bash", "-eu", "-c", 'source "$1"; check_provider_runtime "$2" "$3" uki',
                            "verify-worker", sys.argv[2], pid, sys.argv[3]], check=True)
            print("Verified community Nix worker runtime")
            sys.exit(0)
    sys.exit("No community daemon worker for the test connection")
PY
}

check_provider() {
    local expected=$1 pid features payload=$kit/usr/lib/finite/dakota-nix/payload
    [[ /nix -ef /var/home/nix && $(< /nix/.finite-provider) == "$expected" ]]
    if [[ $expected == community ]]; then payload+=-community; fi
    cmp "$payload/runtime.json" "$state/control/runtime.json"
    runtime=$(< "$state/control/runtime")
    jq -e --arg name "$expected" --arg path "$runtime" \
        '.provider == $name and .runtime == $path' "$state/control/runtime.json" >/dev/null
    as_user nix store info --store daemon --json | jq -e '.url == "daemon" and .trusted == false' >/dev/null
    systemctl is-active --quiet finite-nix-prepare.service
    pid=$(systemctl show --value --property=MainPID finite-nix-daemon.service)
    [[ $pid =~ ^[1-9][0-9]*$ ]]
    check_provider_runtime "$pid" "$state/control/runtime.json" uki
    features=$(as_user nix config show system-features)
    [[ -n $features && " $features " != *" kvm "* ]]
    if [[ $expected == determinate ]]; then
        [[ /proc/$pid/exe -ef "$state/control/determinate-nixd" ]]
        grep -zFxq 'DETSYS_IDS_TELEMETRY=disabled' "/proc/$pid/environ"
        grep -zFxq 'NIX_SENTRY_ENDPOINT=' "/proc/$pid/environ"
        systemctl is-active --quiet finite-nix-companion.socket
    else
        [[ /proc/$pid/exe -ef "$state/control/build-hook/nix-daemon" ]]
        check_community_worker "$pid"
        [[ ! -e $state/control/determinate-nixd && ! -S /nix/var/determinate/determinate-nixd.socket ]]
    fi
}

# Collect a single-file output and a directory tree containing a systemd
# unit. Never install the fixture as a host unit.
add_dead_outputs() {
    local tree=$scratch/finite-gc-unit unit
    printf '%s\n' 'Unreferenced GC fixture' >"$scratch/finite-gc-file"
    dead_file=$(nix-store --store daemon --add "$scratch/finite-gc-file")
    [[ $dead_file =~ ^/nix/store/[0-9a-df-np-sv-z]{32}-finite-gc-file$ ]]
    [[ -f $dead_file && ! -L $dead_file && $(stat -c %h "$dead_file") == 1 ]]
    mkdir -p "$tree/lib/systemd/system"
    printf '%s\n' '# Unreferenced GC fixture' >"$tree/lib/systemd/system/finite-gc.service"
    dead_unit=$(nix-store --store daemon --add "$tree")
    [[ $dead_unit =~ ^/nix/store/[0-9a-df-np-sv-z]{32}-finite-gc-unit$ ]]
    unit=$dead_unit/lib/systemd/system/finite-gc.service
    [[ -f $unit && $(realpath -e "$unit") == "$unit" ]]
    cmp "$scratch/finite-gc-file" "$dead_file"
    cmp "$tree/lib/systemd/system/finite-gc.service" "$unit"
    as_user nix-store --store daemon --verify-path "$dead_unit" "$dead_file"
}

# Nix creates a shared socket during GC. Its directory must prevent other
# users from replacing it. Both views of the store must reach the same inode.
check_gc_socket() {
    local dir=$1 backing=$2
    check_directory "$dir"
    check_directory "$backing"
    [[ $dir -ef $backing && -S $dir/socket && ! -L $dir/socket &&
       $dir/socket -ef $backing/socket && $(stat -c %u "$dir/socket") == 0 ]]
}

# Run outside the daemon service. Profile links alone cannot detect a GC
# that lost sight of other processes, e.g. after a PID namespace change.
check_live_gc_roots() {
    as_user python3 -I - <<'PY'
import mmap
import os
from pathlib import Path
import subprocess
import tempfile


def store(*args):
    return subprocess.check_output(["nix-store", "--store", "daemon", *args], text=True)


with tempfile.TemporaryDirectory() as tmp:
    sources = [Path(tmp) / f"finite-gc-{name}" for name in ("fd", "mapping", "dead")]
    for path in sources:
        path.write_text(path.name)
    opened, mapped, dead = map(Path, store("--add", *sources).splitlines())
    store("--check-validity", opened, mapped, dead)

# Each reference is independent. Close the mapping's original descriptor
# and don't let mmap duplicate it. The GC client inherits neither descriptor.
with mapped.open("rb") as source:
    mapping = mmap.mmap(source.fileno(), 0, access=mmap.ACCESS_READ, trackfd=False)
with mapping, opened.open("rb") as handle:
    store("--gc")
    assert not dead.exists(), "GC skipped the unreferenced control"
    assert opened.exists() and os.path.samefile(opened, handle.fileno()), "GC removed an open file"
    assert mapped.exists() and mapped.read_bytes() == mapping[:], "GC removed a mapped file"
    store("--check-validity", opened, mapped)

store("--gc")
assert not opened.exists() and not mapped.exists(), "GC retained released references"
PY
}

observe() {
    local provider=$1 phase=$2 output dead_unit dead_file
    check_provider "$provider"
    # Distinct derivations force a real sandbox build by each daemon. These
    # paths are visible to the daemon but must be absent inside the sandbox.
    output=$(as_user nix-build --out-link "$home/$phase" --option substitute false --argstr provider "$provider" \
        --argstr phase "$phase" --expr "$(cat <<'NIX'
{ phase, provider }: derivation {
  name = "finite-switch-" + phase;
  system = builtins.currentSystem;
  builder = "/bin/sh";
  args = [ "-ec" ''
    test ! -e /.finite-nix
    test ! -e /var/home/nix
    test ! -e /nix/var/nix/db
    test ! -e /dev/kvm
    # Both providers start a new session. The alias is present but must
    # never open a controlling terminal from the host.
    test -c /dev/tty
    if (exec 3</dev/tty) 2>/dev/null; then exit 1; fi
    case "${provider}" in community|determinate) ;; *) exit 1 ;; esac
    # Nix writes this account after mapping the host build UID and GID.
    mapped=no
    while IFS=: read -r name pwd_field uid gid rest; do
      if test "$name" = nixbld; then
        test "$uid:$gid" = 1000:100
        mapped=yes
      fi
    done < /etc/passwd
    test "$mapped" = yes
    echo "finite-switch-log-${phase}" >&2
    echo built > "$out"
  '' ];
}
NIX
)" 2>"$scratch/build-$phase.log") || { cat "$scratch/build-$phase.log" >&2; return 1; }
    cat "$scratch/build-$phase.log" >&2
    grep -Fq "finite-switch-log-$phase" "$scratch/build-$phase.log"
    [[ $output =~ ^/nix/store/[0-9a-z]{32}-finite-switch-$phase$ && $(< "$output") == built ]]
    # Only the snapshot is collected. Verify the Foundation activation and
    # the complete surviving store via the current daemon.
    add_dead_outputs
    check_live_gc_roots
    check_gc_socket /nix/var/nix/gc-socket /var/home/nix/var/nix/gc-socket
    [[ ! -e $dead_file && ! -L $dead_file ]]
    [[ ! -e $dead_unit && ! -L $dead_unit ]]
    echo "FINITE_UKI_VM_LIVE_GC $provider $phase"
    nix-store --verify --check-contents
    [[ -L $home/.finite-qa && $(< "$home/.finite-qa") == foundation ]]
    [[ $(realpath -e "$home/.finite-qa") == /nix/store/* ]]
    [[ -L $profile && $(realpath -e "$profile") == "$generation" && $(readlink "$profile") == "$link" ]]
    as_user nix-store --check-validity "$generation" "$output"
    check_database /nix/var/nix/db "$scratch/store.json"
}

check_downloads() {
    echo "FINITE_UKI_VM_DOWNLOADS $runtime"
    # Collect both failures and still run the reverse transition. A failed or
    # inconclusive control prevents qualification, even if rollback succeeds.
    as_user timeout 180 env FINITE_DAKOTA_NO_KVM=1 python3 -I "$kit/completed-resume-416.py" "$runtime/bin" || resumed=false
    FINITE_DAKOTA_NO_KVM=1 timeout 200 python3 -I "$kit/check-native-nix-nars.py" --runtime "$runtime" --check-rejection || signed=false
}

change_provider() {
    local from=$1 to=$2 payload=$kit/usr/lib/finite/dakota-nix/payload
    local sockets=(finite-nix-daemon.socket)
    if [[ $from == determinate ]]; then
        sockets+=(finite-nix-companion.socket)
        payload+=-community
    fi
    [[ $(< "$payload/provider") == "$to" ]]
    # The public interface must reject a mismatching installed provider.
    if bash "$kit/provision-nix.sh" "$kit" --provider "$to"; then
        echo 'A regular provision unexpectedly replaced the installed provider.' >&2
        return 1
    fi
    check_provider "$from"
    systemctl stop "${sockets[@]}" finite-nix-daemon.service finite-nix-prepare.service
    systemctl disable "${sockets[@]}"
    # Save control metadata, never copy, format or recreate the database.
    mv -T "$state" "$scratch/$from"
    for unit in "${sockets[@]}" finite-nix-daemon.service; do
        mv "/etc/systemd/system/$unit" "$scratch/$from/"
    done
    systemctl daemon-reload

    # Simulate the interrupted installation state only in this guest. Reuse
    # the verified kit's normal resume, seeding, preparation and activation paths.
    install -d -m 0755 "$state/control"
    install -m 0444 "$payload/runtime.json" "$state/control/runtime.json"
    printf '%s\n' "$to" >/var/home/nix/.finite-provider
    bash "$kit/provision-nix.sh" "$kit" --provider "$to"
}

round_trip() {
    local original=$1 other signed=true resumed=true
    case $original in
        determinate) other=community ;;
        community) other=determinate ;;
        *) return 1 ;;
    esac
    observe "$original" initial
    check_downloads
    change_provider "$original" "$other"
    observe "$other" alternate
    check_downloads
    change_provider "$other" "$original"
    observe "$original" restored
    echo "FINITE_UKI_VM_ROUNDTRIP $(jq -cn --arg from "$original" --arg via "$other" \
        --argjson signed "$signed" --argjson resumed "$resumed" \
        '{from:$from,via:$via,restored:$from,databaseSchema:10,signedNars:$signed,
          completedResume:$resumed,profiles:true,sandbox:true}')"
    [[ $signed == true && $resumed == true ]]
}

if [[ ${BASH_SOURCE[0]} != "$0" ]]; then return; fi
trap 'echo "Provider round trip failed at line $LINENO" >&2' ERR
[[ $# == 2 && $EUID == 0 && $1 == /run/finite-qa-kit && $2 =~ ^(community|determinate)$ ]]
[[ $(systemd-detect-virt --vm) =~ ^(kvm|qemu)$ ]]
[[ $(< /sys/class/dmi/id/product_name) == 'Finite Dakota UKI Test' ]]
[[ $(< /sys/class/block/vda/serial) == finite-uki-target ]]
[[ $(< "${CREDENTIALS_DIRECTORY:?}/finite-provider-roundtrip") == "$2" ]]
kit=$1
media=/dev/disk/by-id/virtio-finite-dakota-nix
[[ -b $media && $(blockdev --getro "$media") == 1 && $media -ef $(findmnt -nro SOURCE --mountpoint "$kit") ]]
source "$kit/provision-nix.sh"
[[ /nix -ef /var/home/nix && $(< /nix/.finite-provider) == "$2" ]]
state=/var/lib/finite-nix
scratch=$(mktemp -d /var/lib/finite-roundtrip.XXXXXXXX)
home=/var/home/finite-qa
[[ $(getent passwd finite-qa | cut -d: -f6) == "$home" ]]
profile=$home/.local/state/nix/profiles/home-manager
if [[ ! -L $profile ]]; then profile=/nix/var/nix/profiles/per-user/finite-qa/home-manager; fi
link=$(readlink "$profile")
generation=$(realpath -e "$profile")
[[ $generation == /nix/store/* && $generation == "$(< /var/lib/finite-uki-qa/home)" ]]
round_trip "$2"
