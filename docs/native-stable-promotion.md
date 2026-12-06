# Stable native promotion

Dispatch Build Finite on protected main with target `finite-native`. The run
binds the signed UKI, registry image digest, independently imported composefs
root, kernel, and ISO checksum to the same source revision and producer.
It verifies graphical recovery unlock and Escape-to-details, stages the exact
candidate against the signed stable predecessor, checks `/etc`, `/var`, and
`/nix` through rollback, and rehearses the workstation Btrfs layout with the
exact production ISO. Review the retained `migration-acceptance.json` and
`verity-stress.json` alongside the fresh install and lifecycle reports.

The first stable promotion assumes the public `finite-native` tag is absent.
In that case the run uses the reviewed
[bootstrap baseline](../sources/native-stable-predecessor.json) and requires
its Finite OCI signature, matching native profile, distinct composefs root,
and production boot certificate. Later runs use the tag's current immutable
digest. Review new stable scan findings in their own maintainer proposal.
After an accepted security decision changes main, dispatch from that revised
protected source for fresh stable evidence before testing on real hardware.

## Attended hardware acceptance for each stable promotion

The protected run signs the candidate in GHCR by digest. The operator can use
that signed digest and the verified production ISO before the public tag moves.
Get the image reference from `production-input.json` and the ISO checksum from
`production-acceptance.json` in the same run. Read the exact predecessor image
from `predecessor.image` in `production-lifecycle.json`. Verify the registry
signature with Finite's reviewed public key and check the ISO against
`SHA256SUMS`.

On an XPS already running native, check that the booted image in
`sudo bootc status --json` matches the exact qualified predecessor. If needed,
install or switch to that signed predecessor, reboot, and confirm its digest
before staging the candidate. Set `image` to the verified candidate digest
reference and stage it with `sudo bootc switch --enforce-container-sigpolicy
"$image"`. Compare the staged image digest and composefs root with the
production evidence before rebooting. Verify the enrolled boot certificate,
measure the booted UKI, and test the recovery and graphical unlock. Use
`sudo bootc rollback` and reboot to confirm the exact predecessor boots again.
Check the legacy boot separately. For an XPS running OSTree, use the parallel
installation in the [workstation runbook](workstation-native-migration-runbook.md).

When the attended checks pass, review and merge a one-file PR targeting main
with `docs/native-acceptance/<candidate digest hex>.json`. Its JSON envelope
has `schema` equal to `1`, `kind` equal to `native-xps-acceptance`, and a
`payload` object with these fields.

| Field | Value |
| --- | --- |
| `profile`, `machine` | `finite-native` and `Dell XPS` |
| `digest` | Candidate OCI digest, including `sha256:` |
| `predecessorDigest` | OCI digest from `predecessor.image` in `production-lifecycle.json`, including `sha256:` |
| `sourceRevision`, `producerRun`, `producerAttempt`, `bootableRootDigest`, `bootCertificateDerSha256` | Exact strings from `production-input.json` |
| `isoSha256` | Exact checksum from `production-acceptance.json` |
| `installedUkiSha256` | UKI measured on the XPS, present in the same production proof |
| `checks` | An object containing `secureBoot`, `recoveryKeyUnlock`, `graphicalUnlock`, `legacyBoot`, `nativeUpgrade`, and `nativeRollback`, each set to `true` only on observed success |

Retry the stable promotion job on the original Build Finite run after the
receipt merges. Promotion verifies the exact current Decider approval and
document provenance through GitHub, then requires that same authenticated main
revision immediately before moving the public tag. A change during the check
stops the attempt. Every retry repeats hardware authorization against the
original qualified predecessor. When the tag already points to the candidate,
promotion verifies that state and records the result. If the live tag points
to a different digest than either the candidate or the captured public
predecessor, requalify against the current tag. If scan evidence expires,
refresh it against the same sealed digest before another promotion attempt.
If main changes any release inputs, qualify a new candidate and obtain new
attended evidence. Retain the successful promotion receipt for recovery.
[Release pipeline](ci-and-releases.md)

## First stable publication

On 2026-12-06 UTC, the protected workflow published `finite-native` at
`sha256:159b6970ceee28e1f28868cdf5df78df84f16e2a6b693b738c7150823153009e`.
The public tag resolved to that digest and Cosign verified it against the
Finite key. The protected VM qualified rollback using the signed bootstrap digest
`sha256:325aa3b355aef4c2a58402e0b09352ff2137f04589626372851dd2b06964d7b1`.
The original attended receipt predates `predecessorDigest`. Its existing
approval remains valid for this exact published candidate and bootstrap
predecessor pair.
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
