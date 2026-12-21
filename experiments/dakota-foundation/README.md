# Dakota Foundation workstation experiment

The [signed UKI candidate](uki/README.md) uses this GNOME OS desktop and
documents how to qualify a fresh installation on a separate disk.

Build the native-store derivative from the repository root.

```sh
podman build --tag localhost/finite-dakota-foundation:local-base experiments/dakota-foundation/native
```

On a workstation provisioned by Finite, the derivative bind-mounts
`/var/home/nix` at `/nix` before the desktop starts and adds native Nix
clients. Both Determinate and community Nix use the same store layout,
build users and trust settings. The Finite control files remain in
`/var/lib/finite-nix/control`. The image only mounts a directory claimed
by Finite. It never moves a legacy installation or changes its provider.

The [Finite GNOME ISO](../../docs/dakota-physical-pilot.md) installs a
Type 1 deployment with both provider choices and the pinned Foundation
tools. Its image includes the native mount unit. Each regular desktop account
gets an editable flake offline. Home Manager activates at first desktop login with network
access. The separate UKI experiment also uses this system-wide mount. Follow the
[UKI installation guidance](uki/README.md#moving-from-the-split-kernel-deployment)
before testing a Foundation UKI on a separate disk.

Confirm that both paths refer to the same directory.

```sh
findmnt --mountpoint /nix
test /nix -ef /var/home/nix
cat /nix/.finite-provider
```

Verify the mount and `nix store info` from the desktop account and its systemd
user manager before activating Foundation with the `bluefin-gnomeos` preset.

When Home Manager derives its activation PATH from `nix-env`, put the installed
runtime's `bin` directory first so it can also resolve `nix-build`.

```sh
read -r nix_runtime < /var/lib/finite-nix/control/runtime
export PATH="$nix_runtime/bin:$PATH"
export NIX_CONF_DIR=/var/lib/finite-nix/control/config NIX_REMOTE=daemon
```

## Native Dakota service isolation

The Foundation UKI uses Bluefin Dakota's GNOME OS base, bootc and a signed
systemd-boot chain with a strict composefs root. The former Fedora SELinux
overlay is retired. Finite no longer loads an extra policy, changes labels
or requests permissive mode on Dakota. The signed Foundation UKI selects
[AppArmor with Dakota's profiles](uki/README.md#apparmor-on-the-foundation-uki).
The [stock Type 1 installer](../../docs/dakota-physical-pilot.md#check-apparmor-after-installation)
also requires the selector in its boot entries. CI compares the exported
files to the pinned Foundation build and verifies live enforcement on both
installed providers. Flatpak
sandboxing protects applications and does not isolate the system Nix daemon.

Both Nix sockets depend on `finite-nix-prepare.service`. Before either
accepts a connection, preparation checks the selected provider, backing
store, executable and library digests, device identities and private
directories. It preserves the GC lock inode and existing roots. The
private build hook and community listener are root-only copies of the
verified runtime. The public client remains in the store.

The daemon runs as root inside a separate mount namespace with
`NoNewPrivileges=yes`, `ProtectSystem=yes` and `PrivateMounts=yes`.
Its view of `/usr`, `/var`, `/run` and the control directory is read-only.
It has a separate tmpfs at `/tmp`, writable binds for `/nix` and
`/etc/nix`, and a private root under `/var/lib/finite-nix`. Dakota's
Toolbox link at `/run/host` resolves into that root. Preparation verifies
the link target for the service's read-only copy of the host OS release
without modifying the host's `/run`.

The daemon can read home directories and see host processes. GC needs
indirect profile links, open files and memory mappings. The Determinate
supervisor also scans process metadata at startup. This behavior persists
with telemetry disabled. See the [trace and GC controls](procfs.md) for
the difference between the two scans. The service settings do not
provide mandatory access control over a privileged daemon.

Both UKI providers require a sandbox with a mapped build user and fail if
a user namespace cannot be created. They disable sandbox fallback and KVM
discovery. The disposable VM checks that a builder cannot see the backing
store, access KVM or open a controlling terminal. A separate user manager
and child activate the exported Foundation generation as an ordinary user
with no inherited, permitted, effective or ambient capabilities. The user
cannot write to the VM evidence port.

After provisioning, check the live service from a desktop account.

```sh
nix store info --store daemon --json
systemctl is-active nix.mount finite-nix-prepare.service finite-nix-daemon.service
systemctl show finite-nix-daemon.service -p MainPID -p NoNewPrivileges -p ProtectSystem -p PrivateMounts
```

Expect `trusted=false` for an ordinary account. Qualification checks the
actual mounts, service processes, signed boot identity and kernel journal
on each provider boot. A missing enforcing AppArmor policy or a reported
Nix denial fails the trial. Switching
and destructive collection tests run only on disposable snapshots. They
preserve real installation markers and guard the live open-file and
mapping cases in both directions.
