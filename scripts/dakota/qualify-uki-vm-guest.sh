#!/usr/bin/env bash
# Runs only inside the isolated KVM bootstrap or its installed system.
set -Eeuo pipefail
trap 'echo "Finite UKI VM check failed at line $LINENO" >&2' ERR
[[ $(cat /sys/class/dmi/id/product_name) == 'Finite Dakota UKI Test' ]]
finish() {
    local rc=$?
    if [[ -n ${installed_boot:-} ]]; then
        # Keep both journal transports inside the guest. A read error, dropped
        # records or a relevant denial must never produce a clean receipt.
        if journalctl --sync 2>/dev/null &&
            journalctl --boot --quiet --no-pager --output=cat _TRANSPORT=kernel + _TRANSPORT=audit 2>/dev/null |
            awk '
              NF && $0 != "-- No entries --" { seen = 1 }
              /audit(:|\[).*(audit_lost=[1-9]|backlog limit exceeded)/ { bad = 1 }
              /apparmor="(DENIED|KILLED|ERROR)"|avc:[[:space:]]+denied/ &&
                (/\/nix\/|finite[-_]nix|finite-home|\/nami\/|linuxbrew|[Hh]omebrew|[Ff]latpak|snap-confine/ ||
                 /profile="ping"|comm="(nix|determinate-nix|foundation|home-manager|nami|nh"|nvim|bwrap|brew|ruby|gnome-shell|gdm)/) {
                bad = 1
              }
              END { exit (!seen || bad) }
            '; then
            echo FINITE_UKI_VM_AUDIT_COLLECTED
        else
            echo FINITE_UKI_VM_AUDIT_FAILED
            if (( rc == 0 )); then rc=1; fi
        fi
    fi
    echo "FINITE_UKI_VM_EXIT $rc"
    sync
    systemctl --no-block poweroff || true
    exit "$rc"
}
trap finish EXIT

esp_device() {
    lsblk -nrpo NAME,PARTTYPE "$1" | awk '$2 == "c12a7328-f81f-11d2-ba4b-00a0c93ec93b" {print $1}'
}

