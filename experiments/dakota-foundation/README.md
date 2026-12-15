# Dakota Foundation workstation experiment

The [signed UKI candidate](uki/README.md) uses this GNOME OS desktop and
documents how to qualify a fresh installation on a separate disk.

Build the native-store derivative from the repository root:

```sh
podman build --tag localhost/finite-dakota-foundation:20261210 experiments/dakota-foundation/native
```

On a workstation provisioned with the matching Dakota pilot Nix kit, the
derivative bind-mounts `/var/home/nix` at `/nix` before the desktop starts
and adds native Nix clients. The kit selects Determinate by default or
community Nix with `--provider community`. Both use the same store layout,
build users and trust settings. The Finite control files remain in
`/var/lib/finite-nix/control`. The image only mounts a directory claimed
by a kit. It never moves a legacy installation or changes its provider.
See the [physical pilot guide](../../docs/dakota-physical-pilot.md) before
using an existing disk.

Confirm that both paths refer to the same directory.

```sh
findmnt --mountpoint /nix
test /nix -ef /var/home/nix
cat /nix/.finite-provider
```

Verify the mount and `nix store info` from the desktop account and its systemd
user manager before activating Foundation with the `bluefin-gnomeos` preset.

When Home Manager derives its activation PATH from `nix-env`, put the installed
runtime's `bin` directory first so it can also resolve `nix-build`:

```sh
read -r nix_runtime < /var/lib/finite-nix/control/runtime
export PATH="$nix_runtime/bin:$PATH"
export NIX_CONF_DIR=/var/lib/finite-nix/control/config NIX_REMOTE=daemon
```

## Permissive SELinux candidate

The [supervisor and garbage collection checks](procfs.md) distinguish
startup process scans from the store daemon's discovery of live paths.

```sh
experiments/dakota-foundation/build-selinux.sh
```

The build evaluates both patched runtime paths from the same Nix expressions
as the kit. It checks the community path against its source pin and rejects
the unmodified installer runtime for this label.
It layers the pinned Fedora 44 targeted policy and the verified Determinate
Nix module and file contexts onto the native-store image. Fedora tools run
with their own dynamic loader and libraries. The early-boot service loads
the policy only when the kernel command line contains `enforcing=0`.

