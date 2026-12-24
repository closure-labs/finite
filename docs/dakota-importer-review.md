# Review a changed Dakota bootc importer

When the [updater](../.github/workflows/update-bluefin.yml) detects a new
Secure Boot certificate or a different `/usr/bin/bootc`, it stops before
changing pins or requesting a PR token. The failed job summary shows the
signed image digest, source revision and both file hashes. A certificate
change requires a separate trust decision. The importer procedure below
cannot accept it.

## Inspect the candidate

1. Read the failed run on protected `main`. Match its source revision and
   digest with the signed Dakota resolution. The `dakota-pin-review-*`
   artifact contains only diagnostic metadata. If needed, run **Update
   Dakota upstream** on `main` with empty inputs to measure the files again.
2. Independently verify the stable image using the [signed resolver](ci-and-releases.md#finite-gnome-qualification).
   On a disposable host, copy that exact manifest with `skopeo copy
   --preserve-digests`, unpack the OCI layout with `umoci raw unpack --rootless`
   and hash the regular file `usr/bin/bootc` without following links. Check
   the extracted certificate against the current [Dakota pin](../sources/dakota.json).
   Stop if the digest or either measurement differs.
3. Compare the upstream source, build dependencies, patches and install
   targets with the pinned release. Verify the expected version from the
   source. Identical versions can produce different binaries. Resolve any
   unexplained change before selecting the new hash. Keep the independent
   [composefs verifier](../sources/native-composefs-verifier.json) pinned.

## Request a draft

After review, supply all three fields on a new dispatch to protected
`main`. Use the authenticated image digest including `sha256:`, the
64-character lowercase binary SHA-256, and the complete expected version
string such as `bootc 1.17.6`.

```bash
gh workflow run update-bluefin.yml --repo closure-labs/finite --ref main \
  -f scope=dakota \
  -f reviewed_image_digest="${image_digest:?}" \
  -f reviewed_bootc_sha256="${bootc_sha256:?}" \
  -f reviewed_bootc_version="${bootc_version:?}"
```

The updater repeats the signature and file checks. Only a matching importer
can run `--version` inside a read-only Podman container without networking,
host workspace mounts or added privileges. A mismatch stops the draft.
Inspect the previous rollback target and the changed verifier, kernel,
camera and boot inputs on the resulting PR. Require [full qualification,
human review and protected merge](dakota-physical-pilot.md#qualify-and-publish-an-image).
The dispatch grants no approval or publication authority.

Four-hour polls still verify Dakota stable. Only the daily batch and
manual dispatches can propose new pins. For 14 days a live review
artifact from a failed updater run suppresses repeated layer downloads for
the same candidate and pin files. A new candidate, changed inputs or a
fresh manual dispatch allows a new measurement. Existing open or closed
proposals still take precedence. If a dispatch was interrupted, inspect
the branch first and repeat the same verified inputs to resume a matching
push. Check the next [health result](../.github/workflows/upstream-health.yml)
after resolving the block.
