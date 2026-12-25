# Verify a Finite inventory offline

Use this check to compare a saved Actions artifact with an authenticated
[GNOME pilot](dakota-physical-pilot.md#check-the-published-gnome-origin).
The verifier reads the original ZIP in memory. It makes no network calls,
extracts no files and runs no scanner.

For a worked example, see the [critical findings from the first scheduled
inventory](gnome-critical-triage.md).

To compare the Home Manager paths recorded on two installed test VMs,
use the [guest closure verifier](gnome-closure-verification.md).

## Collect the trusted inputs while online

Choose a successful **Verify published Finite integrity** run on
protected `main`. Record the run ID, attempt, pilot tag and artifact name from
that run. Select `origin` for `gnome-inventory-RUN-ATTEMPT` or `vendor` for
`gnome-vendor-RUN-ATTEMPT`. Only manual runs with **vendor_inventory**
produce the latter. Download before the 14-day retention period ends.

Authenticate `finite-publication.json` for that release or
`finite-gnome-publication.json` for a historical pilot using the
[pilot guide](dakota-physical-pilot.md#download-verify-and-install-dakota).
Save those exact bytes with the trusted metadata. Get the ZIP digest
independently from GitHub. A checksum computed from the downloaded ZIP
alone cannot establish its origin.

Set `run`, `attempt` and `kind` to the selected values. In an empty directory,
use GitHub CLI and jq to check the producer, obtain the digest and save the
original artifact. `gh run download` extracts the files and discards the ZIP.

```bash
set -euo pipefail
repo=closure-labs/finite
case "$kind" in
  origin) name="gnome-inventory-$run-$attempt" ;;
  vendor) name="gnome-vendor-$run-$attempt" ;;
  *) exit 1 ;;
esac
sha=$(gh api "repos/$repo/actions/runs/$run/attempts/$attempt" |
  jq -er --arg repo "$repo" --arg run "$run" --arg attempt "$attempt" '
    select(.repository.full_name == $repo and .head_repository.full_name == $repo and
      .path == ".github/workflows/dakota-published-audit.yml" and .head_branch == "main" and
      (.event == "schedule" or .event == "workflow_dispatch") and .conclusion == "success" and
      (.id | tostring) == $run and (.run_attempt | tostring) == $attempt) | .head_sha')
gh api "repos/$repo/actions/runs/$run/artifacts?name=$name" |
  jq -e --arg name "$name" --arg sha "$sha" --arg run "$run" '
    select(.total_count == 1 and (.artifacts | length) == 1) | .artifacts[0] |
    select(.name == $name and .expired == false and (.workflow_run.id | tostring) == $run and
      .workflow_run.head_sha == $sha and (.digest | test("^sha256:[a-f0-9]{64}$")))' > "$name.json"
id=$(jq -er .id "$name.json")
gh api "repos/$repo/actions/artifacts/$id/zip" > "$name.zip"
```

## Check the saved evidence

From a trusted Finite checkout, use Python 3.11 or later. Set `archive` and
`publication` to the saved paths and `digest` to the independently recorded
`sha256:` value from the artifact metadata. Keep that value separate from
any copy of the ZIP you receive later.

```bash
python3 scripts/ci/dakota_verify_inventory.py "$kind" "$archive" \
  --digest "$digest" --publication "$publication"
```

Both modes check the release tag, qualification merge and immutable Finite
image digest. The origin check compares Syft and SPDX package identities,
verifies embedded image bytes, and recomputes the schema 2 Grype summary.
Feed freshness is evaluated at the recorded scan time. Use a new scan for
current vulnerabilities. The vendor check recomputes the signed upstream
SPDX graph counts. Build dependencies can be absent from the installed OS.

The offline check relies on the trusted GitHub digest and previously
authenticated pilot receipt. It cannot repeat the hosted signature checks
or detect a later withdrawal. A successful result grants no release approval.

## Review critical matches

For an origin archive, add `--critical-summary` to the verification command.
The verifier counts active critical matches after the digest, catalog and
receipt checks pass. It leaves the saved evidence and the default output
unchanged. The vendor archive contains a build graph and has no scan.

```bash
python3 scripts/ci/dakota_verify_inventory.py origin "$archive" \
  --digest "$digest" --publication "$publication" --critical-summary
```

Read `criticalSummary.instances` as a count of scanner observations.
`packages` counts distinct Syft package IDs, so an executable can contribute
both its standard library and a dependency. Each `byAdvisory` entry counts
observations and packages for one scanner ID. `cpeOnly` counts observations
supported solely by CPE matching. Check `relatedCves` against the issuer's
advisory before grouping IDs. A package may appear under several IDs.

The [21 December review](gnome-critical-triage.md) illustrates this distinction.
Eight critical observations covered four package IDs. Grype reported six
advisory IDs. Checking the two Go aliases reduced the review to four
advisories. The summary makes no decision about applicability or approval.

## Gate a canonical Finite candidate

For `ghcr.io/closure-labs/finite`, qualification scans the verified base OCI
archive before building the ISO and starting VMs. The scope is the merged
bootc filesystem. The installer, test update and installed Home Manager
closure have separate evidence. The historical `finite-gnome` pilot remains
readable under its original contract.

The preparation job retains `finite-security-RUN-PREPARE_ATTEMPT` for seven
days, including when an urgent finding stops qualification. Inspect
`security.json` for counts. Keep scanner output inside the artifact.
Readiness and queue checks authenticate the exact preparation job, attempt,
upload window and ZIP digest. They recompute the decision from Syft and
Grype, including aliases and suppressed matches. A scan over 24 hours old
requires fresh preparation. The database and GitHub, Go, NVD and KEV feeds
must each be at most 48 hours old at scan and decision time.

Unresolved critical and known exploited matches block delivery. Fix the
component upstream and qualify the new candidate. When evidence establishes
that the exact component is unaffected, propose a reviewed
`sources/dakota-security.json` on a qualification branch. The default set
is empty. Schema 1 contains a `dispositions` array. Each entry requires all
of the following.

- Set `status` to `not_affected`. Include verifiable supporting evidence in
  `analysis` and select the applicable `justification` in
  [the validator](../scripts/ci/dakota_security.py).
- Use the exact `evidenceSha256` from the authenticated candidate scan after
  independently confirming applicability. Its entries follow active then
  suppressed urgent matches in report order. Each binds both source pins,
  scanner versions, package metadata, all located file hashes, advisory
  evidence and matching details. A null entry lacks sufficient evidence for
  review. Changing the inputs invalidates the disposition.
- Set `expiresAt` to a UTC timestamp ending in `Z` within the next 30 days.
  Remove expired records before the next qualification.

Reviewers must verify the analysis. The gate checks identity, scope and
expiry. It cannot establish the truth of a human assessment. No finding
from the historical inventory carries approval.

Staging reproduces the original decision at merge time and automatically
rescans the signed candidate for each publication. The read-only inspection
independently scans the published image. A passing public RC audit triggers
the first stable publication. A fresh inspection of the public stable release
must pass before activation. Each decision expires at the earliest of 24 hours after
the scan, 48 hours after the database build or any required feed capture,
and the first reviewed disposition expiry. The publisher checks its deadline
before making the draft public. Activation checks the inspection deadline
before moving stable and again before updating Latest. Follow the
[retry procedure](finite-delivery.md#recover-without-changing-the-candidate)
if a deadline passes.

For diagnosis, reproduce the signed scan in the release shell from a
trusted checkout. It verifies the candidate tag, digest, qualification and
vendor signature annotations before pulling anonymously by digest. A local
scan cannot promote the candidate.

```bash
python3 scripts/ci/dakota_security.py signed \
  --run "$QUALIFICATION_RUN" --attempt "$QUALIFICATION_ATTEMPT" \
  --pr "$QUALIFICATION_PR" --output "$RUNNER_TEMP/finite-rescan"
```
