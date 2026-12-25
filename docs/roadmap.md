# Roadmap

Finite GNOME targets a fresh installation from the verified stable ISO. The
[release procedure](finite-delivery.md)
requires both Nix providers, an approved qualification revision and a signed
origin before ISO publication. The first public RC audit triggers promotion
automatically. Stable activation requires its own public audit.

## Delivery priorities

- Verify the exact installed desktop, including Home Manager, sandboxing
  and user tools, during [qualification](../.github/workflows/dakota-pilot.yml).
  Report UKI and Type 1 results separately.
- Compare [installed packages](gnome-closure-verification.md) with the
  [origin and upstream inventories](gnome-inventory.md). A successful scan
  measures coverage and can still report vulnerabilities.
- [Record optional hardware checks](dakota-physical-pilot.md#record-the-result)
  against the tested release. Include firmware, Secure Boot, unlock methods,
  networking, display, camera, suspend and recovery.
- Retire Vintage and Native automation without repointing their tags or
  removing verification of published products. Preserve GNOME's shared
  installer, signature and recovery checks.

## How to contribute

Start with the [development guide](development.md). Keep the change focused and
record how you verified it. Run image builds and VM qualification on hosted runners.
