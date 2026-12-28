# CI and releases

## Finite release path

Finite is the GNOME desktop based on signed Dakota. Use a
[clean ISO installation](gnome-transition.md) for cutover. Compatible
subsequent builds support [verified updates](finite-stable-updates.md).
The canonical download is `finite.iso` and the signed stable origin is
`ghcr.io/closure-labs/finite:stable`. Keep the original installation receipt.

1. [Qualify Finite](../.github/workflows/dakota-pilot.yml) checks the exact
   signed inputs, security findings, both installed Nix providers, UKI
   trials, the community installer and final packaging. Each push to
   `fix/dakota-qualification/<topic>` needs its own successful run.
2. Check the eligible human approval of the exact head. The merge queue
   verifies the candidate against the assembled inputs.
3. [Deliver reviewed Finite](../.github/workflows/finite-delivery.yml)
   starts from the protected merge. The origin workflow signs the candidate
   and the ISO publisher authenticates the complete public release.
   For the first stable release, a successful public RC audit triggers
   promotion automatically. The publisher verifies the RC audit evidence
   and inspects the public stable release before activating it.
4. Check [daily inventory](../.github/workflows/dakota-published-audit.yml)
   separately. The scheduled job verifies the active alias. An explicit
   withdrawal proposal requires its own human decision.

