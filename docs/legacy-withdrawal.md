# Inventory legacy release media

Run the [withdrawal inventory](../scripts/ci/legacy_withdrawal.py) from a
trusted Finite checkout using GitHub CLI with read access to repository
releases and both organization packages.

```sh
python3 scripts/ci/legacy_withdrawal.py > finite-withdrawal-inventory.json
```

The command uses GitHub GET requests only. It always reports a hold. Exit
code 1 means the inventory was collected. Exit code 2 means a gap or
validation error requires investigation. An inaccessible package, an empty
draft and an absent tag do not establish withdrawal. Keep snapshots private
because they can include unpublished release metadata.

## Check the inventory

- Identify releases by numeric ID **and** exact tag. Separate drafts, early
  version tags and historical channel layouts from paired Vintage releases
  and GNOME pilots. Preserve the release GitHub marks Latest. Protect every
  other unclassified tag, including canonical releases and release candidates.
- Check the shared `finite` package and the separate `finite-gnome` pilot
  package. `tagToVersionId` covers every listed tag. The version rows show
  all aliases on each digest, including unrecognized tags. A package version
  can carry multiple tags. A change to that version can affect all of them.
- Hold any version sharing a protected reference. This includes canonical
  `stable`, candidate and version tags, pinned base and update digests,
  release decision references, signatures, attestations and untagged
  manifests. A checked-in decision is a reference to investigate and grants
  no authority. Inspect OCI referrers, manifest dependencies and deployments
  separately. The package listing cannot enumerate those relationships.
- If GitHub refuses package reads, ask a package administrator with read
  access to run the inventory. Require complete, unambiguous pagination.
  A public pull or a tags-only view cannot establish package version IDs.
- Review legacy Native Actions artifacts independently using the
  [published ISO receipt](native-stable-promotion.md#download-the-published-stable-iso).
  GitHub releases and registry versions do not account for Actions downloads.

## Keep withdrawal on hold

Require independent evidence before requesting any action.

1. Authenticate the immutable Finite release candidate. Verify the successful
   protected public inspection and its inventory for the exact RC release
   ID, ISO and signed manifest. Check for a subsequent withdrawal.
2. Verify the immutable stable release has the same attested ISO, manifest
   and qualification. Check GitHub Latest by ID and tag and independently
   authenticate the public `ghcr.io/closure-labs/finite:stable` digest.
3. Require a fresh successful scheduled inventory on protected main that
   started after publication. Verify the exact run, attempt, job and upload
   steps, then authenticate the artifact and bind its contents to that same
   stable release and digest. A dispatch or a historical pilot scan cannot
   establish replacement coverage.
4. Recheck all release and registry references immediately before requesting
   a separate administrator review. Resolve every ambiguity and preserve
   evidence needed to authenticate historical downloads and rollback images.

The inventory never certifies these conditions. It contains no approval,
execution or deletion mode.
