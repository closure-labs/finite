# Dell XPS 13 9350 Secure Boot status

Finite retains the pinned Bluefin kernel and modules and their upstream
signatures. Secure Boot uses the upstream Bluefin and Fedora trust model.
Native boots also verify a separately signed UKI.
[Native boot signing](boot-signing.md)

## Verify installed modules

```console
release=$(uname -r)
for module in intel_cvs ipu_bridge intel_ipu7 intel_ipu7_isys ov02c10; do
  path=$(modinfo -k "$release" -F filename "$module")
  printf '%s: %s\n' "$module" "$path"
  modinfo -k "$release" -F intree "$module"
  modinfo -k "$release" -F signer "$module"
done
```

Check the running release and upstream signer for each module. In-tree camera
drivers use `/lib/modules/$release/kernel/` and report `intree` as `Y`. Check
other module providers against their own paths and signatures.

## Verify runtime binding

```console
readlink -f /sys/bus/i2c/devices/i2c-INTC10DE:00/driver
readlink -f /sys/bus/i2c/devices/i2c-OVTI02C1:00/driver
cam -l
journalctl -k -b --no-pager | \
  rg -i 'ipu7|intel.cvs|ipu-bridge|ov02c10|module verification'
```

Recheck the release, provider paths, signatures and camera capture after
updating the approved upstream image.
