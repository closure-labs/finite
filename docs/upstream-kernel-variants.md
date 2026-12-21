# Vintage kernel and module policy

For Finite GNOME, see the [Bluefin Dakota pilot](dakota-physical-pilot.md)
and [clean installation guide](gnome-transition.md). This policy covers the
two legacy Vintage builds. Maintainers [request builds on demand](ci-and-releases.md#build-and-validate).
Updates may pause between builds.

| Vintage channel | Recipe and profile | Upstream | Reassembled installer |
| --- | --- | --- | --- |
| `finite-vintage` | `finite` | Bluefin Classic | `finite.iso` |
| `finite-vintage-dev` | `finite-dev` | Bluefin DX | `finite-dev.iso` |

Both profiles keep the signed, digest-pinned upstream kernel and its matching
modules. Foundation metadata uses `bluefin` or `bluefin-dx`. Upgrade tests can
install a signed predecessor with its historical label and must verify the
expected profile after upgrade. Next channels are retired. Their published
releases remain historical artifacts.

## Preserve the upstream OS

Finite no longer directly removes ZFS, virtual-camera or other inherited kernel modules, replaces the Bluefin kernel, or prunes its module tree. The upstream kernel and module package inventory and file contents are captured before Finite additions and verified afterward. Only the generated initramfs is rebuilt for Finite's installer and encrypted-root boot requirements; module payload preservation and existing initramfs content checks remain required.

The user's explicit policy trusts the inherited Bluefin ZFS modules as part of the authenticated upstream baseline. Native scans still retain ZFS and other advisory observations, refresh the vulnerability database and evaluate the current policy. This does not hide scanner results or create a general exception for unrelated downstream changes.

Finite retains its installer, Secure Boot and encrypted-root setup, Home Manager and profile personalization, Determinate Nix persistence, SELinux integration, first-login/application migration, authentication additions and branding. Authselect retains the upstream profile and enabled features while adding supported Finite authentication features. The separate Fedora replacement-kernel/IPU7 guarantee and its updater are retired.

## Validation

[Vintage promotion](ci-and-releases.md#build-and-validate) requires a passing
security scan, signature and hosted boot qualification for the exact image
digest. Test a fresh install and the desktop, plus upgrade and rollback when
a predecessor exists. Earlier replacement-kernel images cannot supply that
evidence. Kernel and module checks verify unchanged payloads. They do not test
a running ZFS pool.

The [reuse timing experiments](reuse-timing-experiments.md) measured these
checks. Their diagnostic results grant no publication approval.
