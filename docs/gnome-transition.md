# Prepare for a clean Finite GNOME installation

**A new ISO installation is required.** Vintage, Native and earlier pilot
setups do not provide a supported in-place transition. Do not point a
legacy tag at `ghcr.io/closure-labs/finite-gnome` or use `bootc switch` to
convert a machine. The ISO installs the Nix provider, initial Foundation
configuration and boot services together.

Use a spare computer with a blank test disk. Keep trusted rescue media,
recovery keys and an independent backup off that disk. The installer erases
the target. Disconnect other drives, including the backup, before installing.

## Prove you can restore your work

1. Check that your trusted rescue media boots and you have the original disk
   recovery key, backup passphrase and independent access to your accounts.
   Keep them off both computers and out of support reports.
2. Back up each user's documents, unsynced changes, repositories, app data,
   credentials and personal Home Manager files to encrypted storage. Include
   local Flatpak data and any VM disks you need. On either Dev channel,
   export databases with their own tools, preserve container volumes and
   record tool versions, build steps and project-specific settings.
3. Restore a sample from the independent copy to an empty private directory
   on a trusted system. Open a document, compare it with the original using
   `cmp`, and recover access to a test credential without displaying it.
   Restore a development database into an isolated instance and build a
   representative project from the restored files if you use those tools.
   Check ownership and private file permissions. Resolve any failure first.

## Start with the new desktop

1. [Authenticate the pilot media](dakota-physical-pilot.md#download-verify-and-install-dakota).
   Choose a provider during installation. Keep Secure Boot and encryption on.
2. [Complete first login](dakota-physical-pilot.md#first-desktop-login) with
   a network connection. Confirm the active Home Manager generation before
   adding settings. Run `finite-configure` to select roles.
3. Restore personal data selectively. Keep the freshly installed system
   files, boot entries, Nix store and account-specific Home Manager flake.
   Test any custom modules with `foundation home check` before applying.
4. [Check the hardware](dakota-physical-pilot.md#record-the-result) and
   both unlock methods for this exact image. A deployment rollback on the
   new system cannot recover files erased during installation.
