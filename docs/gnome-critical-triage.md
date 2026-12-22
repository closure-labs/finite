# Critical findings in the 21 December 2026 GNOME inventory

**Eight scanner matches map to four advisories.** The HTTP/2 review found
no affected server path in Gum or Git LFS. Two FFmpeg fixes are present in
the pinned source. The fourth advisory only affects Windows. This review
covers the signed Linux origin for [pilot 50771938360, attempt 1](https://github.com/closure-labs/finite/releases/tag/finite-gnome-pilot-50771938360-1).
It grants no exception or release approval.

| Advisory and alias | Origin component | Matches | Assessment |
| --- | --- | ---: | --- |
| [GO-2026-6612](https://vuln.go.dev/ID/GO-2026-6612.json) / CVE-2026-78663 | Gum 2.0.2, Go 1.27.1 and x/net 0.40.0 | 3 | Affected versions. Grype counts the standard library under both IDs and x/net once. The command omits the affected HTTP packages. |
| GO-2026-6612 / CVE-2026-78663 | Git LFS 3.8.1, x/net 0.57.0 | 1 | Affected module version. Go 1.27.4 already contains the standard library fix. The client uses the patched standard library through wrappers. |
| [GO-2026-6604](https://vuln.go.dev/ID/GO-2026-6604.json) / CVE-2026-56857 | Gum, Go 1.27.1 | 2 | Both IDs refer to a Windows-only issue. Gum's recorded build target is Linux amd64. |
| [CVE-2026-135736](https://www.cve.org/CVERecord?id=CVE-2026-135736) | FFmpeg 8.1.4 | 1 | Version match. The SDK source includes [backport a4024c9](https://github.com/FFmpeg/FFmpeg/commit/a4024c9db1a0100bdcdd8e403a24397ec1575859). |
| [CVE-2026-135743](https://www.cve.org/CVERecord?id=CVE-2026-135743) | FFmpeg 8.1.4 | 1 | Version match. The SDK source includes [backport 572719f](https://github.com/FFmpeg/FFmpeg/commit/572719fc3d06f5c0259765cffff08b8f5fedfec9). |

## HTTP/2 applicability on 22 December 2026

**No affected HTTP/2 server path was identified in either executable.**
The [Go advisory](https://vuln.go.dev/ID/GO-2026-6612.json) describes
server-side resource exhaustion. The four observations remain in the
inventory. This assessment applies only to the two Linux amd64 files
[identified below](#recheck-the-evidence).

### Gum 2.0.2

The [release source](https://github.com/charmbracelet/gum/blob/879f048103adf0214b85943b52d8d65b08d772c5/go.mod#L53)
declares x/net indirectly. The Go 1.27.1 dependency list contained 275
packages. The [formatting code](https://github.com/charmbracelet/gum/blob/879f048103adf0214b85943b52d8d65b08d772c5/format/formats.go#L9)
uses Glamour and its HTML sanitizer. Only `golang.org/x/net/html` and
`golang.org/x/net/html/atom` came from x/net. The list contained none of
the three advisory packages, `net/http`, `net/http/internal/http2` or
`golang.org/x/net/http2`. The executable's Go function table corroborated
the HTML dependencies and showed no entries from those three HTTP packages.
The source check reported affected modules with no affected package or
function in the command. This explains all three Gum observations.

### Git LFS 3.8.1

The Go 1.27.4 dependency list contained 323 packages. Only
[the Git LFS HTTP client](https://github.com/git-lfs/git-lfs/blob/a662a6dbfedf706cfa9fc7a5b7bcc7ba2e2c8a65/lfshttp/client.go#L411-L425)
imported `golang.org/x/net/http2` directly. The source check reported two
client transport entries and one shared frame-handling entry. None
established use of the affected server implementation.

The [SDK](https://gitlab.com/freedesktop-sdk/freedesktop-sdk/-/blob/c5c56bafc5ffd18a979e91622533d0b6bc1b9406/elements/components/git-lfs.bst#L154)
pins the x/net 0.57.0 module ZIP with SHA-256
`f8d652c629374b43846ef4f2efd419e8d1c81779eb728306d09f0de1cc1bab80`.
The verified source [excludes the old server](https://github.com/golang/net/blob/b8f09f6f062ceb4531b7af4bd17a5c8fe9c4b2b5/http2/server.go#L5)
on Go 1.27 unless the build sets `http2legacy`. The published binary records
no such tag. The matching build selected the
[server wrapper](https://github.com/golang/net/blob/b8f09f6f062ceb4531b7af4bd17a5c8fe9c4b2b5/http2/server_wrap.go#L5-L7)
and [client wrapper](https://github.com/golang/net/blob/b8f09f6f062ceb4531b7af4bd17a5c8fe9c4b2b5/http2/transport_wrap.go#L5-L7).
The executable's function table also records code from `transport_wrap.go`.
This configuration delegates to Go 1.27.4, which includes the standard
library fix from 1.27.2.

### Evidence and limits

1. Verify the [origin inventory](gnome-inventory.md) and authenticated
   pilot receipt. Match the Syft file layer IDs to the image configuration
   and the corresponding compressed layers in the signed manifest. The
   zero-based indices were 91 for Gum and 67 for Git LFS. Both compressed
   digests and both uncompressed layer hashes matched. The two file hashes
   matched Syft and SPDX. Neither executable was run.
2. Read the build settings with `go version -m`. At the linked source
   revisions use the corresponding Go release on Linux amd64 v1, with
   `CGO_ENABLED=0` for Gum and `CGO_ENABLED=1` for Git LFS. Compare
   `go list -deps -mod=readonly -buildvcs=false -json .` with the embedded
   module list. Every external module name and version matched, 44 for Gum
   and 28 for Git LFS. The Git LFS binary lacks module checksums.
3. Run [govulncheck v1.9.0](https://pkg.go.dev/golang.org/x/vuln/cmd/govulncheck@v1.9.0)
   in source mode from each command root against a local database containing
   only GO-2026-6612. Use the same build settings and command roots as in
   step 2 with `govulncheck -db "file://$db" -mode=source -scan=symbol .`.
   The advisory JSON used here had SHA-256
   `76c44a4cbdbc463286fb968abd288a26025b8576fe2aed3dcda542fde9518452`.
   Both binaries are stripped. The checker's
   [binary fallback](https://github.com/golang/vuln/blob/v1.9.0/internal/vulncheck/binary.go#L107-L113)
   can report the advisory's symbols at module-level precision. Counting
   those rows would overstate the evidence. Go's `debug/gosym` package can
   read function metadata in `.gopclntab` for corroboration. Inlining can
   omit entries.

This was a static review. It did not reproduce the builds byte for byte or
observe runtime traffic. Recheck if the executable, dependencies, build
tags, provider or advisory change. Keep the upstream updates below as
maintenance work. No scanner filter or release authorization changes.

## Upstream maintenance

1. [Dakota packages a prebuilt Gum archive](https://github.com/projectbluefin/dakota/blob/41dbd36d4b2d25b8610a27ef43b17ccfe39ad21a/elements/bluefin/gum.bst#L6-L8).
   Its executable hash matches the [upstream release inventory](https://github.com/charmbracelet/gum/releases/download/v2.0.2/gum_2.0.2_Linux_x86_64.tar.gz.sbom.json).
   Seek a rebuilt archive with both a patched toolchain (at least Go 1.27.2
   on the 1.27 line) and golang.org/x/net 0.60.0 or later. Updating the
   host compiler leaves these embedded copies unchanged.
2. The [Freedesktop SDK recipe](https://gitlab.com/freedesktop-sdk/freedesktop-sdk/-/blob/c5c56bafc5ffd18a979e91622533d0b6bc1b9406/elements/components/git-lfs.bst#L154)
   builds Git LFS from source. Its embedded revision matches
   [v3.8.1](https://github.com/git-lfs/git-lfs/releases/tag/v3.8.1).
   Seek an SDK backport or release with x/net 0.60.0 or later.
   [Git LFS development](https://github.com/git-lfs/git-lfs/blob/70ab27b7190ed1ff46675cee08bcac90390f5072/go.mod#L25)
   has 0.63.0. The SDK still pins 0.57.0.
3. As of this review [Dakota stable-20261217](https://github.com/projectbluefin/dakota/releases/tag/stable-20261217)
   is the latest stable input and still ships both affected versions.
   When a signed stable replacement is available, verify the changed binaries
   and their embedded versions, qualify the new pilot with both Nix providers
   and repeat the origin inventory. Reassess any remaining matches against
   that exact digest.

## Why the FFmpeg assessment differs from the scanner

Grype used CPE version ranges and listed 9.1 as the fix. The
[Dakota SDK pin](https://github.com/projectbluefin/dakota/blob/41dbd36d4b2d25b8610a27ef43b17ccfe39ad21a/elements/freedesktop-sdk.bst#L3-L11)
selects the [8.1.4 source](https://gitlab.com/freedesktop-sdk/freedesktop-sdk/-/blob/c5c56bafc5ffd18a979e91622533d0b6bc1b9406/elements/include/ffmpeg.yml#L155-161)
at `b591b1fc`. It descends from both the
[first](https://github.com/FFmpeg/FFmpeg/compare/a4024c9db1a0100bdcdd8e403a24397ec1575859...b591b1fc0f69af869a2462963b96ef8aeeb456b6)
and [second](https://github.com/FFmpeg/FFmpeg/compare/572719fc3d06f5c0259765cffff08b8f5fedfec9...b591b1fc0f69af869a2462963b96ef8aeeb456b6)
backports. Dakota's codec configuration patch preserves this pin. This is
strong evidence for two version-only overmatches. The installed library
has not been independently rebuilt. The separate Foundation Nix payload
cannot establish the patch status of these system libraries.

## Recheck the evidence

The [scheduled run](https://github.com/closure-labs/finite/actions/runs/50884995003)
on main at [5d9282be](https://github.com/closure-labs/finite/commit/5d9282be8bc57610d3528b2b679f893da8c4ae40)
recorded 1,303 packages and 788 matches at 19:55 UTC, including 510 CPE-only
matches. Grype could not identify the distribution. The eight critical
package IDs, versions and advisory IDs agree with the earlier
[manual run](https://github.com/closure-labs/finite/actions/runs/50827244890),
which also checked the signed Dakota build inventory.

Use the [offline verifier](gnome-inventory.md) for both archives against
the authenticated pilot receipt. The following SHA-256 values identify
the reviewed inputs.

| Input | SHA-256 |
| --- | --- |
| Published GNOME origin | `bfd46d2eaa4035d83ae8e32a09d5fc06daef0a0d6757258342c6d0677010ceca` |
| `gnome-inventory-50884995003-1.zip` | `dad7674a0803452b91075eb117b46884172c253afcfa7f51af9b71ebde5429ad` |
| `gnome-vendor-50827244890-1.zip` | `bd13867fafecee5d09cec087d219ba1f50f63ca583f7205a041ed0dcc6819bff` |

Join critical matches to Syft packages by artifact ID. Check each executable's
path and layer against its Go build settings and embedded module versions.
Compare the Go database aliases before counting advisories. The origin
Syft and SPDX inventories agree on all three file digests below.

| Origin file | SHA-256 |
| --- | --- |
| `/usr/bin/gum` | `279fb12ba05ebfec7ef77707c3874800b42acdc4d62f83d854b780d91db5e034` |
| `/usr/bin/git-lfs` | `8a72fcb300b464ba4e67105666a418575c037844d6b8639efe8fff42489452eb` |
| `/usr/lib/x86_64-linux-gnu/libavfilter.so.11.14.104` | `05accc898237748f2f22c93bc99fb45b027c4bbc8c6b176d2d7809524b270c28` |
