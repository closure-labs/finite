# Process visibility during Nix garbage collection

The [Determinate UKI trial](https://github.com/closure-labs/finite/actions/runs/49301365365/job/151750393896)
reported 6,597 unexpected procfs denials from `finite_nix_supervisor_t`
on the first boot alone. This was a permissive guest. Each count represents
an audit event, and multiple events can refer to the same process.

## Supervisor startup

In a private PID and network namespace, the pinned `determinate-nixd`
3.25.0 opened other processes' `task` directories and `stat` files before
any client connected. The scan persisted with `DETSYS_IDS_TELEMETRY=disabled`,
an empty `NIX_SENTRY_ENDPOINT`, and even with automatic GC explicitly
disabled in the test. Keep the supervisor's access to other services denied.
The trace establishes local reads only.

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

Finite pins a prebuilt companion. Its exact call site is unconfirmed.
Changing the Nix store library cannot apply this Rust change to the companion.
Verify a vendor build with the same idle startup trace and full UKI audit.

## Store daemon

Both providers use `finite_nix_daemon_t` to find runtime roots, including
open file descriptors and memory mappings. A private PID namespace for the
whole service caused the collector to delete both kinds of live paths in a
disposable test. The experimental external roots daemon preserved them when
healthy, but an accepted connection closed before returning roots allowed
collection of live paths. Keep the store daemon's process visibility intact.

The disposable UKI round trip tests the initial, alternate and restored
providers. A separate unprivileged process holds one unrooted file open and
maps a second with no remaining descriptor. The first collection must remove
a third file and preserve both live paths. The second must reclaim both
after release. Ordinary profiles, store contents and database checks still
run after collection. Never run this collection test on an installed store.
