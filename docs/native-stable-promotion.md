# Verify retained Native Stable media

Hosted production of Native Stable and Native Dev has ended. The signed
`finite-native` and `finite-native-dev` tags still receive [daily security
audits](security-review.md#find-a-waiting-decision). Build Finite no longer
publishes new tags or media for these channels. To move to Finite GNOME,
follow the [clean ISO installation guide](gnome-transition.md).

## Earlier publication records

The [Native evidence checker](../scripts/bluebuild/native-publication.py) accepts
only `verify` for both profiles. It retains the protected workflow checks for
the candidate, boot seal, VM receipts and security evidence. Recomputing a
historical build identity requires the matching producer checkout. Current
main lacks the retired producer jobs. Use the original signed digest and ISO
receipts below to verify published media.

The [former publication procedure](https://github.com/closure-labs/finite/blob/0f97b09c5dc0ba010f96e96187815b5935583686/docs/native-stable-promotion.md)
describes the encrypted transfer between qualification and publication.
Qualification checked the signed UKI, independently imported composefs root,
Secure Boot, graphical unlock and rollback against the signed predecessor.
Publication required the exact signed image digest, verified ISO and installation
manifest. The publisher recorded its intent before moving the public tag
and uploading the official archive. Preserve those receipts when investigating
a previous release. Do not rerun an older publishing job to replace withdrawn
or expired media.

## Download the published stable ISO

Successful stable promotion recorded the official download in
`native-iso-publication.json`. Find it in
`native-stable-iso-publication-<run>-<promotion-attempt>` on the same Build Finite
run. The receipt identifies the exact download artifact, its archive digest, the
qualified ISO SHA-256 and the published OCI digest. The qualification and
promotion attempts can differ when promotion reuses evidence from an earlier
attempt of the same run.

Sign in to GitHub to download the linked Actions artifact if still available.
The official archive had a 30-day retention window. The encrypted transfer
expired separately after seven days. Match the original archive SHA-256
with the publication receipt, then check the extracted ISO against
`SHA256SUMS` and the ISO SHA-256 in that receipt. Verify the [image
signature](ci-and-releases.md#image-signing) on the recorded OCI digest.
Stop if the evidence is missing or any check fails.

## Review retained downloads

The hosted Native ISO withdrawal workflow has retired. No workflow now
opens withdrawal proposals or deletes these Actions artifacts. Retiring
the workflow leaves existing downloads, signed tags and installed systems
unchanged. Keep the original receipts and check the exact artifact ID
separately from any [release or registry inventory](legacy-withdrawal.md).

For current Finite media, see [release operations](finite-delivery.md)
and the [hardware review procedure](dakota-physical-pilot.md).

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
