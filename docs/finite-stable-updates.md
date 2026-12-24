# Update an installed Finite stable system

Use this procedure **only for the direct hop from the previous Finite
stable image to the current stable image**. It becomes available once two
compatible stable releases are public. The first cutover, RCs, GNOME pilots,
Bluefin Classic, Native and Vintage require a
[clean installation](gnome-transition.md). Do not change the origin manually
to qualify a machine for an update.

The helper stages the OS image by its signed digest. It keeps the existing
Nix provider, Foundation seed and user data. An installer refresh with the
same OS digest needs no switch. It does not deliver a new installer payload
to an existing system. The VM trials exercise offline switches and rollback
on a new installation. They cannot guarantee an upgrade on your hardware or
with your current configuration.

## Before staging

1. Back up your data and test recovery. Keep trusted rescue media and the
   disk recovery key accessible off the machine. Confirm that Secure Boot,
   TPM unlock and the installed desktop work. Record the booted digest
   from `sudo bootc status --json` for recovery.
2. Keep the authenticated `finite-publication.json` from your **original
   stable ISO installation**. It identifies the embedded Nix payload that
   stays on disk through later OS updates. Never substitute a later installer
   receipt or use a stable receipt for an RC installation. Releases can
   share an image or payload, so a digest alone cannot prove installation
   history.
3. Use a current trusted checkout of Finite, Python 3.11 or newer, a current
   GitHub CLI signed in to GitHub.com with attestation support, Cosign,
   Skopeo and curl. Use an ordinary account with permission to run sudo.
   Leave the system online and avoid other deployment operations until the
   checks finish.

## Verify and stage

From the checkout root, set `receipt` to your saved file and run the
read-only check. The helper uses noninteractive sudo for local checks,
including the root-owned installer record. Never run the Python program
itself as root.

```bash
receipt="$HOME/finite-install/finite-publication.json"
updater="$PWD/scripts/ci/finite_stable_update.py"
sudo -v
python3 -B "$updater" --installed "$receipt"
```

The check requires GitHub Latest and the signed registry alias to agree.
It authenticates the adjacent releases, their complete asset inventories,
the permanent VM receipts for both providers and both registry signatures.
It compares the running composefs root, bootc, kernel, initramfs, loader,
shim, enrolled MOK, kernel lockdown and Nix installation with the verified
evidence. An installed [XPS camera override](../scripts/dakota/xps9350-webcam/README.md)
blocks an update that changes its qualified kernel or camera pins.

Review the exact target tag and digest against the
[stable release](https://github.com/closure-labs/finite/releases/latest).
To proceed, copy the printed `--stage` arguments onto the same command.
Replace both placeholders below with the reviewed values.

```bash
sudo -v
python3 -B "$updater" --installed "$receipt" --stage TAG sha256:DIGEST
```

The helper rechecks publication before and after `bootc switch`. It never
reboots, rolls back, or removes deployments. If the command stops after
staging starts, inspect `sudo bootc status` before doing anything else.

Before rebooting, especially after a delay, recheck the pending deployment.

```bash
sudo -v
python3 -B "$updater" --installed "$receipt" --check-staged
sudo bootc status
```

Only reboot manually if both checks succeed and the staged digest matches
the reviewed target. Afterwards, check the booted digest, login, network,
Nix daemon and hardware. Keep the previous deployment while you test.

## Withdrawals and recovery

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
