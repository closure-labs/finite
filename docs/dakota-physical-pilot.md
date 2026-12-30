# Finite installation and optional hardware checks

The Finite ISO includes **Determinate Nix, community Nix and Foundation**.
The first installed boot sets up the selected Nix provider and Foundation
tools offline. Each regular account gets an editable Home Manager flake.
**Connect to the internet at first desktop login** so Foundation can download
the packages for your desktop. The verified ISO is the only installation
media you need.

Use an x86-64-v3 UEFI machine with TPM 2.0, a blank disk and trusted
rescue media. For optional hardware tests, use a spare machine.
[Download and verify the image](#download-verify-and-install-dakota) before
booting it. Moving from a previous installer, Vintage or Native requires
[a clean installation from the ISO](gnome-transition.md). Back up the target
before starting. Changing bootc origins alone cannot install the payload.

## Qualify and publish an image

The [upstream workflow](ci-and-releases.md#bluefin-updates-and-recovery)
opens a draft for each new verified Dakota image. For manual changes, push
a branch named `fix/dakota-qualification/<topic>` in this repository and
open a draft PR against `main`. **Keep it out of the
merge queue until Qualify Finite succeeds on the exact PR head.**
Each new push cancels the previous qualification on that branch. Other
branches and manual validation on `main` run independently.

Changes to `sources/dakota.json` or `sources/foundation.json` must use this
branch prefix, including changes proposed by updaters. If a proposal uses
another branch, carry the full change onto a new qualification branch.
Ordinary PR checks run in parallel with qualification. For Decider-authored
drafts the [review workflow](../.github/workflows/dakota-ready.yml) checks
the successful push, receipts and proposed merge on trusted `main` before
marking the exact draft ready. Mark a hand-written draft ready yourself.

Wait for both providers to pass the installed ISO tests, including Home Manager
activation, the separate Foundation UKI trials, the upstream installer trial
and final packaging. Then obtain the required human
`/decider approve <full PR head SHA>` review and use the merge queue.
A publishable PR must include a [governed change](../scripts/ci/governed_tree.py)
and run the Nix and runtime contracts. Check that **Maintainer decision
authority** reports `Eligible human approval verified for governed changes.`
before queueing. A successful check that says no review was required cannot
authorize publication. Manual runs on `main` provide validation only.

Before setting up Nix, the [queue check](../scripts/ci/dakota_preflight.py)
compares the candidate’s qualification inputs with the assembled merge
group, including changes from earlier entries in the queue. It also
requires one successful qualification push on the exact branch and head.
If the VMs are still running, wait for packaging to finish and requeue the
same approved head. After the source checks, the final gate checks the
current attempt again, verifies the provider, security and packaging
receipts, and compares the ISO upload and assembled qualification inputs.
If inputs changed, evidence expired or the push is ambiguous,
push a fresh commit based on current `main` and repeat qualification and
review. The publisher independently verifies the full ISO bytes.

Opening a draft on a different qualification branch leaves a merged
candidate eligible. Before merging changes to
[qualification inputs](../scripts/ci/dakota_release_candidate.py#L36-L48),
finish stable activation for any candidate you still intend to publish.
Even a retry checks those inputs against the reviewed head, the publisher
checkout and current protected `main`. Unrelated merges can proceed.

The qualification workflow retains the ISO and evidence for seven days
from each upload. Allow time for the public audits and stable publication
before the earliest required artifact expires. Both the ISO and security
archive come from preparation. Expired evidence requires fresh qualification.
After merge, [automatic delivery](finite-delivery.md) signs the candidate.
The installer metadata archive excludes the ISO. The publisher verifies
the separate raw ISO against the prepared byte count and SHA-256 before
publishing its numbered parts. A read-only job verifies every public part
and scans the signed image. For the first release, that RC audit triggers
stable publication automatically. A separate audit of stable must pass
before activation. See [recovery instructions](finite-delivery.md#recover-without-changing-the-candidate)
if delivery stops.

If an installer must be withdrawn, request `operation=propose` with the exact
public `release_tag`. This opens a withdrawal PR or reopens the original
unmerged bot PR, including an earlier pilot's hardware PR. Review the exact
tag and ISO digest. An eligible Super Admin must submit the single-line
`/decider revoke-iso <full PR head SHA>` as a **Comment** review. Merging the
approved proposal withdraws that release and preserves the Git tag. To retry
an interrupted withdrawal, use `operation=revoke` with the merged
`pull_request` number.

Preparation retains [three temporary input archives](ci-and-releases.md#failed-job-qualification-retries)
for three days. One receipt identifies the raw ISO, both OCI archives and
the embedded Nix payload. Stock guests install from the ISO alone and use
both reconstructed and verified deployments for update tests. The Foundation
UKI jobs download just the payload and receipt. Packaging checks the original
ISO digest against the metadata and provider receipts. Use the ISO link in
the summary of a successful run. A failed run may still contain an ISO.

Use GitHub Actions **Re-run failed jobs** while the required uploads remain
available. Each job checks the original preparation receipt and the hashes
of its own inputs. The installer metadata retains the preparation attempt
in `inputs.json`, even when packaging succeeds on a later attempt.

## Check the published GNOME origin

[Verify published Finite integrity](../.github/workflows/dakota-published-audit.yml)
runs daily at 10:23 UTC and on request from protected `main`. It checks the
current release, including its GitHub attestation, tag
target and immutable asset inventory. It reads the Dakota pin at the
qualification merge so a newer candidate on `main` cannot change the expected
digest. For a stable release it verifies anonymous access to `ghcr.io/closure-labs/finite:stable`
and the Cosign signature binding that digest to the vendor and qualification.

The check fails if the release is missing, its publication time is ambiguous,
or the release or registry alias changes during verification. If a promotion
is in progress, wait for stable activation to finish and rerun the
check. Otherwise compare the release receipt, the qualified source pin and
the public alias before distributing the ISO. The audit has read access only.
The daily check also scans packages in the signed image. Installer downloads
and the upstream build inventory are optional. Neither daily nor manual runs
open approval requests.

To check saved origin or upstream evidence later, [keep the original Actions
ZIP and its independent digest](gnome-inventory.md).

### Verify the permanent GNOME installer

Select **verify_iso** on **Verify published Finite integrity** or run
`gh workflow run dakota-published-audit.yml --ref main -f verify_iso=true`.
This optional check downloads the public ISO parts and supporting files for
the selected release with embedded Nix. It checks each asset against the attested
inventory, verifies `SHA256SUMS` and computes the whole ISO digest in part
order. It checks that the public receipts identify the qualified installer,
the same embedded payload and successful desktop activation for both providers
at the Foundation revision selected by the qualification merge.

The runner deletes the downloaded files after verification. It never mounts
or boots the image. An older pilot with a separate Nix kit cannot pass this
check. Verify your own download before writing installation media.

### Triage packages in the public GNOME origin

The scheduled job updates the package evidence daily. To rescan after an
advisory, select **inventory** on **Verify published Finite integrity** or run
`gh workflow run dakota-published-audit.yml --ref main -f inventory=true`.
Syft catalogs the merged filesystem by signed digest. The job validates
the embedded manifest and configuration, updates Grype once in an isolated
directory and scans the same SBOM with that database. It checks the database
and GitHub, Go, NVD and KEV feeds for freshness within 48 hours. Invalid
evidence or a failed refresh stops the job. The stable alias and release
are checked again before upload.

Download `gnome-inventory-RUN-ATTEMPT` within 14 days. Match the digest in
`inventory.json` to the verified summary and check its three SHA-256 values
against the Syft, SPDX and Grype files. The schema 2 receipt separates
matches from suppressed matches. It counts occurrences and distinct primary
advisory IDs separately because several binaries can embed one dependency.
The `cpeOnly` count flags matches based only on product and version.
The `distroIdentified` field indicates whether Grype named a distribution.
Even a recognized distribution may have gaps in advisory coverage.
Check affected paths, versions, aliases, fixes and any known exploitation
in `vulnerabilities.json` before deciding which findings need follow-up.

A successful run means the scan completed. The public Dakota origin lacks
a Fedora RPM inventory. Language packages, kernel metadata and detected
binaries provide partial coverage. Even zero matches cannot establish OS,
installer, installed Nix or hardware safety. No result authorizes publication.

### Verify the upstream build inventory

Select **vendor_inventory** on the same workflow or run
`gh workflow run dakota-published-audit.yml --ref main -f vendor_inventory=true`.
Download `gnome-vendor-RUN-ATTEMPT` within 14 days. The job locates the
SPDX attachment on the exact qualified Dakota digest. It verifies the
publisher identity, Sigstore signature, manifest subject, layer hash and
source revision. It rejects ambiguous attachments and incomplete graphs.
Check the release tag, qualification merge and Finite digest in
`vendor-inventory.json` against the job summary. Keep the receipt with
`vendor.spdx.json`.

Use the BuildStream element paths for version checks against upstream
advisories. For example, kernel headers and the booted Linux kernel can
have different versions. The graph includes build tools. Confirm affected
components in the shipped system before making a risk decision. A missing or
invalid attachment fails this manual check. Daily origin scans can still run.

## Download, verify, and install Dakota

Use Linux with Python 3.11 or newer, Cosign, Skopeo and a current GitHub CLI signed in to
GitHub.com with attestation support. From the root of a trusted checkout of
[Finite on main](https://github.com/closure-labs/finite/tree/main), run the
following commands in Bash. Keep this terminal open.

```bash
verifier="$PWD/scripts/ci/dakota_verify_download.py"
```

GitHub Latest can still point to an older Dev build. Use the stable channel
below for installation and wait if it is unavailable.
To test an RC on spare hardware, change `channel=stable` to `channel=rc`.

### Finite RC and stable downloads

Run these commands in the same Bash terminal. Start in a fresh empty
directory. Save the three JSON files and SHA256SUMS from the selected
release, verify them, then download every numbered part from that URL.

```bash
(
  set -eu
  channel=stable
  url=$(python3 "$verifier" --channel "$channel")
  echo "$url"
  tag=${url##*/}
  gh release download "$tag" --repo closure-labs/finite \
    --pattern finite-publication.json --pattern dakota-iso-qualification.json \
    --pattern iso-integrity.json --pattern SHA256SUMS
  python3 "$verifier" --channel "$channel" --receipts .
  gh release download "$tag" --repo closure-labs/finite --pattern 'finite.iso.part*'
  export LC_ALL=C
  cat finite.iso.part[0-9][0-9] > finite.iso
  sha256sum --check SHA256SUMS
  python3 "$verifier" --channel "$channel" --receipts . --iso finite.iso
)
```

Stop if the signature, attestation, origin, provider, release URL or ISO
check fails. Compare the full ISO digest with the authenticated receipt
before writing the image. Continue with the [installation steps](#check-the-image-and-choose-a-provider)
after the final check. For a stable or RC installation, keep the original verified
`finite-publication.json` off the target disk. You will need it for
[future updates](finite-stable-updates.md).

### Historical GNOME pilots

Use `--channel pilot` to verify an archived pilot that is still public.
Use the [pilot download instructions](https://github.com/closure-labs/finite/blob/c1db61e58289333d0b4e943c31f3e83e9733781a/docs/dakota-physical-pilot.md#download-verify-and-install-dakota)
for its original filenames. Use the current verifier with `--channel pilot`
at each step. Older pilots cannot qualify the renamed release.

### Check the image and choose a provider

**Continue only if the final command succeeds and prints `Verified ISO SHA-256`
and the expected release URL.** If the release changed, restart in an empty
directory. The verifier checks the GitHub attestation at the publisher
revision, signed origin, qualified providers, live asset inventory and ISO
digest. Save the original installer’s `finite-publication.json` separately for
future upgrades. Keep backups away from the installation disk.

Write the verified ISO to the installation media and choose **Finite Live**
or **Finite Live (basic graphics)**. The Finite fin appears at the bottom
of the Plymouth splash on supported displays. A firmware logo, such as
Dell's, can remain in the center. For
**Determinate Nix**, proceed directly to installation. For **community Nix**,
open a terminal in the live session and run this before starting the install.

```bash
sudo /etc/finite-nix/select-provider community
```

To restore the default in the same live session, run
`sudo /etc/finite-nix/select-provider determinate`.

Select the blank disk and keep encryption and Secure Boot enrollment selected.
After **Erase and Install**, keep the machine on power with the lid open.
Dakota starts GNOME Initial Setup on a second display while the installer
copies the system. Create your account there. Reserve the login name `nix`
for the store at `/var/home/nix`. Wait for **Finite Is Installed** in the
new session. Save the recovery key securely off the machine. Do not include
the key or a screenshot of that page in a bug report.

Choose **Restart Now** and remove the USB when the machine restarts.
Follow the displayed MokManager instructions for the expected Dakota key.
On a Lunar Lake XPS 13 9350 the installer also offers the Finite IPU7
module-only key when the camera needs the external bridge. Confirm the
expected keys together to enable capture on the first installed boot.
Sign in to the installed system with the account you just created. Dakota
provides shim, its signing certificate and the bootloader refresh service.
Finite maintains the digest-pinned OS update origin for this image.

- [Dakota live installer and media documentation](https://github.com/projectbluefin/dakota/blob/6fa94a3d92def77aed4399b71bed0a1d50131c0c/docs/live-iso.md)
- [Dakota Secure Boot commands](https://github.com/projectbluefin/dakota/blob/6fa94a3d92def77aed4399b71bed0a1d50131c0c/README.md#secure-boot)

## First desktop login

On the first installed boot, before GDM starts, `finite-nix-first-boot.service`
verifies the embedded Nix and Foundation archives and installs the tools.
It starts `nami-daemon.service` with a signed catalog and both Mesa driver
trees before enabling account setup and removing the archives. This works
offline. Proprietary NVIDIA drivers still need user-space libraries matching
the host kernel driver.

1. Sign in to GNOME. The user service `finite-home-seed.service` creates
   `~/.config/home-manager/` offline with a pinned `flake.nix`, `flake.lock`
   and a `bluefin-gnomeos` profile for your account. It preserves existing
   configurations.
2. At first login, Finite waits up to 15 seconds for an IPv4 or IPv6 route.
   A disconnected adapter or a local VPN interface alone leaves setup pending.
   If you logged in offline, connect and sign out and back in to retry.
   After networking comes up, Finite waits up to two minutes for Nami
   and the graphics links. If they fail, check
   `journalctl -b -u nami-daemon.service` and sign in again after recovery.
3. Stay connected while `finite-home-first-login.service` refreshes the
   Nami catalog and runs `foundation home apply`. Nami installs the apps
   in your profile. Finite sends a desktop notification when setup starts
   and another when it finishes or fails. Wait for the first activation
   before editing the flake. Automatic setup stops if it detects edits.
4. After the default profile activates, use the setup window to choose
   roles and **Additional tools**. Run `finite-configure` to change those
   choices later. Sign out and back in to refresh GNOME's application list.

## Verify Nix after installation

In a GNOME terminal, run these commands as the desktop user. Check the
selected provider, the shared daemon and your active Home Manager generation.

```bash
cat /var/home/nix/.finite-provider
nix --version
nix store info --store daemon
test /nix -ef /var/home/nix
systemctl is-enabled nami-daemon.service
systemctl is-active nami-daemon.service
readlink -e /run/opengl-driver /run/opengl-driver-32
nami status --json
nami info ripgrep
nami config --user path
command -v nami-gui tack
foundation home --help
test -f ~/.config/home-manager/flake.nix
readlink -e ~/.local/state/home-manager/gcroots/current-home
```

The last command should print a `/nix/store/…-home-manager-generation` path.
If setup fails, check the [recovery instructions](troubleshooting.md#finite-gnome-nix-recovery)
before updating the OS. After activation, [customize the flake](configuration.md#your-personal-configuration)
in `~/.config/home-manager/`.

Finite builds community Nix from the NixOS 2.36.1 source release with its
[completed-download fix](native-nix-resume-backport.md#community-nix-on-finite-gnome).
The ISO carries the patched CLI, daemon and store library for offline use.
Qualification runs the original NixOS installer on its own fresh VM.

Both providers use the [community](https://github.com/NixOS/nix-installer/blob/2.36.1/src/planner/ostree.rs)
and [Determinate](https://github.com/DeterminateSystems/nix-installer/blob/v3.25.0/src/planner/ostree.rs)
OSTree default of `/var/home/nix` for the store, database, profiles and GC
roots. Reserve this path for Nix. Finite keeps the client wrappers,
service root and receipts under `/var/lib/finite-nix`. Back up both trees.

Finite verifies the vendor signature and provenance, then adds a small OCI
layer before sealing the Type 1 deployment. It contains the Finite image
identity and artwork, a branded initramfs, an empty `/nix` directory, the
`nix.mount` unit and its enablement link. The unit binds the provisioned store
system-wide. GNOME, terminals and user services retain the normal system root.
The Nix daemon still runs in its own private service root. Finite signs the
derived image separately. Dakota's signature covers the original base only.

The layer also links `/usr/libexec/fwupd/efi/shimx64.efi.signed` to Dakota's
signed shim. When scheduling a firmware update under Secure Boot, `fwupd`
can check the shim's revocation policy and copy it to the EFI system
partition even if `EFI/org.gnome.os/shimx64.efi` is missing. This works
when the machine starts through `EFI/BOOT/BOOTX64.EFI`. Qualification checks
the link on each installed boot and verifies the firmware updater's signature
against the Dakota certificate for both images.

The display name is **Finite** and the image name is `finite`. The internal
Dakota IDs stay the same for bootc, as do the Bluefin Secure Boot key and
the `bluefin-gnomeos` Foundation preset. The installer keeps the original
handover logic. After checking the pinned source, Finite updates labels
and icon paths and adds the camera enrollment option for matching hardware. Both the base image and the offline switch
image keep their original early boot archives and add one Plymouth watermark
before sealing. CI verifies both archive hashes, the boot menu titles
and the installed identity.

### Check AppArmor after installation

The [download verifier](#finite-rc-and-stable-downloads) checks the signed
qualification for both Nix providers. Finite RC and stable releases require
[stock receipt schema 6](../scripts/ci/dakota_provider_evidence.py). It
requires enforcing AppArmor and zero relevant denials on all nine offline
boots and the separate desktop boot. The [desktop probes](application-sources.md#what-the-iso-tests-cover)
include a Flatpak launch and a local Homebrew installation. Stop if the
verifier rejects the receipts or ISO.

Use a fresh ISO for this change. Both bootc deployments include the
Foundation selector `security=apparmor`. Both require a running kernel in
enforce mode, an active loader and the enforcing ping profile. The December
22 image restores the missing [policy package](../files/dakota/apparmor/NOTICE)
and rejects Snap. The December 17 rollback still requires the Snap loader
drop-in and enforcing snap-confine profile. On the installed system, run

```bash
sudo /usr/libexec/foundation-dakota-apparmor-verify --verify
systemctl is-active apparmor.service
```

After [first login](#first-desktop-login), run the following as the desktop
user. Check for the active generation, the expected Brew prefix and any
Flatpak applications you selected.

```bash
foundation home check
readlink -e ~/.local/state/home-manager/gcroots/current-home
flatpak list --app
/home/linuxbrew/.linuxbrew/bin/brew --prefix
```

The installed VM tests start Neovim from the active Nami profile,
query system and user Flatpak inventories, test an isolated
Bubblewrap network namespace and run Brew's prefix and version commands.
On the separate desktop boot, the regular user also runs an
[isolated Flatpak with Wayland](application-sources.md#launch-an-isolated-flatpak-offline)
and [installs a local formula](application-sources.md#install-a-local-homebrew-formula-offline).
The VM reads the combined kernel and audit journal for this boot. It fails
if the journal cannot be synchronized or read, the combined query returns
no entries, or it finds relevant denials, reported audit loss or a backlog
limit warning. Unreported gaps can go undetected.
These checks do not prove that every application is confined or that a
Flathub download, graphical portal or third-party formula works. Test your
chosen app and formula on the installed system. Keep AppArmor and Nix sandboxing
enabled. For a failure, inspect both journal sources locally.

```bash
sudo journalctl -b -u apparmor.service
sudo journalctl -b -g 'apparmor=|avc:[[:space:]]+denied|audit_lost=|backlog limit exceeded' \
  _TRANSPORT=kernel + _TRANSPORT=audit
```

Remove private paths, usernames and keys from any report.

## Verify the GNOME origin

Moving to another pilot requires a [clean ISO installation](gnome-transition.md).
The installed bootc origin pins an immutable manifest. Ordinary
`bootc upgrade` stays on that digest. Different pilots can share the same
origin while shipping different installer payloads. Keep the release tag
and ISO checksum alongside the booted digest from `sudo bootc status`.

For a canonical Finite release, after [authenticating the receipts](#download-verify-and-install-dakota),
run this read-only check in the download directory with Bash, jq and Cosign.
It verifies the Finite signature for the exact origin, qualification and
upstream digest. It leaves the installed system unchanged.

```bash
(
  set -euo pipefail
  receipt=finite-publication.json
  digest=$(jq -er '.baseManifest | select(test("^sha256:[0-9a-f]{64}$"))' "$receipt")
  evidence=$(jq -er '[.producerRun, .producerAttempt, .qualificationPr] | join("/")' "$receipt")
  vendor=$(jq -er '.upstream.baseDigest | select(test("^sha256:[0-9a-f]{64}$"))' iso-integrity.json)
  image="ghcr.io/closure-labs/finite@$digest"
  cosign verify --certificate-identity https://github.com/closure-labs/finite/.github/workflows/dakota-native-origin.yml@refs/heads/main \
    --certificate-oidc-issuer https://token.actions.githubusercontent.com \
    -a "qualification=$evidence" -a "vendor=$vendor" "$image"
)
```

Stop if verification fails. A valid origin signature alone cannot identify
the installer. [Verify the complete ISO](#check-the-image-and-choose-a-provider)
before writing installation media.

## Upgrade Determinate Nix in place

On native Finite GNOME, check that `cat /nix/.finite-provider` prints
`determinate` and `test /nix -ef /var/home/nix` succeeds. The installer
ships the latest stable Determinate release available when the offline
kit was assembled. You can upgrade it independently of the OS.

If your installation predates the command, run this once from a trusted
checkout of Finite containing the [installer](../scripts/dakota/install-determinate-upgrader.sh).
It adds the command without replacing your current Nix runtime.

```bash
sudo bash scripts/dakota/install-determinate-upgrader.sh
```

Finish active builds before upgrading. The check only compares versions.
The upgrade needs network access and restarts the shared daemon after
the replacement is ready.

```bash
determinate-nixd version
sudo determinate-nixd upgrade --check
sudo determinate-nixd upgrade
nix --version
nix store info --store daemon
```

If sudo cannot find the command, use
`sudo /var/lib/finite-nix/bin/determinate-nixd upgrade`. The installer
leaves sudo policy and unrelated programs in `/usr/local/bin` alone.

Finite supplies this command because the daemon and clients use a shared
runtime outside the upstream installer's default profile. It checks the
release lock, builds or substitutes the patched client and library, and
switches them with the matching Determinate companion. It rejects
prereleases and downgrades. If a new release needs incompatible patch
changes, the build stops before the service switch. Refresh the command
from an updated Finite checkout after those changes land.

If the new daemon fails its health check, Finite attempts to restore the
old runtime. Run `sudo determinate-nixd rollback` to return to the previous
generation or recover an interrupted switch. This changes only the runtime.
Keep backups of the Nix store, database and profiles. Community Nix,
private-mount pilots and the experimental Foundation UKI use separate
provisioning paths.

## Existing installations

The [stable updater](finite-stable-updates.md) refreshes the installed Nix
kit, Foundation, Nami and graphics from a verified ISO. It can also stage
a direct stable OS upgrade. An RC running the identical stable OS can
[adopt the stable host payload](finite-stable-updates.md#adopt-stable-from-a-release-candidate)
without an OS switch. Earlier pilots still need a clean installation.

The live selector applies to fresh installations only. Changing the provider
of an existing installation is blocked. Switching is tested only on disposable
VM disk snapshots. An unsuccessful upstream trial, including the
[completed-download regression](native-nix-resume-backport.md), blocks
publication. A validation artifact alone does not qualify a release.

Before using `sudo bootc rollback` for recovery, check the previous
deployment with `sudo bootc status`. If a rollback restores a deployment
without Nix units, return to the
provisioned deployment before continuing. See
[recovery guidance](troubleshooting.md#finite-gnome-nix-recovery).

## Enable the webcam on a Dell XPS 13 9350 (2024)

The ISO includes a signed Intel CVS driver and patched libcamera for the
[pinned Dakota kernel](../sources/dakota-uki-verifier.json).
First boot enables the OV02C10 service and WirePlumber policy for every
user on the matching XPS. Other models skip this step. A native driver takes
priority. See the [camera guide](../scripts/dakota/xps9350-webcam/README.md)
for verification, enrollment recovery and removal.

After rebooting, open **Built-in Front Camera** in Firefox. Check that the
preview moves, then close and reopen it to verify that capture resumes.

## Record the result

Hardware checks are optional. They can reveal firmware or device problems
that the hosted VMs cannot reproduce. Reporting a result does not trigger
promotion or withdrawal. Record the release tag, ISO SHA-256, signed bootc
digest, hardware model, Nix provider and results below, including the
[AppArmor checks](#check-apparmor-after-installation). Omit private paths,
usernames, keys and raw logs.

Use a fresh installation of the same verified release throughout the test.
Leave the bootc origin and deployments intact. The hosted VMs exercise
updates and rollback. The [installed update procedure](finite-stable-updates.md)
requires two compatible stable releases.

- Verify Secure Boot, systemd-boot Type #1, and the expected strict composefs
  digest with `bootctl status` and `bootc status --json`.
- Verify unattended TPM unlock and a recovery-key unlock using Dakota's
  documented recovery route on the authorized spare. Keep the key out of
  evidence.
- As two ordinary users, run `nix store info --store daemon` and confirm
  both can read the same file in `/nix/store`. Repeat after the TPM and
  recovery-key reboots. Record the unchanged booted digest and whether
  the file remained accessible to both users.
- Verify that each desktop account has its own editable flake, active
  Home Manager generation and Nami profile. Open an app you selected and
  confirm it launches again after signing out and back in.

For earlier pilots, keep physical results on their original hardware PRs.
**Merging one of those PRs withdraws its ISO.** Record any passing result
on the matching PR and close it without merging.

### What the hosted VMs verify

The ISO boots the Finite derivative of the [pinned Dakota stable image](../sources/dakota.json).
Hosted qualification stages the previous Finite derivative from an
offline OCI archive with `bootc switch`. The `updated` phase checks that
distinct deployment. Rollback restores the exact release shipped on the ISO.
For a Finite image, each provider also runs a forward update trial. Once
the previous deployment is staged and the VM has shut down, CI snapshots
the disk, firmware and TPM. The `forward-stage` boot runs the previous
deployment. Since bootc rejects a switch to an already deployed root, CI
checks both manifest and verity digests against the stage receipt and
verifies the candidate archive. Only on this disposable VM fork, it removes
the matching unpinned candidate from the rollback slot, verifies the
running deployment again and invokes `bootc switch` against the exact
candidate archive sealed during preparation. The `forward-boot` boot must start the candidate
and queue rollback. The `forward-rollback` boot must return to the previous
deployment. CI restores the snapshot before the original `updated` and
`rolled-back` checks. Stock receipt schema 6 requires all nine offline
boots, distinct boot IDs and the same encrypted disk and Nix witness.

After the initial cutover, promotion checks both provider trials against
the authenticated stable release and its measured boot files. An image
upgrade must start with that exact stable manifest. An installer refresh
must keep the image and rollback pins. Changes to bootc, its importer or
the boot certificate require separate compatibility review.

These trials use the new installer and its embedded Nix and Foundation
payload. They exercise offline switches, rollback and state persistence.
They do not exercise a registry download in the guest, migration from a
previous installer’s user configuration or a physical machine upgrade.

The stock jobs check that first boot provisions the selected provider without a second
disk for Nix. The host verifies the blank VM target and live ISO, then drives
the actual GTK installer on a private QEMU display. CI requires Initial Setup
to take the seat before live logout, creates the account during migration,
checks the recovery page and uses the restart button. A separate guest
observer verifies the embedded payloads and enrollment request. On every
installed boot, CI checks the attached images,
formats and access modes through QEMU's monitor. Only the staging boots
may attach the read-only update drive. The guest verifies that the EFI
partition and encrypted root share the writable install target.

Both stock and Foundation UKI jobs verify QEMU's epoll fallback before
launching guests. On boots with a virtual TPM, the launcher blocks only
`io_uring_setup` in QEMU to avoid a [firmware TPM command stall](https://github.com/giantswarm/vm-manager/issues/84).
This includes the graphical installer and MOK enrollment. The recovery
boot still runs without a TPM and uses QEMU directly. The filter changes
neither the installed OS nor the host kernel settings.

On the first installed boot, CI checks live access cleanup and signs in to
the migrated account through GDM.
Nine offline boots check the shared store, the desktop user's Foundation
flake and persistence of a personal edit. On a separate boot with networking,
the host signs in to that same account through GDM. The guest checks the
active GNOME Shell Wayland session, automatic Foundation activation and the
installed Home Manager generation. At both interactive logins CI checks the
profile's command and application search paths in GNOME Shell, the user
manager and a login shell. These paths must exist in the environment even
before the first profile is created. CI verifies the Nami socket, catalog
lookup and both driver trees. After activation it checks that the login
shell finds `nami-gui` in the user's Nami profile and GIO discovers its
visible `nami.desktop` launcher.

At both interactive logins the desktop user also builds a unique
fixed-output derivation with substitution disabled.
It reads the system resolver inside a sandbox without sending a DNS query.
The guest verifies that the daemon follows the live resolver through its
read-only `/run` mount and records `resolver-sandbox-verified`. Both stock
receipts must include the graphical checks. Use the optional hardware checks
to assess display, firmware and input compatibility on a particular machine.

Each stock guest checks the files in the activated Home Manager generation
and all its dependencies against the Nix store's registered archive hashes.
This read-only check includes locally built outputs. Cache signature
requirements for new substitutions remain in force. For seven days, download
`finite-home-closure-PROVIDER-RUN-ATTEMPT` from **Qualify Finite**.
Check the SHA-256 of the matching `stock-qualification.json` against
`stockQualificationSha256` in `home-closure.json` and compare provider, ISO
digest, desktop boot ID and source revision. Use the
[offline verifier](gnome-closure-verification.md) to compare both providers.

Schema 2 records the checked SHA-256 Nix archive hash, registered byte count
and direct references per path. Earlier schema 1 inventories list paths only.
Content verification cannot authenticate the build source, prove the reference
list is complete or establish vulnerability status. This inventory excludes
unrelated roots and subsequent user changes. It stays separate from the
release receipt and grants no publication authority.

Both Foundation UKI trials must also prove live AppArmor enforcement,
service isolation and GC safety. Each successful UKI boot must pass
the pinned Foundation aspect's privileged verifier. The Home Manager
hook reports status to the user and cannot establish enforcement.
The packaged evidence requires
`appArmorEnforcing`, `serviceIsolation` and `liveGc` for each UKI provider,
alongside the copied-store round trip, HTTP 416 recovery and signed NAR
controls. AppArmor evidence covers the vendor policy. Nix has no dedicated
profile in this release of Dakota.
