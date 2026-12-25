# Finite upstream checks

[The organization monitor](https://github.com/closure-labs/.github) decides
when to run these checks. The worker runs on a clean checkout of Finite's
default branch. It has read access to GitHub metadata. Only the separate
publisher can create a branch or a draft pull request.

From the repository root, run `python3 .github/upstream/prepare.py observe`
for the daily Dakota UKI report. Set `WATCH_WEEKLY=1` for the weekly legacy
Nix report as well. Both call the existing observers. The Dakota report is
source evidence only. Secure Boot, ESP layout, PCR 11 and disk unlock still
require installed guest qualification.

For a candidate, replace `observe` with a single ID below. The worker tests a
temporary copy of tracked files. It copies the listed changes back only after
the recipe passes. An unchanged checkout means the workaround is still
needed or has already been retired. A failed lookup, missing tool, changed
source layout or failed test stops the run. Inspect the runner log and the
diff before reviewing the draft. No recipe merges a change or deletes a
shared patch.

## Nix transfer recovery

All three IDs use read-only GitHub access, Python 3.11+, Nix with flakes,
Git, Bash and jq. Community and Determinate do not have to ship the fix
together. The built-in fixture requires an exact completed-length retry
and rejects ambiguous or malformed 416 responses. Each stock runtime
also exercises the isolated signed NAR cache with unsigned, wrong-key and
corrupt content controls. A successful issue or PR check alone cannot
create a diff.

* `finite-nix-legacy` calls the existing [legacy watcher](../../docs/native-nix-resume-backport.md).
  It requires a later stable release, source and cached binary proof, then
  additionally checks rejected-import cleanup. Only the existing source
  updater can write `sources/determinate-nix.json`. It requires the exact
  proven installer version and refreshes the installer and SELinux pins.
* `finite-nix-community` accepts either NixOS/nix#16722 or #17084 merged.
  It checks the latest numeric release tag, the pinned source and the
  original x86-64 runtime from a trusted cache. It updates the community
  pin, build and packaging test together.
* `finite-nix-determinate` requires a stable nix-src release newer than
  the closure of DeterminateSystems/nix-src#750, a matching installer,
  companion and cached runtime. It pins Dakota's flake by commit and
  verifies the NAR hash. The legacy build can keep its original shared
  input, source hashes and transfer patch.

The Dakota IDs retire only the transfer patch. The `nativeBackport.transfer`
field becomes `upstream`. The payload receipt records the retained namespace
patch and the unchanged transfer source digest. Rebuilding still enforces
the namespace, import-lock, BLAKE3 and KVM controls. The exact runtime must
pass `scripts/dakota/check-provider-runtime.sh`, including import cleanup.
A changed patch context or an unrelated globals.cc change needs manual
review. Keep the source build until every remaining control has an upstream
replacement. Run the full image, installer, signed NAR, Secure Boot and UKI
jobs before merging.

## Hardware checks

Hardware recipes require the matched `WATCH_RECORD` JSON from the scheduler.
The publisher rechecks upstream status before writing anything.

* `finite-camera` requires accepted Patchwork change 29065. With Podman,
  it probes the current Dakota image by digest. The stock library must
  differ from the old one, export the pending-request fix, pass SONAME,
  dependency and relocation checks, and report a compatible version.
  The draft replaces the build with extraction from the verified base and
  clears the WirePlumber override. It retains the module, signing and
  enrollment guards. Require repeated capture, reopen and suspend/resume
  on the XPS 9350 before merging. Review the standalone library cache
  workflow separately once its last consumer has gone.
* `finite-tpm` requires QEMU issue 4581 closed. It provisions the pinned
  QEMU and OVMF via Nix and uses swtpm, Python with PyYAML, and KVM or TCG.
  Five fresh unfiltered boots must reach firmware boot selection, issue a
  PCR extension and exercise io_uring. A runner denying io_uring cannot
  provide this proof. The draft keeps launcher and measured boot tests.
  Require the stock and UKI installation suites, including encrypted
  unlock, PCR 11 and recovery, before merging.

## Cutover and rollback

Before the first scheduled run, reconcile the repository's live Actions
allowlist with `automation/github/repository-security.json`. The only new
entry is `closure-labs/.github/.github/workflows/upstream-worker.yml@*`.
The caller and the control checkout must use the same full commit SHA.
Keep verified-publisher bypass disabled.

Keep both local schedules during seven consecutive days of shadow runs.
Compare the Dakota issue, build and installer observations every day and
compare the legacy conditions and release version on at least one weekly
run. Record links to matching runs and resolve any failure or discrepancy
before switching. Confirm that a shadow candidate produces no write.

From a checkout of `closure-labs/.github`, run
`python3 watch/cutover.py ../finite` against the sibling Finite checkout.
Review the resulting diff. Leave the separate `upstream-health.yml`
freshness check scheduled. Remove only `on.schedule` from
`.github/workflows/dakota-uki-watch.yml` and
`.github/workflows/update-determinate-nix.yml`. Keep manual dispatch and
read-only permissions. Verify that the trigger assertion in
`tests/ci/native-backport-watch.py` expects only `workflow_dispatch`. Then
update the cadence descriptions in `docs/ci-and-releases.md` and
`docs/native-nix-resume-backport.md`. Run the following tests and dispatch
both manual observers before enabling the organization publisher for Finite.

```sh
python3 -B tests/ci/upstream-retirement.py
python3 -B tests/ci/native-backport-watch.py
python3 -B tests/ci/dakota-uki-watch.py
```

To roll back, suspend publication for Finite and revert the cutover change.
The original daily and weekly observers can run without the publisher.
