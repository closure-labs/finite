# Review security findings

For Finite GNOME, [check the pilot inventory](gnome-inventory.md) against
the signed origin and [review the installed packages](gnome-closure-verification.md).
The [critical findings review](gnome-critical-triage.md) shows how to check
which components and code paths an advisory affects.

For legacy images, CL Decider opens a pull request when a scan needs a human
decision. The Vintage profiles share a review, and each Native profile has
its own. A proposal includes a findings summary, vulnerability links and
the complete evidence packet.

Only a current member of **Super Admins** with maintain or admin repository
access can authorize a decision. Approval applies to the exact reviewed PR head.

## Review a decision PR

1. Open the CL Decider PR and read its proposed disposition and rationale.
2. Review new or worsened findings, affected components, severity, exploitation
   status and shipped-file exposure. Follow the advisory links and immutable
   evidence packet for detail.
3. For acceptance, use **Files changed → Review changes → Approve → Submit
   review**. Approve the latest head after any push. The App verifies your
   current team membership and repository role.
4. Let the required **Maintainer decision authority** and **CI gate** checks
   finish. The merge queue then integrates the approved proposal.

Approval carries forward within the same profile and review scope for unchanged
or reduced risk. New or worsened risk requires a new decision. Current scan
health, signatures and exact-image boot qualification are checked independently
for every publication. Merging an acceptance starts no legacy builds.

## When several reviews arrive together

Match each review to its own PR. To check the current commit, run
`gh pr view NUMBER --repo closure-labs/finite --json headRefOid --jq .headRefOid`
with that PR's number. If you use a
[Comment review](automation/security-decisions.md#authoritative-human-decision),
the command must name this exact commit. If you submitted another PR's
commit by mistake, submit a new review with the correct one.

Check whether each proposal comes from a **published image audit** or a
**candidate scan**. The PR links the producer attempt. Automatic acceptance
proposals show how many findings are new or worse against each active decision
at collection time. A changed file location can expand exposure even when the
advisory and package name are unchanged. Inspect the complete packet before
approving.

Each scope needs a fresh decision after the cutover, even for an empty
snapshot. The 104 older acceptances no longer grant permission. Expect up
to three initial public reviews, one for the Vintage pair and one per Native
channel. Candidate reviews can still arise during recovery.
Review each PR against the evidence from its own producer. A public audit
cannot approve a candidate, even with identical findings. Pending reviews
grant no authority. See the [original incident](ci-cd-audit.md#why-the-reviews-repeat).

After a Vintage candidate approval merges, check whether the candidate still
needs publication. To recover it, run **Build Finite** from current `main`
with one Vintage target, the original `resume_run` and exact `resume_digest`.
If a fresh paired snapshot is required, leave that candidate blocked.
Older workflow attempts use the old review policy. Follow the
[recovery requirements](ci-and-releases.md#build-and-validate).

## Check a remediation

For the published GNOME pilot, run [Verify published Finite GNOME integrity](../.github/workflows/dakota-published-audit.yml)
on `main` with `inventory` enabled to scan the signed origin. For Home Manager
changes, compare the [installed closures from both qualification guests](gnome-closure-verification.md).

Native Stable and Native Dev retain daily public audits. Native production
has ended, and approving a finding cannot restart it. For an unpublished Vintage
image, run **Build Finite** on the fix branch with `diagnostic_security` enabled
and select one Vintage target. This diagnostic grants no publication approval.

## Find a waiting decision

Check the PR's latest checks first. A pending or failed authority check
includes its reason; confirm that an eligible reviewer approved the latest head.
A failed CI check links to the failing job. CL Decider's **Maintainer decision
pipeline health** issue reports audit failures and freshness for each public
channel, plus decisions waiting beyond their monitoring window.

**Audit published image security** scans the signed public digest of `finite`,
`finite-dev`, `finite-native` and `finite-native-dev` daily. A scan fails if its
channel moves before it finishes. For a legacy decision, rerun the whole audit
so both legacy profiles have successful evidence in one attempt. Successful
Native scopes reach the review process independently of the other channels.
Scheduled decision reconciliation can recover a missed audit callback. It checks
the newest successful audit attempt per review scope within the evidence age
limit and records completed collection on the decision journal. If collection
fails, the next scheduled run can retry. For an explicit recheck, supply the
audit run ID to **Reconcile maintainer decisions**.

The [implementation status](ci-maintainer-decisions.md#bootstrap-and-cutover)
tracks the one-time activation and release transition. The baseline was approved
in [PR 188](https://github.com/closure-labs/finite/pull/188); the policy activation
is tracked in [PR 191](https://github.com/closure-labs/finite/pull/191).

## Change a decision

Use **Reconcile maintainer decisions** on `main` to propose a rejection or
revocation with a rationale. Revocation withdraws permission for future
publication. It receives the same Super Admin review as acceptance.
When proposing a rejection from an audit run, select the Native audit scope
explicitly. Automatic selection retains the paired legacy rejection scope.

For payload identities, live authority checks, risk comparisons and recovery,
read the [security decision contracts](automation/security-decisions.md). App
permissions and Community scanner settings are in the
[App guide](maintainer-decision-app.md).
