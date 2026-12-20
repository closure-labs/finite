# How pull requests receive the maintainer authority check

GitHub's [default policy for public repositories](https://docs.github.com/en/actions/reference/security/securely-using-pull_request_target#default-policy-for-pull_request_target)
can block `pull_request_target` before the first job starts. For example,
[the direct event on PR #758](https://github.com/closure-labs/finite/actions/runs/50670010359)
failed to start even though [Build Finite](https://github.com/closure-labs/finite/actions/runs/50670008056)
passed for that PR.

The authority workflow no longer subscribes to that direct event.
When a same-repository `pull_request` build succeeds, the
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

## Review, queue and recovery events

The read-only **Build Finite** review job runs when a review is submitted,
edited or dismissed. Its completion prompts the authority workflow to inspect
the current head and active queue commit. A successful merge-group build
prompts a separate check of the exact queue commit. A replaced queue
reference cannot receive a late result.

A fork, a failed build, or a draft or base change without a fresh successful
PR build may leave the current head without a result. Use the
[manual recheck](approval-recheck.md#recheck-now) on `main` for that PR.
The daily check at 06:07 UTC also looks for missing and stale results on
open PRs targeting `main`. Both routes read the current head and queue
references from GitHub. Where approval is required, the review must cover
the current commit.

Only the trusted worker receives the App token for writing checks. It verifies
the live submitter and reviewers, the governed changes and any required
evidence before publishing a result. Incoming and historical secret scans,
execution admission and image publication checks remain independent. See
GitHub's [secure use guidance](https://docs.github.com/en/actions/reference/security/secure-use)
for the risks of running untrusted code in privileged workflows.

## Observed fanout and limits

A 100-run sample on 2026-11-03 included 32 admission callbacks, nine
event-driven authority runs and nine collector runs. The collectors handled
four PR lifecycle events, three reviews and two merge groups. Examples
include admission runs [41583773365](https://github.com/closure-labs/finite/actions/runs/41583773365)
and [41565729381](https://github.com/closure-labs/finite/actions/runs/41565729381)
and review collector [41583903830](https://github.com/closure-labs/finite/actions/runs/41583903830).
This sample predates [the PR build callback](https://github.com/closure-labs/finite/pull/759).
A workflow blocked before its first job uses no runner time, so the number
of blocked runs says little about potential savings.
