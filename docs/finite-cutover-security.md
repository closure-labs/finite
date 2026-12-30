# Review the first Finite security scan

[Qualification 51487420855, attempt 1](https://github.com/closure-labs/finite/actions/runs/51487420855)
stopped before building an ISO. At 02:32 UTC on 24 December 2026 its
verified image had 1,274 packages, 693 matches, eight critical observations
and no known exploited matches. None was suppressed. The eight observations
cover four advisories. The [proposed dispositions](../sources/dakota-security.json)
apply to this exact evidence through 6 January 2027 UTC. They expire at
the start of 7 January. They leave the findings visible.

Review the evidence below before approving the new head. If any conclusion
cannot be supported, withhold approval and require a vendor fix or stronger
evidence. A passing scan with the proposed dispositions cannot approve a
release. A changed candidate must qualify again.

## Review the signed rescan after #867

[Qualification 51513443487](https://github.com/closure-labs/finite/actions/runs/51513443487)
used the 23 December Grype database. The [signed rescan](https://github.com/closure-labs/finite/actions/runs/51536224185/job/159274083602)
stopped before RC publication with four unresolved observations. The failed
job retained the totals only. Replaying Grype 0.112.0 with the 24 December
database on the exact same authenticated Syft catalog reproduced all four
failures. This isolates a sufficient cause without relying on the failed
runner's temporary files.

- Verify artifact `17740189867` against GitHub and the ZIP digest
  `800dd32ef87d504e699de152dccfe2dfc55c51e13347443fd022466f04001794`.
  Check both inner hashes against `security.json` and bind the catalog
  to the signed native manifest. The fresh database was built at
  06:22:58 UTC on 24 December. Its published archive SHA-256 was
  `201570a2b35b41bea692b4e9aa0a059a1c0dc154f2cc0e4448985db0d04fe11f`.
- Both assessments have 1,274 packages, eight critical observations and
  zero known exploited. The new database added one low-severity observation.
  For the eight critical observations the only differences after excluding
  volatile risk rankings were six first-observed dates. Four moved from
  October 14 to 15 and two from November 25 to 24. The available versions,
  releases, advisory dates, aliases, severity, exploit status and affected
  bytes were unchanged.
- For `fix.available` records whose kind is exactly `first-observed`, the
  review now excludes just the feed's observation date after checking that
  the record has a version and valid calendar date. The original reports
  and archive hashes retain the date. Release and advisory dates, fix state,
  versions and all other fields remain bound. Missing or malformed
  first-observed dates stop review.
- The four revised fingerprints require review on a fresh qualification.
  The remaining four, all analyses and all expirations stay unchanged.
  Replaying both catalogs with each individual disposition removed blocks
  precisely that observation. A fresh signed rescan is still required.

## Review the AppArmor correction

[Qualification 51492887227](https://github.com/closure-labs/finite/actions/runs/51492887227)
passed the scan with the original dispositions but failed AppArmor checks.
The [profile correction](../files/dakota/apparmor/NOTICE) changes the native
manifest to `sha256:0786c9051f104f0bbde1261a6f98f302fa26a8c299310d8fefaf3124954a040a`.
The pinned vendor layers, the eight affected files below and the Foundation
revision are unchanged. The original dispositions are scoped to the earlier
manifest and cannot authorize this image.

The new entries propose the same analyses and expiration dates for the new
pin. To reproduce them, verify the earlier run's security ZIP (artifact
`17732299603`, SHA-256 `b980862cd13c8c84a7fffbcea7d74930523ee990823760cb939a6702b65c8282`).
Compare every urgent package, file hash, location, advisory and scanner
version. Recompute each fingerprint with the updated pin scope. Require
the next qualification to confirm those exact predictions in a fresh scan
and a maintainer to review the new commit. Any mismatch remains blocking.

## Recheck for Foundation 0.7 on PR #896

[Run 52439206485, attempt 1](https://github.com/closure-labs/finite/actions/runs/52439206485/job/162217987063)
scanned commit `91103bf34d1e846fa9ebe4a743ae46af290633cc`.
The [Foundation branch](https://github.com/closure-labs/foundation/actions/runs/52429262086)
advanced to `2b625a6b493506faca9a2a424b3605a8396b5d6f`. The signed
Dakota base stayed at stable-20261222 and the native manifest stayed at
`sha256:0786c9051f104f0bbde1261a6f98f302fa26a8c299310d8fefaf3124954a040a`.
The Foundation change invalidated all eight prior assessments.

Compare the following security artifacts. Verify each ZIP digest and both
inner hashes against its receipt before replaying the scan.

| Run | Artifact ID | ZIP SHA-256 |
| --- | --- | --- |
| [Previous](https://github.com/closure-labs/finite/actions/runs/52378469158) | `18085632666` | `0c98642217ebbd661e130b17fa0d00daed8c1e17f8dc95aa945e1d38d6ede309` |
| [Candidate](https://github.com/closure-labs/finite/actions/runs/52439206485) | `18111526422` | `5d4977caf41aca939028f93788233a6df0d9ffc908f5cd009d4b7cabef1b71af` |

Syft 1.44.0 and Grype 0.112.0 reported eight critical observations
across four advisories and zero known exploited matches. Replaying the
candidate catalog with only the prior Foundation revision
`7350db496c229ecc82cf4bdb2fc2b09824180da2` reproduces all eight previous
fingerprints, including the package, locations, advisory and file evidence.

- After checking the Dakota signature and provenance, verify the compressed
  and uncompressed digests of layers 47, 63 and 91. All eight SHA-256 values
  in the [file table](#verify-the-original-evidence) matched the installed
  catalog and the extracted files.
- Go build metadata confirms Linux amd64 for both executables. Gum's Go
  function table contains none of the affected HTTP packages. Git LFS uses
  Go 1.27.4, contains the x/net client wrapper and lacks the `http2legacy`
  build tag. The [Go analysis](#gum-and-git-lfs) applies to these bytes.
- The signed FFmpeg n8.1.4 tag contains both [backports](#ffmpeg-814-on-dakota-stable-20261222).
  Their changed lines match the mainline fixes and both patched source
  blobs match the release. Attribution to the installed libraries still
  relies on Dakota's build provenance without an independent rebuild.

The proposed fingerprints use the new scan in report order. The expiry
remains 7 January 2027 at 00:00 UTC. In replay, deleting any one entry
blocks that observation. Changing either source pin blocks all eight.
A fresh qualification and maintainer review of the exact proposal are
required. The signed publication scan remains mandatory.

## Recheck for Nami 0.51.0 on PR #902

[Qualification 52801194691, attempt 1](https://github.com/closure-labs/finite/actions/runs/52801194691/job/163438828293)
scanned `2b5f30436bd48a321c5addf50f071e723e4ae9a9` on 30 December 2026.
The [Foundation update](https://github.com/closure-labs/foundation/actions/runs/52706763482)
to `f9663f16c6f71c066ccbb1027fa5838b41e185d6` changes the scope of every
review. The signed Dakota base and Finite manifest are unchanged from
[#896](#recheck-for-foundation-07-on-pr-896). The scan now reports nine
critical observations and zero known exploited matches.

Verify artifact `18263287474` against ZIP SHA-256
`deb10ea0c3e1e7ddb504503fc4669c46fab4769c28ac49859455780ea93df658`.
Check both inner hashes in `security.json` for this artifact and the
previous scan (`18111526422` above). Replay each at its recorded scan time
with [the admission check](../scripts/ci/dakota_security.py). Substituting
only the previous Foundation revision in the new scan reproduces all eight
previous fingerprints in order, with one new observation in second place.

The [attested stable release](https://github.com/closure-labs/finite/releases/tag/v2026.12.30.1)
and the candidate catalog identify the same native manifest. Check the
embedded manifest and configuration digests, then verify the compressed
and uncompressed hashes of layers 47, 63, 83 and 91 (zero-based). All
eight [previously reviewed files](#verify-the-original-evidence) match.
The Go build settings and function tables still support the
[Gum and Git LFS analysis](#gum-and-git-lfs). The FFmpeg assessment still
relies on the two SDK backports and build provenance without a rebuild.

### Linux 7.3.9 and SMB Direct

[CVE-2026-146269](https://nvd.nist.gov/vuln/detail/CVE-2026-146269)
concerns the SMB Direct client. The [stable fix](https://github.com/gregkh/linux/commit/715fc832e42553716b16b8564f9128cf50a797cf)
changes code gated by `CONFIG_CIFS_SMB_DIRECT`. In Linux 7.3.9 the
[client Makefile](https://github.com/gregkh/linux/blob/v7.3.9/fs/smb/client/Makefile#L31)
only adds `smbdirect.o` when that option is set. The affected callers in
[file.c](https://github.com/gregkh/linux/blob/v7.3.9/fs/smb/client/file.c#L306-L309)
and [smb2ops.c](https://github.com/gregkh/linux/blob/v7.3.9/fs/smb/client/smb2ops.c#L516-L519)
use the same guard.

Layer 83 has compressed SHA-256
`817d1b4f0d2f07f41e318e59dc2aa374b94e7828860a68612c82f8097fd763af`
and uncompressed SHA-256
`5f92306476414976a3ecbe4ec84800df761d845e38cb7832a33cbb841520f722`.

| File under `/usr/lib/modules/7.3.9/` | SHA-256 |
| --- | --- |
| `vmlinuz` | `2b19ea9642a540027993dc814ada7009f8b6e46302533e96e9f09e4dc9cb732d` |
| `config` | `c40f7f9a347e62e2b032ab64d6e01071dae2becfd95ef034c4117e5113c134a7` |
| `kernel/fs/smb/client/cifs.ko.zst` | `09becc1d422a29435527427c4211cf94665714bd99319a2d91914fe5ffbe1166` |

Extract the embedded configuration from `vmlinuz` and compare it with
`config`. Both record `CONFIG_CIFS=m` and `# CONFIG_CIFS_SMB_DIRECT is not set`.
After decompressing the module, `readelf -Ws` shows `cifs_abort_connection`
but no `smbd_get_parameters`, `smbd_register_mr` or `smbd_debug_proc_show`.
The affected implementation is absent from this build.

The proposed reviews expire on 7 January 2027 at 00:00 UTC. In replay,
removing any entry blocks its observation. Changing either source pin
blocks all nine. Require fresh qualification, human review of the exact
head and a signed publication scan.

## Verify the original evidence

- The [preparation job](https://github.com/closure-labs/finite/actions/runs/51487420855/job/159114793470)
  ran on `1c7f7f169819d5d7e176481359fd6835d009189e`. It verified both vendor
  signatures and their provenance, reconstructed the native image, checked
  the [new importer](dakota-importer-review.md#first-finite-iso) in isolation
  and reached the security gate.
- Match artifact ID `17730565255`, name `finite-security-51487420855-1`,
  size 589,453 bytes and SHA-256
  `d62bd6270f5267ae868db5326c24cef41caa0ad2add53d08425bf0666def09d8`
  against GitHub. Verify both file hashes in `security.json`. The native
  manifest digest is `sha256:0aac7a9a437080171a3233e022eaada00c6c258a5fc40f79cdc143208c5d6f6d`.
  The original Actions artifact has seven days of retention.
- The [gate](../scripts/ci/dakota_security.py) checks the embedded image
  manifest and configuration, package locations, scanner versions and
  freshness of the database and advisory feeds. Replaying the original
  scan without dispositions blocks all eight. Removing any single original
  entry blocks its observation. Changing the Foundation pin blocks all eight.
  A fresh qualification, protected queue check and signed public rescan
  remain mandatory.
- Compare the [earlier review](gnome-critical-triage.md#recheck-the-evidence).
  The package versions, advisory metadata and aliases agree after excluding
  volatile risk rankings. Syft 1.44.0 and Grype 0.112.0 agree on the locations.
  The bytes below were independently hashed from the authenticated compressed
  and uncompressed vendor layers. The merged Finite catalog agrees on every
  location, layer and file hash. Git LFS moved to a different layer but its
  file is identical. The FFmpeg and Gum layer digests also matched.

| File | Layer index | SHA-256 |
| --- | ---: | --- |
| `/usr/bin/git-lfs` | 63 | `8a72fcb300b464ba4e67105666a418575c037844d6b8639efe8fff42489452eb` |
| `/usr/bin/gum` | 91 | `279fb12ba05ebfec7ef77707c3874800b42acdc4d62f83d854b780d91db5e034` |
| `/usr/lib/x86_64-linux-gnu/libavcodec.so.62.28.104` | 47 | `90f78ff3f05e089aa56f8c993fc9cb9373c5187b6a697fa7c77f474a2f285c52` |
| `/usr/lib/x86_64-linux-gnu/libavdevice.so.62.3.104` | 47 | `3f2fa99b50e9227c7fafb216cc5cd4719b54f08bce7abd32972a3bc5180e6e0a` |
| `/usr/lib/x86_64-linux-gnu/libavfilter.so.11.14.104` | 47 | `05accc898237748f2f22c93bc99fb45b027c4bbc8c6b176d2d7809524b270c28` |
| `/usr/lib/x86_64-linux-gnu/libavformat.so.62.12.104` | 47 | `1500aac80981ae0a329543f0370d772105c0356156f754391406a792d2d9f348` |
| `/usr/lib/x86_64-linux-gnu/libavutil.so.60.26.104` | 47 | `c1e6c7bd937de3dd47da0887a7640e540886542f4f6f14f143ccd171173025c3` |
| `/usr/lib/x86_64-linux-gnu/libswresample.so.6.3.104` | 47 | `f2fdbad352308dd06744b5a0e93f0bddaff854e1230ebdcc03a7cc6f2204bebc` |

## Assess the four advisories

### Gum and Git LFS

The [build and package review](gnome-critical-triage.md#http2-applicability-on-22-december-2026)
applies to the identical executables above.

- Two Gum observations concern GO-2026-6604 and its alias. These apply only
  to Windows. The executable was built for Linux amd64.
- Three Gum observations concern GO-2026-6612. The build dependency graph
  and function table omit all three affected HTTP packages.
- One Git LFS observation concerns GO-2026-6612. This executable uses
  client wrappers on Go 1.27.4, which includes the standard library fix.
  The affected server implementation requires the absent `http2legacy` tag.
  The source and binary checks support the conclusion that the server path
  does not execute in this build.

### FFmpeg 8.1.4 on Dakota stable-20261222

Both fixes are present in the pinned source. The [Dakota release inventory](https://github.com/projectbluefin/dakota/releases/download/stable-20261222/dakota.spdx.json)
identifies FFmpeg 8.1.4 from `freedesktop-sdk.bst:components/ffmpeg.bst`.
Its SHA-256 matched [GitHub asset metadata](https://api.github.com/repos/projectbluefin/dakota/releases/assets/923684049)
at `25960063995607a91a6fa5fa6e49d2825c1383698b9db5c7624d48c3b1e6cadb`.

[Dakota’s signed commit](https://github.com/projectbluefin/dakota/blob/547143f4a4e879af09ececf0173f1108dccd76fa/elements/freedesktop-sdk.bst#L3-L11)
pins SDK 26.08.6. Its [component](https://gitlab.com/freedesktop-sdk/freedesktop-sdk/-/blob/c5c56bafc5ffd18a979e91622533d0b6bc1b9406/elements/components/ffmpeg.bst#L7-8)
includes the [source pin](https://gitlab.com/freedesktop-sdk/freedesktop-sdk/-/blob/c5c56bafc5ffd18a979e91622533d0b6bc1b9406/elements/include/ffmpeg.yml#L155-161).
GitHub verified the [signed n8.1.4 tag](https://api.github.com/repos/FFmpeg/FFmpeg/git/tags/c76d21d928d5f6e10e3c7c896ce0c29681baacff)
targeting that exact commit, `b591b1fc0f69af869a2462963b96ef8aeeb456b6`.
[Dakota’s only FFmpeg patch](https://github.com/projectbluefin/dakota/blob/547143f4a4e879af09ececf0173f1108dccd76fa/patches/freedesktop-sdk-dakota/0002-ffmpeg-enable-all-native-codecs.patch)
changes the description and codec flags.

| Advisory | Mainline fix | Backport | Identical Git blob at backport and release |
| --- | --- | --- | --- |
| [CVE-2026-135736](https://www.cve.org/CVERecord?id=CVE-2026-135736) | [24ad423](https://github.com/FFmpeg/FFmpeg/commit/24ad423d908cd595c983b6c503ddb0ee94901ba2) | [a4024c9](https://github.com/FFmpeg/FFmpeg/commit/a4024c9db1a0100bdcdd8e403a24397ec1575859) | [`6dd08dd10f80ec1c8b5f2664d42aeee2e585c89e`](https://github.com/FFmpeg/FFmpeg/blob/b591b1fc0f69af869a2462963b96ef8aeeb456b6/libavfilter/vf_deband.c) |
| [CVE-2026-135743](https://www.cve.org/CVERecord?id=CVE-2026-135743) | [3dd257f](https://github.com/FFmpeg/FFmpeg/commit/3dd257f99b5cdc1bf38e1cadff1e34ec559c7b7c) | [572719f](https://github.com/FFmpeg/FFmpeg/commit/572719fc3d06f5c0259765cffff08b8f5fedfec9) | [`e00405995c17bbcc5fd9b6f3cf3782a82a844fc4`](https://github.com/FFmpeg/FFmpeg/blob/b591b1fc0f69af869a2462963b96ef8aeeb456b6/libavfilter/af_dynaudnorm.c) |

The added and removed lines match each advisory’s mainline fix. Recheck with
GitHub’s read-only API under `repos/FFmpeg/FFmpeg`. Resolve `git/ref/tags/n8.1.4`
through `git/tags/{object.sha}` and check `verification.verified` and `object.sha`.
For each backport, `compare/{backport}...{release}` should return that backport
as `merge_base_commit.sha`. Compare each `files[].sha` from `commits/{backport}`
with `sha` from `contents/{filename}?ref={release}`. Matching blobs show the
patched files survived unchanged.

This supports two version-only overmatches. The SDK commit signature was
unavailable. No independent rebuild or binary attestation tied the installed
library to those sources. Keep the findings visible.
