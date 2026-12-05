# Roadmap

Finite builds on the Bluefin and Bluefin DX desktops. The next delivery work
focuses on bringing signed UKI and composefs updates to the native stable
channel, with a tested way back to a working system.

## Delivery priorities

- [Qualify the first native stable release](native-stable-promotion.md) against
  the exact signed image, with fresh install, update, rollback, and XPS checks.
- [Review new or worsened security findings](ci-maintainer-decisions.md) before
  distributing an affected image.
- [Keep personal settings portable](configuration.md) so app choices and custom
  modules carry across Foundation and OS updates.
- [Measure CI changes](reports.md#releases-and-measurements) on comparable hosted
  runs before adopting them.

## Hardware and recovery

Keep a working deployment available when changing channels. Record the image
digest, hardware model, firmware, and test date when you run the
[physical hardware checklist](workstation-qualification.md#physical-hardware-checklist).
Use the [Dell guide](dell-xps-9350.md) for XPS-specific display and camera checks.

## How to contribute

Start with the [development guide](development.md). Keep the change focused and
record how you verified it. Run image builds and VM qualification on hosted runners.
