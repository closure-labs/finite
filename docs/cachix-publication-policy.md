# Finite binary cache policy

The public substituter is `https://finite-os.cachix.org`. The shared setup
action applies its pinned public key to every Nix CI job. Five workflows use the
same upload credential with separate sets of allowed outputs.

## Build signatures

Some paths served by `finite-os`, including the locked `vic/import-tree`
source and Packer 1.15.3, carry only a `nix-community.cachix.org-1` signature.
The shared [build policy](../lib/project-policy.nix), [flake](../flake.nix)
and [Dakota provisioning kit](../files/dakota/common/usr/lib/finite/dakota-nix/host.conf)
pin that public key. This trusts the signer for **any store path** from
a configured substituter in CI, on newly provisioned Dakota installations
and for local builds that accept the flake configuration. The cache URLs
stay the same. Existing installations keep their original configuration.

Compare the key published by [nix-community](https://cachix.org/api/v1/cache/nix-community)
with the one advertised by [finite-os](https://cachix.org/api/v1/cache/finite-os)
when reviewing a rotation. Keep key changes explicit. The patched runtime
verification below still requires Finite's own signature on both outputs.

## Patched Nix runtime

[Cache patched Nix runtimes](../.github/workflows/runtime-cache.yml) runs on
canonical `main` pushes touching runtime pins, patches, locked inputs,
build definitions or workflow. Use **Run workflow** on `main` to retry after
a failure or eviction. No path or revision input is accepted. The runtime
writer works independently of the default-off `FINITE_CACHIX_WRITER` switch.
Disable this workflow in Actions to suspend runtime uploads.

Separate matrix jobs seed the patched Determinate and community Nix CLIs.
Each provider selects its own pinned build and matching `libnixstore` from
`scripts/dakota/provisioning-payload.nix`. The normal image and the Dakota ISO
share the Determinate derivation. The upstream installers remain unmodified.

Only the selected CLI is a publication root. Its recursive closure must
include its evaluated store library and fit within **512 paths and 1 GiB
of uncompressed NAR bytes per provider**. The writer excludes installers,
the proprietary companion, provisioning payloads and disk images as roots.

1. The writer verifies the checkout SHA and builds both outputs without
   credentials. It checks the resulting derivations and paths and hashes a
   receipt binding the provider, revision, target cache and complete closure
   metadata. Each matrix job emits its own digest and build time. The
   community job runs the HTTP 416 and signed NAR checks before upload.
2. Anonymous NAR metadata checks count hits and reject conflicting hashes,
   sizes or references. Both patched outputs must be on `finite-os`. An exact
   match on `cache.nixos.org` also counts for dependencies. A complete match
   skips the upload. A miss first prepares the pinned devenv and Cachix CLIs
   without credentials. Publishing requires the repository secret
   `CACHIX_AUTH_TOKEN` with write access to `finite-os`. Only the upload
   step maps it to `FINITE_CACHIX_TOKEN` for devenv's SecretSpec provider.
   The step rechecks identities, the receipt and anonymous cache inventory
   before upload. If the uploader exits successfully but both initial reads
   still show missing paths, the writer retries the same CLI root once.
   A failed read never authorizes another upload. A missing token, conflicting
   metadata or incomplete final inventory fails the job. No secret values are logged.
3. A fresh runner for each provider checks that both paths are absent
   and requests the same outputs with signature checks enabled and all
   builds disabled. The receipt must match. The reader runs `nix store verify`
   on both outputs with only the pinned `finite-os` signing key trusted.

The Actions summaries report hits, compressed NAR bytes for newly available
paths, realization time and clean substitution time. The avoided build time
counts only the CLI and library when Nix reported local build timing and CPU
usage. A warm writer has no fresh compilation measurement. Neither the size
nor the time is an estimate of total CI savings.

## Host bootc importer

[Cache the Finite bootc importer](../.github/workflows/bootc-cache.yml)
runs on protected `main` when the importer pins, build or cache code change.
For a retry or eviction, use **Run workflow** on `main`. The workflow takes
no path or revision inputs. It selects the same `native-bootc` output from
`lib/ci-tools.nix` as qualification. The only upload root is the host
importer, with at most 512 paths and 1 GiB of uncompressed NAR data in
its closure. The vendor bootc, media and qualification evidence stay
outside this cache.

The writer runs the qualification binary check before loading credentials.
On a confirmed miss the upload step rechecks the binary hash, derivation,
revision, lock and full closure receipt. Only that step receives the
existing Cachix credential. A fresh runner with builds disabled must
substitute the exact output, match the receipt and verify the Finite
signature before checking the importer. The job summaries report
realization and substitution times separately.

Qualification can still build locally on a miss. Every candidate checks
the importer against the publication lock and performs both OCI imports.

## Patched camera library

[Cache the Finite camera library](../.github/workflows/libcamera-cache.yml)
runs on protected `main` when the weekly lock, camera recipe, patch or
cache implementation changes. To retry or recover an eviction, run the
workflow on `main` without inputs. Qualification already requests the
[same Nix output](../scripts/dakota/xps9350-webcam/ci-libcamera.nix)
and can build it locally if the cache is empty.

The [earlier](https://github.com/closure-labs/finite/actions/runs/50684052416/job/156395957853)
and [cutover](https://github.com/closure-labs/finite/actions/runs/51543938176/job/159299550815)
builds used different nixpkgs revisions and derivations, but produced
identical patched library bytes at the same Nix output path. The workflow
looks up that path from the current lock. A hit must have a Finite
signature. A miss builds from source using upstream Nix dependencies.

Only a single regular `libcamera.so.0.8` with the reviewed SHA-256 and a
reference-free NAR of at most 64 MiB can be uploaded. The upload step
rechecks the current commit, derivation, output, file and NAR against
the preparation receipt. A fresh runner must obtain the same signed
output with builds disabled. The kernel module, keys and assembled
camera kit stay outside the cache. Each qualification still runs the
[ABI checks](../scripts/dakota/xps9350-webcam/ci-libcamera-check.sh)
against the authenticated Dakota base and signs its own module.

If a toolchain update changes the library bytes, the cache job stops
before upload. Compare fresh qualified builds and review the new
patched hash in [the writer](../scripts/ci/libcamera-cache.py) before
resuming uploads. The stock Dakota library has a different hash.

## Foundation Software Center

[Cache Foundation Software Center](../.github/workflows/xinux-cache.yml)
runs on canonical `main` pushes that change the pinned Foundation input,
its selection policy or the cache implementation. It requires the matching
Foundation release receipt. Its sole upload root is the Rust GUI inside
Foundation’s Xinux Software Center package. The small launcher wrapper
can vary with the personal Foundation command. The GUI can be shared across
those wrappers, saving the first login a Rust build on a cache hit.

This writer uses the existing `finite-os` credential only after a confirmed
miss and applies the same anonymous metadata and digest checks as the runtime
writer. The GUI closure is limited to **1,024 paths and 3 GiB** uncompressed.
A separate clean runner must substitute the exact GUI with builds disabled,
match the full closure receipt and verify the Finite signature. No new
substituter, signing key or credential in Foundation is required.
A cold cache can still result in a local build.

## Small CI check results

The optional check writer selects the current flake's named `checks` outputs.
It evaluates the allowlist from the checked-out source and locked inputs,
recording each check name, derivation and output path. Nix can reuse the exact
derivation result of a successful formatting, dependency-lock, workflow, home
evaluation or runtime-contract check.

The current check families are home, nix-lifecycle, bluebuild, vm-iso,
vm-firmware, dependency-updates, dependency-locks, workflows,
repository-security, formatting, home-configurations, flake-input-boundary,
payload-entry and cache-configuration. CI check source changes naturally change
their derivation and output identities. The writer excludes image payloads,
scanners, SecretSpec, interpreters and other tool roots. Read-only substitution
of toolchains remains available.

Before uploading, publication queries the recursive closure of the complete
selection. Every path and reference must be another evaluated current check
output. The union may contain at most **128 distinct store paths** and
**1 MiB of total uncompressed NAR bytes**, counting shared paths once. Per-root
limits alone are insufficient. Missing, duplicate, unreachable, unknown,
malformed or changed metadata fails closed, as do tool references even when
small. These bounds are constants shared by hosted and local publication.

Hosted maintenance retains its existing successful canonical-main workflow
admission and token mapping. Credential-free preparation builds the check
aggregate and verifies every named link against evaluated identities. Its
schema-2 manifest binds source revision, roots, NAR hashes, references, distinct
path count and union bytes. Push checks current identities and the complete
receipt again; the native uploader independently enforces the same policy
before starting devenv. Old tool-root manifests are rejected.

`nix run .#local-cache` retains its successful-check requirement and owned,
mode-0600 handoff. Its final native uploader validates current output identities
and the same union budget. Temporary devenv configuration contains only
validated store roots. No ambient store watcher or post-build upload hook is
introduced. Historical tool-preparation benchmarks remain credential-free
read-only diagnostics; their receipts cannot be used as publication manifests.

Tests use fake metadata and uploader boundaries. They do not access Cachix,
publish artifacts, or establish production boot/upgrade parity. Inventory and
deletion of existing cache contents remain separate and unresolved. This policy
does not change GitHub artifacts, GHCR, production signing or release gates.
