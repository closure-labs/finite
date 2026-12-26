# Dell XPS 13 9350 webcam

The Finite ISO includes the Intel CVS bridge and patched libcamera for
the Lunar Lake Dell XPS 13 9350. The bridge exposes the OV02C10 sensor to the
IPU7. WirePlumber publishes **Built-in Front Camera** for all users.

## Installation with Secure Boot

Leave Secure Boot enrollment selected. On a matching XPS without the native
bridge, the installer offers to enroll the missing Dakota boot and Finite IPU7
camera keys together. Check the proposed keys in MokManager before confirming.
The camera key is specific to this build. A fresh ISO can have a different
signer. Other models continue to use Dakota's normal enrollment.

First boot checks the Dell model and both ACPI IDs. It installs the camera
service, tuning and WirePlumber rules before login. The rules filter raw IPU7
capture nodes and the HM1092 infrared feed. An existing Foundation policy takes
precedence. No Home Manager switch or separate driver build is needed.

To check enrollment for this ISO, run
`mokutil --test-key /etc/finite-nix/finite-ipu7.der`. If you declined enrollment,
verify the certificate against your trusted installation media before using
`sudo mokutil --import /etc/finite-nix/finite-ipu7.der` and confirming at reboot.
The service retries the driver on the next boot. Keep Secure Boot enabled.

## Image build

The hosted qualifier keeps the verified Type #1 base filesystem in private
scratch for `build-camera.sh` and removes it before packaging. Local ISO builds
import the verified base OCI archive. Both Nix providers receive the same
offline kit. Nix uses the repository lock and pinned upstream source archives.

- `ci-kernel.nix` reads the kernel release and expected SHA-256 digests from
  `sources/dakota-uki-verifier.json`. It checks the Dakota kernel, its BTF
  type data, the build configuration, the IPU bridge and the Linux source tarball. This build disables symbol versioning, so the helper can
  reconstruct the required export information from the actual kernel.
  It checks the compiled module's ABI, dependencies and ACPI alias.
- `ci-libcamera.nix` applies the pending-request fix to libcamera 0.8.0.
  The build checks dependencies, relocations and the patched version in
  a network-isolated container of the verified base.
- `camera-signing.py` creates a temporary module-only key in memory-backed
  storage and uses the kernel's `sign-file` with SHA-512. It removes the
  private key after signing. The ISO builder verifies the detached signature
  with the exact public certificate in the kit. The installer binds its
  enrollment request to that certificate's digest. See the
  [kernel signing guide](https://docs.kernel.org/admin-guide/module-signing.html)
  and [shim's module-only key usage](https://documentation.ubuntu.com/security/security-features/platform-protections/secure-boot/).

The installed kit lives in `/var/lib/finite-nix/xps9350-webcam`. Its three
binary additions are `intel_cvs.ko`, `libcamera.so.0.8` and `finite-ipu7.der`.
The ISO delivers the kit at installation time. A bootc update alone does
not add the kit to an older installation.

A changed kernel or userspace pin requires requalification. When Dakota
ships the bridge, verify native capture twice and after suspend. Then remove
the external driver build and enrollment step. The boot service already
prefers the native driver. Retire the library override separately once the
stock library passes the repeated capture test.

## Optional local override

For a custom ISO with an independently qualified driver, supply
`--xps9350-webcam /path/to/intel_cvs.ko /path/to/libcamera.so.0.8` to
`scripts/dakota/build-dakota-iso.sh`. This option requires a pre-enrolled
signer. Keep its private key off the ISO. For a manual build, use this directory
in a checkout or copy the installed kit to a writable directory. A standalone
copy of the source scripts also needs `sources/dakota-uki-verifier.json` from
the matching Finite revision beside `install.sh`.

Reuse an already qualified signed module on a machine that trusts its signer.
For a new build, use the source and prepared build directory for the exact
Dakota kernel, including its configuration and matching `Module.symvers`.
Run these commands as the development user. The external module build selects
`CONFIG_VIDEO_INTEL_CVS=m`. The upstream kernel change makes this the default
when the IPU driver is built as a module. [Linux CVS selection change](https://github.com/torvalds/linux/commit/3b266ee2a63b5b71c44c7550261e172a3ff5703e)

```sh
mkdir -p out
./source-build-intel-cvs.sh "$kernel_source" "$kernel_build" "$PWD/out/intel_cvs.ko"
"$kernel_build/scripts/sign-file" sha512 "$signing_key" "$signing_cert_der" out/intel_cvs.ko
mokutil --test-key "$signing_cert_der"
```

Build the camera library in a matching x86-64 development environment with
the native compiler, the target's development headers and pkg-config files
(including EGL/GLES, libjpeg, static libyuv, GnuTLS, libudev and libyaml), Meson, Ninja,
libcamera's Python build dependencies and patchelf. The source archive can
also be supplied as a second argument for an offline build. The patch
finishes outstanding capture requests when the software ISP is stopped.
The build checks the SONAME and runtime dependencies against the host
library. [libcamera stop fix](https://patchwork.libcamera.org/patch/29065/)

```sh
./source-build-libcamera.sh "$PWD/out"
sudo bash install.sh out/intel_cvs.ko out/libcamera.so.0.8
```

The installer stores both artifacts under root ownership in
`/var/lib/finite-xps9350-webcam`. At boot, the preparation service loads the
bridge before desktop sessions. It selects a matching in-image driver first.
The external driver loads when its module hash, kernel release and the
running kernel's BTF digest match the installed kit.
WirePlumber uses the patched library while the native libcamera and
libcamera-base fingerprints match the qualified versions. A different
userspace build uses the image's own libraries until requalified. The OV02C10
profile in `/etc/libcamera/ipa/softisp/` applies the sensor's black level
and a 10% reduction in the linear green channel.

## Verify after a reboot

```sh
systemctl status finite-xps9350-webcam.service
readlink /sys/bus/i2c/devices/i2c-INTC10DE:00/driver
readlink /sys/bus/acpi/devices/OVTI02C1:00/physical_node/driver
journalctl --user -b -u wireplumber.service -o cat | rg 'finite-stop29065|Using tuning file'
wpctl status | rg 'Built-in Front Camera'
```

On the qualified build the drivers should be `intel_cvs` and `ov02c10`.
The WirePlumber journal should show `v0.8.0+finite-stop29065` and
`ov02c10.yaml`. Check movement in the Firefox preview, close it, and open
it again. Use the unfiltered preview to check the camera independently of
website background effects.

To remove the companion, disable the boot unit, remove the files installed
below and reboot at a convenient time. Secure Boot and its existing trust
database stay under the machine owner's control. If the module-only MOK is
no longer needed, check its fingerprint and use `sudo mokutil --delete
/etc/finite-nix/finite-ipu7.der` followed by confirmation in MokManager.

```sh
sudo systemctl disable finite-xps9350-webcam.service
sudo rm -f /etc/wireplumber/wireplumber.conf.d/50-finite-ipu7.conf \
  /etc/systemd/system/finite-xps9350-webcam.service \
  /etc/systemd/user/wireplumber.service.d/71-finite-xps9350-webcam.conf \
  /etc/libcamera/ipa/softisp/ov02c10.yaml
sudo rm -f /var/lib/finite-xps9350-webcam/{prepare-webcam,intel_cvs.ko,kernel.sha256,libcamera.so.0.8}
sudo rmdir /var/lib/finite-xps9350-webcam
sudo systemctl daemon-reload
```
