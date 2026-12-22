# Native bootc runtime

Hosted Native builds and publication have ended. Use these instructions
only for local inspection of legacy inputs. For Finite GNOME, follow the
[clean installation guide](gnome-transition.md).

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

## Propose a Native runtime update

Start from a clean branch based on current `main`. Use Python 3.11 or later
and an authenticated GitHub CLI. The updater reads public release metadata
and edits the local pin. It needs no merge queue credential.

```sh
python3 scripts/ci/update-bootc-runtime.py
git diff -- sources/bootc-runtime.json
python3 tests/bluebuild/bootc-runtime.py
```

The updater checks the latest official stable release against the minimum
and current versions. It resolves the tag to a commit, checks that the commit
contains the required XBOOTLDR fix and verifies the archive's declared
version before recording its SHA-256. If no newer release qualifies, the pin
stays unchanged.

Review the tag, commit and checksum against the expected upstream release.
Changing a local runtime pin leaves the installed systems, published tags
and [previously qualified media](native-stable-promotion.md) unchanged.

## Related components

The [separately pinned OCI importer](../sources/native-bootc.json) verifies
image integrity. The [Native installer](../scripts/native-installer/README.md)
uses the runtime RPM to install with systemd-boot. Vintage uses a separate
OSTree Anaconda installer.

Keep [existing deployments](installation.md) on the same installation type.
Finite no longer supports converting an OSTree installation to Native.
Moving from either to Finite GNOME requires a [clean ISO installation](gnome-transition.md).
