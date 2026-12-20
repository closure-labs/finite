# Review security findings

CL Decider opens a pull request when image scans need a human decision. The
legacy profiles share a review, and each Native profile has its own. A proposal
includes a findings summary, vulnerability links and the complete evidence packet.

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

An accepted decision lets covered builds continue unattended. New or worsened
risk opens another decision; unchanged or reduced risk carries forward.
Acceptance has no renewal timer. Current scan health, signatures and exact-image
boot qualification are checked independently for every publication.

## When several reviews arrive together

Check whether each proposal comes from a **published image audit** or a
**candidate scan**. The PR links the producer attempt. Automatic acceptance
proposals show how many findings are new or worse against each active decision
at collection time. A changed file location can expand exposure even when the
advisory and package name are unchanged. Inspect the complete packet before
approving.

Both producers compare against one active decision per scope. Two PRs can
therefore cover different images and compete to replace the same decision.
Do not bulk-approve them. After a merge, check the remaining proposal against
the new baseline. A stale proposal needs fresh evidence and approval of the
new head. Pending reviews grant no authority. See the
[worked example](ci-cd-audit.md#why-the-reviews-repeat).

If an open audit already covers a later candidate's findings, the candidate
can wait without a separate review. Merging the audit does not restart the
candidate. Use [scheduled recovery or an explicit build](ci-and-releases.md)
when the channel still needs qualification.

## Test a native developer remediation

To check a remediation before merging it, dispatch **Validate remediation prerequisites** on the fix branch with `native_dev_root` enabled. The `diagnostic-finite-native-dev-RUN-ATTEMPT` artifact contains the scan result and source provenance for the exact unpublished root manifest. Compare its observations with the last accepted developer scan. Production sealing adds boot artifacts and changes the manifest digest. The protected `Build Finite` workflow scans that sealed digest on `main` before signing and promotion.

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
