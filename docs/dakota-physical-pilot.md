# Finite GNOME physical pilot

The Finite GNOME ISO includes **Determinate Nix, community Nix and Foundation**.
The first installed boot sets up the selected Nix provider and Foundation
tools offline. Each regular account gets an editable Home Manager flake.
**Connect to the internet at first desktop login** so Foundation can download
the packages for your desktop. The verified ISO is the only installation
media you need.

Use a spare x86-64-v3 UEFI machine with TPM 2.0, a blank test disk, and trusted
rescue media. Use the newest published Finite GNOME prerelease.
[Download and verify the image](#download-verify-and-install-dakota) before
booting it. Moving from a previous installer, Vintage or Native requires
[a clean installation from the ISO](gnome-transition.md). Back up the target
before starting. Changing bootc origins alone cannot install the payload.

## Qualify and publish an image

The [upstream workflow](ci-and-releases.md#bluefin-updates-and-recovery)
opens a draft for each new verified Dakota image. For manual changes, push
a branch named `fix/dakota-qualification/<topic>` in this repository and
open a draft PR against `main`. **Keep it out of the
merge queue until Qualify Finite GNOME succeeds on the exact PR head.**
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

The [queue check](../scripts/ci/dakota_preflight.py) requires one successful
push run on the exact branch and head. It checks the current attempt, the
provider and packaging jobs, five small receipt archives, the live pilot
and ISO upload metadata, and every qualification input in the assembled
merge. It fails immediately if the VMs are still running. Requeue after
success. If inputs changed, evidence expired or the push is ambiguous,
push a fresh commit based on current `main` and repeat qualification and
review. The publisher independently verifies the full ISO bytes.

Opening a draft on a different qualification branch leaves a merged
candidate eligible. Before merging changes to
[qualification inputs](../scripts/ci/dakota_release_candidate.py#L36-L48),
finish both publication steps for any candidate you still intend to publish.
Even a retry checks those inputs against the reviewed head, the publisher
checkout and current protected `main`. Unrelated merges can proceed.

The qualification workflow retains the ISO and evidence for seven days.
The packaging job summary lists the run and attempt to use. After the
protected merge, use both workflows on `main` in this order. Give each the
same `qualification_run`, `qualification_attempt` and `qualification_pr`.

1. Run **Promote the qualified Finite GNOME bootc origin**. It verifies the
   qualification and reconstructs the exact manifest from the verified
   Dakota base. The protected release job signs the Finite digest and checks
   public access before and after updating the `stable` alias. On first use
   a package administrator may need to make `ghcr.io/closure-labs/finite-gnome`
   public and rerun the failed job. Do not publish an ISO with a private
   or unsigned origin.
2. Run **Publish or withdraw Finite GNOME ISO** with `operation=publish`.
   Publication checks the signed origin against the same qualification.

The publisher verifies the hosted receipts, splits the original ISO and
attests the publication receipt. Before exposing the draft it rechecks
the merge and approval, current qualification inputs, exact artifacts, signed
origin, release immutability and draft assets. If protected main moves during
this final check, the draft stays private. Retry the failed job after the
merge settles. A change to qualification inputs requires a fresh run and
review. Use **Re-run failed jobs** on the original publication run to resume
its draft. Publishing an ISO does not open a withdrawal PR.

For the first Finite release candidate, use `operation=hardware` on protected
`main` with its exact `release_tag` to open or recover the
[physical test issue](#record-the-result). It requires an authenticated
Finite RC. Earlier GNOME pilot tags cannot satisfy the cutover check.

If an installer must be withdrawn, request `operation=propose` with the exact
public `release_tag`. This opens a withdrawal PR or reopens the original
unmerged bot PR, including an earlier pilot's hardware PR. Review the exact
tag and ISO digest. An eligible Super Admin must submit the single-line
`/decider revoke-iso <full PR head SHA>` as a **Comment** review. Merging the
approved proposal withdraws that release and preserves the Git tag. To retry
an interrupted withdrawal, use `operation=revoke` with the merged
`pull_request` number.

The workflow also retains `finite-gnome-validation-inputs-<run>-<attempt>` for
three days after preparation. Its receipt identifies the exact ISO, update
archive, and embedded Nix payload. The ISO metadata records the Foundation
revision and archive digest. The separate Foundation UKI jobs use an internal
copy of the Nix payload. Stock ISO jobs install from the ISO alone.

To retry the VM on the same revision while the prepared artifact is still
retained, use GitHub Actions **Re-run failed jobs**. The qualification job reads
the original preparation receipt from that workflow run. Its `inputs.json`
preserves the preparation attempt even when the physical pilot artifact name
contains a later qualification attempt.

## Check the published GNOME origin

[Verify published Finite GNOME integrity](../.github/workflows/dakota-published-audit.yml)
runs daily at 10:23 UTC and on request from protected `main`. It checks the
most recently published public pilot, including its GitHub attestation, tag
target and immutable asset inventory. It reads the Dakota pin at the
qualification merge so a newer candidate on `main` cannot change the expected
digest. It verifies anonymous access to `ghcr.io/closure-labs/finite-gnome:stable`
and the Cosign signature binding that digest to the vendor and qualification.

The check fails if the pilot is missing, its publication time is ambiguous,
or the release or registry alias changes during verification. If a promotion
is in progress, wait for both publication steps to finish and rerun the
check. Otherwise compare the release receipt, the qualified source pin and
the public alias before distributing the ISO. The audit has read access only.
The daily check also scans packages in the signed image. Installer downloads
and the upstream build inventory are optional. Neither daily nor manual runs
open approval requests.

To check saved origin or upstream evidence later, [keep the original Actions
ZIP and its independent digest](gnome-inventory.md).

### Verify the permanent GNOME installer

Select **verify_iso** on **Verify published Finite GNOME integrity** or run
`gh workflow run dakota-published-audit.yml --ref main -f verify_iso=true`.
This optional check downloads the public ISO parts and supporting files for
the newest pilot with embedded Nix. It checks each asset against the attested
inventory, verifies `SHA256SUMS` and computes the whole ISO digest in part
order. It checks that the public receipts identify the qualified installer,
the same embedded payload and successful desktop activation for both providers
at the Foundation revision selected by the qualification merge.

The runner deletes the downloaded files after verification. It never mounts
or boots the image. An older pilot with a separate Nix kit cannot pass this
check. Verify your own download before writing installation media.

### Triage packages in the public GNOME origin

The scheduled job updates the package evidence daily. To rescan after an
advisory, select **inventory** on **Verify published Finite GNOME integrity** or run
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
Check the pilot tag, qualification merge and Finite digest in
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
python3 "$verifier"
```

The verifier selects stable first, then the newest RC, then the last GNOME
pilot. GitHub Latest can still point to an older Dev build during cutover.
For a physical test, require the RC URL in the hardware issue. To verify
the first public stable build, replace `rc` with `stable` below.

### Finite RC and stable downloads

Run these commands in the same Bash terminal. Start in a fresh empty
directory. Save the three JSON files and SHA256SUMS from the selected
release, verify them, then download every numbered part from that URL.

```bash
(
  set -eu
  channel=rc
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
check fails. Compare the full ISO digest with the physical test issue
before writing the image. Continue with the [installation steps](#check-the-image-and-choose-a-provider)
after the final check. The legacy file names below apply only to pilots.

### Historical GNOME pilots

In a new, empty download directory, save `SHA256SUMS`, `iso-integrity.json`,
`dakota-iso-qualification.json` and `finite-gnome-publication.json` from
that URL. Change to the download directory in the same terminal. Verify
the receipts **before** using the checksum manifest.

```bash
python3 "$verifier" --receipts .
```

The verifier requires provenance from the hosted publication workflow on
`main` at the exact publisher commit. It checks the signed hashes, qualified
Dakota and Foundation pins, both Nix providers, stock AppArmor evidence and
UKI results. It checks the live release and its assets again before returning.
**Stop on any failure.** If your network blocks temporary storage redirects,
add `--inline-provenance` to both verification commands to retrieve the
signed bundle from GitHub's API. The same signature checks apply.

### Option 1. Download one ISO

Sign in to GitHub and follow the qualification run link in the release notes.
The final job uploads `finite-gnome-dakota-<run>-<attempt>.iso` and links it
in the run summary for seven days after qualification. Save the file as
`finite-gnome-dakota.iso` beside the receipts. Continue to
[check the complete ISO](#check-the-image-and-choose-a-provider).

### Option 2. Reassemble the permanent release parts

GitHub requires each release asset to be under 2 GiB. Download all numbered
ISO parts from the same prerelease, then verify the parts, the combined image
and both receipts.

```bash
export LC_ALL=C
cat finite-gnome-dakota.iso.part[0-9][0-9] > finite-gnome-dakota.iso
sha256sum --check SHA256SUMS
```

### Check the image and choose a provider

Run this final check after either download method. It reads the complete ISO
and compares its size and SHA-256 with the authenticated publication receipt.
It also checks that the release is still current.

```bash
python3 "$verifier" --receipts . --iso finite-gnome-dakota.iso
```

**Continue only if the command succeeds and prints `Verified ISO SHA-256`
and the expected release URL.** If the pilot has changed, start again in
an empty directory. These checks do not authorize publication or establish
that your hardware will work.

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
verifies the embedded Nix and Foundation archives, installs the tools and
removes the archives after successful setup.

1. Sign in to GNOME. The user service `finite-home-seed.service` creates
   `~/.config/home-manager/` offline with a pinned `flake.nix`, `flake.lock`
   and a `bluefin-gnomeos` profile for your account. It preserves existing
   configurations.
2. Leave the network connected while `finite-home-first-login.service` runs
   `foundation home apply`. Finite sends a desktop notification when setup
   starts and another when it finishes or fails. The setup window lets you
   select roles and optional packages after the default profile activates.
   Run `finite-configure` to change those choices later. Sign out and back
   in to refresh GNOME's application list.
3. At first login, Finite waits up to 15 seconds for an IPv4 or IPv6 route.
   A disconnected adapter or a local VPN interface alone leaves setup pending.
   If you logged in offline, connect and sign out and back in to retry.
   Wait for the first activation before editing the flake. The automatic
   setup stops if it detects personal changes.

## Verify Nix after installation

In a GNOME terminal, run these commands as the desktop user. Check the
selected provider, the shared daemon and your active Home Manager generation.

```bash
cat /var/home/nix/.finite-provider
nix --version
nix store info --store daemon
test /nix -ef /var/home/nix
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

New Type 1 qualifications require stock receipt schema 5 on both providers.
The [December 21 pilot](https://github.com/closure-labs/finite/releases/tag/finite-gnome-pilot-50771938360-1)
uses schema 4. It verifies the installed policy and the basic desktop tools.
Only schema 5 proves a Flatpak launch and local formula installation.
Keep the Home Manager profile schema separate.

After [authenticating the download](#download-verify-and-install-dakota),
check the evidence for the **new** probes in the signed qualification.
This check intentionally fails on earlier media.

```bash
jq -e '
  .providers | keys == ["community", "determinate"] and
  all(.[]; .stock.result |
    .schema == 5 and
    (.desktop.foundation.apparmor ==
      {enforcing:true, denials:0, nixpkgs:true, flatpak:true, homebrew:true,
       flatpakLaunch:true, homebrewInstall:true}) and
    (.bootTests | length == 6 and
      all(.[]; .nix.foundation.apparmor == {enforcing:true, denials:0})))
' dakota-iso-qualification.json
```

Use a fresh ISO for this change. Both bootc deployments include the
Foundation selector `security=apparmor` and loader drop-in. The verifier
checks the running kernel, active loader, enforce mode and loaded Dakota
profiles for ping and snap-confine. On the installed system, run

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

The installed VM tests start Neovim from the activated Home Manager
generation, query system and user Flatpak inventories, test an isolated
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
chosen app and formula on the pilot. Keep AppArmor and Nix sandboxing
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

After [authenticating the receipts](#download-verify-and-install-dakota),
run this read-only check in the download directory with Bash, jq and Cosign.
It verifies the Finite signature for the exact origin, qualification and
upstream digest. It leaves the installed system unchanged.

```bash
(
  set -euo pipefail
  receipt=finite-gnome-publication.json
  digest=$(jq -er '.baseManifest | select(test("^sha256:[0-9a-f]{64}$"))' "$receipt")
  evidence=$(jq -er '[.producerRun, .producerAttempt, .qualificationPr] | join("/")' "$receipt")
  vendor=$(jq -er '.upstream.baseDigest | select(test("^sha256:[0-9a-f]{64}$"))' iso-integrity.json)
  image="ghcr.io/closure-labs/finite-gnome@$digest"
  cosign verify --certificate-identity https://github.com/closure-labs/finite/.github/workflows/dakota-native-origin.yml@refs/heads/main \
    --certificate-oidc-issuer https://token.actions.githubusercontent.com \
    -a "qualification=$evidence" -a "vendor=$vendor" "$image"
)
```

Stop if verification fails. A valid origin signature alone cannot identify
the installer. [Verify the complete ISO](#check-the-image-and-choose-a-provider)
before writing installation media.

## Existing installations

After the first two compatible Finite stable releases, follow the
[stable OS update and recovery guide](finite-stable-updates.md) for a
verified one-release update. Earlier pilots still need a clean installation.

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

For the Finite cutover RC, use the [hardware issue](https://github.com/closure-labs/finite/issues?q=is%3Aissue+%22Check+Finite+cutover+hardware%22+in%3Atitle)
opened by `github-actions[bot]`. Match its release tag, ISO SHA-256 and signed
bootc digest to the authenticated download. Record the hardware model,
provider and results below, including the
[AppArmor checks](#check-apparmor-after-installation). Omit private paths,
usernames, keys and raw logs.

After every check passes, a current member of `closure-labs/super-admins`
with maintain or admin access must post the exact `/decider hardware-pass`
line printed in the issue as a separate, unedited comment. For a failure,
report the failing check and use the corresponding `/decider hardware-fail`
line. The latest eligible decision controls promotion. Closing an issue
cannot supply a pass. Neither comment withdraws an ISO.

For earlier pilots, keep physical results on their original hardware PRs.
**Merging one of those PRs withdraws its ISO.** Record any passing result
on the matching PR and close it without merging.

- Verify Secure Boot, systemd-boot Type #1, and the expected strict composefs
  digest with `bootctl status` and `bootc status --json`.
- Verify unattended TPM unlock and a recovery-key unlock using Dakota's
  documented recovery route on the authorized spare. Keep the key out of
  evidence.
- As two ordinary users, ping the daemon and access the same store path before
  updating, after updating, and after rolling back. Record the exact booted
  digest and the surviving store path.
- Verify that each desktop account has its own editable flake and an active
  Home Manager generation. Open an app you selected and confirm it launches
  again after signing out and back in.

The ISO boots the Finite derivative of the [pinned Dakota stable image](../sources/dakota.json).
Hosted qualification stages the previous Finite derivative from an
offline OCI archive with `bootc switch`. The `updated` phase checks that
distinct deployment. Rollback restores the exact release shipped on the ISO.
For a Finite image, each provider also runs a forward update trial. Once
the previous deployment is staged and the VM has shut down, CI snapshots
the disk, firmware and TPM. The `forward-stage` boot runs the previous
deployment and invokes `bootc switch` against the exact candidate archive
sealed during preparation. The `forward-boot` boot must start the candidate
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
Six offline boots check the shared store, the desktop user's Foundation
flake and persistence of a personal edit. On a seventh boot with networking,
the host signs in to that same account through GDM. The guest checks the
active GNOME Shell Wayland session, automatic Foundation activation and the
installed Home Manager generation. At both interactive logins CI checks the
profile's command and application search paths in GNOME Shell, the user
manager and a login shell. These paths must exist in the environment even
before the first profile is created. After activation, CI checks that the
login shell finds Nix Software Center and GIO discovers its visible launcher
from the active generation.

At both interactive logins the desktop user also builds a unique
fixed-output derivation with substitution disabled.
It reads the system resolver inside a sandbox without sending a DNS query.
The guest verifies that the daemon follows the live resolver through its
read-only `/run` mount and records `resolver-sandbox-verified`. Both stock
receipts must include the graphical checks. Physical display, firmware and
input compatibility still require a hardware test.

Each stock guest checks the files in the activated Home Manager generation
and all its dependencies against the Nix store's registered archive hashes.
This read-only check includes locally built outputs. Cache signature
requirements for new substitutions remain in force. For seven days, download
`finite-gnome-home-closure-PROVIDER-RUN-ATTEMPT` from **Qualify Finite GNOME**.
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
