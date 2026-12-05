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

## First stable hardware acceptance

The protected run signs the candidate in GHCR by digest. The operator can use
that signed digest and the verified production ISO before the public tag moves.
Get the image reference from `production-input.json` and the ISO checksum from
`production-acceptance.json` in the same run. Verify the registry signature
with Finite's reviewed public key and check the ISO against `SHA256SUMS`.

On an XPS already running native, set `image` to the verified digest reference
and stage it with `sudo bootc switch --enforce-container-sigpolicy "$image"`.
Compare the staged image digest and composefs root in `sudo bootc status --json`
with the production evidence before rebooting. At the XPS, verify the enrolled
boot certificate, measure the booted UKI, and test the recovery and graphical
unlock. Use `sudo bootc rollback` and reboot to confirm the previous native
deployment boots. Check the legacy boot separately. For an XPS running OSTree,
use the parallel installation in the [workstation runbook](workstation-native-migration-runbook.md).

When the attended checks pass, review and merge a one-file PR targeting main
with `docs/native-acceptance/<candidate digest hex>.json`. Its JSON envelope
has `schema` equal to `1`, `kind` equal to `native-xps-acceptance`, and a
`payload` object with these fields.

| Field | Value |
| --- | --- |
| `profile`, `machine` | `finite-native` and `Dell XPS` |
| `digest` | Candidate OCI digest, including `sha256:` |
| `sourceRevision`, `producerRun`, `producerAttempt`, `bootableRootDigest`, `bootCertificateDerSha256` | Exact strings from `production-input.json` |
| `isoSha256` | Exact checksum from `production-acceptance.json` |
| `installedUkiSha256` | UKI measured on the XPS, present in the same production proof |
| `checks` | An object containing `secureBoot`, `recoveryKeyUnlock`, `graphicalUnlock`, `legacyBoot`, `nativeUpgrade`, and `nativeRollback`, each set to `true` only on observed success |

Retry the stable promotion job on the original Build Finite run after the
receipt merges. Promotion verifies the exact current Decider approval and
document provenance through GitHub, then requires that same authenticated main
revision immediately before moving the public tag. A change during the check
stops the attempt. The retry reauthenticates the receipt and the expected tag
predecessor. If scan evidence expires, refresh
it against the same sealed digest before another promotion attempt. If main
changes any release inputs, qualify a new candidate and obtain new attended
evidence. Retain the successful promotion receipt with the preceding digest
for recovery. [Release pipeline](ci-and-releases.md)
