# Stable native promotion

## Configure the stable ISO transport

Before enabling stable publication, a repository administrator provisions the
`native-iso-publication` GitHub environment. Restrict deployments to the `main`
branch and disable administrator bypass. Native Dev publication has ended.

Generate a dedicated classic X25519 `age` identity in a directory accessible only
to its custodian. With `age` 1.4 or newer, run `age-keygen -pq=false -o identity`
and derive the public recipient with `age-keygen -y identity`. Set the repository
Actions variable `FINITE_NATIVE_ISO_AGE_RECIPIENT` to the `age1…` recipient. Set
the environment secret `FINITE_NATIVE_ISO_AGE_IDENTITY` to the single
`AGE-SECRET-KEY-1…` line. Keep a secure recovery copy. Retain the old identity
until any pending publication or withdrawal drill finishes before rotating the
pair. Use separate identities for ISO transport and signing.

Dispatch Build Finite on protected main with target `finite-native`. The run
checks the public recipient and main-only environment policy before building the
shared payload or Native root. It checks the private identity at publication.

Qualification binds the signed UKI, registry image digest, independently
imported composefs root, kernel, and ISO checksum to the same source revision
and producer. It verifies graphical recovery unlock and Escape-to-details,
stages the exact candidate against the signed stable predecessor, checks `/etc`, `/var`, and
`/nix` through rollback, and rehearses the workstation Btrfs layout with the
exact production ISO. Review the retained `migration-acceptance.json` and
`verity-stress.json` alongside the fresh install and lifecycle reports.

When the public `finite-native` tag is absent, the run uses the reviewed
[bootstrap baseline](../sources/native-stable-predecessor.json) and requires
its Finite OCI signature, matching native profile, distinct composefs root,
and production boot certificate. Otherwise the run uses the tag's current
immutable digest. Review new stable scan findings in their own maintainer proposal.
After an accepted security decision changes main, dispatch from that revised
protected source so the next run uses the current decisions.

The protected run signs the exact digest after VM, migration and security
qualification. Promotion verifies its signature and rechecks the current source,
ISO and public predecessor before moving the tag. Qualification uploads
only encrypted stable media. The publication runner decrypts it locally after
admission, checks the qualified ISO and installation manifest, and records a
durable publication intent. It uploads the official plaintext archive after
verifying the public tag by digest.

If the tag write succeeded and the publication job failed afterward, retry the
failed job on the original run while the exact digest and source remain eligible.
An already uploaded archive is checked against the original intent and reused.
If the tag has moved or the source inputs have changed, prepare and qualify a new
candidate. If security evidence expires, refresh it against the same sealed
digest before another promotion attempt. A withdrawn or expired download stays
unavailable on retry. If an earlier upload stopped after it started and the
artifact is missing, the original run cannot publish that media again.
[Release pipeline](ci-and-releases.md)

## Download the published stable ISO

Successful stable promotion records the official download in
`native-iso-publication.json`. Find it in
`native-stable-iso-publication-<run>-<promotion-attempt>` on the same Build Finite
run. The receipt identifies the exact download artifact, its archive digest, the
qualified ISO SHA-256 and the published OCI digest. The qualification and
promotion attempts can differ when promotion reuses evidence from an earlier
attempt of the same run.

Sign in to GitHub to download the linked Actions artifact. Stable ISOs are
retained for 30 days from upload. Check the extracted ISO against `SHA256SUMS`
and compare its SHA-256 with the publication receipt before writing the media.
The encrypted transfer expires separately after seven days.

## Optional post-publication XPS checks

Use the published image digest from `production-input.json` and the predecessor
from `predecessor.image` in `production-lifecycle.json` in the same run. Verify
the image signature and compare `sudo bootc status --json` with the predecessor
before testing an upgrade on an XPS already running native. Set `image` to the
verified digest reference, then run `sudo bootc switch --enforce-container-sigpolicy "$image"`.
Check the staged digest and composefs root against the production evidence before
rebooting. On the new deployment, check Secure Boot and both unlock paths, then
run `sudo bootc rollback` and reboot to confirm the predecessor boots. Check any
existing legacy boot path separately. Skip this upgrade test on OSTree hosts.
Moving to Finite GNOME requires a [clean ISO installation](gnome-transition.md).

## Revoke a published stable ISO

