# CI stage and cohort observations

[Observe workflow costs](../.github/workflows/workflow-costs.yml) runs each
Friday and on manual request. Both collect the preceding seven days. Download the
`workflow-costs-<run>-<attempt>` artifact for the Markdown summary and the full
JSON report. Its `window` includes the start and excludes the end. To collect
the same window locally with an authenticated GitHub CLI, run
`python3 scripts/ci/workflow-costs.py --receipts`.

## Reading the delivery table

The collector identifies jobs by workflow path and GitHub display name.
Source validation, review requests, dispatches, RC promotion and
withdrawals have separate roles. The qualification report distinguishes
preparation, stock and UKI trials for each Nix provider, and packaging.

The delivery table includes runner time for the origin and ISO publication
workflows on main. It appears only when publication work ran. Failed attempts
and RC publication consume runner time. Only a completed, successful
`activate` job in the ISO workflow counts as a stable activation. A retry can
confirm an existing tag, so the count measures successful operations, including
retries. The publisher's signed receipt identifies the actual release.

Activation latency starts when GitHub creates the ISO workflow run and ends
when its activation job completes. It includes queue and retry time. It excludes
earlier qualification, review, origin signing and the first RC audit. The
collector reports a nearest-rank p95 after 20 timed activations. Missing or
inconsistent timestamps stay out of the latency sample.

## Finding recurring work

Compare runner seconds across jobs with the same workflow, event, role, profile
and source revision. This measures elapsed runner occupancy. Queue time appears
separately. A workflow can use several runners at once. Nested steps already
contribute to their job's total, so adding them again overstates cost.

Failed, cancelled and active work stays visible. The collector counts copied
job executions once across retries when their runner identity, timestamps,
steps and results agree. The final job and intervals with a single active
runner help locate delays. They cannot establish a complete critical path.
Source proof observations record eligibility and reuse separately from job
duration. A missing receipt leaves reuse unknown.

## Metadata coverage

The hosted collector uses the read-only audit App for high-volume run and job
metadata. It uses the workflow's Actions read token for artifact listings and
downloads. The [API budget analysis](ci-workflow-audit-2026-10-23.md) explains
why the metadata reads have a separate allowance.

The collector lists runs before requesting their jobs. It reads the newest
runs first and limits the collection to 4,000 metadata reads, including
pagination and attempt lookups. This leaves room for transport retries and
other users of the App. A completed single-attempt run GitHub marks
`skipped` stays in the run list without job or receipt lookups. Retried runs
still need their earlier attempts, even if GitHub skipped the final attempt.

Check `metadataCoverage` before comparing totals. If GitHub rate-limits job
reads or the collector reaches its limit, the summary flags incomplete
coverage and `metadataCoverage.unavailableRunIds` lists every omitted run.
The collector drops a run from all totals if any of its attempts could
not be read. Retry after the quota resets for a fresh rolling window.
An incomplete run listing, malformed pagination or other job read error
fails collection.

## Receipt coverage

The collector reads optional receipts newest first. It checks the source,
run, attempt, archive digest, member names and unpacked sizes. A collection
allows 256 artifact inventory page reads and 40 archive downloads, with at
most 16 archives per run and 8 MiB per archive. A run must fit the remaining
budget in full. Expired, oversized or failed transfers use their reserved
slots. Smaller run sets can still fit after a larger one was skipped.

The JSON field `receiptCollectionCoverage` records complete and degraded run
sets, unavailable inventories, unmatched receipts and failure reasons. When a
receipt is invalid, the collector discards that run's extra measurements.
Job timings and activation counts come directly from GitHub and remain
available for runs with complete job listings. The report cannot authorize
a release.
