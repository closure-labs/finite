# CI and publication implementation

[Vintage recovery](ci-and-releases.md#build-and-validate) requires a retained
candidate. Recovery does not incorporate newer DNF or BlueBuild inputs.
Publication still requires healthy scans, signed Bluefin provenance, Cosign
signatures, and fresh-install and upgrade/rollback qualification. Scheduled
audits continue for published images, including Native Stable and Native Dev
after the end of Native production. GNOME uses its own
[qualification workflow](dakota-physical-pilot.md).

Full native SPDX SBOMs are retained as immutable OCI referrers. A signed
[SBOM-reference predicate](automation/sbom-reference-v1.md) binds each full
document's hash and size to the exact image; this avoids GitHub's 16 MiB inline
SBOM limit without dropping packages or file evidence. Build provenance remains
independently attested.

CodeQL scans Python and Actions. Nix and shell retain their existing dedicated
checks. StepSecurity Harden Runner runs in Community audit mode on GitHub-hosted
build, scan, attestation and signing jobs. Neither integration decides whether a
vulnerability is acceptable. Harden Runner's upstream global blocklist still
blocks known malicious destinations in audit mode; no custom egress allowlist
or paid policy feature is configured. Community does not include StepSecurity GitHub Checks,
workflow run policies, or Actions governance. No subscription or trial is needed.

Dependabot remains the dependency updater. This repository currently uses its
GitHub Actions ecosystem, grouped updates, cooldowns, and composite-action
discovery. Renovate does not provide enough additional value here to justify a
second updater. Foundation and Bluefin keep their provenance-aware updaters.
Cloudflare deployment/runtime controls do not replace source, dependency, or
native image scanning.

## Human decisions

The default-branch App controller creates bot-authored review PRs. The complete
security proposal includes its scope, covered profiles, all severities including Unknown,
normalized CVE/component/exposure records, risk ceilings, and an immutable GHCR
packet. Review summaries link vulnerabilities; the full packet contains native
reports and authenticated producer identities and hashes.

Before Nix or App credential setup, a completed build callback checks whether
the producer failed, was cancelled or timed out without any native scan
artifacts. The read-only check binds repository identity, workflow, event,
source and attempt to live run metadata, verifies a complete bounded artifact
inventory, then rechecks the run for a retry race. Only that case skips the
controller callback. Missing, malformed or changing metadata keeps the existing
controller path. Any `security-` artifact, including partial, expired or
older-attempt evidence, also keeps strict collection and validation.

This skip records the failed producer conclusion; it does not certify scan
health or authorize publication. Independent delivery health still observes
the build failure. Only manual builds and public audits feed collection.
Scheduled reconciliation replays missed audits. A merge of a security decision
does not trigger the controller.

Only a current human member of `closure-labs/super-admins` (team ID `20196962`)
with effective maintain/admin access may approve the exact PR head. The App-origin `Maintainer decision authority` check verifies current role,
review state, live pinned-team membership, immutable proposal content and merge provenance. It also protects
changes to the verifier and privileged workflow controls. Labels, PR comments,
self-reported approvers, AI `reviewedBy` fields, publisher provenance and merged
JSON alone cannot grant authority. Loss of team membership, a push, dismissed review or unresolved eligible
changes-requested review prevents admission. Merge queue content must match the
approved governed content even though its synthetic SHA differs.

Every [GNOME qualification input](../scripts/ci/dakota_release_candidate.py)
requires review on its exact PR head. This applies to all branches targeting
`main`, including single-file changes to `lib/`, `sources/`, `patches/nix/`,
`devenv.lock`, the Secure Boot certificate, the logo or a guest test.
The review also covers `lib/check-sources.nix`, which defines the files
available to CI checks but is outside the GNOME image inputs. The
[review rules](../scripts/ci/governed_tree.py) also cover both names of a
renamed file. A passing check that found no governed changes cannot supply
the human approval evidence required for
[publication](dakota-physical-pilot.md#qualify-and-publish-an-image).
Keep the reviewed revision through successful qualification and merge.

Accepted risk has no renewal timer. Same CVE/component/profile risk may carry
across package versions and image digests when severity, CVSS, exploitation and
exposure stay the same or improve. New/worsened risk requires another decision;
new fix availability alone does not. Components without a stable package URL are
bound to an exact image digest. Missing coverage, malformed evidence, stale
current scanner databases and API failures cannot be accepted as vulnerability
risk. Scanner completion and admission remain separate states.

Supersession is explicit. Revocation blocks future publication; it does not
withdraw published releases. Only the active leaf needs current human authority;
superseded records retain immutable bot merge provenance so a new authorized
maintainer can reaffirm a decision after an earlier reviewer's departure.

## Official versions

One release-set proposal covers finite and finite-dev for a version, while the
existing `finite-VERSION` and `finite-dev-VERSION` release pages remain separate.
Both qualified ISOs and immutable core asset hashes are prepared before approval.
Large ISOs split into deterministic GitHub-sized parts before their approval
identity is calculated. Refreshed scan/signature evidence remains outside the
immutable product identity. New unresolved findings wait for a separate security
decision rather than repeating release approval for unchanged product bytes.

Publication rechecks authority and admission before credentials and before
publishing. Its durable journal uses a payload identity and compare-and-swap
updates, reserves versions, and reconciles existing exact tags/assets. It never
retargets a tag or overwrites a mismatched asset. Both drafts are staged before
either is published. GitHub cannot atomically publish two releases: a partial
outcome is recorded and resumed without pretending both succeeded.

## Bootstrap and cutover

CL Decider is installed, its App-bound required check is live, and Super Admins
membership verification has passed against the private team. The initial
both-profile baseline was approved and merged in
[PR 188](https://github.com/closure-labs/finite/pull/188).
[PR 191](https://github.com/closure-labs/finite/pull/191) tracks the separately
reviewed activation of `maintainer-decision` mode. Its CI correction gives
historical policy tests an explicit legacy fixture; the complete 1,072-test
CI/BlueBuild matrix passes in both legacy and maintainer modes.

The exact merged release proposal is the single manual release approval. The
`release` environment retains signing secrets and main-only deployment access;
it adds no second reviewer prompt. Current authority and fresh evidence are
checked before signing and publication. Package-cleanup retains its separate
Super Admin approval. The sequence below records the earlier activation and
verification boundaries.

Initial baseline proposals use the same native severity and CVSS calculations as
the eventual maintainer mode. Legacy AI dispositions cannot suppress those
observations, and preparing a proposal does not change publication enforcement
or grant human approval.

1. Install the repository-scoped App and configure its public IDs/bot login and
   SecretSpec private key. Grant Organization Members read and approve the
   installation update; verify the pinned Super Admins team. Keep the existing audit App read-only.
2. Exercise authority checks on ordinary PRs, exact-head reviews, stale/dismissed
   reviews, forged proposals and merge queue commits. Add the required check with
   this App's integration ID to live main protection and both checked ruleset
   policies. The proposer refuses to autoqueue before this binding exists.
3. Compare complete scan observations with existing enforcement. Merge an explicit
   human-approved initial baseline covering both profiles. Existing AI reviews and
   publisher authentication are not grandfathered into that baseline.
4. In a separately reviewed cutover PR, change image policy to `maintainer-decision`
   with only native-health fields and confirm both profiles can independently
   verify `covered` admission before signing/promotion. Run the new two-image
   release path and its retained-evidence recovery checks.
5. Update checked repository policy and live release environment together to
   remove its repeated human reviewer, retaining main-only credential access.
   Cancel superseded publication runs. Old release paths must not bypass the
   unified decision path; retire their entrypoints when cutover is complete.

The mode's native-health fields are schema, mode, maxDatabaseAgeHours,
maxEvidenceAgeHours, distributionAliases, requiredReleasePackage,
minimumRpmPackages, requiredProviders, and coverageProbePackage. Remove obsolete
AI review/exception fields when constructing that cutover policy. Activation must
fail closed if the App, baseline, or verifier is unavailable.

Operators can request recovery of an approved candidate after a fresh review.
The six-hourly health check maintains one issue for an
audit missing more than 36 hours or a human decision pending more than 72 hours.
Neither timeout approves nor rejects risk. All diagnostic/cache benchmarks remain
on demand. New caches require three comparable measurements before activation.
The decision packet GHCR package is separate from existing image/ISO cleanup;
referenced packet digests must be retained permanently.

## Verification

Focused tests cover risk carryover, new/worsened/unknown findings, empty initial
baselines, scanner failures, forged/stale/dismissed approvals, role changes,
supersession/revocation, exact queue content, packet integrity, release retries
and immutable assets. Hosted CI supplies full Nix checks. Local verification uses
installed Python/shell/lint tools to avoid the documented workstation Nix OOM.
