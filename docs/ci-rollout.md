# Measured CI rollout

> Historical record: October 14 CI rollout plan. For current operations, use
> [CI and releases](ci-and-releases.md) and [security review](security-review.md).
> See [reports](reports.md) for dated evidence and related work.

The review branch has passed the 27-run cache experiment and all four diagnostic
Secure Boot qualifications. These receipts validate the installer and test code;
they cannot authorize production promotion or populate production reuse. The
protected pull request and merge queue must also pass `CI gate` at their own
revisions. The initial implementation, hosted fixes and measurements are recorded
in [CI optimization review](ci-optimization-review.md).

The October 14 rollout tested four channels, a distinct-successor ISO
roundtrip and a scoped Cachix writer/reader pilot. See the
[measured results](ci-rollout-results.md) for receipts. The
[v0.8 continuation](v0.8-release-plan.md) expanded ISO preservation beyond
the initial Next pilot.

## Initial main rollout

The [original setup](https://github.com/closure-labs/finite/blob/7a99806012da98e471b8c9ea4c4909d87b474c21/docs/ci-rollout.md#initial-main-rollout)
used the retired `finite-next` channel to test pristine ISO preservation.
Its channel selection and standalone ISO fallback are historical. For current
media, follow the [GNOME release path](ci-and-releases.md#finite-gnome-release-path)
or the [legacy installation guide](installation.md#how-the-installer-is-built).

The initial main run, [38626712683](https://github.com/closure-labs/finite/actions/runs/38626712683),
passed all four security/signing gates and seven of eight VM phases. Generic
rollback stopped at disk unlock because a kernel record split the word
`passphrase` in its serial prompt. Generic promotion was blocked; `finite-next`
and both developer channels passed their aggregates and were promoted. The
originating run failed overall, so even its preserved `finite-next` ISO is not a
trusted reuse producer. Do not relax that successful-origin requirement.

The follow-up recognized complete interleaved kernel records without changing
raw logs, key redaction or one-time submission. The test harness change
required a new successful producer before testing predecessor reuse.

## Warmed source cache measurement

The [three-repetition experiment](https://github.com/closure-labs/finite/blob/953d13fbe22b1507c19efd6a9558a9e4bcc373d4/docs/ci-rollout.md#warmed-source-cache-measurement)
selected no Actions cache for small jobs. The benchmark has been retired.
Use [workflow costs](../.github/workflows/workflow-costs.yml) to measure
current setup and job time.

## Predecessor ISO reuse on finite-next

The [completed pilot](https://github.com/closure-labs/finite/blob/7a99806012da98e471b8c9ea4c4909d87b474c21/docs/ci-rollout.md#predecessor-iso-reuse-on-finite-next)
used two distinct candidates. The second had to authenticate the first
candidate's original installer and pass upgrade and rollback tests. Testing
the same candidate twice cannot demonstrate an upgrade. Rebuilding an ISO
does not recover the original qualified bytes.

## Separate Cachix check writer pilot

The [patched runtime workflow](cachix-publication-policy.md#patched-nix-runtime)
runs independently. Leave the general check writer disabled unless repeating
the pilot. To enable the check writer for a pilot, run

```bash
gh variable set FINITE_CACHIX_WRITER --repo closure-labs/finite --body true
```

Publishing check outputs requires a successful trusted main `Build Finite` workflow-run event.
A manual cache-maintenance dispatch does not publish. Use the next already planned
successful build. A `reconcile=true` Build Finite dispatch is suitable only when
read-only reconciliation confirms no pending image profiles; otherwise it also
builds and publishes the pending profiles. A failed overall originating build
does not trigger this writer, even when its Nix checks passed.

Require the independent checkout/source SHA check, strict evaluated check/output
associations and a total of at most 128 paths and 1 MiB of NAR bytes. Keys
are resolved only by devenv’s built-in SecretSpec integration for the final
upload, after credential-free realization. The hosted upload step supplies
`FINITE_CACHIX_TOKEN` to the `env` provider; local proof uploads use the system
keyring. A minimal temporary environment exposes only validated store roots to
devenv’s uploader. Complete remote closure hashes must match before success. Exclude image stores, VM disks, personalized ISO media and keys.
On three subsequent matched reader runs, require actual substitutions from
`https://finite-os.cachix.org` and end-to-end measurements. Cache configuration
or a successful metadata query alone does not prove reader savings.

## Rollback and later stages

Disable a pilot independently for subsequent runs:

```bash
gh variable set FINITE_OPTIMIZED_CACHES --repo closure-labs/finite --body false
gh variable set FINITE_QUALIFIED_ISO_PRESERVATION --repo closure-labs/finite --body false
gh variable set FINITE_CACHIX_WRITER --repo closure-labs/finite --body false
```

Workflow environment values are snapshots, so existing jobs continue with their
original settings. Disabling preservation can leave a paired Vintage release
without its [required original ISOs](installation.md#how-the-installer-is-built). Turning
off the check writer stops future check uploads while public substituter reads
remain. Turning off optimized caches restores the bounded full-store baseline.

Keep the pinned certificate, earlier eligibility checks and mandatory parallel
qualification gates. Broader ISO selection, exact qualification reuse, inventory
reuse and Grype transport caching each need separate measured main evidence.
Security audits continue to refresh their database and policy even when immutable
inventory is reused.
