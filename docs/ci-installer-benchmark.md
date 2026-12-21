# Installer benchmark controls and CI savings

The first corrected zstd and default controls passed both profiles' fresh-install
and upgrade/rollback qualification. Their native aggregates and hash-bound
desktop acceptance also passed. The [cold observation](../archive/evidence/ci-installer-cold-observation-2026-10-24.json.gz)
preserves those results separately from the earlier incomplete and failed
snapshots in the [diagnostic report](ci-iso-compression-diagnostic.md).

| Profile | Default workflow runner seconds | Zstd workflow runner seconds | Observed reduction | Default fresh ISO bytes | Zstd fresh ISO bytes |
| --- | ---: | ---: | ---: | ---: | ---: |
| finite | 3357 | 2956 | 11.95% | 5154144256 | 5218238464 |
| finite-dev | 3777 | 3145 | 16.73% | 7127236608 | 7191396352 |

These are descriptive comparisons. Three of four profile/phase pairs used
different runner image revisions; runtime RPM/repository cohorts were unknown.
Pinned VM tools, firmware, immutable products and base qualification contexts
matched. The observations cannot pass the performance gate. All diagnostic
workflow cost, including 328 seconds from the earlier failed probe, totals
13563 runner seconds. Source-check cost is separate. Nested ISO stages are not
additional runner cost. Actual registry storage and deletion cost is unknown.

The [original controls and trial plan](https://github.com/closure-labs/finite/blob/953d13fbe22b1507c19efd6a9558a9e4bcc373d4/docs/ci-installer-benchmark.md)
describe the retired benchmark. These observations do not qualify a GNOME ISO.

## First controlled cold round

The first [default arm](https://github.com/closure-labs/finite/actions/runs/40110223014)
was assigned `20261012.334.1` for fresh install despite the plan requiring
`20261023.334.3`. The phase stopped before Nix setup. Its upgrade sibling and the
[zstd arm](https://github.com/closure-labs/finite/actions/runs/40110319161) had
already started; both workflows were cancelled rather than continuing an
ineligible pair. Complete native occupancy was 185 and 192 seconds, respectively.
The [retained stop record](../archive/evidence/ci-installer-cohort-stop-2026-10-24.json.gz) binds the
frozen plan, complete native job accounting, collector and rollout status.
These **377 runner seconds** remain failed diagnostic cost. No developer, warm
or replacement samples were launched, and no comparison or adoption gate passed.
The requested image was still a pre-release at the observation endpoint,
October 24, 2026 at 16:44 UTC. The immutable plan and failed cost remain unchanged.

The transport benchmark also failed its adoption gate. The legacy pipeline
kept original-ZIP verification. No cost reduction can be attributed to the
cancelled experiment.
