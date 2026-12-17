# Dell XPS 13 9350 webcam

This Finite GNOME companion supports the 2024 Lunar Lake XPS 13 9350 on Dakota
stable-20261210, kernel 7.3.8 and libcamera 0.8.0. The Intel CVS bridge makes
the OV02C10 sensor available to the IPU7. WirePlumber publishes it as
**Built-in Front Camera**. The two binary inputs are the kernel module signed
for the target machine and the repaired libcamera library. First boot of
the installed Finite GNOME ISO places the build scripts, patch, sensor tuning
and boot units under `/var/lib/finite-nix/xps9350-webcam`. Copy the directory
to a user-owned working directory before building the two inputs.

```sh
work=$(mktemp -d)
cp -R /var/lib/finite-nix/xps9350-webcam "$work/"
cd "$work/xps9350-webcam"
```

## Finite GNOME first boot

The installed ISO checks the Dell model and both ACPI device IDs before
enabling the system service, sensor tuning and WirePlumber rules for every
user. The rules hide raw IPU7 nodes and the HM1092 infrared feed. An existing
Foundation policy takes precedence. No Home Manager switch or sudo prompt is
needed for new installations.

For a locally built ISO, add `--xps9350-webcam /path/to/intel_cvs.ko /path/to/libcamera.so.0.8`
to `scripts/dakota/build-dakota-iso.sh` when building its offline payload.
Use only independently verified inputs from a trusted build. The image
includes both files in the authenticated offline kit. Keep signing keys off
the ISO. The target must already trust the module signer.

Stock builds contain no external module or patched library. A kernel without
the bridge still needs the signed pair below. The service logs the missing
driver and retries discovery at subsequent boots. An in-image driver takes
priority. Remove the companion using the steps below after confirming native
capture, including a second open after suspend.

## Prepare the two inputs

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
The external driver is qualified against the running kernel's BTF digest.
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
database stay under the machine owner's control.

```sh
sudo systemctl disable finite-xps9350-webcam.service
sudo rm -f /etc/wireplumber/wireplumber.conf.d/50-finite-ipu7.conf \
  /etc/systemd/system/finite-xps9350-webcam.service \
  /etc/systemd/user/wireplumber.service.d/71-finite-xps9350-webcam.conf \
  /etc/libcamera/ipa/softisp/ov02c10.yaml
sudo rm -f /var/lib/finite-xps9350-webcam/{prepare-webcam,intel_cvs.ko,libcamera.so.0.8}
sudo rmdir /var/lib/finite-xps9350-webcam
sudo systemctl daemon-reload
```
