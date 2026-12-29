# Finite release operations

Finite publishes numbered parts of `finite.iso` and an attested
`finite-publication.json` under a CalVer tag. After the reviewed qualification
merges, a successful public audit of the first release candidate (RC)
automatically triggers stable publication. Stable activation requires a
second audit of the published stable release.
[Hardware checks](dakota-physical-pilot.md#record-the-result) are optional.

## Release a reviewed candidate

1. Start from an immutable `fix/dakota-qualification/` proposal. Wait for the
   security check, both stock VM providers, both Foundation UKI providers
   and the independent clean UKI installer trial.
   Check the exact SHA, boot trust, input changes and qualification receipts.
2. An eligible Super Admin submits a GitHub **Comment** review on the head
   with `/decider approve <40-character SHA>`. For a routine bot proposal
   under `fix/dakota-qualification/inputs-…`, the
   [readiness workflow](../.github/workflows/dakota-ready.yml) requests
   protected auto-merge only after qualification and queue preflight pass
   for the exact head. The maintainer decision and CI gate remain mandatory.
   The Decider token cannot change checks or rules. It must have no admin
   merge rights. GitHub hides the full bypass list from read-only Apps, so
   keep checking it in the administrator security audit.
   Check the PR after approval. If auto-merge was unavailable or the review
   arrived first, manually enqueue the same approved head unless it is
   already queued. Requalify a changed head before review. The queue checks
   the exact push and assembled input tree again.
3. [Deliver reviewed Finite](../.github/workflows/finite-delivery.yml)
   recognizes the protected merge and selects its exact push run and attempt.
   The [signer](../.github/workflows/dakota-native-origin.yml) checks the four
   provider receipts and installer metadata against the prepared inputs and
   the raw ISO upload's size and SHA-256. It rebuilds the image, rechecks
   the merge before signing, and verifies anonymous access to the signed
   candidate digest. Only the activation job can move the stable alias.
4. The [publisher](../.github/workflows/dakota-iso-reconciliation.yml)
   rescans the signed image while checking qualification and downloading
   the raw ISO once. It verifies the ISO size and digest before splitting it.
   Both paths must pass before the publisher writes to a draft. After
   attesting the receipt, it checks release policy, current approval and
   [scan validity](gnome-inventory.md#gate-a-canonical-finite-candidate)
   before making the immutable assets public. A separate read-only job
   downloads all public parts, checks the ISO and provider receipts,
   verifies the signed upstream inventory and scans the deployed image.
   Unresolved critical or known-exploited findings stop promotion.
5. For the first release, `promote` requests stable publication of the
   latest public `vYYYY.MM.DD.N-rc.1` and passes the inspection run ID
   and attempt as `rc_audit`. The stable publisher checks that the protected
   `inspect` job succeeded at the publisher's exact revision. It verifies
   the identity and expiry of the corresponding inventory artifact,
   `finite-public-<run>-<attempt>-<tag>-<release-id>-<expiry-epoch>`.
   It drops the `-rc.1` suffix and requires the same qualification run,
   attempt, PR, signed image, ISO and asset digests.
6. Later releases go directly to stable publication. The signed previous
   stable and new qualification must prove a direct compatible update,
   including forward boot and rollback in both installed guests. A matching
   image can also receive installer-only changes. A new boot trust or
   importer identity needs separate review.
7. For every stable release, `inspect` independently checks the public
   stable assets and origin. Only then does `activate` recheck the approval
   and inspection deadline, move `ghcr.io/closure-labs/finite:stable` by
   digest, verify anonymous access and update GitHub Latest last.

## Where delivery spent time on [#887](https://github.com/closure-labs/finite/pull/887)

GitHub job timestamps on 26 December 2026 UTC give **1h26m38s** from the
first qualification job to packaging and **53m10s** from merge to activation.
The full interval was **2h28m01s**, including review, queue and dispatch gaps.
The first stable release required both the RC and stable workflows. Later
releases take the direct stable path and verify the previous release.

| Stage | Observed wall time | What determines the wait |
| --- | ---: | --- |
| [PR checks](https://github.com/closure-labs/finite/actions/runs/51869847747) | 4m39s | Ran during qualification |
| [Shared preparation](https://github.com/closure-labs/finite/actions/runs/51869811624/job/160364039393) | 24m36s | 20m41s building and checking the inputs |
| [Parallel VMs](https://github.com/closure-labs/finite/actions/runs/51869811624) | 59m41s | Community UKI ran the clean installer for 18m40s before its 37m27s lifecycle test. The next longest job took 31m04s |
| [Packaging](https://github.com/closure-labs/finite/actions/runs/51869811624/job/160394136023) | 2m15s | Download verified inputs and retain the complete ISO |
| [Merge queue](https://github.com/closure-labs/finite/actions/runs/51879542791) | 5m00s | Check the assembled commit and qualification evidence |
| [Discovery](https://github.com/closure-labs/finite/actions/runs/51880259989) and [signing](https://github.com/closure-labs/finite/actions/runs/51880309555) | 4m59s | Verify the merge, rebuild, sign and dispatch |
| [Release candidate](https://github.com/closure-labs/finite/actions/runs/51880768156) | 25m27s | Publish 15m35s, inspect 9m24s, request promotion 21s |
| [Stable](https://github.com/closure-labs/finite/actions/runs/51883557232) | 22m29s | Publish 14m26s, inspect 6m07s, activate 1m49s |

The separate installer runner could have removed about 18m40s from this
qualification, at a cost of roughly three additional runner minutes for setup.
Kit assembly now overlaps base preparation. The base scan overlaps update
verification. The two imports stay serial and both certificates must match
before camera or ISO work starts.

The RC and stable staging steps took 14m31s and 13m04s. Each waited for
the signed scan, then the ISO, then sequential uploads. The publisher now
uploads at most two ISO parts at once. It reconciles the transfers against
the reserved draft and writes the receipt last.
Each inspection checks the public installer alongside the deployed image.
Each scan refreshes the Grype database while Syft builds the catalog, then
requires both before scanning. Approval, freshness, signature, vendor
inventory, public asset and alias checks still gate activation.

Compare subsequent runs by job and step. Network, disk and CPU contention
can reduce these gains. Overlapping work in the same interval saves time
only once.

## Preparation and transfers after [#888](https://github.com/closure-labs/finite/pull/888)

The [qualification run](https://github.com/closure-labs/finite/actions/runs/51897824842)
took 58m09s. Preparation used 25m54s, including 20m01s building and checking
the inputs, 82s uploading the ISO with its metadata and 79s uploading the
two stock archives. Packaging used another 53s downloading that ISO and
25s uploading it again. The five parallel VM jobs took 30m36s altogether.

Preparation now builds the Foundation tools during the base fetch and fetches
the previous deployment during the base import. The verified base filesystem
also supplies the camera inputs, avoiding two Podman imports. The private
copy is removed before ISO construction. The UKI jobs overlap Home Manager
export with the unsigned root build, then seal both images in sequence.

The two pinned vendor manifests shared 87 layers totaling 2.51 GB. Each
stock job receives the shared bytes once and verifies both original archives
after reconstruction. Preparation uploads the raw ISO once. Its artifact
name and lifetime follow the preparation attempt, even on a packaging retry.
Use the [retry guide](ci-and-releases.md#failed-job-qualification-retries)
to check which inputs remain available.

## UKI sealing and VM timing after [#889](https://github.com/closure-labs/finite/pull/889)

The [first run](https://github.com/closure-labs/finite/actions/runs/51908716475)
took 69m22s and the [repeat](https://github.com/closure-labs/finite/actions/runs/51916233272)
took 76m33s. The last jobs were Determinate stock and Community UKI,
respectively. Compare elapsed time across all five parallel jobs and check
the individual phases before attributing a change to one optimization.

Type 1 and UKI validation unpack fresh root filesystems without repack
metadata. Each UKI provider exports its unsigned root once. The second
seal includes the revision marker in the kernel relocation layer. Each
seal imports its own canonical OCI layout directly, writes the final archive
once and verifies it with a fresh import and unpack. The guest checks the
marker on update and its absence on the base and after rollback.

The UKI bootstrap disk can be built during sealing when the host has room.
Stock jobs prepare the update disk during installation. Both paths wait for
their workers before using the result. No boot, signing identity, or VM
state is shared between jobs.

Search the logs for `Finite UKI timing`, `Finite Type 1 timing`, `Dakota stock timing`
and `Dakota Foundation timing`. Concurrent phases overlap. Foundation reports
observed copy and build message counts and offsets from service start in
milliseconds. Missing offsets are -1. The cold online login, activation
checks and closure verification still run independently of these diagnostics.
The runner summary samples available RAM and the change in free space on
the scratch filesystem every two seconds. Other processes can affect both.

## Shared preparation and sealing after [#891](https://github.com/closure-labs/finite/pull/891)

The [shared runner](https://github.com/closure-labs/finite/actions/runs/51927823231/job/160549768534)
started with 85 GiB free and spent 168 seconds removing preinstalled tools.
Preparation used 46 GiB of additional scratch at peak. This job now skips
that cleanup with 80 GiB available. At this point both VM job types still
used a 110 GiB threshold.

After each Type 1 import, repository cleanup can overlap filesystem
extraction. The camera build uses the verified base after its security
scan succeeds, while the previous deployment finishes verification. The
unsigned module stays in private scratch. Both deployments must pass
and their certificates must match before signing and kit assembly.

The [Community UKI job](https://github.com/closure-labs/finite/actions/runs/51927823231/job/160558909760)
spent 116 seconds repeating the unsigned extraction. A single validation
process can now move its own private unsigned bundle to the successor.
Both seals recheck the archive hash, boot inputs and marker. Each gets
its own canonical layout, signature and final verification. The final
import and unpack read the same fresh final layout concurrently and must
both finish before signed sections are checked. Low available memory or
disk space selects serial verification or a second unsigned extraction.

## Direct stable delivery after [#896](https://github.com/closure-labs/finite/pull/896)

On 29 December 2026, the first qualification job started at 03:43:00 UTC.
The [stable release](https://github.com/closure-labs/finite/releases/tag/v2026.12.29.1)
became public 18m57s after merge. The workflow finished 27m08s after merge,
including the independent verification and activation. The full interval
was 1h44m05s. Parallel jobs and overlapping dispatches count only once.

| Stage | Wall time | What determined the wait |
| --- | ---: | --- |
| [Shared preparation](https://github.com/closure-labs/finite/actions/runs/52443096737/job/162230734194) | 29m56s | Building the kit and Foundation tools delayed the base import and previous image fetch |
| [Five parallel VM jobs](https://github.com/closure-labs/finite/actions/runs/52443096737) | 32m19s | Determinate UKI finished last, 40s after Determinate stock |
| [Packaging](https://github.com/closure-labs/finite/actions/runs/52443096737/job/162257139249) | 12s | Complete qualification took 1h02m33s including scheduling |
| [Merge queue](https://github.com/closure-labs/finite/actions/runs/52452006186) | 5m56s | Contracts on the assembled tree and verification of the qualification push |
| [Authority](https://github.com/closure-labs/finite/actions/runs/52452781398) | 1m07s | Authenticate the review for the queued revision |
| [Discovery](https://github.com/closure-labs/finite/actions/runs/52452967624) and [signing](https://github.com/closure-labs/finite/actions/runs/52453053998) | 4m39s | Select the producer, verify receipts, rebuild, sign and dispatch |
| [Publication](https://github.com/closure-labs/finite/actions/runs/52453574295/job/162265306809) | 14m18s | Signed scan, verified media staging, draft uploads and attestation |
| [Public inspection](https://github.com/closure-labs/finite/actions/runs/52453574295/job/162271470823) | 5m29s | Download all public parts, scan the signed image and verify the vendor inventory |
| [Activation](https://github.com/closure-labs/finite/actions/runs/52453574295/job/162273851023) | 2m26s | Recheck authority and freshness, verify stable by digest and change Latest last |

The base check and previous image fetch now run during the kit and
Foundation build. Both paths must succeed before resolving the scanner
tools. Search for `Finite preparation timing kit-wait` to measure the
remaining wait. The memory-intensive scan stays separate from the build.

Removing preinstalled tools took 72–137s per VM. Including setup, stock
used about 45 GiB and the UKI providers used about 63 GiB. Stock now skips
cleanup at 80 GiB free and UKI at 84 GiB. Check minimum free space in the
runner summaries. Bootstrap, unsigned tree reuse and parallel verification
still check local resources independently. After a parallel final import,
its private repository can be removed while the verifier checks the signed
sections in the separate unpacked tree. Cleanup must succeed before it
writes evidence.

The first two part uploads finished 77s apart. The publisher can now
start the next part when a slot opens. It drains active uploads before
recovering an empty placeholder and requires the complete remote inventory
before writing the receipt. The public audit downloads up to two assets at
a time under one deadline while independent workers verify the vendor and
image inventories. It reassembles the digest in numeric part order.
Compare the logged scan, staging, download and inventory times on the
next release. The original run did not time those overlapping phases
separately.

## Verify the release tag

The CalVer tag points to `publisherRevision`, the exact protected main
commit that attested the release. The receipt records the reviewed PR
head in `sourceRevision` and its landing commit in `qualificationMerge`.
The publisher verifies ancestry and compares qualification inputs across
those commits and live main. The RC and stable tags can identify different
publisher commits. Their qualification and asset bytes must still match.

GitHub can deny draft creation when a workflow token tries to tag an older
commit with different workflow files. If creation fails, check the exact
tag and draft before retrying. Never move a tag or use a floating branch
as the target. Resume an existing draft from its original publisher run.

## Recover without changing the candidate

Confirm the workflow SHA, attempt, exact PR and release before retrying.
Keep the raw ISO, installer metadata, provider receipts, qualification and
security evidence available for publication. They expire seven days after
their respective uploads.

- For a partial draft, confirm the tag, publisher revision and reservation
  belong to the original run. Use **Re-run failed jobs** on that publication.
  An unrelated later merge can leave the original run eligible if the
  revision remains an ancestor of `main` and the qualification inputs still
  match. A retry can also recover a stable alias move followed by a failed
  Latest update.
- If the inspection expires while activation waits, re-run the **inspect**
  job and its dependents. The deadline is the earliest expiry of the scan,
  its database or feeds, and reviewed security dispositions. Re-running
  activation alone reuses the same deadline.
- Stop on unexpected tag ownership, expired producer artifacts, a withdrawn
  decision or a changed predecessor. Requalify changed inputs, including a
  renewed security disposition, on a fresh head.

If the protected merge did not start delivery, give the coordinator the
merged qualification PR number. It reads live GitHub records and rechecks
the qualification.

```bash
gh workflow run finite-delivery.yml --ref main -f qualification_pr="$merged_pr"
```

If the first public RC still awaits promotion, check for an existing stable
draft or tag first. Stop on a conflicting reservation. If qualification
inputs changed after the RC was built, open a fresh qualification PR.
Its new RC supersedes the old one without moving the existing tag.

If an unrelated merge advances `main` during the original RC inspection,
promotion automatically requests one new inspection on the updated revision.
If `main` moves again, the audit expires, or the branch changes between
the final check and dispatch, retry after `main` settles. Set `verified_rc` to the
exact public RC tag and repeat the audit on protected `main`. The workflow
supplies the qualification identifiers and `rc_audit` automatically after
inspection succeeds.

```bash
gh workflow run dakota-iso-reconciliation.yml --ref main \
  -f operation=promote -f release_tag="$verified_rc"
```

## Maintain installed systems and retire old media

For a compatible stable release, follow the [installed update and rollback
procedure](finite-stable-updates.md). Keep the original installer
receipt. Use the verified target ISO for host updates even when the OS
digest stays fixed. Stage only the verified direct successor for an OS change.

Use the [legacy inventory procedure](legacy-withdrawal.md) to check release
IDs and shared registry tags. The report cannot authorize removal. Keep the
legacy media available until the public stable verification and a scheduled
inventory cover the same active replacement. Manual inspections and
historical pilot scans cannot satisfy the inventory requirement.
