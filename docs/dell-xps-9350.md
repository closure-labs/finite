# Dell XPS 13 9350

Finite uses the pinned kernel and modules from its Bluefin base. Check the
running kernel with `uname -r` before investigating a driver. Keep the previous
deployment when switching signed channels. [Install and update](installation.md)

## Optional Home Manager display policy

At first login, Finite uses the Dell/XPS DMI identity to select the
`dell-xps-9350-intel` Home Manager aspect. The aspect applies these settings to
the internal panel.

- `1920x1200@120.000+vrr` on AC
- `1920x1200@60.000` on battery
- Automatic GNOME ambient brightness

The service verifies the DMI identity before changing the panel and skips
external or complex layouts. Edit and check it from your user account.

```console
$EDITOR ~/.config/finite/dell-xps-9350-panel.conf
systemctl --user restart finite-dell-xps-9350-panel.service
systemctl --user status finite-dell-xps-9350-panel.service
gdctl show --modes --properties
```

## IPU7 camera

Driver availability depends on the selected upstream kernel. Check the CVS
bridge, IPU bridge, IPU7, IPU7 ISYS and OV02C10 modules and camera graph.

```console
uname -r
for module in intel_cvs ipu_bridge intel_ipu7 intel_ipu7_isys ov02c10; do
  modinfo -n "$module"
  modinfo -F intree "$module"
  modinfo -F signer "$module"
done
journalctl -k -b | rg -i 'ipu7|intel.cvs|ipu-bridge|ov02c10|camera'
cam -l
wpctl status
```

Finite's IPU6/IPU7 browser aspect selects the PipeWire camera source exposed
by WirePlumber. In native Firefox, including Nix Firefox, check
`media.webrtc.camera.allow-pipewire` in `about:config`. In Chromium and
Ungoogled Chromium, check `chrome://flags/#enable-webrtc-pipewire-camera`.
[Browser setup on the Finite GNOME pilot](dakota-physical-pilot.md#browser-camera-capture-on-intel-ipu6-and-ipu7)

Module paths should match the running release and signatures should match the
upstream provider. In-tree camera modules report `intree` as `Y`.
[Secure Boot checks](dell-xps-9350-secure-boot.md)
