# CI and releases

## Finite GNOME release path

Use a [clean ISO installation](gnome-transition.md). The GNOME pilot has its
own registry package, `ghcr.io/closure-labs/finite-gnome`, and its own
prerelease tags. GitHub's **Latest** badge can select an older Vintage product.

| Stage | What to verify |
| --- | --- |
| [Qualify Finite GNOME](../.github/workflows/dakota-pilot.yml) | Push a governed change to `fix/dakota-qualification/<topic>` and open a draft against `main`. Wait for preparation, both installed Nix providers, both UKI trials, the community installer and final packaging on that head. |
| Review and merge | Obtain the eligible human review for the exact head. Check that **Maintainer decision authority** verified that review. Enqueue only after qualification succeeds. A manual validation on main cannot authorize publication. |
| [Promote the origin](../.github/workflows/dakota-native-origin.yml) | After merge, provide the qualification run, attempt and PR. Verify public access and the keyless Cosign signature on the exact reconstructed digest. |
| [Publish the ISO](../.github/workflows/dakota-iso-reconciliation.yml) | Use `operation=publish` with the same three identifiers. Verify the attested receipt and release assets. Merging the subsequent hardware PR withdraws the ISO. A passing tester records the result and closes the PR. |
| [Audit the release](../.github/workflows/dakota-published-audit.yml) | The scheduled job checks the signed origin and scans packages. Request `verify_iso` and `vendor_inventory` for the installer parts and signed upstream inventory. |