After a manual Native stable build on protected main, the reconciler checks
for a published ISO even if the run failed or was cancelled. It skips known
source-only, Vintage and historical Native Dev run titles. This includes
the explicit `finite-vintage-pair` target. Older runs without a target in the
title and unrecognized titles still go through publication verification. An upload can
finish before the final receipt is recorded. When it verifies the publication,
Decider opens a withdrawal proposal under
`automation/decisions/native-iso/<canonical-hash>.json`. Confirm
that its production run, qualification attempt, artifact ID, archive digest,
ISO SHA-256, and OCI digest identify the published media you intend to withdraw.

An active Super Admins team member with repository maintain or admin access
submits a pull request review in the **Comment** state. Use the full 40-character
head SHA of the withdrawal proposal as `<revision>`.

```text
/decider revoke-iso <revision>
```

Decider verifies the review author, their current team membership and repository
permission, and GitHub's review commit against that exact PR head. If the head
changes, submit a fresh review on the new revision. The protected merge queue
lands the authorized proposal. The resulting push to `main` starts reconciliation,
which verifies the merged response and deletes the exact Actions artifact by its
ID. Retain the publication receipt and merged proposal as the audit trail.

To recover a missed event, dispatch **Reconcile native stable ISO** on `main`.

| Recovery | Workflow inputs |
| --- | --- |
| Open the proposal for a successful publication | `operation=propose`, `producer_run` set to the Build Finite run ID, and `promotion_attempt` set to the attempt that produced `native-iso-publication.json` |
| Retry an approved withdrawal | `operation=revoke` and `pull_request` set to the exact merged withdrawal PR number |

If the official archive was uploaded and its final receipt was lost, use the
original archive upload attempt for `promotion_attempt`. The reconciler reads
the original protected intent and verifies the uploaded bytes before proposing
withdrawal. If GitHub retained the final receipt but reported its upload as
failed or cancelled, use that receipt's attempt. The reconciler checks the
receipt against the original intent and verifies the official archive before
reusing it. If the failure happened before the archive upload, retry the original
protected publication while its source and digest remain eligible.

Deletion permanently removes the hosted download. Copies already saved can
still be used offline with their original signatures. Installed systems keep
their current deployment and signed OCI update channel.

## First stable publication

On 2026-12-06 UTC, the protected workflow published `finite-native` at
`sha256:159b6970ceee28e1f28868cdf5df78df84f16e2a6b693b738c7150823153009e`.
The public tag resolved to that digest and Cosign verified it against the
Finite key. The protected VM qualified rollback using the signed bootstrap digest
`sha256:325aa3b355aef4c2a58402e0b09352ff2137f04589626372851dd2b06964d7b1`.
The original attended receipt predates `predecessorDigest`. Its approval covered
this exact published candidate and bootstrap predecessor pair.
[Protected run](https://github.com/closure-labs/finite/actions/runs/47573174725)
[Promotion receipt](https://github.com/closure-labs/finite/actions/runs/47573174725/artifacts/15964055170)

Attempt 1 qualified the sealed image from
`7150ff3f05404335addd345db4a1245522318cba` and its ISO, with SHA-256
`74c1f43c84038009e212a475f17e3f24c8a766298b833f25d5ab11fdbfe3270b`. The Btrfs
rehearsal read 116,104 staged composefs objects, completed all 24 stress
rounds at 256 MiB per file with zero new fs-verity corruption messages, and
recovered the legacy boot after three simulated interruptions. The Dell XPS
review recorded Secure Boot, both unlock paths, native upgrade and rollback,
and the return to the legacy boot. Attempt 2 reran only promotion after the
hardware receipt merged and used the evidence retained by attempt 1.
[VM and migration evidence](https://github.com/closure-labs/finite/actions/runs/47573174725/artifacts/15960878558)
[Exact ISO](https://github.com/closure-labs/finite/actions/runs/47573174725/artifacts/15961550348)
[Attended acceptance](https://github.com/closure-labs/finite/pull/543)

GitHub Actions recorded these elapsed times in the first protected run.

| Interval | Elapsed |
| --- | ---: |
| Source merge to VM qualification complete | 2 h 38 min 39 s |
| Source merge to OCI signing complete | 2 h 40 min 14 s |
| Exact-media job including setup, verification and uploads | 1 h 39 min 50 s |
| Independent seal verification and exact-ISO qualification step | 1 h 35 min 38 s |
| Production candidate and VM evidence upload | 2 s |
| Qualified ISO upload | 63 s |
| Attended approval to completed public tag readback | 8 min 14 s |
| Promotion-only retry job | 1 min 44 s |

[Source merge](https://github.com/closure-labs/finite/pull/540)
[Exact-media job](https://github.com/closure-labs/finite/actions/runs/47573174725/job/145857851961)
[Promotion retry](https://github.com/closure-labs/finite/actions/runs/47573174725/job/145903357790)
