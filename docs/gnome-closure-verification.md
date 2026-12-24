# Compare installed GNOME Home Manager paths

The [offline verifier](../scripts/ci/dakota_verify_closures.py) compares
the active Home Manager generation and its Nix store paths after first login
in the community and Determinate Nix test VMs. It also reports the AppArmor
and desktop checks recorded for each provider. It reads six original
Actions ZIPs in memory without extracting files or contacting GitHub.

## Save the evidence

Choose a successful **Qualify Finite** run in `closure-labs/finite`.
Verify the workflow, repository, run ID, attempt and head SHA on GitHub.
Record the `rev` in `sources/foundation.json` at that head. Use one complete
attempt. A partial retry that reuses jobs from an earlier attempt is unsupported.

Within seven days, download the following **original ZIPs** into a directory
named `qualification`. Keep each filename in the form
`finite-NAME-RUN-ATTEMPT.zip`. Historical pilots used
`finite-gnome-NAME-RUN-ATTEMPT.zip`. Keep all six under the same prefix.
Substitute these six names for `NAME`.

- `preparation` and `qualification`
- `stock-community` and `stock-determinate`
- `home-closure-community` and `home-closure-determinate`

Independently save the six matching entries from
[GitHub's run artifact list](https://docs.github.com/en/rest/actions/artifacts#list-workflow-run-artifacts)
as a JSON array in `trusted/artifacts.json`. Keep `name`, `id`, `size_in_bytes`,
`digest` and `workflow_run`. Preserve that metadata separately. A digest
supplied only by the sender of the ZIPs cannot establish their origin.

Use GitHub CLI and jq from a trusted checkout matching the qualification
inputs. For new runs set the prefix in the jq expression to `finite-`
and use the current run, head and Foundation revision. This historical example selects the
[qualification for #832](https://github.com/closure-labs/finite/actions/runs/50965123044).
For the [December 21 pilot](https://github.com/closure-labs/finite/releases/tag/finite-gnome-pilot-50771938360-1),
use [run 50771938360](https://github.com/closure-labs/finite/actions/runs/50771938360)
and head `da176871ee45d2831adc39306a4745cf36f88647` instead. Both runs used
attempt 1 and the same Foundation revision. Qualification alone does not
establish which pilot is published.
After expiry, use previously saved ZIPs and trusted metadata or choose
another complete attempt.

```bash
set -euo pipefail
repo=closure-labs/finite
run=50965123044
attempt=1
head=b41151ea2f74eb29660b078b8d52d4ff71aff8b9
foundation=7350db496c229ecc82cf4bdb2fc2b09824180da2
evidence=$(mktemp -d)
mkdir "$evidence/trusted" "$evidence/qualification"
printf 'Evidence directory %s\n' "$evidence"
gh api "repos/$repo/actions/runs/$run/attempts/$attempt" |
  jq -e --arg repo "$repo" --arg head "$head" --arg run "$run" --arg attempt "$attempt" '
    .repository.full_name == $repo and .head_repository.full_name == $repo and
    .repository.id == 1293375784 and .head_repository.id == .repository.id and
    .workflow_id == 447967996 and .path == ".github/workflows/dakota-pilot.yml" and
    .head_sha == $head and (.id | tostring) == $run and
    (.run_attempt | tostring) == $attempt and
    .status == "completed" and .conclusion == "success"' >/dev/null
gh api "repos/$repo/actions/runs/$run/artifacts?per_page=100" |
  jq -e --arg run "$run" --arg attempt "$attempt" --arg head "$head" '
    select(.total_count == (.artifacts | length)) | .artifacts as $all |
    ["preparation", "qualification", "stock-community", "stock-determinate",
     "home-closure-community", "home-closure-determinate"] |
    map("finite-gnome-" + . + "-" + $run + "-" + $attempt) as $wanted |
    [$all[] | select(.name as $name | $wanted | index($name))] |
    select((map(.name) | sort) == ($wanted | sort) and
      all(.[]; .expired == false and (.id | type) == "number" and .id > 0 and
        (.size_in_bytes | type) == "number" and .size_in_bytes > 0 and
        (.workflow_run.id | tostring) == $run and .workflow_run.head_sha == $head and
        (.digest | test("^sha256:[a-f0-9]{64}$"))))' >"$evidence/trusted/artifacts.json"
jq -r '.[] | [.id, .name] | @tsv' "$evidence/trusted/artifacts.json" |
  while read -r id name; do
    gh api "repos/$repo/actions/artifacts/$id/zip" >"$evidence/qualification/$name.zip.part"
    mv "$evidence/qualification/$name.zip.part" "$evidence/qualification/$name.zip"
  done
printf 'Saved evidence in %s\n' "$evidence"
```

If the artifact API cannot follow a download redirect, use the original
ZIPs from the same run in GitHub Actions. Leave the trusted metadata
unchanged and save each archive under its exact name. The verifier checks
both size and digest. Repacking extracted files breaks that check.

## Compare the paths offline

Use Python 3.11 or later in a trusted Finite checkout with matching Dakota
and Foundation pins. Reuse the variables above or set `evidence` to the
directory holding your saved `trusted` and `qualification` directories and
supply the corresponding identifiers.

```bash
python3 scripts/ci/dakota_verify_closures.py "$evidence/qualification" \
  --artifacts "$evidence/trusted/artifacts.json" --run "$run" --attempt "$attempt" \
  --head "$head" --foundation "$foundation" >"$evidence/comparison.json"
jq '{schema, stockSchema, commonPathCount, storeComparedPathCount,
     differences: (if .schema == 2 then (.storeMismatches | length) else null end),
     providers: (.providers | map_values({pathCount, unique: (.onlyPaths | length), desktopAppArmor}))}' \
  "$evidence/comparison.json"
```

Both runs used Home Manager inventory `schema` 2. In each run the two
guests shared all 1,121 paths and the corresponding store records matched.
The stock receipt uses a separate `stockSchema`. Check each provider's
`desktopAppArmor` for the probes that ran under the installed policy.

- The December 21 pilot used stock schema 4. Both providers recorded
  enforcement, zero relevant denials, Neovim from Home Manager, Flatpak
  inventory and Homebrew discovery.
- The #832 qualification used stock schema 5. Both providers also recorded
  `flatpakLaunch` and `homebrewInstall`. The [desktop probes](application-sources.md#what-the-iso-tests-cover)
  launched a Flatpak in a Wayland session and installed and ran a local
  formula in a disposable Homebrew prefix.

An omitted probe provides no evidence for that operation. A successful
probe does not establish confinement of individual applications.

The verifier checks each archive against GitHub's digest, compares the
preparation and final package, then binds each path list to its stock
qualification, ISO, desktop boot and provider. Both guests must use the
same evidence schema. Inspect `commonPaths` and each provider's `onlyPaths`.

- **Schema 1** compares path names only. Matching names cannot prove identical
  installed bytes.
- **Schema 2** records that Nix checked the guest files against its local
  store registrations. The verifier checks that the active generation
  reaches every listed path and all references resolve. It compares the
  shared paths counted in `storeComparedPathCount`. For each differing
  path, `storeMismatches` lists which fields changed between providers
  (`narHash`, `narSize` or `references`). Inspect the two `store` entries
  in the original receipts for the values.

This comparison cannot verify publisher signatures, assess vulnerabilities
or cover other system packages. It grants no publication approval.
