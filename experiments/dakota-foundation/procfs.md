# Process visibility during Nix garbage collection

The policy results below document an earlier experiment with a Fedora
SELinux overlay. Current Dakota images inherit the vendor settings and
[verify service isolation](README.md#native-dakota-service-isolation).
The startup scan and live GC requirements still apply.

The [Determinate UKI trial](https://github.com/closure-labs/finite/actions/runs/49301365365/job/151750393896)
reported 6,597 unexpected procfs denials from `finite_nix_supervisor_t`
on the first boot alone. This was a permissive guest. Each count represents
an audit event, and multiple events can refer to the same process.

## Supervisor startup

In a private PID and network namespace, the pinned `determinate-nixd`
3.25.0 opened other processes' `task` directories and `stat` files before
any client connected. The scan persisted with `DETSYS_IDS_TELEMETRY=disabled`,
an empty `NIX_SENTRY_ENDPOINT`, and even with automatic GC explicitly
disabled in the test. The startup scan is independent of garbage collection.

The control used the original installer payload, companion, socket names
and [vendor launch arguments](https://github.com/DeterminateSystems/nix-installer/blob/v3.25.0/src/action/common/configure_determinate_nixd_init_service/nix-daemon.determinate-nixd.service).
Each run had its own synthetic filesystem, no network and an unrelated
`sleep` process. A test launcher supplied systemd's socket descriptors.
Neither the Finite module nor an installed host store was involved.

| Two seconds before client traffic | Opens on the unrelated PID | Symlink reads |
| --- | ---: | ---: |
| Installer payload with the original companion | 14 | 6 |
| Same pair with telemetry and Sentry disabled | 14 | 6 |
| Finite CLI, companion and service options | 14 | 6 |
| Same Finite setup with automatic GC off | 14 | 6 |
| Original Nix daemon with no companion | 0 | 0 |

The supervisor visited ten paths twice, including `cmdline`, `environ`,
`exe` and `cwd`. The trace records opens and symlink reads. It cannot
show how much data the program read or whether it sent any data elsewhere.

The public Determinate IDS client reproduces this pattern. Its
[check-in worker](https://github.com/DeterminateSystems/detsys-ids-client/blob/ee0792153b2734ca159381212474c835712271e4/src/configuration_proxy.rs#L148-L175)
ticks immediately. Gathering session properties takes a
[snapshot](https://github.com/DeterminateSystems/detsys-ids-client/blob/ee0792153b2734ca159381212474c835712271e4/src/system_snapshot/mod.rs#L52-L78)
even with reporting disabled. Only total RAM uses the `System` instance.
Replacing `System::new_all()` with the following in that library eliminated
numeric procfs reads in isolated startup and event probes with sysinfo
0.36.1. All ten serialized snapshot fields matched.

```rust
let mut system = System::new();
system.refresh_memory_specifics(sysinfo::MemoryRefreshKind::nothing().with_ram());
```

The public client visited the same ten paths twice in a two-event test.
A subsequent debugger trace on the pinned 3.25.0 companion confirmed
the first two startup sweeps in both the original vendor setup and the
Finite setup with automatic GC disabled. The session property handler
and the event handler each called `SystemSnapshot::default`, followed by
`System::new_all` and the Linux `refresh_procs` function. The exact
embedded source revision remains unknown.
Changing the Nix store library cannot apply this Rust change to the companion.
Repeat the idle trace and full UKI audit on any proposed replacement.

## Why the SELinux results differ

The pinned Determinate module has one access rule, allowing `init_t` to
read a `default_t` symlink. It supplies file contexts and no supervisor
transition. With the pinned Fedora policy, an ordinary `bin_t` launch
from `init_t` selects `unconfined_service_t`. Starting from `kernel_t`
selects `kernel_generic_helper_t`. The former Finite policy placed the supervisor
in `finite_nix_supervisor_t` for either starting context.

Replaying the [Determinate](https://github.com/closure-labs/finite/actions/runs/49301365365/job/151750393896)
and [community](https://github.com/closure-labs/finite/actions/runs/49301365365/job/151798913966)
archives against the combined policy reproduced all 48,984 and 25,919
denied permission bits, respectively. Some audit events cover multiple
permissions. Of the supervisor procfs events targeting types shared by both
policy configurations, the unconfined service could perform all 33,287.
The generic kernel helper and Finite supervisor could perform none.
The startup scan occurs independently of Finite. These offline decisions
explain why service confinement makes it visible and give no indication
that the installer module was applied incorrectly.

## Store daemon

Both providers scan procfs to find runtime roots, including
open file descriptors and memory mappings. A private PID namespace for the
whole service caused the collector to delete both kinds of live paths in a
disposable test. The experimental external roots daemon preserved them when
healthy, but an accepted connection closed before returning roots allowed
collection of live paths. Keep the store daemon's process visibility intact.

The disposable UKI round trip tests the initial, alternate and restored
providers. A separate unprivileged process holds one unrooted file open and
maps a second with no remaining descriptor. The first collection must remove
a third file and preserve both live paths. The second must reclaim both
after release. A separate dead output containing a systemd unit tests
collection of a complete directory tree.
Ordinary profiles, store contents and database checks still run after
collection. Never run this collection test on an installed store.

## Rejected imports

In both pinned releases a signed NAR with a corrupted payload can leave an
empty store lock after hash rejection. In the former policy experiment, the
next provider switch labeled that lock `usr_t`, resulting in an unlink
denial during collection. The same sequence occurred twice in each UKI job of run
[49444605945](https://github.com/closure-labs/finite/actions/runs/49444605945).

The Finite backports record whether the importer exclusively created the
lock and took the flock immediately. On a hash mismatch the importer can
retire its own fresh file while it still holds the flock. The file must
be empty, private, singly linked and owned by the caller. Its descriptor
and name must identify the same inode. This assumes a trusted store
directory, as in Nix. A failed unlink leaves the empty lock reusable.
Waiters check both the stale marker and link count after taking the flock.
Repair, pre-existing and borrowed build-hook locks retain their normal
ownership. Older abandoned locks require separate investigation.

The isolated and copied-store tests check for leftover output and lock
names immediately after rejection. The isolated check also imports the
same path with intact bytes. Review this behavior before retiring the
shared Determinate backport or updating either pinned source.

## Startup probes

Both pinned Nix runtimes check `/dev/kvm` before parsing configuration.
The Foundation UKI sets `FINITE_DAKOTA_NO_KVM=1` for the daemon and native
clients. The copied-store trial checks that neither provider advertises
KVM or exposes the device to a sandboxed build. The stock ISO and other
images retain automatic detection with this variable unset.

A separate community Nix startup trace identified
`libtbbmalloc.so.2.17` in oneTBB 2022.3.0 opening
`/proc/sys/vm/nr_hugepages` during allocator initialization. Setting
`TBB_MALLOC_USE_HUGE_PAGES=0` still produced this open. The same
probe occurred in the Determinate daemon in the hosted UKI and in a
networkless boot with its original supervisor. Each runtime now uses
its pinned BLAKE3 library without oneTBB. Standard images using the
patched Determinate runtime also share this change. Large BLAKE3 hashes
may take longer. No changes to Nix build concurrency or GC are required.

Nix normally reads `/proc/sys/user/max_user_namespaces` to decide whether
it can use a user namespace. The UKI service sets
`FINITE_DAKOTA_REQUIRE_USERNS=1` to require one on the actual sandbox clone.
The builder rejects disabled or relaxed sandboxing and enabled fallback.
A failed clone or UID map aborts the build. The copied-store trial checks
for the mapped build account in the generated sandbox password file.
The stock CLI and standalone installer use their original namespace logic.
In an earlier networkless test of the Fedora policy overlay, the
unmodified Determinate supervisor started the patched daemon in
`finite_nix_daemon_t`. The daemon built the test derivation with the mapped
build account. Neither sysctl probe appeared. With no user namespaces
available, the same sandbox failed during process creation and produced
no output. The supervisor still scanned processes. The current trial keeps the mapped build
and live GC reference checks for both providers.
