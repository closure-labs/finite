# Finite CI and delivery audit

20 December 2026 · [Reviewed main revision](https://github.com/closure-labs/finite/commit/7ecbd919fd1fad0ee90e4c91bc0d7fbd46c582ee) · Workload sample through 18:05 UTC

**Cutover update.** Legacy review generation and replay have retired.
Only [revocation](security-review.md#change-a-decision) remains available.
[Security reviews](security-review.md) now separate public
audits and candidates. Both Native production channels have retired.
[Vintage](ci-and-releases.md#build-and-validate) retains manual recovery on
main and unpublished branch tests.
The diagram and workload sample describe the incident at the reviewed
revision. The [execution matrix](#execution-matrix) reflects
the cutover.

**CL Decider compared different images against one active approval per scope.**
An older published system and a newer candidate can each introduce files missing
from the other's snapshot. Accepting either replaces the other's baseline.
An acceptance merge could itself produce another build, scan and review.
Meanwhile, failed qualification keeps the published image behind the candidate.

The routing changes remove avoidable builds and repeated API reads.
They retain daily scans, required checks, live authorization and independent
release qualification. Separate review histories address competing PRs
when public and candidate evidence differ.

## Cutover verification

[The cutover](https://github.com/closure-labs/finite/pull/762) starts both
review histories empty. The 104 retired records through
[#758](https://github.com/closure-labs/finite/pull/758) were all acceptances.
There were no revocations or rejections in that inventory. A simulated scan
against the full Git inventory required review in all eight combinations of
profile and producer scope, with no historical PR lookups. The old
[#723 provenance mismatch](#native-stable-evidence-for-github-support) can
no longer authorize or hold up new reviews.

A replay of the 104 merged snapshots yielded **102 requests with a shared
baseline and 97 with separate baselines**. The five differences were Vintage
candidates [#514](https://github.com/closure-labs/finite/pull/514),
[#557](https://github.com/closure-labs/finite/pull/557),
[#593](https://github.com/closure-labs/finite/pull/593),
[#691](https://github.com/closure-labs/finite/pull/691) and
[#740](https://github.com/closure-labs/finite/pull/740).
The public audit between #735 and #740 used to turn an identical candidate
snapshot into 163 exposure increases. The candidate baseline kept #735 and
found zero increases. #758 still had 19 new findings.

To reproduce, read the [inventory](../automation/security/retired/acceptances.json)
at the cutover in first-parent addition order. Start each run with empty
baselines. Group by profile list alone for the first run, then by profile list
and authenticated producer scope for the second. Apply
[`compare_findings`](../scripts/ci/security_decisions.py) and replace the
baseline only for the first snapshot or a new or worsened finding. This
assumes each requested snapshot was accepted. It measures the effect of scope
alone. It excludes closed PRs, live authority changes, blocked jobs and builds
that manual dispatch now avoids.

### First live public audit after cutover

The [public audit](https://github.com/closure-labs/finite/actions/runs/50683318287)
produced four healthy scans. [Scheduled reconciliation](https://github.com/closure-labs/finite/actions/runs/50684905026)
collected the results first. It requested one fresh review per public scope.
The [completion callback](https://github.com/closure-labs/finite/actions/runs/50684993793)
reported `already-collected` for all three and opened no duplicates.

| Scope | Normalized findings by profile | Review | Main run after merge |
| --- | --- | --- | --- |
| Vintage pair | 508 standard, 577 Dev | [#772](https://github.com/closure-labs/finite/pull/772) | [Checks only](https://github.com/closure-labs/finite/actions/runs/50686300609) |
| Native | 2,976 | [#773](https://github.com/closure-labs/finite/pull/773) | [Checks only](https://github.com/closure-labs/finite/actions/runs/50686661256) |
| Native Dev | 577 | [#774](https://github.com/closure-labs/finite/pull/774) | [Checks only](https://github.com/closure-labs/finite/actions/runs/50687039474) |

All three main runs skipped image work. An [explicit replay](https://github.com/closure-labs/finite/actions/runs/50687081907/job/156405536905)
of the same audit after the merges returned `covered` and
`proposalRequired: false` for all three scopes. Collection reported
`authorizesPublication: false`. Comparing identical findings locally as
candidate scans still required a fresh review for every profile. New or
worsened findings can still require review within either scope.

### Repeat audit on 21 December 2026

The [next scheduled public scan](https://github.com/closure-labs/finite/actions/runs/50865942778)
scanned all four published channels again. The [completion callback](https://github.com/closure-labs/finite/actions/runs/50869457366/job/157012182451)
identified that producer and returned `covered` with `proposalRequired: false`
for the Vintage pair, Native and Native Dev. It needed no new review. This
checks a new set of scans against the accepted public baselines. Candidate
admission still uses its own history.

The separate [repository history check](https://github.com/closure-labs/finite/actions/runs/50865565658)
on `7a998060` completed with zero findings across 936 refs after
[#800](https://github.com/closure-labs/finite/pull/800) and
[#801](https://github.com/closure-labs/finite/pull/801). This was a manual
verification of the repaired scanner.

### GNOME coverage

The [first GNOME integrity run](https://github.com/closure-labs/finite/actions/runs/50679574893)
verified the public pilot, asset inventory and signed origin. The
[installer check](https://github.com/closure-labs/finite/actions/runs/50685818111)
verified all four parts and both provider receipts for
[`finite-gnome-pilot-50371204464-1`](https://github.com/closure-labs/finite/releases/tag/finite-gnome-pilot-50371204464-1).
Its [hardware review](https://github.com/closure-labs/finite/pull/743) closed
without a recorded test result. [#718](https://github.com/closure-labs/finite/pull/718)
covers an earlier ISO. A physical result must identify the exact release.

The [GNOME audit](dakota-physical-pilot.md#triage-packages-in-the-public-gnome-origin)
refreshes digest-bound package evidence daily. A [combined run](https://github.com/closure-labs/finite/actions/runs/50687822079)
checked the origin and signed upstream build inventory. The scanner found
1,303 origin entries but could not identify the distribution. Build inputs
can include tools absent from the installed system. These checks grant no
approval. [The patched pilot](https://github.com/closure-labs/finite/pull/784)
added measured installed Nix evidence for both providers. The
[public verification](https://github.com/closure-labs/finite/actions/runs/50768012902)
covered the origin, upstream inventory and ISO parts. The
[physical test](https://github.com/closure-labs/finite/pull/785) is separate.

The [next pilot](https://github.com/closure-labs/finite/releases/tag/finite-gnome-pilot-50771938360-1)
has its [own hardware review](https://github.com/closure-labs/finite/pull/796).
Its [manual verification](https://github.com/closure-labs/finite/actions/runs/50827244890)
checked the four installer parts, the signed origin and the upstream inventory.
The [offline verifier](gnome-inventory.md) reproduced 1,303 origin packages
and 788 matches, including eight rated critical. The scanner could not
identify the distribution. The 1,222 upstream build elements have a different
scope. Only a scheduled origin scan satisfies the daily inventory check.

The [first scheduled inventory](https://github.com/closure-labs/finite/actions/runs/50884995003)
on 21 December reproduced all eight critical matches. The
[advisory review](gnome-critical-triage.md) traces four of them to one
HTTP/2 advisory in Gum and Git LFS.

On 22 December 2026, [#832](https://github.com/closure-labs/finite/pull/832)
shipped [pilot 50965123044, attempt 1](https://github.com/closure-labs/finite/releases/tag/finite-gnome-pilot-50965123044-1).
It shares the preceding pilot's bootc digest. Its [qualification](https://github.com/closure-labs/finite/actions/runs/50965123044)
records [schema 5 desktop checks](application-sources.md#what-the-iso-tests-cover)
under enforcing AppArmor for both providers. The [manual installer check](https://github.com/closure-labs/finite/actions/runs/50992857681)
verified all four public parts, the combined ISO and both provider receipts.
That run did not refresh the scheduled inventory. The [hardware check](https://github.com/closure-labs/finite/pull/848)
is specific to this ISO. If the hardware tests pass, record the results
and close the PR. Merging it withdraws the release.

## Why the reviews repeat

This section describes the original incident at `7ecbd919`. For current
triggers and decisions see the [execution matrix](#execution-matrix).

The checked-in [image policy](../automation/security/image-policy.json)
uses maintainer decisions. The 24-hour evidence age and 48-hour database
age constrain scanner freshness. Human acceptance has no automatic expiry.
The 7/30-day renewal report is informational. CodeQL, Dependabot, Gitleaks
and repository policy drift have separate triggers and outputs.

```mermaid
flowchart TD
  S[Daily or explicit build and ordinary main changes] --> C[Build Finite]
  U[Bluefin drift recovery every four hours] --> C
  C --> B[Candidate digest and scan artifacts]
  A[Daily signed public digest audit] --> D[Review controller]
  B --> D
  R[Six-hour audit replay for missed scopes] --> D
  D --> E{Live acceptance covers risk?}
  E -->|Yes| N[No review request]
  E -->|No| P{Covering pending review?}
  P -->|Yes| W[Wait without granting approval]
  P -->|No| H[CL Decider PR and exact-head human review]
  H --> Q[CI gate and authority check in merge queue]
  Q --> L[Replace active snapshot for this scope]
  L -->|Candidate recovery| C
  L -->|Published audit only| X[No candidate dispatch]
  B --> G[Live admission and digest-bound qualification]
  G -->|Pass| T[Promote verified signed digest]
  G -->|Fail| F[Prior public image stays in service]
  F --> A
  T --> A
  K[Dakota qualification branch] --> M[Both Nix providers and installed ISO tests]
  M --> V[Governed merge and protected GNOME origin signing]
  V --> I[Attested pilot ISO and hardware review]
```

- [Build](../.github/workflows/build.yml#L8) and [audit](../.github/workflows/image-security.yml#L3)
  request daily starts at 08:17 and 08:41 UTC. Hosted starts can be hours late.
  The audit verifies each signed digest and checks the tag again after scanning.
  The [controller](https://github.com/closure-labs/finite/blob/7ecbd919fd1fad0ee90e4c91bc0d7fbd46c582ee/.github/workflows/decision-proposals.yml#L3) collects
  trusted main evidence even when a later signing or VM job failed.
- [Admission](../scripts/ci/security_admission.py#L249) selects one active
  decision per profile. Vintage pairs `finite` with `finite-dev`. Native Stable
  and Dev each stand alone. Both producers use those same scopes.
  The [comparator](../scripts/ci/security_decisions.py#L193) checks component,
  advisory, severity, CVSS, known exploitation and exact shipped paths. A
  version-only change carries forward, but a different versioned path can
  expand exposure. Missing previously known CVSS fails closed.
- [Proposal creation](https://github.com/closure-labs/finite/blob/7ecbd919fd1fad0ee90e4c91bc0d7fbd46c582ee/scripts/ci/decision-controller.py#L30) checks current
  coverage and [pending proposals](https://github.com/closure-labs/finite/blob/7ecbd919fd1fad0ee90e4c91bc0d7fbd46c582ee/scripts/ci/decision_controller.py#L531).
  It binds the complete snapshot, prior records and producer packet into the
  proposal hash. A matching pending proposal grants no signing authority.
  [Queue verification](../scripts/ci/decision-check.py#L80) rejects stale or
  conflicting leaves. The PRs can coexist until that check.
- The [replay journal](https://github.com/closure-labs/finite/blob/7ecbd919fd1fad0ee90e4c91bc0d7fbd46c582ee/scripts/ci/decision-controller.py#L57) records
  completed collection per producer attempt and scope. A partial failure can
  retry one scope without generating the other PRs again. [Scheduled replay](https://github.com/closure-labs/finite/actions/runs/50627097949/job/156217368721)
  reported both other scopes already collected. A repeated run is not
  necessarily a repeated request for approval.

### Two observed chains

1. [#735](https://github.com/closure-labs/finite/pull/735) and
   [#740](https://github.com/closure-labs/finite/pull/740) contain the same
   660 normalized findings. Between them [#738](https://github.com/closure-labs/finite/pull/738)
   audited published kernel 7.3.8 against a 7.3.9 build. It added 386 findings
   and expanded exposure for 227. Returning to the candidate removed 386 but
   expanded 163 relative to the audit, including different kernel module paths.
   Both #738 and #740 came from revision `dd023719`. Removing path checks would
   hide real shipped-file changes.
2. [#745](https://github.com/closure-labs/finite/pull/745) accepted a Native
   Dev public audit. Its only change was a decision file. The resulting
   [main push](https://github.com/closure-labs/finite/actions/runs/50503839739)
   selected Native Dev and both drifted Vintage profiles. The paired scans
   produced [#746](https://github.com/closure-labs/finite/pull/746). Its
   [push](https://github.com/closure-labs/finite/actions/runs/50509118795)
   selected both Vintage profiles again. Both signing jobs exhausted API
   quota. Decider separately dispatched [Vintage](https://github.com/closure-labs/finite/actions/runs/50514356329)
   and [Vintage Dev](https://github.com/closure-labs/finite/actions/runs/50521910974)
   recovery. Both reached VM qualification and failed. Another chain ran from
   #683 through #688, #691 and #693. Each transition required a merge.

### Reviews open at the audited revision

The [audit callback](https://github.com/closure-labs/finite/actions/runs/50640852054/job/156260503832)
opened #748 and #749. The [build callback](https://github.com/closure-labs/finite/actions/runs/50649322874/job/156287060515)
opened #750 and #751. The build logs show [Vintage](https://github.com/closure-labs/finite/actions/runs/50637632414/job/156257752388)
and [Native Dev](https://github.com/closure-labs/finite/actions/runs/50637632414/job/156286134380)
stopped before signing for lack of acceptance.

The table compares exact PR-head JSON against the checkout's latest scope
records (#746 and #745). Counts are normalized occurrences, not distinct CVEs
or a live authorization verdict. Every worsening here was a path expansion.

| PR | Source | Scope | Total | New | Worse | Interpretation at observation time |
| --- | --- | --- | ---: | ---: | ---: | --- |
| [744](https://github.com/closure-labs/finite/pull/744) | Audit | Vintage pair | 1,066 | 396 | 227 | Missing #746 in supersession list. #748 covers this snapshot |
| [747](https://github.com/closure-labs/finite/pull/747) | Build | Native Dev | 366 | 0 | 77 | #750 covers the findings and adds ten |
| [748](https://github.com/closure-labs/finite/pull/748) | Audit | Vintage pair | 1,085 | 415 | 227 | Conflicts with #751 |
| [749](https://github.com/closure-labs/finite/pull/749) | Audit | Native Dev | 577 | 10 | 0 | Conflicts with #750 |
| [750](https://github.com/closure-labs/finite/pull/750) | Build | Native Dev | 376 | 10 | 77 | 77 expansions even against #749 |
| [751](https://github.com/closure-labs/finite/pull/751) | Build | Vintage pair | 689 | 19 | 0 | 163 expansions even against #748 |

The two newer pairs were incomparable in both directions. These historical
comparisons grant no authority under the current policy.

## Findings and remediation order

The evidence column describes the audited revision. The action column
includes subsequent fixes and remaining validation. **H** means confirmed
by code, history or run records. **M** means an inference needing validation.

| ID and confidence | Evidence and impact | Action, verification and risk |
| --- | --- | --- |
| P0.1 H | Shared authority in [admission](../scripts/ci/security_admission.py#L249) and competing recovery in [build selection](../.github/workflows/build.yml#L157). Five accepted proposals in the sampled week traced to builds on decision-only merges. | [#762](https://github.com/closure-labs/finite/pull/762) separated the scopes and paused automatic legacy builds. [#767](https://github.com/closure-labs/finite/pull/767) removed obsolete dispatch routing. The [live audit](#first-live-public-audit-after-cutover) confirmed the result. |
| P0.2 H | [Native Stable collection](https://github.com/closure-labs/finite/actions/runs/50640852054/job/156260503832) repeatedly receives 404 for #723 during [merge verification](../scripts/ci/decision-authority.py#L424). Healthy scanner output cannot reach review. | The cutover retired this acceptance. [#773](https://github.com/closure-labs/finite/pull/773) and the live replay verified fresh Native Stable collection without any provenance exception. |
| P0.3 H | [Repository security drift #591](https://github.com/closure-labs/finite/issues/591) reports deviations for verified action publishers, workflow PR approval permission and the Native ISO environment. [Policy](../automation/github/repository-security.json#L2) also defines [environment protections](../automation/github/repository-security.json#L122). | Resolved on 21 December. [Two passing audits and an independent bypass check](ci-and-releases.md#resolve-actions-and-native-iso-drift) covered the reported settings. |
| P1.1 H | [Vintage](https://github.com/closure-labs/finite/actions/runs/50514356329/job/155871703505), [Dev](https://github.com/closure-labs/finite/actions/runs/50521910974/job/155894970569) and [drift retry](https://github.com/closure-labs/finite/actions/runs/50587214428/job/156100567312) all log missing `nh` at `fresh/initialize`. [The shared recipe](../recipes/shared/base.yml#L8) and [bootstrap](../files/system/usr/libexec/finite/home-init#L3) invoke Foundation without provisioning that tool explicitly. | [#756](https://github.com/closure-labs/finite/pull/756) supplies pinned `nh` during bootstrap. [Hosted fixtures](https://github.com/closure-labs/finite/actions/runs/50663679746/job/156332048269) passed. Verify first login, upgrade and rollback on both channels during their next manual qualification. |
| P1.2 H | [Both](https://github.com/closure-labs/finite/actions/runs/50509118795/job/155855443988) [signers](https://github.com/closure-labs/finite/actions/runs/50509118795/job/155857889977) hit HTTP 403 with zero quota. Each Vintage profile revalidated the same 71 retired records. | [Paired collection](../scripts/ci/decision_controller.py#L509) shares retired provenance within one operation and immutable revision. The decision workflow no longer dispatches builds. Signers still verify live authority independently. |
| P1.3 H | [Authority](../.github/workflows/decision-authority.yml#L4) and [CI admission](../.github/workflows/ci-run-admission.yml#L3) had 169 and 157 `pull_request_target` startup failures respectively. GitHub explicitly [blocked authority](https://github.com/closure-labs/finite/actions/runs/50650732071) and [admission](https://github.com/closure-labs/finite/actions/runs/50650733264) under its [public repository default policy](https://docs.github.com/en/actions/reference/security/securely-using-pull_request_target#default-policy-for-pull_request_target). Review and queue callbacks still ran. | [#759](https://github.com/closure-labs/finite/pull/759) added trusted completion recovery. [#766](https://github.com/closure-labs/finite/pull/766) removed the blocked triggers. Keep the default restriction, review callbacks and both queue checks. |
| P1.4 H | [Single-profile recovery](../scripts/ci/decision_controller.py#L579) and [reused evidence](https://github.com/closure-labs/finite/blob/7ecbd919fd1fad0ee90e4c91bc0d7fbd46c582ee/scripts/ci/decision-controller.py#L30) could request a paired rebuild before checking for a pending review. The old PR summary hid the cause below up to 150 rows. | [#760](https://github.com/closure-labs/finite/pull/760) checks pending reviews and summarizes changed exposure. Missing paired evidence now blocks recovery. |
| P2.1 H | Twelve Dakota-only paths forced legacy selection. The [GNOME workflow](../.github/workflows/dakota-pilot.yml#L1) has a separate trigger. Ordinary PR success alone does not qualify that pilot. | **Patched** [exact paths](../scripts/ci/impact.py#L201) and pilot guidance. Verify mixed changes and both Nix providers. Keep unknown files conservative. Low effort and risk. |
| P2.2 H | The [bootc updater](https://github.com/closure-labs/finite/blob/7ecbd919fd1fad0ee90e4c91bc0d7fbd46c582ee/.github/workflows/update-bootc-runtime.yml#L22-L35) installed Nix before checking for updates and repeated setup on changes. The [image audit](https://github.com/closure-labs/finite/blob/7ecbd919fd1fad0ee90e4c91bc0d7fbd46c582ee/.github/workflows/image-security.yml#L31-L33) exported the read token throughout the job. | [#753](https://github.com/closure-labs/finite/pull/753) made setup conditional and scoped credentials. The hosted bootc updater has since retired. Maintainers can [propose a verified pin locally](bootc-runtime.md#propose-a-native-runtime-update). |
| P2.3 H | ShellCheck 0.12 flagged recursive removal of `/opt` in the [disposable builder](https://github.com/closure-labs/finite/blob/55c75e514a42552b01a6da773f1b1f8c70a82152/experiments/containerfile/build.sh#L16). | The patch restricted removal to empty directories and links. The unpublished builder has since been retired. |
| P2.4 M | The former drift recovery job could retry the same broken revision on every poll. One [Native root job](https://github.com/closure-labs/finite/actions/runs/50503839739/job/155837309604) hit a GHCR throttle. | [Upstream polling](../.github/workflows/update-bluefin.yml) covers Dakota only. Review [Classic and DX pins locally](ci-and-releases.md#manual-classic-and-dx-pins) and dispatch each intended build explicitly. |
| P3.1 M | GNOME [promotion](../scripts/ci/dakota_native_origin.py#L85) verifies vendor inputs, digest, OIDC signature and public visibility. The four-channel [scan matrix](../.github/workflows/image-security.yml#L28) omits GNOME. No equivalent recurring Finite digest admission was found there. | The [separate GNOME audit](#gnome-coverage) verifies the public origin and refreshes package evidence. Check the installed closure and physical results separately. |

### Native Stable evidence for GitHub Support

[PR #723](https://github.com/closure-labs/finite/pull/723) reports merged
and its approved head is `15d34e0c29ac57ca9ebdc74a3768113b9235d2a4`. The REST
response's `merge_commit_sha` is [403b5a43](https://github.com/closure-labs/finite/commit/403b5a43113928228e68737e49d1249892299c0d),
which merged #724 and lacks the proposal. The [verified child merge](https://github.com/closure-labs/finite/commit/3f3c95c462d7870205bef05ba6577d6c6b5a81eb)
has that SHA and the reviewed head as its two parents. The reviewed head,
child and audited main all contain blob `f762d10bf61d244ec06f4913e57ba35c7bfc37fd`.
The parent returns 404 for the same path. [Replay](https://github.com/closure-labs/finite/actions/runs/50627097949)
failed on the same record. The [merge group](https://github.com/closure-labs/finite/actions/runs/50122756885)
and [authority run](https://github.com/closure-labs/finite/actions/runs/50124032938)
point to the child. GitHub's PR API associates neither the child with #723
nor the approved file with the reported merge. Reproduce with read-only requests.

```bash
repo=closure-labs/finite
file=automation/decisions/security/f0eb2036abdc599e455bcf1045d54838d887b62a2d6f9706e8a3e961c4254da0.json
gh api "repos/$repo/pulls/723" --jq '[.merged,.head.sha,.merge_commit_sha]'
gh api "repos/$repo/commits/3f3c95c462d7870205bef05ba6577d6c6b5a81eb" --jq '[.commit.verification.verified,.parents[].sha]'
gh api "repos/$repo/contents/$file?ref=403b5a43113928228e68737e49d1249892299c0d" --jq .sha
```

The cutover removed this historical dependency. No SHA exception or
alternate ancestry rule was added. Keep exact provenance checks for every
active decision.

## Workload and expected savings

The GitHub Actions REST query used `created=2026-12-13..2026-12-19` in UTC.
GitHub reported 2,500 runs across the repository. The following are workflow
runs including skipped callbacks, not runner jobs. Counts use the latest
recorded conclusion. The 1,000-result filter limit affected CI admission,
so its startup failures were counted with a separate event filter.

| Workflow | Observed in seven days | Interpretation |
| --- | ---: | --- |
| Build Finite | 382 | 103 PRs, 84 review events, 66 merge groups, 65 main pushes, 8 scheduled, 56 dispatches |
| Main pushes adding only security decisions | 27 of 65 | 17 public audits and 10 candidate acceptances. 24 failed and three succeeded |
| Build dispatches | 56 of 56 failed | 16 Decider requests and 40 GitHub Actions targets including 14 Vintage, 12 Vintage Dev and 14 Native Dev |
| Published image security | 8 successful | Four channels per matrix, 32 channel selections |
| Reconcile maintainer decisions | 140 | 78 successful, 47 failed and 15 canceled. A failed run can still produce valid proposals for healthy scopes |
| Update Bluefin upstream | 19 successful | Resolver success does not imply a successful dispatched build |

The audited ledger had 103 accepted records and 95 distinct normalized finding arrays.
The eight repeats include historical conflict resolution. There are 72 Vintage
pairs, 20 Native Dev records and 11 Native Stable records. GNOME hardware
reviews are separate. Seven scheduled builds previously selected 21 legacy candidates.
The retained daily public audit checks 28 channel digests per seven runs.

- **Observed opportunity.** Summing `completed_at - started_at` for non-skipped
  image, staging and Native tool jobs gives 63.9 runner-minutes on the #745
  push and 46.0 on #746. The revised selector removes those routes for these
  two diffs, about **110 gross runner-minutes** before later recovery,
  release overrides or retries. Checks, concurrent jobs and billing rounding
  make this different from elapsed time or net cost. No weekly extrapolation.
- **Read volume.** A paired check against #746 has 71 retired ancestors per
  profile. Initial reads under an unchanged main revision can reuse the first
  71 historical validations instead of repeating them. Savings vary on a moving
  main. No cache crosses an invocation or replaces live publication checks.
- **Other reductions.** The bootc updater originally ran daily and was already
  manual when retired. A first-parent replay from November 19 found #679 and #681
  no longer forced legacy selection from Dakota-only paths. Operators now
  [check Vintage drift locally](ci-and-releases.md#manual-classic-and-dx-pins)
  without starting a production build.
- **Measure after rollout.** Compare the next seven full days by actor, event,
  SHA, image, proposal scope and source attempt. Track signed delivery age,
  scanner health, approval-to-publication time, rate-limit failures, duplicate
  finding arrays and job seconds. Preserve the 36-hour audit freshness alarm.
  Hosted savings and the remaining approval count are unmeasured.

## Execution matrix

| Event | Before | After cutover |
| --- | --- | --- |
| Contributor or fork PR | Source checks, secret scan and CodeQL | Same. Execution holds may apply |
| PR review and merge queue | CI gate and App authority required | Same. Verify exact reviewed heads and queue trees |
| Main pushes, including recipe changes | Source validation plus legacy selection and drift recovery | Validate sources. Vintage image assembly is limited to validation branches |
| Accepted public audit | Could trigger drift recovery and displace a candidate approval | Updates only the audit scope. No candidate work |
| Accepted candidate | Main push and decision recovery could compete | Resume only an eligible retained Vintage candidate by run and digest |
| Pending or incomplete scan | Reused and partial scans could request another pair | Check for a matching pending review. Keep recovery blocked if the required evidence is unavailable |
| Scheduled work | Daily candidate rebuilds plus public audits | Daily signed public audits, six-hour missed-audit replay and GNOME integrity and package checks |
| Dependency updates | Grouped Actions updates, pinned inputs and drift polling | Keep GNOME and shared input automation. Prepare legacy Bluefin, bootc and Determinate updates locally. The weekly Determinate check reports evidence only |
| Manual dispatch and release decisions | Explicit targets, recovery and paired release publishing | Require a main dispatch and the approved proposal hash to publish a prepared Vintage pair. Recheck live candidate authority |
| GNOME publication | Dedicated qualification branch, protected promotion and ISO hardware review | Same. Manual qualification on main remains validation only |

### Retired manual jobs

The unpublished Bluefin Containerfile comparison, Fedora Nix backport pilot
and targeted RPM transaction test have been removed. The installer no longer
accepts validation archives from either Fedora Nix pilot branch.

The one-time Native image and console add-on signers depended on a fixed
image and kernel. Their reviewed records remain in the [archive](../archive/README.md).
The disposable Native migration rehearsal was retired in
[#787](https://github.com/closure-labs/finite/pull/787). New installations use
the [GNOME qualification workflow](../.github/workflows/dakota-pilot.yml).

### Legacy workflow changes on 21 December

The [Native importer trial](https://github.com/closure-labs/finite/pull/802)
and [fixed-run remediation probes](https://github.com/closure-labs/finite/pull/803)
were removed. The [first](https://github.com/closure-labs/finite/actions/runs/50875400966),
[second](https://github.com/closure-labs/finite/actions/runs/50875418326) and
[third](https://github.com/closure-labs/finite/actions/runs/50875431768)
main-push callbacks all skipped Native ISO reconciliation. Dispatched builds
can still leave an ISO behind if interrupted during upload.

The [scheduled upstream check](https://github.com/closure-labs/finite/pull/804)
now follows Dakota. The [standalone Vintage ISO and VM jobs](https://github.com/closure-labs/finite/pull/805)
were retired. A paired release needs the exact preserved ISO from each
qualification. If the artifacts expire, qualify again.

After [#806](https://github.com/closure-labs/finite/pull/806) and
[#808](https://github.com/closure-labs/finite/pull/808) merged, a
[dispatch without inputs](https://github.com/closure-labs/finite/actions/runs/50876863467)
on `16f0a410` selected `checks-only`. Selection, documentation checks,
Nix and runtime contracts, and the CI gate passed. The other 19 jobs
skipped, including all image, signing and publication work. The
[review callback](https://github.com/closure-labs/finite/actions/runs/50878055754/job/157042082911)
reported `checks-only-without-scans` for attempt 1 of that run. It skipped
Nix setup, review token creation and proposal collection.

## GNOME transition and compatibility

[GNOME](../sources/dakota.json#L3) uses `ghcr.io/closure-labs/finite-gnome:stable`.
[Vintage and Native](../scripts/ci/image_identity.py#L15) use the separate
`ghcr.io/closure-labs/finite` package. Vintage retains the `finite` and `latest`
aliases, Vintage Dev retains `finite-dev`, and Native has its own
`finite-native` and `finite-native-dev` tags. Keep the four profile identifiers,
historical decisions and signed release receipts stable. Redirecting an
OSTree alias to a different boot architecture could strand existing users.

At the audited revision a case-insensitive literal search found 24 files for
`finite-gnome`, 166 for `finite-native`, 26 for `finite-vintage` and 161 for
`dakota`, with 327 distinct paths including history and fixtures. Reproduce
the line inventory with `git grep -inIE 'finite-(gnome|native|vintage)|dakota' 7ecbd919`.
Review semantic aliases in the [selector](https://github.com/closure-labs/finite/blob/c1db61e58289333d0b4e943c31f3e83e9733781a/scripts/ci/release-selection.py),
[registry mapping](../scripts/ci/image_identity.py), [recipes](../recipes),
[installed update tools](../files/system/usr/bin) and [release policy](ci-and-releases.md)
before retiring any path. Downstream private deployments cannot be counted here.

The current [installation policy](gnome-transition.md) requires a fresh ISO.
The original migration and notice schedule has been retired. Retain verification
of published artifacts while removing redundant legacy jobs. GNOME still
uses shared [memory monitoring](../scripts/native-installer/watch-memory.py),
[UKI tooling](../scripts/dakota/qualify-uki-providers.sh), the bootc importer
and the Dakota upstream watcher.

## Verification and rollback

- Reviewed all 49 workflow files, local composite actions, release paths,
  security policy, dependency updates and relevant scripts. The live rules
  required `CI gate` and `Maintainer decision authority`, with up to three
  speculative builds and one all-green entry per merge. Reviewed workflow
  action references were SHA-pinned. CodeQL uses separate Python and Actions
  categories. Default CodeQL settings were inaccessible (403). No evidence
  implicated CodeQL in creating these decision PRs.
- Replayed all 103 first-parent decision diffs through the protected-push
  selector. All 38 audit records avoided forced image work, all 14 Native Dev
  candidate acceptances retained qualification, 50 Vintage candidate records
  used the coordinator route and one Native Stable candidate stayed manual.
  Compared the open PR snapshots with `security_decisions.compare_findings`.
  These comparisons identify changes only and grant no approval.
- Local validation of the combined changes covered 49 Python test files including controller,
  admission, authority, revocation, replay, release selection, updater,
  recovery, security, image identity and GNOME qualification fixtures.
  1,106 passed and two required a Nix store fixture or packaged credential
  wrapper. Actionlint 1.7.12 used the repository projection. ShellCheck 0.12,
  Gitleaks 8.30.1 fixtures, SecretSpec 0.19.1 and offline Zizmor 1.33.1 ran.
  Existing Zizmor ignores and suppressions still apply.
- The initial audit dispatched no hosted workflow. No full Nix build, signed image,
  registry update, hardware install, VM cycle or live credential mutation
  was performed. The startup policy diagnostic appeared in the run annotations.
  Branch controls, review eligibility, ledger history, publication gates,
  release tags and existing PRs were left in place.
- On a regression revert the affected scheduling, summary, updater or
  selector change separately. Use the existing explicit channel dispatch
  if a candidate needs immediate recovery. Verify the next healthy four-way
  audit, actual reviewer check and release readiness before declaring success.
  Never roll back by deleting decision records.

### Upstream references

- GitHub documents [event filters and privileged triggers](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows)
  and [concurrency](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency).
  The default pending slot permits replacement. Retain scoped replay and
  measure cancellations before changing queue behavior.
- GitHub's [REST guidance](https://docs.github.com/en/rest/using-the-rest-api/best-practices-for-using-the-rest-api)
  favors bounded reads and respecting rate limits. The [PR](https://docs.github.com/en/rest/pulls/pulls#get-a-pull-request)
  and [commit comparison](https://docs.github.com/en/rest/commits/commits#compare-two-commits)
  contracts explain the independent provenance checks.
- [Secure use of Actions](https://docs.github.com/en/actions/reference/security/secure-use)
  supports full commit pins, least privilege and separation of untrusted PR
  code from credentials. For GNOME parity use [SLSA provenance](https://slsa.dev/spec/v1.2/provenance)
  and [Cosign verification](https://docs.sigstore.dev/cosign/verifying/verify/)
  alongside vulnerability evidence.