Determinate's installer policy supplies store and socket labels. Its type
enforcement module lets systemd read a symlink. The pilot adds domains for
the supervisor, daemon, and derivation executables, plus labels for the
private daemon root, persistent state, build logs, and sockets.
[Determinate v3.25.0 policy sources](https://github.com/DeterminateSystems/nix-installer/tree/v3.25.0/src/action/linux/selinux)

The Nix socket units require `finite-nix-relabel.service`. Its first run
labels the existing persistent tree before systemd opens the sockets.
The service records the file-context rules' digest and the store directory's
modification time in a root-only extended attribute on `/nix/store`.
An unchanged boot checks the service entry points and startup directories
and skips the store walk. When Nix publishes or removes an output, the next
boot checks the store entries individually. The `restorecon` directory
digests let it skip the contents of previously labeled immutable outputs.
Changing or rolling back the labeling rules triggers a full migration.

After a restore or an offline edit that changes labels inside existing
outputs, removing the receipt requests a full migration on the next boot.

```sh
sudo setfattr -x trusted.finite_nix_relabel /nix/store
```

Dakota's Toolbox sets `/run/host` to `../`. With the daemon's read-only
`/run` bind, systemd therefore stages host release information directly
under the private service root. Startup prepares an empty
`.os-release-stage` directory and checks that the root-owned `os-release`
symlink targets exactly `.os-release-stage/os-release`. A separate label
lets systemd read that link while keeping the private directory protected
against new entries. The test checks the live read-only mount and compares
the service's view with `/usr/lib/os-release`. Nothing changes the host
`/run/host` link.

Dakota's systemd was built with `-SELINUX`, so the policy uses executable labels for
domain transitions. The Determinate companion enters `finite_nix_supervisor_t`.
Its child enters `finite_nix_daemon_t`. Community Nix starts directly in
`finite_nix_daemon_t` without the companion. For each connection it runs
`/proc/self/exe` again. The UKI prepares a root-only copy of the pinned CLI
as `/.finite-nix/build-hook/nix-daemon` inside the service. This gives the
listener and its workers a distinct inode and label. The copy must match
the runtime receipt, and the running daemon must map the verified store
library. The stock ISO still runs the store executable. Build-time checks
test the native and backing paths and reject similarly named runtimes.

After relabeling, a regular file that is itself a hashed store output
uses a separate type so garbage collection can unlink it without
unlinking host `usr_t` files. The daemon cannot change its contents.
Directories, symlinks, nested files and `.lock` paths keep their prior
labels. Executable outputs still enter the builder domain when launched
by the daemon.

The collector accepts new temporary roots from other store workers at
`/nix/var/nix/gc-socket/socket`. Only the daemon creates this socket
and connects to its own listener. Workers can also lock store directories
so that concurrent GC skips active imports. The VM checks the socket label
on both mount paths after collecting with each provider. The daemon can
enumerate the runtime pins in `gcroots/finite-dakota-runtimes` but cannot
change entries in that directory. Both versions of Nix also enumerate
`gcroots/per-user`, even when empty. Only the top directory has a
dedicated label. The daemon can list that directory without gaining
permission to list arbitrary `var_t` directories or to change the index.
The signed NAR
test binds only to loopback port 8008, an HTTP port in the pinned policy.

Changing the login UID alone leaves the systemd user manager in `init_t`.
The UKI includes an opt-in launcher for the confined Fedora `user_t` domain.
Only the disposable activation account selects it through a per-UID drop-in
under `/run`. The launcher checks all four user IDs, enters the confined user
domain and uses `setpriv` to clear both inheritable and ambient capabilities
and set `NoNewPrivileges` before starting `systemd --user`. The pinned
[PAM module](https://github.com/systemd/systemd/blob/v262.2/src/login/pam_systemd.c#L800-L813)
normally supplies `CAP_WAKE_ALARM` to regular user managers. Setting
`NoNewPrivileges` alone leaves that capability in the inherited set.
The test verifies the manager executable, UID, context and privilege flag
before activating Home Manager. It also checks that both the manager and a
child have empty permitted, effective, inheritable and ambient capability
sets. Normal login setup is unchanged.

The disposable user services use journal sockets for output. With
`systemd-run --pipe`, the launcher passed the raw VM evidence port into
the user manager. Nix then probed that character device as a terminal.
The test now checks the child's file descriptors and runs the privilege
and Nix trust checks inside the session. The caller waits for each
service to exit and prefixes diagnostic text from that unit's journal.
Only successful commands can advance the test. The separate audit still
reads both the kernel and audit transports.

The daemon can read systemd units in hashed store outputs to verify
their contents. These units have a separate type from host system units.
The daemon cannot edit either kind. The UKI prepares empty bind targets
before service startup. For build logs, Nix allocates a private PTY and
passes the open slave to the builder. The builder starts a separate session.
The switch test checks that it cannot open the controlling terminal alias
`/dev/tty` and that its stderr reaches the client. The relabel service checks
character device numbers before restoring the standard labels for this alias
and `/dev/zero`. It leaves the console, numbered TTYs and devpts nodes alone.

Both UKI providers opt out of automatic KVM detection and stop a build if
Nix cannot create the sandbox. The existing permissive
pilot still has unresolved access decisions for namespace setup, process
references during collection and removal of relabeled outputs. See the
[process visibility investigation](procfs.md) for scope and controls.

The remote-build hook also uses the Nix multi-call executable. The pilot
gives this root-only helper a separate inode and label so it can use the
daemon database. A derivation invoking the public Nix executable enters
the build domain. Built-in operations that Nix handles without executing a
builder run within the daemon process domain.

The UKI service opts out of Determinate telemetry and sets an empty
`NIX_SENTRY_ENDPOINT`. This prevents the optional Crashpad process from
starting in the builder domain and trying to write the daemon's cache.
Neither setting changes SELinux audit collection.

Local builds still require permissive mode on this image. The pinned Nix runtime
creates a private output store inside a per-derivation chroot under
`/nix/store`. A sandboxed build in a permissive Dakota guest completed,
but the kernel reported that the builder needed to create its output in a
directory labeled like the real store. The policy denies the builder that
access. An enforcing implementation needs to distinguish writable sandbox
outputs from published store objects when Nix moves them into place. The
guest audit also recorded denials during sandbox namespace and mount setup.

After boot, check that the loader and relabel service are active. Connecting
to the Nix store starts the selected service. Expect `finite_nix_supervisor_t`
for Determinate and `finite_nix_daemon_t` for community Nix.

```sh
getenforce
systemctl is-active finite-selinux-policy.service finite-nix-relabel.service
nix store info
pid=$(systemctl show --property=MainPID --value finite-nix-daemon.service)
sudo cat "/proc/$pid/attr/current"
sudo getfattr -n security.selinux /nix/var/nix/db /nix/var/nix/daemon-socket/socket
```

The expected database and socket types are `finite_nix_state_t` and
`finite_nix_socket_t`. Verify Nix builds, Foundation activation and new AVCs
on the permissive deployment. The bundled `restorecon` can show which labels
it would change in the persistent Nix tree.

```sh
bundle=/usr/libexec/finite-selinux
sudo "$bundle/lib/ld-linux-x86-64.so.2" --library-path "$bundle/lib" \
    "$bundle/bin/restorecon" -nRv /var/home/nix
```

From the repository root, query the loaded policy's transitions and access
vectors. The checker covers Nix clients, the supervisor, daemon, build workers,
and the sockets that systemd creates. It also checks that workers cannot write
the daemon's database or enter its domain. It runs in permissive mode.

```sh
sudo bash tests/dakota/selinux-nix-access.sh
```
