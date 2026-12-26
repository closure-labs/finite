# Finite release operations

Finite publishes numbered parts of `finite.iso` and an attested
`finite-publication.json` under a CalVer tag. After the reviewed qualification
merges, a successful public audit of the first release candidate (RC)
automatically triggers stable publication. Stable activation requires a
second audit of the published stable release.
[Hardware checks](dakota-physical-pilot.md#record-the-result) are optional.

## Release a reviewed candidate

1. Start from an immutable `fix/dakota-qualification/` proposal. Wait for the
   security check, both stock VM providers and both Foundation UKI jobs.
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
   rescans the signed image and downloads the raw ISO once. It checks the
   size and digest before splitting the image and staging the release. After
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
procedure](finite-stable-updates.md). Keep the original stable installer
receipt and stage only the verified direct successor by digest.

Use the [legacy inventory procedure](legacy-withdrawal.md) to check release
IDs and shared registry tags. The report cannot authorize removal. Keep the
legacy media available until the public stable verification and a scheduled
inventory cover the same active replacement. Manual inspections and
historical pilot scans cannot satisfy the inventory requirement.
