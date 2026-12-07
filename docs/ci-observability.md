# CI stage and cohort observations

The observation endpoint remains `2026-10-30T05:01:17Z`. Keep the original
rollout anchor `2026-10-23T05:01:17Z`; later producer revisions are separate
cohorts and must not be attributed to the first VM tools rollout. Natural runs
supply evidence. This change does not dispatch extra VM rounds.

`vm-acceptance.sh` retains the historical combined `home-activation` interval.
Its nested guest stages now separate startup checks, Homebrew setup, predecessor
preparation and `home-init`; a separate host stage records persistence and
customization fixtures. Initialization still runs once, with inherited
`NIX_CONFIG` and its original stdin isolation. The guest EXIT trap records the
active failed stage; unstarted stages are absent rather than zero. SSH loss can
leave incomplete guest evidence. Host installation failures and cleanup have
status-bearing timings. Complete acceptance occupancy includes cleanup and log
export, so nested measurements must not be added to their parent intervals.

Main qualification records `image-acquisition` (immutable source tag copy),
`installer-prepare`, `iso-build` and `vm-acceptance`. ISO construction includes
installer-internal image transfer; it does not isolate that transfer from Lorax
work. Failure statuses propagate unchanged. No installer or guest behavior is
changed, and unseeded fresh installs and actual bootc activation remain required.

Qualification phases probe usable KVM before Nix setup, image acquisition and ISO
construction. The bounded probe checks Linux KVM API version 12, creates an empty
VM descriptor and closes it without allocating guest memory or booting a guest.
Missing devices, denied access and VM creation failures stop the phase and retain
their distinct failure stages in `*-vm-host.json`, uploaded even on failure. A
timeout may leave no probe receipt; the native step still records failure. The
later VM launch retains its own KVM requirement.

