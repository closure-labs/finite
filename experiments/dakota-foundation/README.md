# Dakota Foundation workstation experiment

Build the native-store derivative from the repository root:

```sh
podman build --tag localhost/finite-dakota-foundation:20261210 experiments/dakota-foundation/native
```

On a workstation provisioned with the Dakota pilot Nix kit, the derivative
bind-mounts the existing store at `/nix` before the desktop starts and adds
native Nix clients. It uses the pilot's daemon, build users and configuration.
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

```sh
experiments/dakota-foundation/build-selinux.sh
```

This layers the pinned Fedora 44 targeted policy and the verified Determinate
Nix module and file contexts onto the native-store image. Fedora tools run
with their own dynamic loader and libraries. The early-boot service loads
the policy only when the kernel command line contains `enforcing=0`.

The candidate needs a permissive boot test. Dakota's systemd is built with
`-SELINUX`. Verify the policy service, PID 1 and service contexts, composefs
labels, GNOME login, Nix builds, Foundation activation, and AVC denials before
considering enforcing mode. Audit proposed labels for the persistent Nix tree
with the bundled `restorecon` in dry-run mode:

```sh
bundle=/usr/libexec/finite-selinux
sudo "$bundle/lib/ld-linux-x86-64.so.2" --library-path "$bundle/lib" \
    "$bundle/bin/restorecon" -nRv /var/lib/finite-nix/data
```