Follow the [publication and retry procedure](finite-delivery.md).
Keep [qualification inputs](../scripts/ci/dakota_release_candidate.py) unchanged
through stable activation. An unrelated documentation merge can proceed.
If it changes the publisher SHA between the RC audit and stable dispatch,
[check the draft and repeat the RC audit](finite-delivery.md#recover-without-changing-the-candidate).
The VM retry window is shorter than the publication window. Check
[which artifacts must still be available](#failed-job-qualification-retries).
Read [installed closure measurements](gnome-closure-verification.md) alongside
[origin package evidence](gnome-inventory.md). A scan can succeed with findings.

## Workflow responsibilities

| When | Work and purpose |
| --- | --- |
| Pull request or merge group | Build Finite checks the assembled source and calls the protected incoming scan. The GitHub App verifies human decisions independently. |
| Execution hold or review change | CI admission can release a held run. A review event wakes the authority worker without producing a source gate result. Only the queue checks the final assembled qualification inputs. |
| Main push | Source checks and CodeQL verify the merged tree. Input-specific cache jobs build and test public substitutes. Delivery starts only for an eligible reviewed merge. |
| New candidate | Upstream discovery checks signed Dakota releases. A batch prepares the draft. Qualification tests both providers, then readiness requests review and can opt the verified head into protected auto-merge. |
| Release | The signer and ISO publisher run with separate permissions. The first RC audit triggers promotion. Stable activation and withdrawal require independent evidence. |
| Scheduled maintenance | Repository settings, secrets history, published inventory, audit freshness and upstream changes can drift without a commit. Cache pruning and cost reports use separate deletion and read permissions. |
| Manual diagnostics | Go binary inspection and optional full public ISO verification provide evidence for investigation. Neither can satisfy qualification or activate a release. |

## Vintage and Native scope

Hosted builds, candidate recovery and publication have ended for Classic,
DX, Vintage and Native. Existing images still receive daily security audits
until registry retirement. Preserve the [Native ISO verification records](native-stable-promotion.md).
Do not rerun a historical writer. Moving to GNOME requires a
[clean installation](gnome-transition.md).

For human findings decisions, start with [security review](security-review.md).
[Implementation status](ci-maintainer-decisions.md#bootstrap-and-cutover) tracks
the one-time policy activation and release transition.

## Build and validate

[Build Finite](../.github/workflows/build.yml) validates pull requests,
merge groups and pushes to main. Selection, text checks and local Markdown
links share one checkout. The preflight checks governed files on PRs and
queue entries. A two-commit fetch depth includes the parents of the test
merge. The comparison includes both sides of a rename. A missing base,
empty diff or unavailable comparison selects the full Nix aggregate.
Nix evaluates a shallow checkout of the selected commit. The incoming
and historical secret scans retain the full history they inspect.

Only [known prose paths](../scripts/ci/impact.py) can skip Nix. Policy
examples, test data and the tested App guide still run their contracts.
The aggregate includes [real Gitleaks fixtures](gitleaks-workflow.md).
Separately, the read-only incoming scan checks every PR and queue entry,
including documentation, with tools from protected source. The required
`CI gate` consumes that run's result directly. The historical audit tracks
older findings separately.

CodeQL checks Actions and Python on PRs and main pushes, weekly and on
request. PRs run read-only. Only the branch job can write security events.
CodeQL is outside the required merge-queue checks. If it becomes required,
add the queue trigger with that policy change.

The [trusted CI execution policy](ci-execution-admission.md) can release
execution holds on the current head before human review. For a stale
approval result, use [approval recheck](approval-recheck.md). Periodic
reconciliation also refreshes stale observations.

A manual **Build Finite** run always checks source. It accepts no release
inputs and rejects bot dispatches. No build job has a registry writer,
signing key or release environment. To qualify GNOME, use the
[dedicated workflow](../.github/workflows/dakota-pilot.yml).

Governed workflow, signing, policy and tooling updates require an eligible
submitter as well as human review. Official Dependabot remains the author of
[strictly classified Actions pin updates](dependency-review.md); an eligible
Super Admin must still approve the exact current head. This narrow exception
does not apply to release/security proposals, arbitrary workflow edits or lock
files. Other submitters retain their existing rules. The early read-only
preflight checks native identity, file shape and exact trees without granting
human authority; the trusted App worker additionally parses the complete pin
diff and verifies live reviewer eligibility.

Use hosted CI for full Nix evaluation, aggregate checks, VM qualification and
large ISO verification. Local full-check evaluation exhausted memory on the
15-GiB development workstation during the October 14 rollout. Keep local review
to small standalone tests and text checks; do not run unbounded or parallel Nix
verification alongside desktop work. Any specifically requested local heavy
run needs explicit process memory and CPU limits before it starts.

Maintenance, registry and publication commands use `lib/ci-tools.nix`, which
reads the existing `flake.lock` directly. Its shells share package definitions
with the flake's CI and release shells without evaluating the Home Manager/Den
configuration. SecretSpec mapping and trusted PR validation use the same
lightweight entry point and retain their existing credential and review checks.
The devenv check and lock-validation tasks also obtain their launchers here.
Image identity calculation and payload staging use `lib/ci-payload.nix` to
evaluate the existing payload from the root flake's locked tools and the
same Foundation Tack pin used by the public image outputs.
The root flake defers its nine existing exports, avoiding Den composition when
reading inputs; accessing an export still evaluates the original module result.
The aggregate's
`payload-entry` proof requires the exact same derivation as the public
`image-payload` output. Local-path evaluation uses `--impure` only to open the
checkout; lock updates and writes remain disabled. See the
[payload evaluation incident](ci-payload-evaluation-2026-10-23.md).
The check launcher discovers the proof names and aggregate derivation in one
root-flake evaluation, releases that evaluator, builds the aggregate, then checks
standard flake outputs and every proof closure. Creating the launcher itself
does not evaluate Den or Home Manager. The lock updater retains its exact
flake-provided devenv package for the weekly input refresh.

Foundation owns the Home Manager modules, catalog and tested dependency lock.
Finite pins a CI-qualified Foundation source with Tack and includes its source
and an offline-ready personal consumer in the image. The update workflow
follows the configured Foundation maintenance branch and proposes its exact
CI-qualified commit, Tack lock and source provenance for review. Foundation's CI
validates its default profile and role/package combinations. Finite validates
its OS integration. [Foundation delivery](foundation-delivery.md)

Finite still pins Den and its gen hub for repository module orchestration. These
tooling dependencies do not override Foundation's independent Home Manager pins.

Nix concurrency is measured per runner, including CPU affinity and cgroup limits.
The shared setup verifies the Determinate client and effective build/evaluation
settings after installation. A standard 4-CPU/16-GiB runner uses four build jobs,
one core per job and four evaluation threads; smaller or larger runners receive
a CPU/memory budget. The 2-CPU/4-GiB qualification guest receives one build job,
two cores per job and one evaluation thread. See the
[Nix workflow resource audit](nix-workflow-resources.md) for coverage and limits.

The [shared Nix setup](../.github/actions/setup-nix/action.yml) configures the
public substituters and trust keys for every job. Actions caching is opt-in.
Only aggregate checks request `cache-mode: checks`. Check snapshots use the platform, Nix and
Tack locks, tool-shell definition and SecretSpec source identity as their key.
A miss can reuse the latest v3 snapshot for the same platform. Nix still
evaluates every current check derivation.

Before restoring a store snapshot, setup checks the installed `ValidPaths`
columns against the nine supported by cache-nix-action v7. If the schema
differs or cannot be read, setup caches only source downloads. This preserves
the provenance column in Determinate Nix 3.25.0. An explicit `cache-mode: sources`
restores only downloads. The default `none` skips both Actions caches.

Only successful checks on main pushes and manual main builds save shared
caches. PR and merge queue jobs can read them. Successful aggregates keep
a temporary GC root through the save. Garbage collection targets a 1 GiB
store before saving a snapshot. Rooted paths can prevent reaching that target.
Registry credentials remain outside cached paths.

VM validation uses the pinned `vm-tools` output from `lib/ci-tools.nix`, with the
existing Determinate client and public binary caches. The shared setup action
provides QEMU's VM-test build, OpenSSL, Skopeo, SSH, ISO/firmware editors and
Secure Boot firmware. It preserves the host Nix and BlueBuild executables.
Firmware paths enter only through a validated Nix store output. Qualification
records the actual executable paths and hashes, package versions and firmware
hashes; legacy apt contexts remain readable and different contexts cannot reuse
qualification. Changing this tooling requires fresh VM evidence.

Contract checks declare separate source inputs for home integration, Nix lifecycle,
firmware/ISO editors, dependency updates, workflow lint and repository policy.
The full `.#ci-checks` aggregate remains required. Changes outside a group's
inputs can reuse its existing Nix result; changed tests or their dependencies
change the derivation normally. Documentation checks use the runner's
Git and Python. The Foundation and lock updaters use the same
[repository checker](../scripts/ci/repository-check.py) in text-only mode before
they request PR credentials.

The [runtime cache workflow](cachix-publication-policy.md#patched-nix-runtime)
seeds the patched Determinate and community runtimes on relevant main pushes.
Run it manually on protected main to retry. The optional check writer
requires `FINITE_CACHIX_WRITER=true` and a successful **Build Finite** push
or manual run on main. It realizes allowlisted check outputs at the exact
build commit before loading the Cachix upload token.

[Maintain trusted CI caches](../.github/workflows/cache-maintenance.yml)
prunes Actions caches every six hours or on manual dispatch from protected
main. Cleanup requires a complete inventory. For each platform it keeps
the two newest main check snapshots and Grype databases, and the newest
main source download cache. It leaves other keys and branches alone.
Only the cleanup job has Actions write permission. Scheduled and manual
maintenance cannot publish to Cachix.

Nix uses its native 15-second connection timeout, 60-second stalled-download
timeout and three download attempts. The stall timeout measures inactivity,
not total transfer duration. Verbose Nix output reports fetch and evaluation
activity during checks; test and evaluation failures remain fatal.

Hosted checks evaluate the aggregate derivation in one process, then build that
exact derivation in a separate process. This releases the Home Manager evaluation
heap before builders start. Each phase retries only recognized transport failures;
build retries reuse the evaluated derivation. The successful aggregate remains
rooted for post-job cache collection. Job summaries report evaluation and build
time separately, including retries; no lock updates are allowed during evaluation.

The required `CI gate` runs for each source check and manual build. It requires success from selected
jobs and verifies that other jobs were explicitly skipped. Failures,
cancellations and missing selection outputs block merging. Merge-queue checks
use the queue's base and proposed merge revisions.

Historical build inputs, qualification receipts and OCI evidence retain the
original profile names. See the [workstation qualification record](workstation-qualification.md)
and [upstream preservation contract](upstream-kernel-variants.md).

## Bluefin updates and recovery

[Update Dakota upstream](https://github.com/closure-labs/finite/actions/workflows/update-bluefin.yml)
checks signed Dakota stable every four hours at minute 43. These discovery
runs do not download image layers or open PRs. At 09:47 UTC the same
workflow collects one set of [qualification inputs](#daily-finite-candidate).
GitHub may delay a run.

### Daily Finite candidate

Automatic drafts require the `ghcr.io/closure-labs/finite` origin, the
qualification preflight and the protected readiness workflow on `main`.
Before cutover, a manual Dakota dispatch can measure an importer change.
It cannot create a legacy pilot PR.

The daily job checks the signed Dakota release and the [CI-qualified
Foundation branch](foundation-delivery.md). Monday's job also refreshes
`flake.lock` and `devenv.lock`. A pending Foundation check leaves the
existing verified pin in place. An unresolved Dakota trust change stops
the combined batch. Read the [importer review guide](dakota-importer-review.md)
before requesting another measurement.

For an urgent update, dispatch **Update Dakota upstream** on protected
`main`. Choose `daily` for the usual Dakota and Foundation inputs,
`all` to include both general locks, or `dakota`, `foundation` or `locks`
for a single source. A Foundation-only run can advance a security fix
while the new Dakota importer awaits review. Every scope still verifies
the signed upstream observation. For example, to check the configured
Foundation maintenance line immediately, run

```bash
gh workflow run update-bluefin.yml --repo closure-labs/finite --ref main -f scope=foundation
```

The proposal stops if another qualification PR is open, the branch has
already been proposed, `main` advances, or no files change. Wait for the
next eligible batch or dispatch the desired scope again. An expedited run
cannot replace a pending head or reopen a declined set of pins. If a
Monday refresh was deferred, include `locks` or `all` on the retry.

### Manual Classic and DX pins

These inputs remain available for inspection of historical evidence.
The [former updater procedure](https://github.com/closure-labs/finite/blob/c1db61e58289333d0b4e943c31f3e83e9733781a/docs/ci-and-releases.md#manual-classic-and-dx-pins)
describes the original Classic and DX references. A recipe change cannot
restart a legacy release. Use the signed Dakota resolver for GNOME.

### Finite qualification

**Resolve Dakota stable** maps the latest [Dakota release](https://github.com/projectbluefin/dakota/releases/latest)
to its source commit and requires that commit's image and
`ghcr.io/projectbluefin/dakota:stable` to have the same digest. The job verifies
the publisher signature, SLSA workflow and Linux amd64 bootc image labels
using the same checks as qualification. A hotfix can have distinct source
and publishing workflow commits. The image version can predate the release.

When the digest differs from the base in `sources/dakota.json`, the job warns
and records the candidate in its summary and a 14-day `dakota-upstream-*`
artifact. A rollback, a changed release under the same tag, conflicting
aliases or failed verification fails the check. To check Dakota locally, run

```bash
nix develop --file lib/ci-tools.nix shell --command python3 scripts/ci/bluefin-upstream.py dakota
```

For a new digest, a separate job checks for a previous proposal before
downloading any layers. It verifies the release again, reconstructs the
Finite image and initrd, and refreshes the UKI, kernel and camera inputs.
The previous base becomes the offline switch target. A changed Secure Boot
certificate or bootc importer stops automation for a
[separate trust review](dakota-importer-review.md).

The Decider App pushes a create-only `fix/dakota-qualification/inputs-<hash>`
branch and opens a [draft PR](dakota-physical-pilot.md#qualify-and-publish-an-image).
Its hash covers the final Dakota, Foundation and general Nix inputs.
If a PR request failed after a push, the next identical batch can recover
the branch only when the exact single-commit changes still match. Wait for
both Nix providers, UKI trials, packaging, [inventory evidence](gnome-inventory.md)
and the exact human review before queueing. Finish publication before
merging another change to the qualification inputs.

[Request review of the qualified Finite candidate](../.github/workflows/dakota-ready.yml)
checks a successful push against the current Decider draft before marking
it ready for human review. The protected queue rechecks qualification for
the exact candidate and assembled inputs. See [qualification and retry
instructions](dakota-physical-pilot.md#qualify-and-publish-an-image).
For canonical inputs a separate App token can request protected auto-merge
for the exact tested head. The human approval and both queue checks still
have to pass. The readiness workflow cannot publish a release.

[Dakota upstream check freshness](https://github.com/closure-labs/finite/actions/workflows/upstream-health.yml)
runs daily at 07:11 UTC. It requires a signed resolution in the last 24
hours. After cutover it requires a four-hour discovery run for that check
and also checks the latest completed scheduled batch
within 36 hours, including proposal failures and pending trust reviews.
A successful discovery or expedited dispatch cannot replace that batch.

The same read-only job reports the state of [Dakota #2017](https://github.com/projectbluefin/dakota/issues/2017),
the latest stable release, and boot-entry evidence from the installer’s source.
The report distinguishes the release tag from the source revision and image
digest used by a recent upstream stable ISO build when that receipt is available.
Confirm the installed ESP, Secure Boot, PCR 11 measurement, and disk unlock
on the exact candidate in qualification.

## Image signing

GNOME uses keyless signing. [Verify the workflow identity, issuer, qualification and vendor digest](dakota-physical-pilot.md#verify-the-gnome-origin).

Previously published Vintage and Native images use the legacy `cosign.pub`
trust key. Retain the public key for verification. Build Finite no longer
reads a private signing key or password.

Verify a published digest from a trusted checkout.

```bash
cosign verify --new-bundle-format=false --key cosign.pub IMAGE_REFERENCE
```

The image configures signature verification for `ghcr.io/closure-labs/finite`
with these files:

| File | Purpose |
| --- | --- |
| `/etc/pki/containers/finite.pub` | Finite public key |
| `/etc/containers/policy.json` | `sigstoreSigned` policy with `matchRepository` identity |
| `/etc/containers/registries.d/closure-labs-finite.yaml` | Enables Sigstore attachments for the repository |

## Publish a release

Use the [GNOME procedure](#finite-release-path). Build Finite
cannot requalify a historical image, publish an approved Vintage pair,
resume a partial release or replace existing assets. Report incomplete
legacy assets for investigation and preserve their original digests and
[approval history](release-set-controller.md). Do not retarget historical
tags or retry an old writer.

## Maintain dependencies and repository policy

Repository-local action and reusable-workflow references use GitHub's
[`$/` self-repository syntax](https://github.blog/changelog/2026-07-30-reference-same-repository-actions-with-self-repository-syntax/).
They resolve at the workflow commit, independently of later workspace writes.
Hosted runner 2.338.0 meets the feature's 2.336.0 minimum. Actionlint 1.7.12
does not yet recognize this syntax: `scripts/ci/lint-workflows.py` validates
canonical existing targets and rejects symlinks, then projects only YAML `uses`
scalars to the older syntax in a temporary tree for static analysis. It preserves
all Actionlint failures. Zizmor checks the original workflows without new
suppressions. Remove the projection when the pinned Actionlint supports native
self-repository references. The [dependency review guide](dependency-review.md)
covers action updates and nested dependencies.

The [daily candidate](#daily-finite-candidate) and
[Dependabot queue worker](dependency-review.md#human-merge-approval-remains-mandatory)
use short-lived repository-scoped Decider tokens. A successful PR build
selects only its own current Dependabot head. The queue worker validates
the pin changes before minting its write token. Hosted workflows need no
personal queue token.

The checked-in policy at `automation/github/repository-security.json` describes
the action allowlist, SHA pinning, default read-only token and repository
security settings, complete environment protections and effective main-branch
rules. Missing API access fails the audit; excluded controls are explicit in the
JSON output. Audit the live repository from a checkout with GitHub CLI
access:

```bash
nix shell --file lib/ci-tools.nix ci-repository-security-audit --command finite-repository-security-audit
```

The daily/manual **Audit repository security policy** workflow runs this same
read-only audit. Configure the GitHub App client ID as the Actions variable
`SECAUDIT_CLIENTID` and its PEM private key as the Actions secret `SECAUDIT_PEM`.
The App needs repository Administration: read and automatic Metadata: read access
and must be installed on Finite. The same App can serve other repositories;
each audit requests a short-lived token scoped only to its current repository
and Administration: read. The token is revoked when the job finishes.
Organization-level variables/secrets also work when their repository access
includes Finite. Missing credentials or inaccessible settings fail visibly.
Review the retained JSON result and rotate the App private key periodically.

The reporting job tracks **Repository security settings drift** in one issue.
It holds no audit credential and can only write issues. It opens or reopens the
issue for drift or an unavailable audit, including missing credentials, setup
errors and API failures. The next clean comparison closes it. While the issue is
open, unchanged status and displayed keys leave it alone. The issue links to
the run that last updated it and the full audit history.

Before closing the issue, the [reporter](../scripts/ci/repository-security-report.py)
checks every expected endpoint against the policy at the workflow revision.
Missing, duplicate or unexpected reads and inconsistent coverage exclusions
make a passing comparison unavailable. A drift report can have fewer reads
when an environment is missing. The issue still lists the affected setting.

Both drift and unavailable evidence fail the audit. Partial coverage alone
does not. If GitHub withholds ruleset bypass actors from the read-only App,
the report lists them under `excluded` for a separate administrator CLI audit.

### Resolve Actions and Native ISO drift

[Issue #591](https://github.com/closure-labs/finite/issues/591) closed on
21 December 2026 after the [first clean audit](https://github.com/closure-labs/finite/actions/runs/50720892772).
The [scheduled audit](https://github.com/closure-labs/finite/actions/runs/50884980798)
that day inspected 24 endpoints with no drift or unavailable reads. Coverage
was partial. An independent read of active main ruleset `20912451` returned
an empty bypass list. Repository policy still checks the retired Native ISO
environment. Both GNOME publishers use the protected `release` environment.

For each new audit, check the repository, main revision and run attempt.
Download the matching `repository-security-<run>-<attempt>` artifact and
verify the ZIP's SHA-256 against GitHub's artifact digest before extraction.
In `repository-security-audit.json`, require `status: pass`, empty `drift`
and `unavailable` arrays, and the expected `inspected` endpoints for that
revision. Review `coverage` and every entry in `excluded`. A green job alone
cannot establish that the bypass list is empty.

If drift recurs, use a trusted checkout of `main` for the administrator audit.
Compare current settings with the [reviewed policy](../automation/github/repository-security.json).
Keep the audit App read-only. If access fails or an organization rule blocks
a change, resolve that with the administrator before proceeding.

1. In **Settings → Actions → General → Actions permissions**, allow
   `closure-labs` and selected external actions. Keep GitHub-owned actions
   enabled, require full commit SHAs and preserve all reviewed
   `patterns_allowed`, including the [nested Nix installer](dependency-review.md#an-action-bump-is-one-pr).
   Check nested dependencies again if pins have changed. Clear **Allow actions
   created by Marketplace verified creators**.
2. Under **Workflow permissions**, select **Read repository contents and
   packages permissions** and clear **Allow GitHub Actions to create and
   approve pull requests**. Reopen the page after saving and verify both
   sections. PR writers use separate installation tokens.
3. In **Settings → Environments**, check the full list for
   `native-iso-publication`. A single API 404 cannot establish absence.
   If absent, review the discrepancy against current repository policy.
   Under **Deployment branches and tags**, choose **Selected branches and tags**
   and allow only the branch `main`, with no tags or wildcards. Disable
   administrator bypass. Escalate any extra protections for review before
   removing them. The security policy still audits this environment even
   though no active job deploys to it.
4. Repeat the administrator audit. Require a passing result with complete
   coverage and empty drift. Run **Audit repository security policy** on
   `main` to refresh the issue. If only the read-only App can inspect Actions,
   check its `excluded` list and have an administrator verify every gap.
   For an omitted bypass list, require an explicit empty array from the
   [ruleset API](https://docs.github.com/en/rest/repos/rules#get-a-repository-ruleset).
   A missing field or failed request leaves that control unverified.

```bash
ruleset=$(jq -er '.main.ruleset_id' automation/github/repository-security.json) &&
  name=$(jq -er '.name' automation/github/policies/main-merge-queue.json) &&
  gh api "repos/closure-labs/finite/rulesets/$ruleset" |
    jq -e --argjson id "$ruleset" --arg name "$name" '
      .id == $id and .name == $name and
      .enforcement == "active" and .bypass_actors == []'
```

## Hosted diagnostic checks

Use **Qualify Finite** on `main` for an isolated validation and
**Verify published Finite integrity** for read-only public checks.
Measure current job costs with
[Observe workflow costs](../.github/workflows/workflow-costs.yml).

## SecretSpec and local tasks

Hosted jobs receive only the public options they consume. The checks job
reads `FINITE_SOURCE_PROOF_REUSE`. The existing-image audit reads
`FINITE_REUSE_INVENTORY` and `FINITE_GRYPE_DB_CACHE`. The main-branch cache
writer is gated by `FINITE_CACHIX_WRITER`. The
[cache maintenance workflow](../.github/workflows/cache-maintenance.yml)
can also prune Actions caches on a schedule or by manual dispatch on main.

GitHub Actions supplies credential values through the `github-actions`
environment provider. Local tasks use the encrypted `local = "pass://"`
provider, with a separate system keyring for devenv’s Cachix integration.

The pinned SecretSpec 0.19.1 CLI supports standalone profiles and scope filtering.
Its checksum-pinned release package avoids compiling all of devenv just to resolve
CI credentials. Tool realization happens before supplying signing/write keys.
Signing keys reach only signer commands; the audit App key is cleared after token
generation. Secret values never enter Nix evaluation, cached paths or artifacts.
The default developer profile contains public options only. The available devenv
CLI resolves Cachix internally for private pulls and explicit uploads;
`CACHIX_AUTH_TOKEN` has no declaration in `secretspec.toml` and is never exported
into the developer shell. The runtime writer prepares the pinned Cachix client before passing the token
to devenv. Local use relies on devenv's built-in client resolution.
The recommended setup in `devenv.yaml` is:

```yaml
secretspec:
  enable: true
  profile: default
  provider: keyring
  cachix_auth_token: true
```

Run `devenv shell` interactively once to enter the Cachix token and
save it in the system keyring:

```bash
devenv shell
```

Noninteractive commands, including direnv and
cache tasks, cannot prompt. Existing pass entries are not migrated or deleted;
enter the token in the new keyring prompt before using those commands. For a
backend policy requiring a different secret name, replace `true` with that name.
See the [devenv Cachix setup](https://devenv.sh/binary-caching/).

`ci:cache:check` realizes and validates bounded check proofs without credentials,
then starts a separate minimal devenv environment containing only those roots.
Devenv manages the uploader and token. The check and runtime writers share
this transport. GitHub supplies the repository secret `CACHIX_AUTH_TOKEN` only
to each upload step as `FINITE_CACHIX_TOKEN`. The temporary environment selects
SecretSpec’s `env` provider and that custom secret name. It has no signing manifest or developer tasks. Public cache readers
continue to use the Nix setup action without a write token or devenv bootstrap.
Workflows use no Cachix actions or Cachix-hosted runner labels; devenv owns
uploads. The GitHub Nix store snapshot action remains separate from Cachix.
GitHub's secret API returns metadata rather than token values, so a local shell
cannot retrieve the repository secret. Store the local token in the keyring;
Actions supplies the repository secret only to the trusted upload step.
The uploader verifies every remote closure hash after devenv exits, including
when devenv reports an uploader warning without failing its command.

Cachix uses an installed devenv CLI when available; runners without it realize
`.#devenv`. The input follows upstream without a fixed release tag, and the CLI
need not match the module lock's version. The weekly refresh joins the [daily candidate](#daily-finite-candidate)
on Monday. Runners adopt the new inputs after merge.
The lock updater disables SecretSpec in an isolated temporary configuration
and clears write credentials while refreshing public inputs. The developer
configuration keeps its keyring requirement.

Dependabot checks workflow pins and the Nix, Cosign and App-token
composite actions weekly. Its [queue worker](dependency-review.md#human-merge-approval-remains-mandatory)
runs from protected main after a successful PR build.

Populate a task-specific pass entry interactively, then run its task:

```bash
secretspec set GH_TOKEN --profile repository-read --provider pass
secretspec set MERGE_QUEUE_TOKEN --profile updater --provider pass

devenv tasks run ci:cache:options
devenv tasks run ci:cache:writer:prepare
devenv tasks run ci:cache:check
devenv tasks run repository:audit
```

Pass entries use `secretspec/finite/PROFILE/KEY`. `FINITE_SECRETS_PROVIDER=pass`
selects pass explicitly for local scoped wrappers; the default `local` alias
uses the same backend. Existing global file-provider settings are overridden
by these explicit task selections. Do not put private values in this manifest.
`image:verify`, `image:sign` and `release:sign` are explicit developer tasks;
image tasks require an immutable `IMAGE_REFERENCE`. They do not execute as
part of ordinary CI checks or developer shell initialization.

The [October 15 reuse results](new-os-reuse-results.md#production-activation)
record active reuse settings and rollback commands. Earlier cache experiments
are indexed under [reports](reports.md#releases-and-measurements).

## Update reliability and measurement

Foundation and backport watchers use the [GitHub metadata client](../scripts/ci/github_api.py)
for up to three attempts in 45 seconds per GET. Source downloads through
[http-get.py](../scripts/ci/http-get.py) use up to four attempts with a 30-second attempt timeout,
10-second socket timeout and 150-second total retry budget. Retry delays start
at 2, 4 and 8 seconds; a larger `Retry-After` is honored only if it fits within
the budget. Authentication, permission and malformed-release errors fail without
retrying. Missing future branches or HTTP 404 mirrors report no change; outages
fail the update.

The [runtime cache workflow](../.github/workflows/runtime-cache.yml) checks
the latest stable Determinate release daily. Manual runs and relevant main
pushes also cover community Nix. The writer verifies the source revision
and companion against the upstream release lock, checks the patched runtime
and passes the same resolution to the clean reader. Each GNOME kit resolves
stable once and carries the exact release offline. The [workstation upgrade
command](dakota-physical-pilot.md#upgrade-determinate-nix-in-place) uses the
same resolver and Nix expression. Hosts upgrade on request.

Lock generation preserves file content and appends a missing final newline
before computing change outputs. Generated updates pass text checks before a
PR is created. Dedicated credentials remain scoped to existing PR/merge steps;
the default workflow token has contents-read permission.

The daily candidate job realizes updater and validation tools from
trusted main before changing any inputs. It has read permissions only.
It validates synchronized locks and repository text, then passes a bounded
set of file contents to a fresh writer job. The writer stages only the
eight allowlisted input paths in Git's index. It never checks out candidate
code or evaluates candidate Nix inputs. It checks the active qualification,
branch history and main revision again before pushing.

The writer alone obtains a short-lived repository-scoped Decider App token
with Contents and Pull requests write permissions. It verifies the bot's live
identity and uses its noreply address. It has no queue or release token.
An urgent dispatch follows the same qualification and approval process.

The live merge queue allows 240 minutes for required checks. The Actions
validation path has a 100-minute configured ceiling across source selection,
Nix checks and the CI gate. Incoming secret scanning can run concurrently.
The independent App authority check also has to complete before the queue can merge.

The queue builds up to three entries at once and merges one at a time
(`max_entries_to_build: 3`, `max_entries_to_merge: 1`, `ALLGREEN`). The second
and third entries are built speculatively on top of the entries ahead of them,
so a short change no longer waits for a long one to finish before it starts.
Two properties make this safe and are enforced, not assumed:

- Each queue ref names one pull request, and the validation preflight and the
  authority check compare only that pull request's governed paths with its
  approved head. Every entry therefore has to pass on its own. `ALLGREEN` and
  merging a single entry are what guarantee that; the decision controller
  refuses to propose anything while the live rule says otherwise, and it caps
  speculative building at three.
- The incoming secret scan uses the protected `main` revision fetched with the
  queued candidate for tools and existing finding-ID exemptions. Both
  that revision and the event's base must be ancestors of the candidate.
  The event base still defines the introduced commit range. If an entry ahead
  is removed, GitHub rebuilds the entries behind it on a new ref.

Each speculative entry validates its own assembled source tree. Production
image work requires a successful GNOME qualification push.

The [CI optimization review](ci-optimization-review.md) records the 30-day
baseline, confirmed causes, current bottlenecks and ranked follow-up work.

### Check overlapping changes before queueing

Two edits to different lines of the same governed file can merge cleanly in
Git and still fail review validation. GitHub can also keep an earlier PR's
files in a stacked comparison after that PR merges. Inspect the actual
[PR file list](https://docs.github.com/en/rest/pulls/pulls#list-pull-requests-files)
that the [hosted preflight](../scripts/ci/validation-preflight.py) uses.

From a trusted checkout with GitHub CLI signed in, fetch the PR heads
and current main. Set `number` to the PR number and `first` to the commit
immediately ahead in the queue. Use `origin/main` for the first entry or
the preceding speculative merge commit for a longer queue.

```bash
python3 - "$number" "$first" <<'PY'
import os, subprocess, sys
sys.path.insert(0, 'scripts/ci')
from github_api import get_json
from governed_tree import file_inventory, governed, inventory_snapshot

repo, number = 'closure-labs/finite', int(sys.argv[1])
endpoint = f'repos/{repo}/pulls/{number}'
snapshot = inventory_snapshot(get_json(endpoint), repo, number)
if snapshot is None:
    raise SystemExit('Cannot verify this PR against main')
head, _, count = snapshot
_, paths = file_inventory(get_json, endpoint, count)
tree = subprocess.check_output(['git', 'merge-tree', '--write-tree', sys.argv[2], head], text=True).strip()
diff = subprocess.check_output(['git', 'diff', '--no-renames', '--name-only', '-z', head, tree, '--'])
overlap = sorted(p for p in paths & {os.fsdecode(x) for x in diff.split(b'\0')} if governed(p))
if inventory_snapshot(get_json(endpoint), repo, number) != snapshot:
    raise SystemExit('The PR changed during inspection. Fetch and repeat.')
if overlap:
    raise SystemExit('Reconcile before review: ' + ', '.join(overlap))
print('No overlapping governed changes found for', head)
PY
```

When changes overlap, land the earlier change first, update the later
branch and obtain a new review. For a long GNOME run, start from current
main and defer overlapping cleanup until the qualified head lands. If an
already merged parent still appears in the PR file list, compare the
unchanged qualified branch against current main in a fresh PR. Verify the
new file list and repeat human review and queue checks. A new push starts
qualification again. This comparison grants no authority.

## Image vulnerability gate

The Fedora inventory gate applies to Vintage and Native. Dakota uses the
[GNOME origin audit](dakota-physical-pilot.md#triage-packages-in-the-public-gnome-origin).

Native Syft inventory and Grype results bind each scan to an immutable image
and profile. The checked policy requires a substantial RPM inventory, verified
Fedora release identity, current Fedora/KEV coverage and a healthy scanner.
Databases and feeds must be at most 48 hours old. Legacy audits no longer
generate acceptance proposals. The [security review guide](security-review.md)
explains how to revoke an existing acceptance.

**Audit published image security** rescans the four legacy channels daily and can
run manually. CL Decider monitors audit health and maintains a recovery issue.

The health check scheduled every six hours also watches the [daily GNOME audit](dakota-physical-pilot.md#check-the-published-gnome-origin).
It reports a failed or missing scheduled audit, skipped verification or
inventory upload, or a result at least 36 hours old in the same **Maintainer
decision pipeline health** issue. The initial 36-hour grace period applies only
when no scheduled inventory run has completed since rollout.

For a fresh successful audit, the monitor checks GitHub metadata for one
nonempty, unexpired `gnome-inventory-<run>-<attempt>` archive with a SHA-256
digest from the same repository, branch, commit and job window. A missing,
empty or expired archive triggers the same issue. Ambiguous or mismatched
metadata fails the check before any issue changes. Check the linked scheduled
runs and rerun the affected audit after resolving the cause. Manual checks
cannot replace scheduled inventory. The monitor never downloads the archive
or requests a review of GNOME package matches.

## Main advancing during publication

GNOME compares the reviewed qualification inputs through promotion and ISO
publication. Merge changes to those inputs only after the current
publication finishes. A diagnostic run cannot replace the exact
[qualification record](#finite-release-path).

## Delivery resilience and release readiness

For Finite, [authenticate the RC or stable receipts](dakota-physical-pilot.md#finite-rc-and-stable-downloads).
Check both community and Determinate Nix. Stock receipt schema 6 requires
AppArmor enforcement and zero relevant denials on nine offline boots and a
separate GNOME desktop boot per provider. The desktop tests run Neovim
from the active Home Manager generation, draw a Wayland frame in a sandboxed
Flatpak and install, link and run a local Homebrew formula. See
[desktop test coverage](application-sources.md#what-the-iso-tests-cover)
and [AppArmor after installation](dakota-physical-pilot.md#check-apparmor-after-installation)
before relying on a particular app or formula.

[Audit and decision pipeline health](../.github/workflows/delivery-health.yml)
checks published audits and open decision requests every six hours and
on demand. It reconciles one issue when a scheduled audit is missing,
stale or unsuccessful, or when a decision needs attention. For a failure
during delivery, review the failed job and follow
[publication recovery](finite-delivery.md#recover-without-changing-the-candidate).

GitHub authority, controller, release-journal and health metadata reads allow
three attempts with 30-second attempt limits and a 45-second total budget.
Timeouts, connection failures, HTTP 408/429 and transient server failures retry.
HTTP 403 retries only with explicit rate-limit evidence; ordinary permission
failures, invalid JSON and oversized responses stop immediately. Retry-After
and rate-limit reset delays must fit the remaining budget. Diagnostics include
the endpoint path, HTTP status, request ID and attempt, without response bodies
or credentials. Mutations are never blindly retried; subsequent reconciliation
checks remote state before another operation.

[Observe workflow costs](ci-observability.md) reports the preceding seven
days on Fridays and on manual dispatch. It counts failed and cancelled
work and distinguishes qualification, publishing and stable activation.
Missing measurements remain unknown.

### Cosign download recovery

Every maintained Cosign installer call uses the exact-workflow-commit
`setup-cosign` action. It retains the pinned Sigstore installer, requested
release, bootstrap digest and signature verification. Only that installer's
curl configuration changes: its four download attempts wait 15 seconds between
transient failures, with 15-second connection and 60-second transfer limits.
Retries may start only within a 180-second retry budget; an already started
transfer can finish within its 60-second limit. A healthy download has no added
wait. HTTP 504 and curl's other transient conditions retry automatically;
permanent HTTP errors and integrity/signature failures stop installation.
The setting is scoped to the installer step, including sparse signing jobs.
It neither reruns the job nor repeats successful qualification work. A present
bad download is still rejected by the unchanged upstream verification.

### Failed-job qualification retries

For GNOME, check each artifact's `expires_at` on the original run. The
[qualification workflow](../.github/workflows/dakota-pilot.yml) retains
three temporary input archives for **three days** from preparation.
Each name ends in `-<run>-<preparation-attempt>`. The separate raw ISO
has **seven days** from its original preparation upload. Every consumer
verifies its inputs against the same preparation receipt.

| Upload | Required for |
| --- | --- |
| `finite-validation-inputs` | Installer metadata and checkpoint for the stock VMs and packaging |
| `finite-<run>-<preparation-attempt>.iso` | Both stock VMs and the publisher |
| `finite-validation-archives` | Base OCI and the byte ranges needed to rebuild the previous deployment for both stock VMs |
| `finite-validation-kit` | Both UKI providers and the independent clean installer trial |

Each stock runner reconstructs the second archive using the shared OCI
layers from the first. It checks both complete archives and the raw ISO for
exact byte count and SHA-256 before starting the VM. Packaging compares
the original ISO upload digest with the authenticated checkpoint, installer
metadata and provider receipts. The summary links that same upload only
after successful qualification. A raw ISO on a failed run is unqualified.

The clean installer trial uses its own runner and emits no provider receipt.
Packaging depends on all five VM jobs. The verifier checks the most recent
installer job since the current preparation, including its kit download,
kit verification and trial. A failed retry invalidates an earlier success.

Use **Re-run failed jobs** while the required inputs remain available. After they
expire, start a full qualification before merging. A retry after merge
cannot make that merge eligible for publication.

The ISO, installer metadata and evidence uploads have **seven days** each
from their own uploads. A later packaging attempt cannot extend an earlier
provider receipt. Complete stable activation before the first required
artifact expires. A [Home Manager comparison](gnome-closure-verification.md)
needs a single complete attempt even when the publisher can authenticate
separate successful attempts.
