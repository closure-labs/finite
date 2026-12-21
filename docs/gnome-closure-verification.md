# Compare installed GNOME Home Manager paths

The [offline verifier](../scripts/ci/dakota_verify_closures.py) compares
the active Home Manager generation and its Nix store paths after first login
in the community and Determinate Nix test VMs. It reads six original Actions
ZIPs in memory without extracting files or contacting GitHub.

## Save the evidence

Choose a successful **Qualify Finite GNOME** run in `closure-labs/finite`.
Verify the workflow, repository, run ID, attempt and head SHA on GitHub.
Record the `rev` in `sources/foundation.json` at that head. Use one complete
attempt. A partial retry that reuses jobs from an earlier attempt is unsupported.

Within seven days, download the following **original ZIPs** into a directory
named `qualification`. Keep each filename in the form
`finite-gnome-NAME-RUN-ATTEMPT.zip`, substituting these six names for `NAME`.

- `preparation` and `qualification`
- `stock-community` and `stock-determinate`
- `home-closure-community` and `home-closure-determinate`

Independently save the six matching entries from
[GitHub's run artifact list](https://docs.github.com/en/rest/actions/artifacts#list-workflow-run-artifacts)
as a JSON array in `trusted/artifacts.json`. Keep `name`, `id`, `size_in_bytes`,
`digest` and `workflow_run`. Preserve that metadata separately. A digest
supplied only by the sender of the ZIPs cannot establish their origin.

For example, run this in an empty directory with GitHub CLI and jq.
Replace the run, attempt and head with the values you verified. This example
requires all six artifacts to appear on the first page.

```bash
set -euo pipefail
repo=closure-labs/finite
run=50684052416
attempt=1
head=9df582630a7f18d9340e6fbe04a99b1d42e92393
mkdir trusted qualification
gh api "repos/$repo/actions/runs/$run/attempts/$attempt" |
  jq -e --arg repo "$repo" --arg head "$head" --arg run "$run" --arg attempt "$attempt" '
    .repository.full_name == $repo and .head_repository.full_name == $repo and
    .path == ".github/workflows/dakota-pilot.yml" and .head_sha == $head and
    (.id | tostring) == $run and (.run_attempt | tostring) == $attempt and
    .status == "completed" and .conclusion == "success"' >/dev/null
gh api "repos/$repo/actions/runs/$run/artifacts?per_page=100" |
  jq -e --arg run "$run" --arg attempt "$attempt" '
    .artifacts as $all |
    ["preparation", "qualification", "stock-community", "stock-determinate",
     "home-closure-community", "home-closure-determinate"] |
    map("finite-gnome-" + . + "-" + $run + "-" + $attempt) as $wanted |
    [$all[] | select(.expired == false and (.name as $name | $wanted | index($name)))] |
    select((map(.name) | sort) == ($wanted | sort))' >trusted/artifacts.json
jq -r '.[] | [.id, .name] | @tsv' trusted/artifacts.json |
  while read -r id name; do
    gh api "repos/$repo/actions/artifacts/$id/zip" >"qualification/$name.zip"
  done
```

## Compare the paths offline

Use Python 3.11 or later and a trusted Finite checkout with the matching
Dakota and Foundation pins. This example uses
[PR #770's qualification](https://github.com/closure-labs/finite/actions/runs/50684052416).

```bash
python3 scripts/ci/dakota_verify_closures.py qualification/ \
  --artifacts trusted/artifacts.json --run 50684052416 --attempt 1 \
  --head 9df582630a7f18d9340e6fbe04a99b1d42e92393 \
  --foundation 18abf7049a8f6cca54f83dd193ac278caf7ffd88
```

The verifier checks each archive against GitHub's digest, compares the
preparation and final package, then binds each path list to its stock
qualification, ISO, desktop boot and provider. Both guests must use the
same evidence schema. Inspect `commonPaths` and each provider's `onlyPaths`.

- **Schema 1** compares path names only. The example from PR #770 uses this
  format. Matching names cannot prove identical installed bytes.
- **Schema 2** records that Nix checked the guest files against its local
  store registrations. The verifier checks that the active generation
  reaches every listed path and all references resolve. It compares the
  shared paths counted in `storeComparedPathCount`. For each differing
  path, `storeMismatches` lists which fields changed between providers
  (`narHash`, `narSize` or `references`). Inspect the two `store` entries
  in the original receipts for the values.

This comparison cannot verify publisher signatures, assess vulnerabilities
or cover other system packages. It grants no publication approval.
