# Dakota Foundation signed UKI candidate

This x86-64 candidate adds a Unified Kernel Image (UKI) to the Dakota
Foundation desktop. It keeps Dakota's shim, MokManager and signed systemd-boot.
Each VM trial signs the UKI with a disposable key. The UKI contains
Dakota's kernel and systemd stub, the branded initramfs, OS identity
and command line. The signed command line
commits to the SHA-512 composefs digest of the operating system.
Each candidate is imported again from its finished
OCI archive and checked against that digest and the trial certificate. The authenticated root and UKI cover the OS. User data and Nix
state have their own storage and recovery requirements.
[bootc sealed images](https://github.com/bootc-dev/bootc/blob/v1.17.5/docs/src/building/bootc-sealed-images.7.md)

## Boot identity

The desktop and boot menu share Finite's `/usr/lib/os-release`. The signer
embeds that file in the UKI's `.osrel` section. bootc reads it to generate
the systemd-boot entry. The pinned Dakota initramfs remains intact in the
image. For the signed `.initrd` section, Finite appends a small CPIO archive
that replaces Plymouth's watermark. The firmware logo and disk unlock
prompt still use Dakota's theme.

The verifier reopens the completed OCI archive and checks the OS identity
and artwork against the repository inputs. It verifies the retained vendor
initramfs against the Dakota pin, reconstructs the branded bytes and checks
the entire `.initrd` section. It also compares `.osrel` with the installed
file and checks the kernel against its original pin.

## AppArmor on the Foundation UKI

AppArmor is on by default for both Nix providers and the clean installer
trial. GNOME OS's `sudo updatectl enable --now apparmor` installs a
[signed add-on](https://gitlab.gnome.org/GNOME/gnome-build-meta/-/blob/ec1fa27342c4f5ae018fe2f06b20d6756ff98a13/elements/gnomeos/signed-boot.bst#L57-62)
for [GNOME OS boot entries](https://gitlab.gnome.org/GNOME/gnome-build-meta/-/blob/ec1fa27342c4f5ae018fe2f06b20d6756ff98a13/files/sysupdate/40-gnomeos-kernel-apparmor.transfer).
Finite uses bootc entries and signs the same `security=apparmor` argument
into each UKI. No `updatectl` step is needed. The kernel selects AppArmor
as its major security module in place of its compiled SELinux default.
The [stock Type 1 installer](../../../docs/dakota-physical-pilot.md#check-apparmor-after-installation)
uses the same selector in the bootc entries for both deployments. It tests
the installed desktop separately from this UKI trial.

Dakota enables `apparmor.service`. The pinned Foundation `home/apparmor`
aspect supplies the kernel argument and verification script through
[apparmor.nix](apparmor.nix). Dakota dropped the common policy package
with Snap in December 2026. Finite restores the matching [AppArmor 4.1.8
policy](../../../files/dakota/apparmor/NOTICE) for both the UKI and the
stock installer. The [adapter](../../../scripts/dakota/dakota_apparmor.py)
expects a Snap-free root and requires the enforcing ping profile. It fails
on a changed Foundation profile declaration or a partial Snap installation.
The older Type 1 rollback retains its original Snap profile, verifier and
loader drop-in. Finite checks the kernel arguments before signing and on
the finished UKI.

The `bluefin-gnomeos` Home Manager hook reports the module and loader
status as an ordinary user. Qualification runs Foundation's stricter
`--verify` check as root on each installed boot, including the clean
installer trial. The VM receives the verifier as a systemd credential
and checks its digest before running it with Dakota's Bash and coreutils.
This works before provisioning and leaves the guest Nix store untouched.

To run Foundation's aspect tests and build the two host inputs from
the repository root, use

```sh
nix build --impure --no-link --print-out-paths --no-update-lock-file --no-write-lock-file \
  --file experiments/dakota-foundation/uki/apparmor.nix check overlay verifier
```

After boot, verify the selection, loader and enforcing ping profile.

```sh
cat /proc/cmdline
cat /sys/kernel/security/lsm
systemctl is-active apparmor.service
sudo cat /sys/module/apparmor/parameters/mode
sudo grep -Fx 'ping (enforce)' /sys/kernel/security/apparmor/profiles
```

Expect one `security=apparmor` argument, `apparmor` in the active module
list, an active loader and mode `enforce`. The vendor policy includes
profiles with different modes. It supplies no dedicated Nix daemon profile.
The [Nix service isolation and sandbox checks](../README.md#native-dakota-service-isolation)
remain required.

## Building and signing

From a committed checkout, build the unsigned root with the pinned Dakota
base and the native Foundation service layer.

```sh
experiments/dakota-foundation/build-uki-root.sh "$PWD/dakota-uki-root.oci.tar"
```

### Disposable community installer test

The standalone NixOS installer test needs its own fresh VM disk. Build its
root separately and seal it with the disposable validation key.

```sh
experiments/dakota-foundation/build-uki-root.sh "$PWD/installer-root.oci.tar" --community-installer
```

This variant creates an empty `/nix` mountpoint on the pinned Dakota image.
It leaves mount creation, users, clients, configuration and service units to
the upstream OSTree installer. Both variants use Dakota's AppArmor policy.
Use the normal Foundation root above to qualify both Nix providers and
their systemd isolation. Keep the standalone trial disk separate from the
Finite provisioning and provider-switch tests.

### Dell XPS 13 9350 with the Intel IPU7 webcam

For the Lunar Lake XPS 9350, add the signed `intel_cvs.ko` and the patched
`libcamera.so.0.8` when building the root. Use the module signed for the
current [Dakota kernel](../../../sources/dakota-uki-verifier.json) with a key trusted by the target laptop. Finite's UKI
signing step signs the boot image. The kernel checks the module signature
separately. The [libcamera build script](../../../scripts/dakota/xps9350-webcam/source-build-libcamera.sh)
accepts an output directory and an optional local source archive.

```sh
experiments/dakota-foundation/build-uki-root.sh "$PWD/dakota-xps9350-root.oci.tar" \
  --xps9350-webcam /path/to/signed/intel_cvs.ko /path/to/patched/libcamera.so.0.8
```

The camera layer verifies the base kernel and library fingerprints, installs
the driver under `/usr/lib/modules/<kernel-release>/updates`, rebuilds the module alias
index, and checks the Intel CVS ACPI alias. It installs the Dell OV02C10
color profile and libcamera 0.8.0 with the camera-stop patch. The resulting
OCI image records the module and library SHA-256 digests in the
`io.finite.camera.intel-cvs.sha256` and `io.finite.camera.libcamera.sha256`
labels. This root can then follow the same sealing and verification process.

To validate only the camera layer against an existing local root, supply a
separate output tag. This step runs offline and uses no signing key.

```sh
experiments/dakota-foundation/build-xps9350-webcam-layer.sh \
  "localhost/finite-dakota-foundation-uki-root:$revision" localhost/finite-xps9350:trial \
  /path/to/signed/intel_cvs.ko /path/to/patched/libcamera.so.0.8
```

### Hosted qualification

[Qualify Finite](../../../.github/workflows/dakota-pilot.yml) exercises
both providers on disposable UKIs. The [trial script](../../../scripts/dakota/qualify-uki-providers.sh)
creates a short-lived signing identity for each VM lifecycle and verifies
each sealed archive against its independently imported root. CI uses no
production boot key. Never enroll trial certificates on physical hardware.

The [released installer](../../../docs/dakota-physical-pilot.md) uses
Dakota's signed Type 1 boot components. Use the attested RC and hardware
checklist for physical acceptance. A UKI trial cannot authorize publication.

## Testing an archive

Use a Linux x86-64 KVM host with rootless Podman, `swtpm`, `e2fsprogs`
and the `seccomp` binding for `/usr/bin/python3` (`python3-seccomp` on Ubuntu).
Run the VM test as a normal user. Put the archive, receipt and matching
public certificate in the working directory under the names below. For
a retained production archive, verify the [published certificate fingerprint](../../../sources/boot-signing.json)
first. Choose a fresh work directory on a filesystem with space for the
extracted OS and guest disks.

```sh
vm_tools=$(nix build --no-link --print-out-paths --file lib/ci-tools.nix vm-tools)
export PATH="$vm_tools/bin:$PATH"
python3 tests/dakota/tpm-qemu.py
python3 scripts/dakota/qualify-uki-vm.py \
    --archive dakota-uki.oci.tar --receipt sealed.json \
    --certificate signer.pem \
    --vm-tools "$vm_tools" --work-dir "$PWD/dakota-uki-vm"
```

The guest installs onto a new virtual disk. The test boots with both signer
certificates, checks the running UKI and root against the receipt, and tries
the same disk with the UKI signer omitted from guest firmware. Pass
`--update-archive` and `--update-receipt` for a second image signed by the
same key to exercise an upgrade and rollback.

The first test checks that the shared Dakota TPM launcher starts QEMU with epoll.
[QEMU's io_uring event loop can stall firmware TPM commands](https://github.com/giantswarm/vm-manager/issues/84).
The launcher blocks only `io_uring_setup` in the QEMU process on TPM boots.
The host kernel settings and the installed OS stay unchanged. Both the
guest and the harness require the boot stub to report PCR 11.

To exercise Nix provisioning in the separate UKI VM, build the payload
from a committed checkout with
`bash scripts/dakota/prepare-kit.sh "$PWD/nix-provisioning"` and pass
`--provisioning-kit "$PWD/nix-provisioning"`. Hosted UKI qualification uses
a verified copy of the payload embedded in the stock ISO. The
[stock installer](../../../docs/dakota-physical-pilot.md) is self-contained.
With Nix provisioned before the switch, Nix 2.35.6 returned `trusted=false`
on the initial image, on the other signed image, and after rollback. Use
`--provision-at updated` to exercise the different case where provisioning
first occurs on the second deployment.
[VM qualification harness](../../../scripts/dakota/qualify-uki-vm.py)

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
[Dakota installer boot configuration](https://github.com/projectbluefin/dakota/blob/6fa94a3d92def77aed4399b71bed0a1d50131c0c/files/live-iso/installer/daemon.py#L896-L911)
· [Dakota TPM enrollment](https://github.com/projectbluefin/dakota/blob/6fa94a3d92def77aed4399b71bed0a1d50131c0c/files/live-iso/installer/daemon.py#L747-L761)

Provision Nix and verify ordinary-user daemon access on the first installed
version before testing an OS update. Finite writes its socket units and build
accounts into the running deployment's `/etc`, while the store and readiness
marker live in persistent `/var`. In the VM, provisioning for the first time
on the successor and rolling back to its unprovisioned predecessor restored
the original signed OS successfully. On that predecessor the client could
no longer connect to the daemon socket. If this applies, select the verified
provisioned version in systemd-boot, then check `findmnt --mountpoint /nix`
and run `nix store info --store daemon` as the desktop user. Returning
to the provisioned successor in the VM restored daemon access with
`trusted=false` without rerunning provisioning. The UKI VM provisioning
script checks the deployment accounts and units before reusing the shared
readiness marker. In this VM, use the same verified payload and provider
to restore missing units on a compatible deployment.
[Provisioning script](../../../scripts/dakota/provision-nix.sh)

Follow the [Dakota UKI tracking issue](https://github.com/projectbluefin/dakota/issues/2017)
for changes to the installer.
