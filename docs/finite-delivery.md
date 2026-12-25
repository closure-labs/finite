# Finite release operations

The first canonical release uses a fresh installation. Old GNOME pilots,
Classic, Vintage, Dev and Native installations are outside the upgrade path.
The existing GNOME publication stays available during preparation.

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
3. Once the canonical image pin is on main, [Deliver reviewed Finite](../.github/workflows/finite-delivery.yml)
   recognizes the merge. The signer reconstructs the verified digest,
   signs it with the qualification identity and checks anonymous access.
   The publication workflow rechecks the signed image, security findings,
   release policy and current human approval. It publishes immutable ISO
   parts and an attested `finite-publication.json` without moving Latest.
4. A separate read-only job downloads every public part, checks the ISO and
   provider receipts and verifies the signed upstream and deployed inventories.
   A critical or known-exploited finding without matching reviewed evidence,
   an expired scan or an unavailable feed stops promotion.
5. For the first release, a successful audit of the latest public RC
   automatically requests stable publication for the same producer and PR.
   Stable must match the RC's qualified inputs, ISO and every asset digest.
   The release tag identifies the verified publisher revision. The attested
   receipt records the source, qualification merge and ISO independently.
   Stable activation waits for a separate public audit of stable.
6. For later releases the signed previous stable and new qualification must
   prove a direct compatible hop, including forward boot and rollback in
   both installed guests. A matching image can also receive installer-only
   changes. A new boot trust or importer identity needs separate review.
   After public verification, activation moves `ghcr.io/closure-labs/finite:stable`
   by digest, verifies anonymous access and updates GitHub Latest last.

## Recover without changing the candidate

Use **Re-run failed jobs** on the failed publication for a partial draft.
After correcting a temporary API or registry failure, retry the same
workflow run. Confirm the workflow SHA, attempt, exact PR and release before
retrying. Re-run the full public inspection if its scan is stale. A retry
can recover the alias after a failed Latest update. Stop on unexpected tag
ownership, expired producer artifacts, new qualification inputs, a withdrawn
decision or a changed predecessor. Requalify changed inputs on a fresh head.

Use the following only for missed events. Give the coordinator one selector.
It reads live GitHub records and can never replace an approval or a test.

```bash
gh workflow run finite-delivery.yml --ref main -f qualification_pr="$merged_pr"
```

To repeat inspection and promotion of the first public RC, use its exact tag.

```bash
gh workflow run dakota-iso-reconciliation.yml --ref main -f operation=promote -f release_tag="$verified_rc"
```

Wait for a scheduled inventory of the active, published replacement before
withdrawing any historical release or registry reference. Manual inspection
and historical pilot scans cannot satisfy that requirement.

## Maintain installed systems and retire old media

For a compatible stable release, follow the [installed update and rollback
procedure](finite-stable-updates.md). Keep the original stable installer
receipt and stage only the verified direct successor by digest.

Use the [legacy inventory procedure](legacy-withdrawal.md) to check release
IDs and shared registry tags. The report cannot authorize removal. Keep the
legacy media available until public stable verification
and scheduled inventory all cover the same replacement.