Follow the [publication and retry procedure](dakota-physical-pilot.md#qualify-and-publish-an-image).
Keep [qualification inputs](../scripts/ci/dakota_release_candidate.py) unchanged
through both publication steps. An unrelated documentation merge can proceed.
The seven-day qualification artifact window limits retries. Read
[installed closure measurements](gnome-closure-verification.md) alongside
[origin package evidence](gnome-inventory.md). A scan can succeed with findings.

## Vintage and Native scope

The manual BlueBuild targets below use the separate `ghcr.io/closure-labs/finite`
repository. Standard profiles follow Bluefin Classic and Dev profiles follow
Bluefin DX. Their paired release, image signing and Fedora vulnerability
policies apply to those legacy channels. The [CI audit](ci-cd-audit.md)
explains why public audits and candidate scans have separate approval histories.

For human findings decisions, start with [security review](security-review.md).
[Implementation status](ci-maintainer-decisions.md#bootstrap-and-cutover) tracks
the one-time policy activation and release transition.

## Build and validate

CodeQL scans Actions and Python on pull requests and main pushes, plus weekly
and manual runs. The protected merge queue retains `CI gate` and maintainer
authority. CodeQL has no queue trigger while it is not a required check; adding
it to required checks must also restore that trigger. See the
[recent census](ci-recent-census-2026-10-27.md) for the measured event duplication
and effective-rule snapshot.

Every PR and merge group also runs the read-only `Repository security audit`
Gitleaks job inside `Build Finite`; the required `CI gate` requires its success
even for documentation-only changes. The separate historical audit leaves old
findings visible as nonblocking debt. See [repository secret scanning](gitleaks-workflow.md)
for exact range, failure handling and the accepted historical tradeoff.

Draft and ready PRs may start validation before human merge review. The
[trusted CI execution policy](ci-execution-admission.md) automatically approves
GitHub execution holds for Decider and live Super Admin authors on the current
PR head; it grants no merge or publication approval.
If a late review leaves an old rejection visible, use the [approval recheck](approval-recheck.md) action; periodic metadata reconciliation also repairs stale authority checks.

[Build Finite](https://github.com/closure-labs/finite/actions/workflows/build.yml)
validates pull requests, merge groups and main pushes. It records review
events separately for maintainer authority. Each PR and assembled merge group
runs the incoming secret scan, governed-tree checks, text and link checks, and
the selected Nix/runtime contracts. A documentation-only change can skip the
Nix aggregate. Missing comparison data selects full validation. Renames include
both paths.

**Vintage and Native builds require manual dispatch.** Main pushes still
check source changes, including recipe edits, release versions and security
decisions. They skip legacy payload staging and image builds. Merging an
approved release proposal still starts publication of the reviewed pair.
Daily security audits continue on all four published channels. Operators must
request rebuilds for new packages, base updates and security fixes.

| Manual action on protected main | Result |
| --- | --- |
| **Build Finite**, default `checks-only` | Run source checks without selecting any image or preparing a release |
| **Build Finite**, target `finite-vintage-pair` | Qualify both Vintage profiles and prepare a paired proposal when the version is eligible |
| **Build Finite**, target `finite-vintage` or `finite-vintage-dev` | Qualify one Vintage channel, also selectable as `finite` or `finite-dev` |
| **Build Finite**, target `finite-native` or `finite-native-dev` | Qualify one Native channel with its own sealing and media checks |
| **Reconcile maintainer decisions**, `operation=resume-candidates` | Recover at most one Vintage channel after candidate approval |
| **Update Bluefin upstream**, `legacy_operation=observe` | Compare signed Classic and DX digests with the approved recipe pins |
| **Update Bluefin upstream**, `legacy_operation=update` | Propose authenticated Classic and DX recipe pins |
| **Update Bluefin upstream**, `legacy_operation=recover` | Check delivery against approved inputs and dispatch eligible channels with drift |

For Vintage drift recovery, select `finite-vintage-pair` with `reconcile=true`.
This limits the build to drifted Vintage channels and skips paired release
preparation. The previous `automatic` target is retired. Use the dedicated
[Qualify Finite GNOME](../.github/workflows/dakota-pilot.yml) workflow for GNOME.

For example, run `gh workflow run build.yml --ref main -f target=finite-vintage-dev`
to qualify and publish Vintage Dev. Leave `manual_recovery`, `decision_request`
and `recovery_revision` at their defaults for direct builds. The recovery
workflows supply a marker and a decision or revision binding so requests from
older automated controllers stop before image selection. Every publication
still requires current security evidence, applicable human decisions and
successful qualification.

Before rebuilding an older Vintage candidate, the coordinator checks for an
open paired candidate review from a build of the current main revision. It
defers only the channel whose fresh scan matches that proposal and shows new
or worsened findings for the current build inputs. A compatible retained
candidate can still resume through its existing checks. Run recovery again
for the next channel. A published audit cannot authorize a candidate build.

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
flake-provided devenv package and reviewed weekly update workflow.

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

The shared Nix setup applies the centralized public substituters and trust keys
for both flakes and lightweight CI tools. The checks store and downloaded source
trees use platform/dependency-generation keys. Checks generations bind the Nix and Tack locks,
the tool-shell definition and SecretSpec source identity, so ordinary source commits
do not repack the store. Nix still evaluates every current check derivation.
Before restoring a store snapshot, setup compares the installed `ValidPaths`
columns with the nine columns supported by cache-nix-action v7. When the
schema differs or cannot be read, setup caches only source downloads.
This preserves the provenance column in Determinate Nix 3.25.0.
Successful check aggregates retain a temporary GC root through post-job save.
Before a new snapshot is saved, garbage collection targets a 1 GiB store; rooted
paths can prevent reaching that target. Explicit baseline benchmarks retain the
old source-revision key and uncapped store for a faithful comparison.
Only successful trusted main checks save shared store snapshots.
Cache maintenance retains two main generations;
PR and merge-queue jobs remain readers. GitHub restores are scoped to the current
and base/default branches. The two v2 fallback snapshots remain until two distinct
bounded generations exist, then maintenance can retire them. Registry credentials
remain outside cached paths.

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
change the derivation normally. Documentation jobs install only missing tools.

With `FINITE_OPTIMIZED_CACHES=true`, small jobs realize pinned closures from
public binary caches without an Actions restore; aggregate checks keep their
store snapshot. Warmed source downloads did not improve these small-job timings,
so `cache-mode: optimized` retains source restoration only for explicit
experiments. Without the switch, jobs keep the baseline full-store restore.

The [runtime cache workflow](cachix-publication-policy.md#patched-nix-runtime)
seeds the patched Determinate and community runtimes on relevant main pushes. Run it
manually on main to retry. `FINITE_CACHIX_WRITER=true` independently enables
the successful-main check writer for small, bounded check outputs. Keep this
general writer disabled pending net savings.

Nix uses its native 15-second connection timeout, 60-second stalled-download
timeout and three download attempts. The stall timeout measures inactivity,
not total transfer duration. Verbose Nix output reports fetch and evaluation
activity during checks; test and evaluation failures remain fatal.

The premerge and main source checks retain the affected product plan for
recipe, shared filesystem, boot and Nix inputs. Only a manual build selects
images for assembly. Both image formats share the payload producer on protected
main. Each image retains its own digest and boot evidence before its channel
can advance.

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

| Run | Registry permissions | Signing |
| --- | --- | --- |
| Pull request or merge group | Read-only validation | No signing |
| Trusted main build | Write | Unsigned candidate only |
| Isolated main signer | Write | Environment-scoped `COSIGN_PRIVATE_KEY`, after security gate |

Both paths use the same Docker builder and BlueBuild CLI v0.9.42, installed
from the digest in `sources/bluebuild-cli.json` after signature verification.
The Nix CI shell supplies the supporting tools. Invoking the verified CLI
directly avoids duplicate cosign, SLSA verifier and CLI downloads during each
image build. Each profile serializes candidate builds until the protected job
verifies the BlueBuild output digest and reads back the immutable image. The CLI
builds, caches and pushes an unsigned `candidate-PROFILE` tag and its generated
candidate aliases. Stable candidate tags preserve per-profile layer caches. Public
channel tags change only after verification succeeds.

The builder's `default-load=true` setting makes validation images available for
inspection. The final-image step runs after the build and checks the
Nix seed, packages, profile, signing policy, kernel, matching initramfs with
LUKS/FIDO2 support, and `bootc container lint`.
Publication resolves the candidate once and verifies its immutable digest,
exact approved base digest and source revision. An independent inventory and
vulnerability scan must pass before a separate fresh job signs that digest.
Encrypted Secure Boot VM qualification follows signing. Promotion rechecks scan
evidence and the live signature, then copies that
same manifest to the profile's channel tags with `--preserve-digests`, and
confirms each destination digest. Signatures remain valid because candidate and
channel tags share the same repository and image digest. Scanner and VM jobs
work from that digest while a later candidate can build. Legacy Cosign signing
serializes by subject digest. Final promotion takes the profile's public lock
and rereads the primary channel and aliases. It accepts the recorded predecessor
and alias states or the exact qualified digest. A retry retains successful writes
and verifies every tag before recording success. GitHub serializes these workflow
writers, while each registry tag update is atomic on its own. Registry write
tokens remain broader than tag-scoped permissions.

Each profile's build artifact contains its image reference, labels, generated
Containerfile and publication plan. Separate artifacts record native Syft and
SPDX inventories, raw Grype results, policy decisions, qualification and promotion. The final image's base-digest label
records the actual Bluefin input. Its source revision identifies the Finite
commit that was built.

Every candidate publication requires successful boot qualification of its exact
digest, including encrypted-root fresh install, upgrade and rollback where a
predecessor exists. Fresh and upgrade scenarios run on separate runners and
aggregate their bound receipts before promotion. An optional pilot reuses
identical authenticated qualification for at most 24 hours, preserving its
original time; new digests require new tests. Missing or failed acceptance blocks
promotion. The `qualify` dispatch input bypasses reuse.
The reuse lookup authenticates producer metadata and archive bytes before checking
static candidate, predecessor, source/build and complete installer/test input
identities. A definite mismatch falls back to fresh qualification without
installing VM context tools. A possible match still provisions and smoke-checks
the pinned tools, constructs the actual firmware/package context and runs the
complete existing acceptance verifier. The filter cannot authorize reuse, and
it does not replace or shorten the bounded artifact lookup. Aggregation and
promotion still recheck reused evidence; predecessor ISO eligibility is unchanged.
See [workstation qualification](workstation-qualification.md) for enforcement,
upstream kernel/module preservation and durable release bundles.

The OSTree images publish to `finite-vintage` and `finite-vintage-dev`. The
standard image also publishes to `finite` and `latest`, and the developer image
to `finite-dev`. The first Vintage publication qualifies an upgrade from the
previously signed image at the corresponding old tag. Kernel and module updates
arrive together through authenticated upstream image updates. See the
[upstream preservation contract](upstream-kernel-variants.md) for details.

## Bluefin updates and recovery

[Update Bluefin upstream](https://github.com/closure-labs/finite/actions/workflows/update-bluefin.yml)
is scheduled every four hours at minute 43. Scheduled runs and the default
manual dispatch (`legacy_operation=none`) check only Dakota stable and can
propose a Finite GNOME qualification. Explicit legacy operations run alongside
the Dakota check. Daily security audits of published Vintage and Native images
continue independently.

Use `legacy_operation=observe` to check Classic and DX manually or
`legacy_operation=update` to check and propose new pins. The resolver maps
both references to immutable Linux amd64 manifests, validates their platforms
and compares them with the committed recipe digests. For an OCI index,
it selects the unique Linux amd64 child so unrelated architecture updates do not
trigger builds. Both lookups must succeed before any recipe is changed. If Cosign
reports that the vendor published a new digest without a signature, the updater
re-verifies and retains the approved pin for that family. The other family can
advance when its exact digest verifies. The check evidence records each held
digest and the retained pin. Other signature, registry and metadata failures
stop the proposal.

Run `gh workflow run update-bluefin.yml --ref main -f legacy_operation=update`
to propose changed legacy digests in one `automation/decider-update-bluefin` PR. The
configured Decider App opens it and supplies the commit author and committer
identity. The dedicated branch keeps earlier human-authored
`automation/update-bluefin` PRs intact. A separate queue credential requests
native auto-merge on the exact current App-authored PR head. Required checks
and maintainer authority still apply. After the PR merges, dispatch a build
or request recovery to publish updated images. The resolution job records the
observed digests and check time in its summary and a 14-day evidence artifact,
independently of the longer PR validation job. Observation, proposal validation,
and recovery use independent concurrency groups. A proposal rechecks the observed
digests and protected main before editing recipe pins, so queued work can stop
when its observation becomes stale.

Edits to `scripts/ci/bluefin-pr-identity.py` run source checks without selecting
images on their own. A proven protected-main advance limited to that helper,
`tests/automation/bluefin-upstream.py`, and documentation can keep an in-flight
qualification eligible. The updater workflow, resolver, recipe pins and trust
policy remain release inputs for this check. Maintainer approval still covers
the exact governed PR and merge-queue trees.

A manual `legacy_operation=recover` request checks all four profiles against
the approved image inputs on main. It runs independently of PR validation
and skips Classic and DX upstream polling. It reports missing or mismatched
tags and differences between each Vintage tag and its compatibility aliases.
It dispatches per-profile recovery for `finite`, `finite-dev`, and
`finite-native-dev` when that profile has no matching active publication.
If a run at the same revision is still selecting the relevant publication jobs,
recovery defers that profile until the next manual request. Matching labels and alias
digests require Finite signature verification before the report marks delivery
`signed-current`. An unverifiable signature is reported as `signature-unverified`
and does not trigger an automatic replacement. The status describes the signed
public image observed in GHCR. Promotion receipts remain the record of how it
was published.
Each dispatch records the main revision it observed. Native stable drift is
reported as `awaiting-protected-qualification`. Use **Build Finite** with
`target=finite-native` to qualify it explicitly.

Registry reads use four attempts at most, each bounded to 30 seconds, with 2, 4
and 8-second retry delays for transient errors. Authentication failures, invalid
metadata and exhausted retries fail explicitly. Only GHCR's `manifest unknown`
response denotes a missing public tag; a generic 404 or outage is an error.

Use the read-only Classic pilot to record the current standard input and the
authenticated `stable` candidate. Run kernel regression, encrypted boot,
migration, and security qualification on the reported digest before proposing a
channel change. Both developer profiles continue to follow Bluefin DX.

```bash
nix develop --file lib/ci-tools.nix shell --command python3 scripts/ci/bluefin-upstream.py stable-pilot
```

**Resolve Dakota stable** runs independently in the same four-hour workflow.
It resolves the latest [Dakota release](https://github.com/projectbluefin/dakota/releases/latest)
to its source commit and requires that commit's image and
`ghcr.io/projectbluefin/dakota:stable` to have the same digest. The job verifies
the publisher signature, SLSA workflow and Linux amd64 bootc image labels
using the same checks as qualification. A hotfix can have distinct source
and publishing workflow commits. The image version can predate the release.

When the digest differs from the base in `sources/dakota.json`, the job warns
and records the candidate in its summary and a 14-day `dakota-upstream-*`
artifact. A rollback, a changed release under the same tag, conflicting
aliases or failed verification fails the check. The Classic and DX proposal
can still proceed. To check Dakota locally, run

```bash
nix develop --file lib/ci-tools.nix shell --command python3 scripts/ci/bluefin-upstream.py dakota
```

For a new digest, a separate job checks for a previous proposal before
downloading any layers. It verifies the release again, reconstructs the
Finite image and initrd, and refreshes the UKI, kernel and camera inputs.
The previous base becomes the offline switch target. A changed Secure Boot
certificate or bootc importer stops automation for a separate trust review.

The Decider App pushes a new `fix/dakota-qualification/stable-<digest>`
branch, triggering **Qualify Finite GNOME**, and opens a [draft PR](dakota-physical-pilot.md#qualify-and-publish-an-image).
Repeat polls respect open and closed proposals and never replace a branch.
If the PR request failed after a push, a retry can use that branch only
when its single commit is based on main and matches the proposed changes. The PR stays out of
the merge queue until qualification succeeds and a human approves the exact head.

[Dakota upstream check freshness](https://github.com/closure-labs/finite/actions/workflows/upstream-health.yml)
is scheduled daily at 07:11 UTC. It requires a successful **Resolve Dakota
stable** job and signed image comparison in the last 24 hours. A successful
resolution counts even if a proposal or manual legacy operation fails.
GitHub can delay scheduled workflows. This monitor exposes stale checks when
it runs but cannot guarantee alerts during a platform-wide Actions outage.

To inspect state locally without publishing or dispatching workflows:

```bash
nix develop --file lib/ci-tools.nix shell --command python3 scripts/ci/bluefin-upstream.py reconcile
```

To request per-profile recovery builds on GitHub, run

```bash
gh workflow run update-bluefin.yml --ref main -f legacy_operation=recover
```

[Dakota stable installer UKI tracker](https://github.com/closure-labs/finite/actions/workflows/dakota-uki-watch.yml)
reports the state of [Dakota #2017](https://github.com/projectbluefin/dakota/issues/2017),
the latest stable release, and boot-entry evidence from the installer’s source.
The report distinguishes the release tag from the source revision and image
digest used by a recent upstream stable ISO build when that receipt is available.
Confirm the installed ESP, Secure Boot, PCR 11 measurement, and disk unlock
on the exact candidate in qualification.

## Image signing

For GNOME, [verify the workflow identity, issuer, qualification and vendor digest](dakota-physical-pilot.md#update-a-native-pilot).
The following public key and container policy belong to Vintage and Native.

`cosign.pub` is the public trust key. The matching private key belongs in the
`image-signing` environment's `COSIGN_PRIVATE_KEY` Actions secret. This
environment admits only `main`. Release-asset signing uses a separate copy in
the main-only `release` environment. The exact release-proposal review supplies
the manual release approval; that environment scopes signing secrets without a
second reviewer. Builders and scanners receive no
signing key; remove the repository-wide copy after migration and retirement of
older workflows. Verify a published digest from
a trusted checkout:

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

When preparing an existing workstation for a new key, verify the published
image with the reviewed public key, install that key, and update the Finite
entry in the container policy and registry configuration. Preserve the
existing policies for other registries. Then use
`bootc switch --enforce-container-sigpolicy` and review the staged deployment
before rebooting.

Generate replacement key pairs in a private directory outside the source
checkout. Upload the private half with
`gh secret set COSIGN_PRIVATE_KEY --repo closure-labs/finite --env image-signing < cosign.key`
and repeat with `--env release`
and commit the public half. Validate the resulting image and host policy as
part of key rotation.

## Publish a release

For GNOME use the [pilot procedure](#finite-gnome-release-path). The paired
procedure below applies to Vintage only.

Stable `VERSION` values use numeric `MAJOR.MINOR.PATCH`. Development prereleases
use `MAJOR.MINOR.PATCH-dev`, such as `0.8.2-dev`. Both use the paired preparation
and publication jobs. Archived per-channel workflows document older releases.
Before preparing a stable version, update `VERSION` and add its dated changelog
entry through the protected queue.

1. Update `VERSION` and add a dated entry to `CHANGELOG.md` in a PR. The version
   also identifies the staged Home Manager template.
2. Pass `CI gate` and merge through the queue. Run
   `gh workflow run build.yml --ref main -f target=finite-vintage-pair`. Wait for signed
   builds, exact-digest qualification and promotion for both Vintage channels.
3. **Build Finite** starts its **Prepare release** job after both
   images qualify at the same revision with preserved ISOs. It creates one
   immutable proposal for tags such as `finite-0.8.2` and `finite-dev-0.8.2`, or
   `finite-0.8.2-dev` and `finite-dev-0.8.2-dev` for the prerelease. Manual
   preparation uses **Build Finite** with `target=finite-vintage-pair` and `prepare_run` set to the successful same-revision build.
4. Review both products, qualification evidence, scan decisions and claimed
   physical-hardware results in the proposal. Its exact-head human approval and
   the protected signing environment remain required; there is no duplicate
   environment reviewer. Merging the decision starts paired
   publication; see [Durable releases](workstation-qualification.md#durable-releases).
   Do not publish a separate `vVERSION` release before installer qualification.

After a stable pair publishes successfully, **Delivery and decision pipeline
health** opens a PR for the next patch's development version, for example
`0.8.1` → `0.8.2-dev`. It checks that both stable pages are published, include
signed-checksum assets, and resolve to the same source commit. A partial stable
release cannot start the cycle. The PR changes only `VERSION` and `CHANGELOG.md`,
adding the development notice and an initial versioned entry. It must pass the
normal queue. To retry a missed development PR, run
`gh workflow run delivery-health.yml --ref main`. Scheduled runs only monitor health.
Once merged, dispatch **Build Finite** with `target=finite-vintage-pair` to qualify
both images and prepare a separate paired prerelease proposal for review.

Prereleases set GitHub's `prerelease` flag and explicitly disable `make_latest`
through the [GitHub release API](https://docs.github.com/en/rest/releases/releases#create-a-release).
They retain the stable publisher's live human authority, security admission,
signatures, immutable assets and recovery journal. Publishing a prerelease does
not bump the version again. Each development version identifies one immutable
pair; subsequent development commits do not replace its tags or assets. The
six-hourly observer and manual health dispatch reconcile missed completion events.
The existing published `0.8.1` pair permits the initial `0.8.2-dev` preparation.
A manually reviewed version bump may skip a reserved development version, such
as `0.8.2-dev` → `0.8.3-dev`. Preparation requires the latest earlier stable patch
in the same major/minor series to have a complete published pair. It discovers
at most 1,000 release records and fails closed on incomplete inventories. A
newer partial, reserved-tag or visible draft stable pair blocks preparation instead of falling back
to an older pair. A skipped prerelease never supplies the stable baseline, and
its payload, tags, assets and version reservation retain their original identity.

Release records identify specific source revisions and image digests for
reproducibility. Channel tags stay on their last successful promotion between
manual builds.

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

Dependency updates use the retained workflows. Weekly lock refreshes and
Foundation release proposals use repository-scoped Decider tokens for PR
creation. Remaining legacy updater/queue operations read the GitHub secret
`MERGE_QUEUE_PAT` (including an organization secret granted to this repository).
Workflows map it to SecretSpec's internal `MERGE_QUEUE_TOKEN` key, so existing
local pass entries keep their names. Release publishing uses the same mapping.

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

Both drift and unavailable evidence fail the audit. Partial coverage alone
does not. If GitHub withholds ruleset bypass actors from the read-only App,
the report lists them under `excluded` for a separate administrator CLI audit.

### Resolve Actions and Native ISO drift

[Issue #591](https://github.com/closure-labs/finite/issues/591) closed on
21 December 2026 after the [first clean audit](https://github.com/closure-labs/finite/actions/runs/50720892772).
The [repeat audit](https://github.com/closure-labs/finite/actions/runs/50721516816)
also found no drift or unavailable endpoints. Both reported partial coverage.
An independent read of main ruleset `20912451` returned an empty bypass list.
The Native ISO environment is for legacy media. Both GNOME publishers use
the protected `release` environment.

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
   sections. The PR workflows use separate App or personal access tokens.
3. In **Settings → Environments**, check the full list for
   `native-iso-publication`. A single API 404 cannot establish absence.
   Hold Native Stable dispatches during setup. If absent, create the environment.
   Under **Deployment branches and tags**, choose **Selected branches and tags**
   and allow only the branch `main`, with no tags or wildcards. Disable
   administrator bypass. Escalate any extra protections for review before
   removing them. Keep secrets untouched. The [ISO transport checks](native-stable-promotion.md#configure-the-stable-iso-transport)
   separately require the matching recipient and environment identity.
4. Repeat the administrator audit. Require a passing result with complete
   coverage and empty drift. Run **Audit repository security policy** on
   `main` to refresh the issue. If only the read-only App can inspect Actions,
   check its `excluded` list and have an administrator verify every gap.
   For an omitted bypass list, require an explicit empty array from the
   [ruleset API](https://docs.github.com/en/rest/repos/rules#get-a-repository-ruleset).
   A missing field or failed request leaves that control unverified.

```bash
ruleset=$(jq -er '.main.ruleset_id' automation/github/repository-security.json) &&
  gh api "repos/closure-labs/finite/rulesets/$ruleset" | jq -e '.bypass_actors == []'
```

## Hosted diagnostic checks

Use **Qualify Finite GNOME** on `main` for an isolated validation and
**Verify published Finite GNOME integrity** for read-only public checks.
Legacy builds require manual dispatch. Measure current job costs with
[Observe workflow costs](../.github/workflows/workflow-costs.yml).

## SecretSpec and local tasks

`secretspec.toml` declares credentials, signing keys, six CI pilot switches and the
`FINITE_QUALIFIED_ISO_CHANNELS` selector. The selector defaults to `finite`;
use comma-separated supported channel names or `all` for a broader rollout.
Preservation, predecessor ISO reuse and pruning apply only to selected
channels while the preservation switch is enabled. ISO pruning runs after
successful **Build Finite** dispatches on `main`. It skips `checks-only`
and both Native targets.
To retry, dispatch [Maintain trusted CI caches](../.github/workflows/cache-maintenance.yml)
on `main`. Pruning requires two newer verified generations of the same profile.

A paired Vintage release requires both original qualified ISOs. If either is
missing or expired, enable preservation for both channels and qualify again
on protected main.
Predecessor ISO lookup excludes only the diagnostic local image entry point and
the predecessor artifact reader from its input comparison. All other input
contents and modes must match. Restored bytes still require authenticated
producer/archive identities, checksums, the original installer binding, an
unchanged installation tag, current signature verification and a new upgrade
and rollback VM run. Full qualification receipt reuse retains the complete
context comparison. See the [October 23 predecessor audit](ci-predecessor-2026-10-23.md).
An optional predecessor archive transfer gets one ten-minute attempt. A timeout
of that exact GET reconstructs the installer for the same signed predecessor
through the existing fallback before upgrade/rollback acceptance. Authorization,
integrity and unrelated errors remain terminal. Exact release asset retrieval
keeps its existing strict policy. See the [ISO transfer audit](iso-transport-2026-10-23.md).
GitHub Actions supplies backend values through the `github-actions` environment
provider; signing and authority tasks use the encrypted `local = "pass://"`
provider locally. Cachix uses devenv’s built-in SecretSpec requirement with
the system keyring, independently of those task profiles.
The same explicit profile/scope names identify image signing,
release signing, release publishing, repository reads, audit App credentials and
trusted updates.
GitHub scheduling guards still use repository variables before a job exists;
runtime switches are resolved and validated by SecretSpec before use.

Production repository overrides enabled inventory and whole-qualification reuse
on October 15, 2026 after the two active variants passed hosted measurements.
The general Cachix check writer and DB transport remain off. See the
[measurements, activation receipt and rollback commands](new-os-reuse-results.md#production-activation).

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
need not match the module lock's version. The existing weekly **Update Nix flake
inputs** workflow refreshes both `flake.lock` and `devenv.lock` and opens a PR.
Runners adopt those updates after merge; Dependabot is not needed for this path.
The lock updater disables SecretSpec in an isolated temporary configuration and
clears write credentials while refreshing public inputs. The developer
configuration keeps its keyring requirement.

The flake, Determinate Nix and Dependabot queue workflows run only from this
repository's `main`, including manual dispatches. Their public setup receives no
updater credential. They realize and validate immutable helper paths before any
candidate source changes, and never reevaluate candidate Nix inputs in a
credential-bearing step. Changed-source validation must succeed before the
existing queue credential is resolved; no-change refreshes do not resolve it.
Dependabot discovers remote action pins in both the Nix and Cosign composite
action directories. These boundaries do not change update authorship, review
eligibility, required checks or protected-branch approval policy.

The standalone `release-publishing` scope resolves the trusted repository token
into `GH_TOKEN` only for the controlled tag/draft child. It needs repository
contents write and workflows write for a frozen source whose workflow files
differ from current main. Signing keys and the original token variable are
absent from that child. Local use resolves the same profile through pass; it
never resolves during ordinary shell startup. Use the [paired publication
recovery procedure](release-set-controller.md#upload-and-publication-recovery)
for current releases.

Populate a task-specific pass entry interactively, then run its task:

```bash
secretspec set GH_TOKEN --profile repository-read --provider pass
secretspec set COSIGN_PRIVATE_KEY --profile image-signing --provider pass
secretspec set MERGE_QUEUE_TOKEN --profile updater --provider pass
secretspec set MERGE_QUEUE_TOKEN --profile release-publishing --provider pass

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

Source lookups use at most four GET attempts, with a 30-second attempt timeout,
10-second socket timeout and 150-second total retry budget. Retry delays start
at 2, 4 and 8 seconds; a larger `Retry-After` is honored only if it fits within
the budget. Authentication, permission and malformed-release errors fail without
retrying. Missing future branches or HTTP 404 mirrors report no change; outages
fail the update. The weekly Determinate job checks backport status. Request
a manual run for a legacy pin update. Pins change only after complete,
nonempty asset downloads and metadata validation.

Lock generation preserves file content and appends a missing final newline
before computing change outputs. Generated updates pass text checks before a
PR is created. Dedicated credentials remain scoped to existing PR/merge steps;
the default workflow token has contents-read permission.

Weekly lock-refresh PRs use a short-lived repository-scoped Decider App token
for branch pushes and PR creation, after public lock generation and validation.
The workflow authenticates the configured bot's live GitHub identity and uses
its bot name and noreply email for both commit author and committer. The PR
validator requires that same App author; it does not fall back to a personal
PAT for creation. Its `automation/decider-weekly-flake-input-refresh` branch
avoids reusing the older personal-authored refresh PR. The existing updater
credential remains separate for protected native auto-merge/queue requests. Existing PR authors
cannot be changed; supersede a personal-authored PR with the reviewed bot PR
that retains its changes.

Foundation update proposals use the same authenticated Decider commit identity,
with only Contents/PR write on this repository. The main-only updater resolves
the configured branch's CI-qualified tip or an explicit tagged release. It
validates the locks and text before issuing its fresh token and clears the App
key before PR creation. It receives no publishing
PAT and grants no merge or release approval. Existing protected review,
qualification and publication requirements still apply.

The Foundation updater stops at PR creation. The weekly flake updater checks
the authored PR's repository, branch, base, title and allowed files. It then
re-reads the head and requests native auto-merge with
`--match-head-commit`. Each metadata read and the single request are bounded to
60 seconds. Successful helper completion means the request was accepted, not
that CI passed or the PR merged. GitHub retains required checks, human authority
and merge-queue enforcement; missing, blocked or failed CI cannot be bypassed.

The helper no longer waits on child runs, approves executions, dispatches a
replacement full OS build or updates a behind branch. Behind PRs retain their
existing head; a deliberate branch update requires review of its new head.
Blocked execution remains with trusted CI admission or an authorized human.
A failed or timed-out queue request is not retried automatically: inspect native
PR state before retrying because the server may already have accepted it.
See the [GitHub CLI merge behavior](https://cli.github.com/manual/gh_pr_merge).
A fresh dispatch after integration uses the corrected workflow; rerunning an
older run uses its older revision.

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
image work requires a separate qualification push or manual build.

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
from governed_tree import changed_paths, governed

endpoint = f'repos/closure-labs/finite/pulls/{int(sys.argv[1])}'
pr = get_json(endpoint)
head = pr['head']['sha']
count = pr['changed_files']
files = []
for page in range(1, (count + 99) // 100 + 1):
    files.extend(get_json(f'{endpoint}/files?per_page=100&page={page}'))
paths = changed_paths(files, count)
tree = subprocess.check_output(['git', 'merge-tree', '--write-tree', sys.argv[2], head], text=True).strip()
diff = subprocess.check_output(['git', 'diff', '--no-renames', '--name-only', '-z', head, tree, '--'])
overlap = sorted(p for p in paths & {os.fsdecode(x) for x in diff.split(b'\0')} if governed(p))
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
Databases and feeds must be at most 48 hours old; publication evidence must be
at most 24 hours old. Signing and promotion verify current evidence again.

In `maintainer-decision` mode, publication also requires authenticated human
acceptance of the findings. New or worsened risk opens a decision PR for a
Super Admin; covered findings continue unattended. The
[security review guide](security-review.md) explains approval, and the
[rollout status](ci-maintainer-decisions.md#bootstrap-and-cutover) identifies the
activation boundary. Technical verification failures stop publication.

**Audit published image security** rescans all four published channels daily and can
run manually. CL Decider monitors audit health and maintains a recovery issue.
Release preparation also collects fresh scan evidence for its exact digest.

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

Bluefin base updates and candidate builds verify immutable base digests using
`sources/bluefin.pub` and its reviewed fingerprint policy. Publisher key rotation
requires review of both files. Cosign signatures bind the exact image used by
bootc's container-signature policy. Full SPDX inventories are retained as OCI
referrers, with their hash and size bound in the signed
[SBOM reference](automation/sbom-reference-v1.md).


## Main advancing during publication

GNOME compares the reviewed qualification inputs through promotion and ISO
publication. The following ancestry rules apply to manual BlueBuild products.

Promotion retains the exact qualified revision and digest. A newer main revision
is acceptable only when GitHub proves it descends from that revision and the
complete comparison changes only `README.md`, `CHANGELOG.md`, `.great_cto/tasks.md`
or files under `docs/`. Renames check both paths; incomplete comparisons, unknown
file statuses, divergent history and API failures cannot authorize promotion.
The main reference is checked again after the comparison, and the public channel
must still match the predecessor recorded before qualification.

Image, signing, policy, workflow and VM harness changes still require qualification
at the new revision. Sequence those merges after active publication finishes to
avoid discarding completed work. In particular, a successful diagnostic run does
not replace the production qualification record.

A manual build on main that was already superseded when its turn arrived fails in `Stage
shared image payload`, at the step `Stop obsolete publication before the payload
build`, before any compilation. This is the same ancestry rule the image,
security and qualification jobs apply later; it costs about a minute instead of
the twenty-minute payload build. Recheck the selected revision before requesting a fresh
manual build. A push to main runs source checks only. A run that becomes obsolete after this step still stops at the
next job boundary.

The payload job stages the same locked Nix payload for native and OSTree. With
`FINITE_PAYLOAD_REUSE=on`, it can reuse a verified protected-main artifact
across Git revisions when the complete derivation matches. A cold or
unverifiable entry builds locally. The [shared payload guide](shared-image-payload.md)
describes the producer, archive checks and per-run provenance.

## Delivery resilience and release readiness

Protected-main OSTree qualification installs the exact signed candidate under
Secure Boot with encrypted storage and enforcing SELinux. It verifies Nix and
Home Manager on fresh install and tests upgrade and rollback when a predecessor
exists. The native lane seals the root and boots its exact installer; the
native developer channel additionally checks graphical unlock, scans and signs
the published digest. PR and merge-group jobs run without registry-write or
signing credentials. Explicit diagnostic branch builds stay unprivileged and
do not supply production release evidence.

The GDM SELinux fixture accepts an absent state directory or a DynamicUser
symlink. It creates its mount target inside a private overlay of `/var/lib`,
removes only the overlay copy of a symlink, and binds disposable fixture data.
Native policy data remains visible. It checks recursive relabeling, preserved
ownership and modes, migration, and repeatability without changing real GDM
state. Unexpected file types fail with a named diagnostic.

**Delivery and decision pipeline health** runs every six hours and on demand.
Its read-only publisher monitor and its separate issue reporter run independently.
The summary links the latest recorded qualification and promotion for
all four channels and reports failing jobs. Manual channels have no promotion
deadline. Missing signed public audits still trigger alerts. Native Stable
and Native Dev report observed VM and promotion jobs
from the same bounded main build history, with links to exact run attempts. The
latest run's phase states appear alongside older successful observations, so a
skipped phase remains separate from the last recorded success. Check the
published-image audit for public tag digests.
Publisher identity artifacts bind each execution to its merged proposal, payload,
version and native run attempt before preparation transfers. Health verifies the
native artifact binding, SHA-256 and bounded JSON before reporting queued,
running, environment approval wait, failed, partial or published states. Missing
or uncorrelated legacy metadata reports unknown with inspection guidance. Failed,
partial and missing publishers make health fail even when builds succeeded;
native environment approval waits are informational blockers. These observations
never authorize approval or publication. See [publication recovery](release-set-controller.md#upload-and-publication-recovery).

When the 150-build history is full and contains no routed publisher, the
monitor can recover an older published pair through the exact merged
decision PR. It checks the protected push, original identity artifact,
all three publication jobs, both public inventories and source tags.
Ambiguous history or an expired identity leaves the publisher unverified.
Inspect the original run before requesting any recovery. A monitoring
failure alone is no reason to republish immutable assets.

For a new stable `VERSION` such as `0.8.2`, dispatch **Build Finite** on main
with `target=finite-vintage-pair` to select both images and force fresh qualification. After both profiles succeed and preserve
their qualified ISOs at that revision, **Build Finite** proceeds directly to
**Prepare release**. Preparation checks readiness before
installing tools or downloading products. A development version such as
`0.8.2-dev` follows the same path only after its latest earlier stable pair succeeds.
Unsupported version formats skip with an explanation. Existing paired releases, open bot release
proposals and recorded release decisions prevent repeated preparation. Drafts,
partial releases and existing tags require recovery of the approved products.
The same version cannot silently replace tags or assets.

A failed or cancelled preparation is visible on the producing build. After
correcting the cause, use **Build Finite** with `target=finite-vintage-pair` and `prepare_run` set to a
qualified producer at the same revision. Use `RUN_ID/ATTEMPT` to select the
original attempt after a failed-job rerun. Its CI gate, both promotions, both
qualifications and ISO artifacts must match. A failure confined to the separate
native lane or the subsequent release preparation can be recovered this way.
If the original OSTree producer failed, dispatch a fresh main build with `target=finite-vintage-pair`.
Paired preparation can reuse authenticated inventory bytes from trusted main
builds; vulnerability databases, findings and policy results are scanned anew.

Human review of the exact paired proposal supplies the release approval. The
main-only `release` environment scopes signing keys without a second manual
reviewer. Merging the proposal starts **Publish approved two-image
release**. Its existing journal, immutable packet, fresh admission checks and
partial-publication recovery remain in force. Archived per-channel release and
recovery workflows remain available as historical source.
Manual publication uses **Build Finite** on main with `target=finite-vintage-pair` and the approved
`proposal_hash`. Supply `packet_ref` to recover the immutable signed packet.

GitHub authority, controller, release-journal and health metadata reads allow
three attempts with 30-second attempt limits and a 45-second total budget.
Timeouts, connection failures, HTTP 408/429 and transient server failures retry.
HTTP 403 retries only with explicit rate-limit evidence; ordinary permission
failures, invalid JSON and oversized responses stop immediately. Retry-After
and rate-limit reset delays must fit the remaining budget. Diagnostics include
the endpoint path, HTTP status, request ID and attempt, without response bodies
or credentials. Mutations are never blindly retried; subsequent reconciliation
checks remote state before another operation.

The read-only **Observe workflow costs** workflow retains native run/attempt,
source, job/profile and phase timings, including failed/cancelled work. It runs
weekly or manually with an optional UTC rollout timestamp for a 14-day baseline
and seven-day observation. Reports convey no approval authority and unavailable
cache/retry/runner detail remains unknown. See the
[October 23 audit](ci-workflow-audit-2026-10-23.md) for findings, candidate recovery
constraints, native links and the remaining measurement gates.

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

Qualification aggregation authenticates each successful phase's actual producing
attempt. GitHub can copy a completed job into a retry with a new check-run ID;
the corresponding artifact retains its original attempt suffix. The collector
requires one exact successful execution and its original immutable archive,
then stages all required phase files before aggregation. A newly failed phase
cannot use an older successful result. Original phase and pristine-ISO producer
identities remain recorded and are independently checked during recovery.
See the [observed retry failure and repair](ci-qualification-retry-2026-10-26.md).