Host receipts record kernel, CPU model, runner image and effective CPU/memory
capacity using the same cgroup-aware detector as Nix setup. Missing capacity is
explicitly unknown and does not create a new eligibility threshold. The expected
guest remains QEMU q35 with SMM, KVM, two vCPUs and 4 GiB RAM. These observations
do not establish resource contention, a speedup or complete guest bootability.
See the [Linux KVM API](https://docs.kernel.org/virt/kvm/api.html) for the empty-VM
probe's limits. Use natural qualification runs to observe rollout costs; this
change dispatches no additional full VM rounds.

Stage receipts also record user/system CPU seconds and block input/output
operation counts from terminated, waited-for child processes. These are
`getrusage(RUSAGE_CHILDREN)` counter deltas, not bytes, device throughput or
whole-runner utilization. Docker, BuildKit and other independent daemons are
outside that scope; a low child CPU count cannot establish that those services
were idle. Missing or decreasing counters remain unknown rather than zero.
Command output and exit status remain unchanged when resource reads fail.
Nested stages overlap their parents and must not be charged again. See
[Python's resource usage reference](https://docs.python.org/3/library/resource.html#resource.getrusage).

The host timing helper is a qualification input rather than an OS filesystem
input. Later timing-only edits therefore preserve image identity while still
invalidating qualification reuse and selecting both required premerge VM
profiles. Updating this identity implementation has a one-time rollout cost
because its own source remains hashed; retain that cohort separately.

The read-only collector joins native image and qualification-phase archives,
limited to 16 archives of 8 MiB each per run and 40 archives per collection.
Security phase receipts can prove inventory reuse; a fresh inventory alone
does not prove eligibility or a miss. It verifies native run/source and
archive digests, bounds expansion and reads only stage receipts. Expired,
oversized, unmatched and missing receipts retain explicit coverage gaps.
Candidate and tool identities are observations, not authorization. Native job
IDs remain unique across attempts; duplicated receipts are deduplicated without
charging their nested durations as additional runner occupancy.

Reports group workflow, event, profile, role and exact producer revision. They
rank recurring work by runner occupancy with job frequency, medians, sole-runner
occupancy and observed final-job counts. Sole-runner intervals provide a measured
lower bound on workflow blocking time; partial or anomalous timing remains unknown. Final-job counts describe the workflow tail; they do not
reconstruct the dependency DAG. Exact critical-path contribution remains unknown
until dependency evidence is available. Reuse eligibility, hits and miss reasons
are distinct: a missing receipt is unknown, and unavailable does not prove a
context mismatch. Compare complete cohorts before changing installer runtime
reuse or guest closure transport. Changing VM helpers invalidates their authenticated reuse context on first rollout;
keep that reconstruction cohort separate. No savings or benchmark adoption is claimed.

Source-proof rollout reports retain whole native source-job occupancy alongside
the authenticated lookup observation. Cost cohorts separate exact revision,
mode, eligibility, hit, reason, job outcome and workflow outcome. Setup, lookup,
retention and cleanup are already inside native occupancy. Failed and active
work remains in known cost; active elapsed time is censored and excluded from
completed-job medians. Missing durations and eligibility remain unknown.
Duplicate job projections are counted once, and conflicting projections fail.
Only a successful source job within a completed successful workflow counts
toward the five natural shadow comparisons. These observations neither activate
reuse nor establish causal savings across revisions.

Use bounded recent-run snapshots to prioritize improvements now; the seven-day endpoint does not block that work. Run the collector with `--receipts --rollout 2026-10-23T05:01:17Z` after the endpoint for the separate complete-window assessment. Include failed,
cancelled, active and cleanup work and identify incomplete later cohorts.
Automatic Cachix writing and Grype database transport remain disabled.

## Rolling operations and bounded receipt coverage

The Friday scheduled cost report now observes the preceding 14 days. Manual
runs default to `window=rollout`, retaining the original October 23 anchor and
October 30 endpoint; select `window=rolling` for a current operational snapshot.
Rolling mode ignores the rollout input and repository rollout variable. The
collector's original `--rollout` interface and historical reports are unchanged.
JSON adds `windowMode` and explicit window boundaries; its existing baseline and
observation fields remain available. The rolling Markdown summary names the
operational window rather than claiming an incomplete seven-day experiment.

The delivery table reports runner occupancy and successful promotion jobs for
each of the four Finite profiles. Shared jobs remain in the broader cost totals.
Elapsed delivery time starts when GitHub creates the run and ends when its
promotion job completes. It includes queue and retry time. A successful retry
may confirm a tag that already moved, so promotion jobs are a count of observed
operations. The nearest-rank p95 is available after 20 timed promotions per
profile. The shared payload cache totals count the consumer job once. An
unavailable receipt leaves reuse unknown.

Receipt selection remains newest-first, with at most 40 reserved archives,
16 matching archives per run and 8 MiB per archive. A complete run set that fits
the remaining budget can now be read even when fewer than 16 slots remain. A
larger set is explicitly skipped while later smaller sets can still fit. Sets
are never truncated: full and compact duplicate projections must still agree.
Reservations include expired, oversized and failed transfers, so transport
failure cannot create extra download allowance. Digest, source, attempt, member
and expansion checks remain required.

At most 256 logical receipt-inventory metadata page reads are attempted per collection,
including empty inventories and partial pagination. The existing bounded GET
retry policy still applies to each logical read. The ceiling exceeds the retained
159-run census, without requiring a producer-workflow allowlist that could miss
a new caller of a reusable workflow. Pagination may still exhaust the ceiling
earlier, with explicit unknown coverage. This bounds the search for
smaller sets; an incomplete inventory is never joined. `receiptInventoryReads`,
`receiptInventoryReadLimit` and `receiptArchivesReserved` expose those limits.
Per-run coverage distinguishes archive-budget and metadata-budget exclusions;
a set not inventoried has an unknown selected count. Native job accounting does
not depend on receipt coverage. Failed, cancelled and retried work still counts.
These are coverage improvements, not representative sampling or measured CI
speedups; unavailable stage details remain unknown.

`receiptCollectionCoverage` summarizes complete and degraded optional receipt
coverage, with counts for missing inventories, unmatched receipts and affected
runs by reason. An invalid receipt or failed transfer discards that run's
receipt enrichment. Native runner occupancy and per-profile promotion timings
remain available. A failed primary run or job inventory still fails collection.
The December 4 observation stopped when a payload timing fell outside its
native job interval. The collector now records that reason and retains the
native report while keeping the interval check in force.
[December 4 observation](https://github.com/closure-labs/finite/actions/runs/47361274214)
