# Dakota Foundation signed UKI candidate

This x86-64 candidate adds a Unified Kernel Image (UKI) to the Dakota
Foundation desktop. It keeps Dakota's shim, MokManager and signed systemd-boot.
Finite signs the UKI containing Dakota's kernel, initrd, systemd stub and
command line. The signed command line commits to the SHA-512 composefs digest
of the operating system. Each candidate is imported again from its finished
OCI archive and checked against that digest and the expected public signing
certificate. The authenticated root and UKI cover the OS. User data and Nix
state have their own storage and recovery requirements.
[bootc sealed images](https://github.com/bootc-dev/bootc/blob/v1.17.5/docs/src/building/bootc-sealed-images.7.md)

## Building and signing

From a committed checkout, build the unsigned root with the pinned Dakota
base and the Foundation and permissive SELinux layers.

```sh
experiments/dakota-foundation/build-uki-root.sh "$PWD/dakota-uki-root.oci.tar"
```

The [candidate workflow](../../../.github/workflows/dakota-uki-candidate.yml)
builds from protected `main`. Its first job seals with a disposable certificate
and independently verifies the result. The signing job consumes the exact
unsigned archive from that run, signs the UKI with the protected Finite Boot
Signing key, and checks that the authenticated root matches preflight. It
retains the signed OCI archive and its `sealed.json` receipt as a workflow
artifact for hardware qualification.

On a fresh machine, shim must trust the Dakota loader and the UKI signer.
Check both enrollments before testing. The Finite production certificate is
published in this repository. A disposable build requires its own certificate
in the test VM. Production credentials belong exclusively to the protected
signing job. [Finite boot signing identity](../../../sources/boot-signing.json)

## Moving from the split-kernel deployment

Keep the existing disk bootable and qualify a fresh install on a spare disk.
bootc 1.17.5 can reject a mix of split-kernel and UKI deployment origins
when reading boot state. An in-place image switch or a manual ESP edit puts
status, upgrades and rollback at risk. bootc can use a small loader entry to
order its signed UKIs. Verify the active deployment with
`bootc status --json | jq -r .status.booted.composefs.bootType` and expect
`Uki`. [bootc maintainer's migration guidance](https://github.com/bootc-dev/bootc/issues/2556#issuecomment-6073817690)
· [bootc UKI boot entries](https://github.com/bootc-dev/bootc/blob/v1.17.5/crates/lib/src/bootc_composefs/boot.rs#L144-L148)

Dakota's pinned live installer explicitly requests a Type 1 BLS installation.
A physical install needs media that deploys the sealed OCI as a UKI and
places the Dakota shim and signed loader on the new disk's ESP. Preserve
access to the original disk and the verified LUKS recovery credential.
The upstream installer selects PCR 7 under Secure Boot. Binding disk unlock
to UKI measurements such as PCR 11 needs its own update and recovery design.
[Dakota installer boot configuration](https://github.com/projectbluefin/dakota/blob/a1d710dc4462bb57483be21404d64c51c9961b43/files/live-iso/installer/daemon.py#L675-L688)
· [Dakota TPM enrollment](https://github.com/projectbluefin/dakota/blob/a1d710dc4462bb57483be21404d64c51c9961b43/files/live-iso/installer/daemon.py#L559-L570)

Before using an internal daily-driver disk, test the **production-signed**
artifact on a spare disk through installation, encrypted boot with TPM and
recovery unlock, GNOME login, Nix provisioning from an empty store, and
`foundation home apply`. Install a second signed version and verify both the
upgrade and rollback under Secure Boot. Confirm the expected UKI and strict
root digest after each boot. The candidate inherits the pilot's permissive
SELinux policy and its outstanding Nix builder denials. Dakota signing would
require upstream participation. [Foundation and SELinux qualification](../README.md)
· [Dakota UKI tracking issue](https://github.com/projectbluefin/dakota/issues/2017)