if [[ $1 == install ]]; then
    grep -qw 'finite.vm.install=1' /proc/cmdline
    udevadm settle
    [[ $(cat /sys/class/block/vdb/serial) == finite-uki-target ]]
    [[ $(blockdev --getsize64 /dev/vdb) == 42949672960 && $(blockdev --getro /dev/vdc) == 1 ]]
    mkdir -p /var/tmp/finite-qa
    candidate=/var/tmp/finite-qa/candidate.oci.tar
    dd if=/dev/vdc of="$candidate" bs=8M status=none
    bootc install to-disk --wipe --generic-image --skip-fetch-check --filesystem btrfs \
        --composefs-backend --bootloader systemd --source-imgref "oci-archive:$candidate" \
        --target-transport oci-archive --target-imgref "$candidate" /dev/vdb
    udevadm settle
    esp=$(esp_device /dev/vdb)
    [[ $esp =~ ^/dev/vdb[0-9]+$ ]]
    mount --mkdir "$esp" /mnt/vmesp
    # Match the upstream Dakota installer’s shim -> systemd-boot fallback.
    fallback=/mnt/vmesp/EFI/BOOT
    mkdir -p "$fallback"
    install -m0644 /usr/lib/dakota/secure-boot/shimx64.efi "$fallback/BOOTX64.EFI"
    install -m0644 /usr/lib/dakota/secure-boot/mmx64.efi "$fallback/mmx64.efi"
    install -m0644 /usr/lib/systemd/boot/efi/systemd-bootx64.efi.signed "$fallback/grubx64.efi"
    sha256sum "$fallback/"* /mnt/vmesp/EFI/Linux/bootc/*.efi
    umount /mnt/vmesp
    exit
fi

[[ $1 =~ ^(verify|stage|rollback|roundtrip|installer-install|installer-verify)$ ]]
# Login's serial getty can hang up ttyS0 while a long upgrade is running.
udevadm settle
[[ -c /dev/virtio-ports/org.finite.qualification ]]
exec >/dev/virtio-ports/org.finite.qualification 2>&1
installed_boot=1
echo FINITE_UKI_VM_CHECK_START
secure_boot=$(mokutil --sb-state)
printf '%s\n' "$secure_boot"
[[ ${secure_boot%%$'\n'*} == 'SecureBoot enabled' && $secure_boot != *'validation is disabled'* ]]
[[ $(findmnt -nr -o FSTYPE --mountpoint /sysroot) == btrfs ]]
findmnt -nr -o OPTIONS --mountpoint / | tr ',' '\n' | grep -x verity=require >/dev/null
cat /sys/kernel/security/lockdown
grep -Eq '\[(integrity|confidentiality)\]' /sys/kernel/security/lockdown
# This credential comes from the host's pinned Foundation build. Check it
# before running the strict probe, including before the first Nix install.
verifier=${CREDENTIALS_DIRECTORY:?}/foundation-apparmor-verify
[[ -s $verifier && $2 =~ ^[a-f0-9]{64}$ ]]
[[ $(sha256sum < "$verifier") == "$2  -" ]]
if ! "$BASH" "$verifier" --verify; then
    echo "AppArmor enforcement check failed" >&2
    exit 1
fi
echo FINITE_UKI_VM_APPARMOR_ENFORCING

# In the hosted lifecycle only the boot that requests rollback is running
# the marked successor. Verify the marker has gone on the next boot.
if [[ -e $CREDENTIALS_DIRECTORY/finite-qa-revision ]]; then
    revision=$(cat "$CREDENTIALS_DIRECTORY/finite-qa-revision")
    [[ $revision =~ ^[0-9a-f]{40}$ ]]
    marker=/usr/share/finite/qa-update
    if [[ $1 == rollback ]]; then
        [[ -f $marker && ! -L $marker ]]
        printf '%s\n' "$revision" | cmp - "$marker"
    else
        [[ ! -e $marker && ! -L $marker ]]
    fi
fi

python3 - <<'PY'
import json
from pathlib import Path
import subprocess

state = json.loads(subprocess.check_output(['bootc', 'status', '--json']))['status']['booted']
cfs = state['composefs']
assert cfs['bootType'] == 'Uki' and cfs['bootloader'] == 'systemd' and cfs['missingVerityAllowed'] is False
cmdline = Path('/proc/cmdline').read_text().split()
assert not {'enforcing=0', 'selinux=0', 'audit=0'}.intersection(cmdline)
assert not Path('/usr/lib/systemd/system/finite-selinux-policy.service').exists()
assert not Path('/usr/lib/systemd/system/finite-nix-relabel.service').exists()
assert cmdline.count('composefs.digest=v1-sha512-12:' + cfs['verity']) == 1
efi = Path('/sys/firmware/efi/efivars')
def variable(name):
    path = efi / (name + '-4a67b082-0a4c-41cf-b6c7-440b29bb8c4f')
    return path.read_bytes()[4:].decode('utf-16-le').rstrip(chr(0))
try:
    pcr = variable('StubPcrKernelImage')
except (OSError, UnicodeError):
    pcr = None
if pcr != '11':
    print('FINITE_UKI_VM_PCR11_FAILED', flush=True)
    raise SystemExit(1)
facts = {name: variable(name) for name in ('LoaderInfo', 'LoaderImageIdentifier', 'StubInfo', 'StubImageIdentifier')}
facts['StubPcrKernelImage'] = pcr
print('Firmware reports', facts, flush=True)
assert facts['LoaderInfo'].startswith('systemd-boot ') and facts['StubInfo'].startswith('systemd-stub ')
assert facts['LoaderImageIdentifier'].replace(chr(92), '/').lower() == '/efi/boot/grubx64.efi'
path = Path(facts['StubImageIdentifier'].replace('\\', '/'))
assert path.as_posix().lower() == '/efi/linux/bootc/bootc_composefs-' + cfs['verity'] + '.efi'
Path('/run/finite-qa-uki-name').write_text(path.name)
print('FINITE_UKI_VM_EVIDENCE ' + json.dumps(dict(manifest=state['image']['imageDigest'], composefs=cfs, **facts)))
PY
esp=$(esp_device /dev/vda)
[[ $esp =~ ^/dev/vda[0-9]+$ ]]
stat /boot/EFI/Linux/bootc >/dev/null
[[ "$esp" -ef $(findmnt -nro SOURCE -t vfat --mountpoint /boot) ]]
digest=$(sha256sum "/boot/EFI/Linux/bootc/$(cat /run/finite-qa-uki-name)")
echo "FINITE_UKI_VM_BOOTED_SHA ${digest%% *}"
cmp /boot/EFI/BOOT/BOOTX64.EFI /usr/lib/dakota/secure-boot/shimx64.efi
cmp /boot/EFI/BOOT/grubx64.efi /usr/lib/systemd/boot/efi/systemd-bootx64.efi.signed
bootctl --esp-path=/boot --no-pager list

media=/dev/disk/by-id/virtio-finite-dakota-nix
kit=/run/finite-qa-kit
control=/var/lib/finite-nix/control
provider=
if [[ -e ${CREDENTIALS_DIRECTORY:?}/finite-nix-provider ]]; then
    provider=$(cat "$CREDENTIALS_DIRECTORY/finite-nix-provider")
    [[ $provider == determinate || $provider == community ]]
fi
if [[ -b $media ]]; then
    [[ $(blockdev --getro "$media") == 1 && $media -ef /dev/disk/by-label/DAKOTANIX ]]
    mount --mkdir -o ro,noload,nodev,nosuid,noexec "$media" "$kit"
    if [[ $1 == installer-* ]]; then
        bash "$kit/community-installer-trial.sh" "$kit" "${1#installer-}"
        umount "$kit"
        exit 0
    elif [[ $1 != roundtrip ]]; then
        [[ ! -e $control/ready ]]
        selection=()
        if [[ -n $provider ]]; then selection=(--provider "$provider"); fi
        bash "$kit/provision-nix.sh" "$kit" "${selection[@]}"
        [[ -e $control/ready ]]
        if [[ -n $provider ]]; then
            install -d -m 0700 /var/lib/finite-uki-qa
            install -m 0400 "$kit/provision-nix.sh" /var/lib/finite-uki-qa/provision-nix.sh
            install -m 0400 "$control/runtime.json" /var/lib/finite-uki-qa/runtime.json
        fi
        if [[ -f $kit/qualify-uki-home.sh ]]; then
            bash "$kit/qualify-uki-home.sh" "$kit"
        fi
        umount "$kit"
        echo FINITE_UKI_VM_NIX_PROVISIONED
    fi
fi
if [[ -e $control/ready ]]; then
    systemctl is-active --quiet nix.mount
    # Unprivileged daemon access and host-visible Nix are Foundation prerequisites.
    info=$(setpriv --reuid=nobody --regid="$(id -g nobody)" --clear-groups \
        env HOME=/ /usr/bin/nix store info --store daemon --json)
    printf '%s\n' "$info"
    jq -e '.url == "daemon" and .trusted == false' <<< "$info" >/dev/null
    echo FINITE_UKI_VM_NIX_UNPRIVILEGED
    if [[ -n $provider ]]; then
        [[ /nix -ef /var/home/nix && $(< /nix/.finite-provider) == "$provider" ]]
        [[ $(jq -er .provider "$control/runtime.json") == "$provider" ]]
        [[ $(< "$control/runtime") == "$(jq -er .runtime "$control/runtime.json")" ]]
        cmp /var/lib/finite-uki-qa/runtime.json "$control/runtime.json"
        source /var/lib/finite-uki-qa/provision-nix.sh
        pid=$(systemctl show --property=MainPID --value finite-nix-daemon.service)
        check_provider_runtime "$pid" "$control/runtime.json" uki
        if [[ $provider == community ]]; then
            [[ ! -e $control/determinate-nixd ]]
            if systemctl is-active --quiet finite-nix-companion.socket; then exit 1; fi
        else
            systemctl is-active --quiet finite-nix-companion.socket
        fi
        if [[ -f /var/lib/finite-uki-qa/home ]]; then
            [[ $(< /var/home/finite-qa/.finite-qa) == foundation ]]
            nix-store --check-validity "$(cat /var/lib/finite-uki-qa/home)"
        fi
        systemctl is-active --quiet finite-nix-prepare.service
        # Check the live private mount namespace. Unit settings alone cannot
        # prove that a bind mount stayed read-only after the daemon started.
        python3 -I - "$pid" <<'PY'
from pathlib import Path
import sys


def verify_mounts(lines):
    required = {path: 'ro' for path in ('/usr', '/var', '/run', '/.finite-nix', '/.os-release-stage')}
    required.update({'/nix': 'rw', '/tmp': 'rw'})
    seen = set()
    for line in lines:
        fields = line.split()
        path = fields[4]
        if path not in required:
            continue
        options = fields[5].split(',')
        if path in seen or required[path] not in options or ('rw' in options and 'ro' in options):
            raise ValueError('Unexpected Nix service mount at ' + path)
        if path == '/tmp' and fields[fields.index('-') + 1] != 'tmpfs':
            raise ValueError('Missing temporary filesystem')
        seen.add(path)
    if seen != required.keys():
        raise ValueError('Missing private mounts ' + str(sorted(required.keys() - seen)))


proc = Path('/proc') / sys.argv[1]
verify_mounts((proc / 'mountinfo').read_text().splitlines())
if (proc / 'root/tmp').samefile('/tmp'):
    raise ValueError('Service shares the host temporary directory')
PY
        cmp "/proc/$pid/root/run/host/os-release" /usr/lib/os-release
        echo "FINITE_UKI_VM_SERVICE_ISOLATED $provider"
        echo "FINITE_UKI_VM_PROVIDER $provider"
    fi
fi
if [[ $1 == roundtrip ]]; then
    [[ -n $provider && -b $media && -f /var/lib/finite-uki-qa/home ]]
    bash "$kit/test-provider-switch.sh" "$kit" "$provider"
    umount "$kit"
fi
case $1 in
  stage)
    [[ $(cat /sys/class/block/vdb/serial) == finite-uki-update && $(blockdev --getro /dev/vdb) == 1 ]]
    manifest=$(cat "${CREDENTIALS_DIRECTORY:?}/finite-uki-update-manifest")
    [[ $manifest =~ ^sha256:[0-9a-f]{64}$ ]]
    install -d -m 0700 /var/lib/finite-uki-qa
    archive="/var/lib/finite-uki-qa/${manifest#sha256:}.oci.tar"
    dd if=/dev/vdb of="$archive" bs=8M status=none
    # Run staging after completion of the ordinary boot job transaction.
    boot_state=$(timeout 120 systemctl is-system-running --wait || true)
    [[ $boot_state == running || $boot_state == degraded ]]
    df -h /sysroot /boot
    bootc switch --transport oci-archive "$archive"
    bootc status --json | jq -cer '.status.staged | select(.composefs.bootType == "Uki" and .composefs.missingVerityAllowed == false) | {manifest: .image.imageDigest, root: .composefs.verity}' | sed 's/^/FINITE_UKI_VM_STAGED /'
    ;;
  rollback)
    bootc rollback
    bootc status --json | jq -e '.status.rollbackQueued == true' >/dev/null
    ;;
esac
