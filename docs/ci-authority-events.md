# Direct PR lifecycle authority events

GitHub's [default policy for public repositories](https://docs.github.com/en/actions/reference/security/securely-using-pull_request_target#default-policy-for-pull_request_target)
can block `pull_request_target` before the first job starts. For example,
[the direct event on PR #758](https://github.com/closure-labs/finite/actions/runs/50670010359)
failed to start even though [Build Finite](https://github.com/closure-labs/finite/actions/runs/50670008056)
passed for that PR.

When a same-repository `pull_request` build succeeds, the existing
[`workflow_run` callback](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#workflow_run)
checks for a missing or stale **Maintainer decision authority** result.
Read-only discovery verifies the Build Finite workflow ID and path, run attempt,
repository, source branch and commit. It requires one native PR association
matching the open PR's identity, head and main base. It targets only that PR head.
The trusted workflow checks out main. It never executes code or artifacts
from the triggering PR.

An unchanged review snapshot with a matching completed App check less than ten
minutes old skips the worker. The serialized worker repeats the freshness check,
evaluates live human authority and rechecks the source and reviews before
posting. A successful build cannot satisfy a human approval requirement.

Where policy permits, the direct `pull_request_target` route also handles
`opened`, `synchronize`, `reopened`, `ready_for_review` and base-retarget
`edited` events on PRs targeting main. The build callback does not cover forks,
failed builds, or draft and base changes without a new successful PR build.
The [manual and daily recheck](approval-recheck.md) remains available.

The collector still handles review submission/edit/dismissal and merge-group
requests. Those events must not execute credentialed code from a candidate tree.
Incoming and historical secret scans, native execution admission, exact-head
human findings acceptance and merge-group integration checks remain separate.
No native protection rule or repository setting is changed.

The direct route checks out main with no persisted credentials. Discovery uses
only the native event's repository/base/PR/source tuple and live PR metadata;
the existing credentialed worker reauthenticates the exact current head, reviews,
team permissions, risk packet and queue tree. Native target-run API metadata
names the PR source branch/SHA, despite the workflow executing in base context;
fixtures cover this distinction and reject an incorrect source/event binding.
The scheduled and manual recovery routes and their existing freshness checks
remain unchanged. A target event grants neither findings acceptance nor merge
approval. Fork code, local actions and artifacts are not executed by this route.

## Observed fanout and limits

The 100-run inventory read on 2026-11-03 included 32 admission completion
callbacks, nine event-driven authority runs and nine collector runs (four PR
lifecycle, three review, two merge-group). Native examples are admission runs
[41583773365](https://github.com/closure-labs/finite/actions/runs/41583773365)
and [41565729381](https://github.com/closure-labs/finite/actions/runs/41565729381),
and review collector
[41583903830](https://github.com/closure-labs/finite/actions/runs/41583903830).
This is a bounded inventory, not a representative cost benchmark.

For each replaced PR lifecycle event, the original direct route removed one collector job
and its downstream admission callback; authority execution itself remains.
Already-skipped callbacks consumed no runner job, so workflow-count reduction
must not be presented as an equivalent billed-time saving. Review and queue
fanout remain for now. No measured speedup is claimed. Hosted PR tests exercise
the code/contracts; the changed native event route takes effect only after review
and merge, so post-merge observation is still required.

GitHub documents base-context execution in its
[event reference](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#pull_request_target)
and cautions against mixing privileged target/run triggers with untrusted code in
[secure use guidance](https://docs.github.com/en/actions/reference/security/secure-use).
The implementation follows that separation instead of treating event identity
or an empty collector's success as human authority.
