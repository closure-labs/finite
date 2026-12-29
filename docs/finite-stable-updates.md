# Update an installed Finite system to stable

On Finite GNOME with the native `/nix` mount, update the Nix provisioning
kit, Foundation tools, Nami daemon and 64-bit and 32-bit Mesa drivers
**without reinstalling**. The updater keeps your chosen Nix provider,
store, original installation identity, personal flake and Nami selections.

- **Stable installations** can refresh the host even when the OS digest
  stays the same, or stage a direct OS upgrade from the previous compatible
  stable image.
- **Release candidates** can [adopt the stable payload](#adopt-stable-from-a-release-candidate)
  only when already running the identical current stable OS.

This procedure requires two compatible public stable releases. Other RCs,
GNOME pilots, Bluefin Classic, Native and Vintage require a
[clean installation](gnome-transition.md). Do not change the origin manually.
Older installations need this host update before `ujust update` can
advance an account’s Foundation release branch.

## Before staging

1. Back up your data and test recovery. Keep trusted rescue media and the
   disk recovery key accessible off the machine. Confirm that Secure Boot,
   TPM unlock and the installed desktop work. Record the booted digest
   from `sudo bootc status --json` for recovery. Also record the provider
   in `/var/home/nix/.finite-provider` and the Foundation revision in
   `/var/lib/finite-nix/control/foundation.json`.
2. Keep `finite-publication.json` from your **original ISO installation**.
   If you know the exact installer tag, you can download that file again
   from its original release. Never substitute another receipt. Releases
   can share a digest, so the running image alone cannot identify the ISO.
3. Use a current trusted checkout of Finite, Python 3.11 or newer, a current
   GitHub CLI signed in to GitHub.com with attestation support, Cosign,
   Skopeo, curl and `btrfs` from btrfs-progs. Use an ordinary account with
   permission to run sudo. Finish active Nix builds before updating the
   shared runtime. Stay online and avoid concurrent deployment operations.
   The VM trials cannot guarantee an upgrade on your hardware.

## Check the target

From the checkout root, set `receipt` to the original receipt and authenticate
with `sudo -v`. Run the Python helper as your ordinary user. It uses
noninteractive sudo to check the root-owned installer record.

```bash
receipt="$HOME/finite-install/finite-publication.json"
updater="$PWD/scripts/ci/finite_stable_update.py"
sudo -v
```

For stable or previously adopted systems, run the read-only check.

```bash
python3 -B "$updater" --installed "$receipt"
```

### Adopt stable from a release candidate

For the **first** adoption, use the original RC receipt and run this
read-only check instead.

```bash
python3 -B "$updater" --installed "$receipt" --adopt-stable
```

The RC and current stable must match in OS manifest, composefs root and
measured boot files. For example, the December 24, 2026 RC and December
29 stable release share the `sha256:0786c905…` manifest. The updater
verifies the full identities and release evidence on every adoption.
This operation never switches the OS.

Keep `--adopt-stable` on the first `--stage` command below, along with any
required ISO and approved handoff options. After success, Finite records
the original receipt’s hash in root-owned state. Continue using **that RC
receipt** with `--installed` on future updates and omit `--adopt-stable`.

### Review the checks

The check requires GitHub Latest and the signed registry alias to agree.
It authenticates the adjacent releases, their complete asset inventories,
the permanent VM receipts for both providers and both registry signatures.
It compares the running composefs root, bootc, kernel, initramfs, loader,
shim, enrolled MOK, kernel lockdown and Nix installation with the verified
evidence. An installed [XPS camera override](../scripts/dakota/xps9350-webcam/README.md)
blocks an update that changes its qualified kernel or camera pins.
The helper compares Finite’s login scripts and units to the originals from
your installer or the last host update. If you edited them, preserve your
changes and resolve the differences before retrying.

If the updater reports that the OS and Foundation are current, no action
is needed. Otherwise, review the printed `--stage` arguments.

## Stage the verified release

Review the printed tag and digest against the
[stable release](https://github.com/closure-labs/finite/releases/latest).
Replace `TAG` and `sha256:DIGEST` below with the values from the check.
For initial RC adoption, add `--adopt-stable` to your chosen command.

### When the host payload is current

If the printed arguments omit `--iso`, use this command. For a missing
`/usr/local/bin/ujust` on an otherwise current system, it installs the
[Finite integration](../files/dakota/iso/ujust) from the trusted checkout
without downloading the ISO or restarting the services.

```bash
sudo -v
python3 -B "$updater" --installed "$receipt" --stage TAG sha256:DIGEST
```

Continue to [check the result](#check-the-result).

### When the host payload needs updating

If the printed arguments include `--iso`, use the following steps.
In a **separate empty directory**, [download and verify the stable ISO](dakota-physical-pilot.md#download-verify-and-install-dakota).
Stop after verifying the assembled `finite.iso`. Leave the original
`receipt` file intact. Allow extra space beside the ISO for a temporary
copy of its live partition and both compressed archives. The updater also
uses `/var` for the import, a rollback record and the new Nix store paths.

Return to your updater terminal. Set `iso` to the assembled file.
If the check identified System Manager, use the [handoff command](#migrate-from-system-manager)
below.

```bash
iso="$HOME/finite-update/finite.iso"
```

For a host without System Manager, run the following command.

```bash
sudo -v
python3 -B "$updater" --installed "$receipt" --stage TAG sha256:DIGEST --iso "$iso"
```

### Migrate from System Manager

If the check identifies the standalone Foundation 0.7 System Manager
configuration, review `systemctl list-dependencies system-manager.target`
before proceeding. The handoff deactivates the **entire** standalone
configuration, including its user-management and wrapper units.
An administrator must explicitly authorize that change with
`--replace-system-manager`. Use this command in place of the stage
command above.

```bash
sudo -v
python3 -B "$updater" --installed "$receipt" --stage TAG sha256:DIGEST \
  --iso "$iso" --replace-system-manager
```

For **initial RC adoption with this handoff**, use the combined command.

```bash
sudo -v
python3 -B "$updater" --installed "$receipt" --adopt-stable \
  --stage TAG sha256:DIGEST --iso "$iso" --replace-system-manager
```

The updater checks the [exact standalone profile and its managed files](../scripts/ci/finite_system_manager.py).
If you maintain a custom System Manager configuration or have a
separate Nami installer, resolve ownership with its administrator before
retrying. Keep a single owner for the daemon and driver links.

### Check the result

For a payload change, the updater verifies the stable ISO and extracts the
Nix provisioning kit and Foundation archive without mounting it. It
refreshes the selected provider’s runtime and update helpers, imports the
tools into the existing store and updates login integration. If the same
runtime is installed, the new kit still replaces the old one. The updater
refuses a runtime downgrade or an unexpected host configuration. It leaves
local Nix policy and enrolled camera keys alone. Finite’s Nami
service uses `nix-system-graphics` to recreate both driver links and
seeds a signed catalog if needed.

The new installer and the stable updater also provide
`/usr/local/bin/ujust`. During migration the updater uses the integration
from your trusted Finite checkout, so older installations can adopt it
even when their target ISO predates it. The host update leaves each
account’s flake alone.

**If the OS digest stayed the same**, no deployment is staged. Sign out
and back in for the new login environment. Skip to [the host checks](#verify-the-host).

**If the OS digest changed**, the updater activates the host tools before
staging the verified digest with `bootc switch`. It never reboots
automatically. Before rebooting, especially after a delay, recheck the
pending deployment and the active payload.

```bash
sudo -v
python3 -B "$updater" --installed "$receipt" --check-staged
sudo bootc status
```

Only reboot manually if both checks succeed and the staged digest matches
the reviewed target. Afterwards, check the booted digest, login, network,
Nix daemon and hardware. Keep the previous deployment while you test.

### Verify the host

After signing in, check the provider, Foundation revision, daemon and
drivers on either path.

```bash
cat /var/home/nix/.finite-provider
nix --version
nix store info --store daemon
sudo cat /var/lib/finite-nix/control/payload.sha256 /etc/finite-nix/payload.sha256
cat /var/lib/finite-nix/control/foundation.json
systemctl is-enabled nami-daemon.service
systemctl is-active nami-daemon.service
readlink -e /run/opengl-driver /run/opengl-driver-32
nami status --json
command -v ujust
```

Both hashes should match the provisioning kit printed by the updater.
Expect the original provider, a working Nix daemon, the target Foundation
revision, an enabled and active Nami service, two driver directories and
a working catalog.
`ujust` should resolve to `/usr/local/bin/ujust`. In an open Bash terminal,
run `hash -r` or sign in again if it still resolves to `/usr/bin/ujust`.

When ready, run [`ujust update` as each desktop user](configuration.md#follow-the-installed-finite-release)
to update that account’s Foundation input and activate the new Home Manager
generation. `ujust upgrade` has the same effect. A host rollback leaves
any later personal flake changes in place.

## Withdrawals and recovery

If staging or verification fails after changing the host payload, the
updater attempts to restore that change automatically. It leaves pending
OS deployments alone. Check the reported outcome, `sudo bootc status` and
`journalctl -b -u nami-daemon.service` before proceeding.

### Restore the previous host payload

To recover an interrupted handoff or undo a completed host update, use
the same trusted checkout to restore the saved provisioning kit, runtime,
Foundation tools, login files and previous service ownership. This includes
the standalone System Manager configuration if you migrated from it.

```bash
sudo -v
python3 -B "$updater" --rollback-foundation
```

Compare the provider and Foundation revision with your earlier records.
If the previous configuration provided Nami, check its service and driver
links again. Sign out and back in to refresh the environment. This command
leaves bootc deployments and personal files alone. **Do not boot into a
pending deployment after undoing its host update.**

### Recover the OS

Stop if either release disappears, a tag or asset changes, a signature fails,
or a maintainer reports a withdrawal. The helper checks live releases and
signatures. There is no separate revocation feed. A withdrawal cannot
automatically remove an image already on disk. If a suspect deployment is
pending, **do not reboot into it**. Stay on the trusted deployment and seek
recovery guidance before changing the pending state.

If the new OS has booted but fails a check, inspect `sudo bootc status`.
Only roll back if the previous deployment is still trusted and matches the
digest you recorded. With no other staged deployment, run the following
commands and inspect the queued rollback before rebooting manually.

```bash
sudo bootc rollback
sudo bootc status
```

If the machine cannot start, select the trusted prior boot entry or use
your rescue media. Rollback restores an OS deployment. It cannot restore
personal files or reverse all changes under `/var`. Keep your backup and
recovery key private. If the prior release is also withdrawn or cannot be
authenticated, use a verified clean installation.
