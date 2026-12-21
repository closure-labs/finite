# Native bootc runtime

`sources/bootc-runtime.json` pins the upstream runtime shared by both Native
recipes and the Native installer. The official release replaced
the temporary snapshot of [upstream PR #2573](https://github.com/bootc-dev/bootc/pull/2573),
which adds VFAT XBOOTLDR support. Finite GNOME does not consume this RPM.

`scripts/bluebuild/stage.sh` stages a native Fedora bootc RPM before image
construction. The builder verifies the source archive checksum, uses Cargo's
locked dependencies, compiles with one job, and caps its container at 2 GiB.
`install-native-bootc.sh` checks the staged payload, applies the RPM with local
dependency checks, and records executable hashes before initramfs generation.
The installer must run this same runtime before invoking native installation;
updating only the installed image cannot fix an older installer binary.

For isolated local builds:

```sh
python3 scripts/bluebuild/stage-bootc-runtime.py --engine podman \
  --output artifacts/bootc-runtime-build/packages
```

`FINITE_PODMAN_ROOT` and `FINITE_PODMAN_RUNROOT` optionally select separate
Podman storage. Reuse requires matching source, build inputs and RPM bytes.
Use a fresh output directory after changing the pin or builder. The RPM's low
release number allows a later official distro RPM to supersede it.

Native runtime updates are manual. To check for a newer release, run
`gh workflow run update-bootc-runtime.yml --ref main` in `closure-labs/finite`.
The workflow proposes a newer official release at or above the minimum in
the pin, including later minor releases. It rejects drafts and prereleases,
resolves the tag's commit, verifies that the required fix is an ancestor, and
checks the source archive's declared version before recording its checksum.
The resulting PR uses an official version tag and normal protected checks.
The recorded commit and archive checksum still identify the reviewed bytes.
Run `python3 scripts/ci/update-bootc-runtime.py` to perform the same selection
locally. The pin stays unchanged if no newer qualifying release is available.

The [separately pinned OCI importer](../sources/native-bootc.json) verifies
image integrity. The [Native installer](../scripts/native-installer/README.md)
uses the runtime RPM to install with systemd-boot. Vintage uses a separate
OSTree Anaconda installer.

Keep [existing deployments](installation.md) on the same installation type.
Finite no longer supports converting an OSTree installation to Native.
Moving from either to Finite GNOME requires a [clean ISO installation](gnome-transition.md).
