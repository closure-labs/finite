# Build the common image payload once per run

In [queue run 41895203864](https://github.com/closure-labs/finite/actions/runs/41895203864),
both profiles independently built the same 30 Nix derivations, including
`qxy0c9rz4m5f2ylivgf1ghba25av5drc-finite-image-payload-0.8.3-dev.drv`.
Authenticated artifact timings recorded 1,702.989 seconds for finite payload
staging and 1,679.697 seconds for finite-dev. The payload expression is shared;
the profile argument in `stage.sh` only validates the supported profile names.

The workflow now builds that existing locked payload in one read-only producer
job after source checks and image selection. It uploads one immutable Actions
artifact and passes its ID, archive SHA-256, checkout revision, run ID and producer
attempt through native job outputs. Both profile jobs consume those exact bytes.
BlueBuild assembly, profile recipes, upstream verification, image inspection,
security admission, signing, fresh/upgrade qualification and promotion gates
remain independent and required as before. Direct local `stage.sh` usage remains
available. Ordinary PR checks, empty image selections and immutable-candidate
resume requests do not start a payload compilation.

The new producer has a 45-minute timeout; existing consumer job limits are
unchanged. This adds a separate bounded prerequisite rather than promising the
same worst-case workflow duration. Actual combined cost requires hosted evidence.

This uses the pinned native [upload](https://github.com/actions/upload-artifact)
and [download](https://github.com/actions/download-artifact/blob/v8/README.md)
actions. A GNU tar file preserves modes and symlinks across Actions transport.
The archive is limited to 2 GiB, 2 GiB expanded content and 65,536 members, with
a 16 KiB context record. Source/run/attempt and digest checks precede extraction.
Duplicate names, traversal, special nodes, privileged modes and linked parents
fail closed. Absolute native-store links must point to members of the exported
runtime closure. Hard links are materialized as regular files; file bytes,
executable modes and symbolic-link targets match direct staging.

An explicitly carried successful producer may come from an earlier attempt of
the same run. Its actual attempt remains in the archive and verification record;
it is not relabelled as the consumer attempt. A future attempt, different
source, changed archive, missing native output or failed producer blocks the gate.
A different run is accepted only under the rule in the next section.
Resume still requires successful source checks and the normal publication path.

The producer has `contents: read` and `actions: read`; only the lookup step
described below receives a token. Image consumers use `actions: read` for the
exact-ID download. There is no new cache writer, Cachix publication, production
credential or custom controller. The archive is retained once for 14 days and
excluded from the consumers' build-evidence uploads. Compact verification
records remain alongside their existing stage timings.

## Reusing the queue run's payload on main

A merged pull request builds the same commit twice: in its merge-queue run and
again in the `main` run. The payload is the same derivation both times. A
trusted `main` run (push, schedule or manual dispatch in `closure-labs/finite`)
may therefore take the payload from the queue run of that exact commit instead
of compiling it again. This follows the
[exact-commit source proof](ci-gate-consolidation-2026-10-25.md#exact-commit-source-proof)
and is the only cross-run path. Pull request and queue runs never look anything up.

The archive context now has schema 2, which adds the payload derivation path
(`drvPath`) evaluated from `lib/ci-payload.nix` before the build. A producer
other than the consuming run is accepted only when all of these hold:

- it is a completed, successful `merge_group` run of
  `.github/workflows/build.yml` in this repository, on a
  `gh-readonly-queue/main/` ref, with both repository IDs matching;
- its head commit equals the consumer's `GITHUB_SHA`;
- it was created before the consumer, finished no later than the consumer was
  created, and finished at most 24 hours before the lookup;
- its `Stage shared image payload` job succeeded in that same attempt;
- exactly one unexpired artifact `image-payload-<run>-<attempt>` exists, and the
  GitHub API binds its ID, size, SHA-256 digest and origin to that run and commit;
- the transferred ZIP matches that digest and holds only `payload.tar`, whose
  context names that run, attempt and commit, and which passes every archive
  check listed above;
- the recorded `drvPath` equals the one the consumer has just evaluated.

The archive SHA-256 passed to the image jobs is computed by the consumer from
those authenticated bytes. The outputs name the producer's run and attempt; the
staging record keeps them and adds `consumerRun` and `consumerAttempt`. Each
image job checks the producer again through the API before it downloads or
stages another run's artifact, except for the 24-hour limit, so a later attempt
of the same consumer can still use the result its payload job verified. In the
image job a failed check stops that job, as a stale output always has.

The repository variable `FINITE_PAYLOAD_REUSE` selects the behaviour:

| Value | Behaviour |
| --- | --- |
| unset or `off` | No lookup. Every run builds its own payload, as before. |
| `shadow` | Verify the queue payload, build anyway, and record whether the two match. |
| `on` | After a verified hit, skip the build, archive and upload, and pass the producer's outputs on. |

Any other value counts as `off` and is recorded as `invalid-mode`. In the
payload job nothing in the lookup can fail the run: a missing producer, an API
or transfer error, a timeout, or any failed check means the payload is built as
usual. The job still ends in success, so the CI gate is unchanged.

`shadow` does not compare archive digests. The archive contains the run-bound
context and tar timestamps, so two runs never produce the same archive bytes.
It compares `treeSha256`, a digest over the names, kinds, modes, link targets
and file bytes under `payload/`. The result is `shadowMatch` in
`payload-reuse.json` inside the `payload-observations` artifact, and in the step
summary, with a reason: `verified-exact-queue-payload`,
`no-exact-queue-payload`, `derivation-mismatch`, `derivation-unrecorded`,
`lookup-unavailable`, `lookup-auth-unavailable`, `not-trusted-main`,
`invalid-mode` or `disabled`. Enable `on` only after several merged pull
requests show `shadowMatch: true`. A `false` means the payload build is not
reproducible for that commit and reuse would publish different bytes than a
fresh build.

To roll back, delete the variable or set it to `off`. This takes effect on the
next run and needs no code change. A run that already reused a payload stays
valid; rerunning all of its jobs after the switch builds a fresh payload.

## Validation and measurement boundary

Offline fixtures compare native tar transport with direct `cp -a` plus the
existing writable-mode adjustment. They cover binary and registration bytes,
file modes, relative/absolute runtime links, corrupt/missing/stale artifacts,
source and attempt substitution, malformed context, traversal and size limits.
Selection/gate fixtures retain both VM profiles and fail on missing, cancelled,
failed or unexpectedly skipped producer work. Workflow lint and the normal
exact-head source/runtime aggregate remain required.

End-to-end savings are **not measured**. The old compilations ran in parallel,
so removing one duplicate build does not imply a 28-minute elapsed-time saving.
One producer setup and two artifact downloads add costs. Producer observations
record setup, build, archive size/member counts and archive time; native Actions
step timings provide upload/download duration, and each consumer records staging
time and the exact artifact context. Compare runner minutes, network/storage
bytes and total queue duration in a reviewed normal merge-queue run. No separate
benchmark cohort is introduced. Overlapping compilation with source checks, or
adding cross-run binary caching beyond the same-commit reuse above, would be
separate decisions. Reuse adds one derivation evaluation to every payload job
and, on a hit, one extra artifact transfer in place of the build.

## Native Nix runtime is optional by declaration

Packing and staging accept a payload only when its tree agrees with its own
`determinate-nix.json`. While `nativeBackport` is an object, or the payload
predates that field, `nix-runtime/runtime.json` is required as before. Once the
field is `null` the payload must have no `nix-runtime/` at all. A mismatch in
either direction, a malformed pin, or a pin that is not a regular file is
refused, at `create` before anything is archived and at `stage` before the
existing staging directory is replaced. See
`docs/native-nix-resume-backport.md` for the switch itself.
