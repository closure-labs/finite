# Security

[Report a vulnerability privately](https://github.com/closure-labs/finite/security/advisories/new).
Include the booted image reference and digest, reproduction steps and impact.
Omit credentials, recovery keys, personal data and unredacted system logs.

## Identify your image

Run `sudo bootc status`. Check the **booted** deployment. A staged update
may show a different digest. Keep the digest with your report because a tag
can move after installation.

| Booted image | Security updates and recovery |
| --- | --- |
| Finite GNOME pilot, `ghcr.io/closure-labs/finite-gnome@sha256:…` | The [signed origin](docs/dakota-physical-pilot.md#verify-the-gnome-origin) pins a digest. Ordinary `bootc upgrade` stays on that digest. A new pilot requires a [clean ISO installation](docs/gnome-transition.md). Include the pilot tag in reports. |
| Vintage, `finite-vintage` or `finite-vintage-dev` in `ghcr.io/closure-labs/finite` | Fresh production builds have ended. Only a retained candidate can advance these tags. See [Vintage recovery](docs/installation.md#update-your-system). |
| Native, `finite-native` or `finite-native-dev` in `ghcr.io/closure-labs/finite` | These tags receive no new image fixes. Keep [recovery media](docs/installation.md#existing-native-installations) available. |

The `finite` and `latest` tags in the legacy package refer to Vintage.
`finite-dev` refers to Vintage Dev. Moving from any legacy channel to Finite
GNOME requires a [clean ISO installation](docs/gnome-transition.md).
Never use `bootc switch` for that transition.

## What the audits cover

The [GNOME inventory](docs/gnome-inventory.md) covers the signed pilot
origin recorded in its receipt. Compare its digest with the running system
before applying a finding to your machine. Separate [Home Manager
evidence](docs/gnome-closure-verification.md) covers the two qualification
VMs. Local customizations can change the packages on your system.

Daily audits of the four legacy channels check their published digests.
The [legacy decision workflow](docs/security-review.md) only proposes
revocation of existing acceptances. Each requires Super Admin review.
[Signature verification and boot qualification](docs/ci-and-releases.md#image-vulnerability-gate)
remain separate publication requirements.

Neither a successful scan nor a review installs a patch. Finite is a personal
desktop project. Response and patch timing depend on maintainer availability.
