#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."
source scripts/dakota/qualify-dakota-iso-guest.sh

scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT

check_apparmor_entry 'quiet security=apparmor root=LABEL=installed'
for invalid in '' 'security=selinux' 'nosecurity=apparmor' 'apparmor=1' \
    'security=apparmor security=apparmor' 'security=apparmor --' 'security=apparmor lsm=bpf' \
    'security=apparmor apparmor=0' 'apparmor.mode=complain security=apparmor' \
    'security=apparmor systemd.mask=apparmor.service' 'audit=0 security=apparmor' \
    'security=apparmor "security=selinux"'; do
  if check_apparmor_entry "$invalid"; then exit 1; fi
done

release=$scratch/os-release
menu=$scratch/entry.conf
sed 's/@VERSION@/20261212/g' files/dakota/branding/os-release.in > "$release"
printf 'title Finite\n' > "$menu"
check_finite_identity "$release" "$menu"
printf 'title Finite 20261212\n' > "$menu"
check_finite_identity "$release" "$menu"
for field in NAME PRETTY_NAME IMAGE_NAME; do
  sed "/^$field=/s/=.*/=Bluefin/" "$release" > "$scratch/bad"
  if check_finite_identity "$scratch/bad" "$menu"; then exit 1; fi
done
for title in 'title Bluefin' 'title FiniteX' 'version 123' $'title Finite\ntitle Bluefin'; do
  printf '%s\n' "$title" > "$menu"
  if check_finite_identity "$release" "$menu"; then exit 1; fi
done

/usr/bin/python3 - "$scratch" <<'PY'
from pathlib import Path
import sys

directory = Path(sys.argv[1])
guid = '4a67b082-0a4c-41cf-b6c7-440b29bb8c4f'
attributes = b'\x06\x00\x00\x00'
fixtures = {
    'LoaderDevicePartUUID': '301bcc10-cc0b-48e8-a454-db5bcc593020\0',
    'LoaderImageIdentifier': '\\EFI\\BOOT\\grubx64.efi\0',
    'LoaderEntrySelected': 'bootc_dakota-20261208-0.conf\0',
    'MissingTerminator': 'must stay private',
    'EmbeddedTerminator': 'must\0stay private\0',
    'RepeatedTerminator': 'must stay private\0\0',
    'ControlCharacter': 'must stay private\n\0',
    'Oversized': 'x' * 4096 + '\0',
}
for name, text in fixtures.items():
    (directory / f'{name}-{guid}').write_bytes(attributes + text.encode('utf-16-le'))
(directory / f'Short-{guid}').write_bytes(attributes)
(directory / f'OddByteCount-{guid}').write_bytes(attributes + b'\x41\x00\x00\x00\x00')
(directory / f'MalformedUnicode-{guid}').write_bytes(attributes + b'\x00\xd8\x00\x00')
PY

[[ $(efi_string LoaderDevicePartUUID "$scratch") == '301bcc10-cc0b-48e8-a454-db5bcc593020' ]]
[[ $(efi_string LoaderImageIdentifier "$scratch") == '\EFI\BOOT\grubx64.efi' ]]
[[ $(efi_string LoaderEntrySelected "$scratch") == 'bootc_dakota-20261208-0.conf' ]]
for invalid in MissingTerminator EmbeddedTerminator RepeatedTerminator ControlCharacter Oversized Short OddByteCount MalformedUnicode; do
  if efi_string "$invalid" "$scratch" >"$scratch/out" 2>"$scratch/err"; then
    printf 'Accepted malformed EFI value in %s\n' "$invalid" >&2
    exit 1
  fi
  [[ ! -s $scratch/out && $(<"$scratch/err") == 'FINITE_DAKOTA_BOOT_EFI malformed' ]]
done
if efi_string Missing "$scratch" >"$scratch/out" 2>"$scratch/err"; then
  exit 1
fi
[[ ! -s $scratch/out && $(<"$scratch/err") == 'FINITE_DAKOTA_BOOT_EFI unavailable' ]]

# vfat can be mounted over a systemd autofs at the same path.
touch "$scratch/esp" "$scratch/other"
ln -s esp "$scratch/esp-alias"
printf '%s\n' \
  '28 23 0:26 / /efi rw,relatime - autofs systemd-1 rw' \
  "29 28 254:1 / /efi rw,nosuid,nodev,noexec - vfat $scratch/esp-alias rw" \
  "31 23 254:2 / /other rw - ext4 $scratch/other rw" >"$scratch/mountinfo"
findmnt() { command findmnt --tab-file "$scratch/mountinfo" "$@"; }
check_esp_mount "$scratch/esp" /efi
if check_esp_mount "$scratch/other" /efi || check_esp_mount "$scratch/other" /other ||
  check_esp_mount "$scratch/esp" /missing; then
  printf 'Accepted a wrong device, non-VFAT filesystem or missing ESP mount\n' >&2
  exit 1
fi
unset -f findmnt

# Model the kernel's /sys/dev/block links, partition parents and dm slaves.
sysfs="$scratch/sys/dev/block"
nodes="$scratch/dev"
mapper="$scratch/sys/devices/virtual/block/dm-0"
disk="$scratch/sys/devices/pci/virtio0/block/vda"
other="$scratch/sys/devices/pci/virtio1/block/vdb"
mkdir -p "$sysfs" "$nodes" "$mapper/dm" "$mapper/slaves" "$disk/vda1" "$disk/vda2" "$other/vdb2"
ln -s "$mapper" "$sysfs/253:0"
ln -s "$disk/vda1" "$sysfs/254:1"
printf '%s\n' CRYPT-LUKS2-301bcc10cc0b48e8a454db5bcc593020-root >"$mapper/dm/uuid"
printf '1\n' >"$disk/vda1/partition"
printf '2\n' >"$disk/vda2/partition"
printf '2\n' >"$other/vdb2/partition"
printf '254:2\n' >"$disk/vda2/dev"
printf '254:18\n' >"$other/vdb2/dev"
if block_device_number /dev/null || block_device_number "$scratch/missing"; then
  printf 'Accepted a non-block device\n' >&2
  exit 1
fi
block_device_number() {
  case "$1" in
    "$nodes/mapper/root") printf '253:0\n' ;;
    "$nodes/vda1") printf '254:1\n' ;;
    "$nodes/vda2") printf '%s\n' "${root_node_devno:-254:2}" ;;
    "$nodes/vdb2") printf '254:18\n' ;;
    *) return 1 ;;
  esac
}
check_crypt_root() {
  crypt_root_partition "$nodes/mapper/root" "$nodes/vda1" "$sysfs" "$nodes"
}
expect_bad_crypt_root() {
  if check_crypt_root; then
    printf 'Accepted a malformed or mismatched encrypted root topology\n' >&2
    exit 1
  fi
}
expect_bad_crypt_root
ln -s "$disk/vda2" "$mapper/slaves/vda2"
printf '0\n' >"$disk/ro"
printf 'finite-dakota-update' >"$disk/serial"
expect_bad_crypt_root
printf 'finite-dakota-target' >"$disk/serial"
[[ $(check_crypt_root) == "$nodes/vda2" ]]
printf '1\n' >"$disk/ro"
expect_bad_crypt_root
printf '0\n' >"$disk/ro"
printf 'finite-dakota-target\n' >"$disk/serial"
[[ $(check_crypt_root) == "$nodes/vda2" ]]
ln -s "$other/vdb2" "$mapper/slaves/vdb2"
expect_bad_crypt_root
rm "$mapper/slaves/vda2"
expect_bad_crypt_root
rm "$mapper/slaves/vdb2"
ln -s "$disk/vda1" "$mapper/slaves/vda1"
expect_bad_crypt_root
rm "$mapper/slaves/vda1"
ln -s "$disk/vda2" "$mapper/slaves/vda2"
root_node_devno=254:3 expect_bad_crypt_root
printf '%s\n' LVM-301bcc10cc0b48e8a454db5bcc593020 >"$mapper/dm/uuid"
expect_bad_crypt_root
unset -f block_device_number

# Dakota uses a plain key-file slot for recovery and a distinct PCR 7 token.
header='{"keyslots":{"0":{"type":"luks2"},"1":{"type":"luks2"}},
         "tokens":{"0":{"type":"systemd-tpm2","tpm2-pcrs":[7],"keyslots":["1"]}}}'
expected='{"tpmToken":"0","tpmKeyslot":"1","tpmPCRs":[7],"recoveryKeyslot":"0"}'
[[ $(luks_slots <<< "$header") == "$expected" ]]

for invalid in \
  'del(.tokens)' \
  '.tokens["0"]["tpm2-pcrs"] = []' \
  '.tokens["0"]["tpm2-pcrs"] = [0]' \
  '.tokens["0"]["tpm2-pin"] = true' \
  '.tokens["1"] = {"type":"systemd-recovery","keyslots":["0"]}' \
  '.tokens["0"].keyslots = ["1","0"]' \
  'del(.keyslots["1"])' \
  'del(.keyslots["0"])'; do
  if jq -c "$invalid" <<< "$header" | luks_slots; then
    printf 'Accepted unexpected Dakota LUKS metadata after %s\n' "$invalid" >&2
    exit 1
  fi
done

digest="sha256:$(printf 'a%.0s' {1..64})"
status=$(jq -cn --arg digest "$digest" '{
  status:{booted:{image:{imageDigest:$digest,
    image:{transport:"registry", image:("ghcr.io/closure-labs/finite-gnome@" + $digest)}}}}}')
check_native_origin "$status" ghcr.io/closure-labs/finite-gnome
finite_status=$(jq '.status.booted.image.image.image |= sub("finite-gnome"; "finite")' <<< "$status")
check_native_origin "$finite_status" ghcr.io/closure-labs/finite
if check_native_origin "$status" ghcr.io/closure-labs/finite; then exit 1; fi
if check_native_origin "$finite_status" ghcr.io/closure-labs/finite-gnome; then exit 1; fi
for invalid in '.image.transport="oci-archive"' '.image.image="ghcr.io/closure-labs/finite-gnome:stable"' \
    '.image.image=("ghcr.io/projectbluefin/dakota@" + .imageDigest)' \
    '.imageDigest |= sub("a$"; "b")' 'del(.image)' 'del(.imageDigest)'; do
  if check_native_origin "$(jq ".status.booted.image |= ($invalid)" <<< "$status")" ghcr.io/closure-labs/finite-gnome; then
    printf 'Accepted invalid native update origin\n' >&2
    exit 1
  fi
done

# Exercise the real account's generated flake, pin and ownership checks
# separately from the VM. A valid CLI alone cannot qualify a stock desktop.
source scripts/dakota/qualify-iso-home.sh
(
  CREDENTIALS_DIRECTORY=$scratch/credentials
  mkdir "$CREDENTIALS_DIRECTORY"
  home=/home/finite-desktop
  for file in gnome-flatpak.sh gnome-flatpak-frame.py gnome-homebrew.sh; do
    gzip -c "tests/integration/$file" > "$CREDENTIALS_DIRECTORY/$file.gz"
  done
  session() {
    local option
    [[ $* == 'systemd-run --user '* ]] || return 1
    for option in --wait --collect --expand-environment=no --working-directory="$home" \
      --property=Standard{Input,Output,Error}=null --property=RuntimeMaxSec=180 --property=TimeoutStopSec=10; do
      [[ " $* " == *" $option "* ]] || return 1
    done
    case "$step" in
      flatpak-launch) [[ $* == *" /usr/bin/bash -p $destination/gnome-flatpak.sh --wayland" ]] || return 1 ;;
      homebrew-install) [[ $* == *" /usr/bin/bash -p $destination/gnome-homebrew.sh" ]] || return 1 ;;
      *) return 1 ;;
    esac
    calls+=("$step")
    printf 'private test output\n'
    if [[ $step == homebrew-install ]]; then return "$brew_status"; fi
    [[ $failure != "$step" ]]
  }
  for failure in success flatpak-launch homebrew-install homebrew-sandbox homebrew-seed \
    homebrew-catalog homebrew-tap homebrew-formula homebrew-receipt; do
    case $failure in
      homebrew-install) brew_status=99 ;;
      homebrew-sandbox) brew_status=41 ;;
      homebrew-seed) brew_status=42 ;;
      homebrew-catalog) brew_status=43 ;;
      homebrew-tap) brew_status=44 ;;
      homebrew-formula) brew_status=45 ;;
      homebrew-receipt) brew_status=46 ;;
      *) brew_status=0 ;;
    esac
    calls=()
    destination=$scratch/$failure
    result=success
    check_desktop_probes "$destination" > "$scratch/output" || result=$step
    [[ $result == "$failure" && ! -s $scratch/output ]]
    if [[ $failure == flatpak-launch ]]; then
      [[ ${calls[*]} == flatpak-launch ]]
    else
      [[ ${calls[*]} == 'flatpak-launch homebrew-install' ]]
    fi
    [[ $(stat -c %a "$destination") == 755 ]]
    for file in gnome-flatpak.sh gnome-flatpak-frame.py gnome-homebrew.sh; do
      [[ $(stat -c %a "$destination/$file") == 444 ]]
      cmp -s "tests/integration/$file" "$destination/$file"
    done
  done
  calls=()
  for failure in missing invalid empty; do
    probe=$CREDENTIALS_DIRECTORY/gnome-flatpak-frame.py.gz
    case $failure in
      missing) unlink "$probe" ;;
      invalid) printf 'invalid' > "$probe" ;;
      empty) gzip -c </dev/null > "$probe" ;;
    esac
    if check_desktop_probes "$scratch/$failure-probe" > "$scratch/output" 2>&1; then exit 1; fi
    [[ $step == desktop-probes && ${#calls[@]} == 0 && ! -s $scratch/output ]]
  done
)
(
  journalctl() {
    if [[ $* == --sync ]]; then return "${sync_status:-0}"; fi
    [[ $* == '--boot --quiet --no-pager --output=cat _TRANSPORT=kernel + _TRANSPORT=audit' ]] || return 1
    printf '%s\n' "$records"
    return "${journal_status:-0}"
  }
  records=$'kernel started\napparmor="STATUS" comm="nix"\napparmor="DENIED" comm="dynamic"'
  check_apparmor_audit > "$scratch/audit"
  [[ ! -s $scratch/audit ]]
  if sync_status=1 check_apparmor_audit || journal_status=1 check_apparmor_audit ||
     records='' check_apparmor_audit || records='-- No entries --' check_apparmor_audit; then exit 1; fi
  for denial in 'apparmor="DENIED" comm="nix-daemon"' 'apparmor="KILLED" comm="determinate-nix"' \
      'apparmor="ERROR" comm="worker" name="/nix/store/private"' 'avc: denied comm="bwrap"' \
      'apparmor="DENIED" comm="home-manager"' 'apparmor="DENIED" comm="nvim"' \
      'apparmor="DENIED" comm="nami"' 'apparmor="DENIED" name="/run/nami/daemon.sock"' \
      'apparmor="DENIED" name="/run/opengl-driver-32/lib/dri/swrast_dri.so"' \
      'apparmor="DENIED" comm="flatpak"' 'apparmor="DENIED" comm="brew"' \
      'apparmor="DENIED" name="/home/linuxbrew/.linuxbrew/bin/brew"' \
      'apparmor="DENIED" profile="ping"' 'apparmor="DENIED" profile="/usr/lib/snapd/snap-confine"' \
      'audit: audit_lost=1'; do
    if records="kernel started"$'\n'"$denial" check_apparmor_audit > "$scratch/audit" 2>&1; then exit 1; fi
    [[ ! -s $scratch/audit ]]
  done
)
(
  # Retain all three success checks and map only known failure codes.
  session() {
    case "$*" in
      'systemctl --user show -P Result login.service') echo "$outcome" ;;
      'systemctl --user show -P ExecMainStatus login.service') echo "$exit_fixture" ;;
      'systemctl --user show -P ExecMainStartTimestampMonotonic login.service') echo "$start_fixture" ;;
      'systemctl --user is-active --quiet login.service') [[ $login_active == yes ]] ;;
      *) return 1 ;;
    esac
  }
  outcome=success start_fixture=42 login_active=yes
  check_home_unit login.service seed
  [[ $step == seed ]]
  check_home_unit login.service activation
  [[ $step == activation ]]
  if check_home_unit missing.service activation || [[ $step != activation-query ]]; then exit 1; fi
  if start_fixture=0 check_home_unit login.service seed || [[ $step != seed-not-started ]]; then exit 1; fi
  if login_active=no check_home_unit login.service activation || [[ $step != activation-inactive ]]; then exit 1; fi
  if outcome=signal check_home_unit login.service seed || [[ $step != seed-unit ]]; then exit 1; fi
  outcome=exit-code
  for expected in 20:apply 21:configure 22:command 23:busy 24:invalid 25:io 1:exit arbitrary:exit; do
    exit_fixture=${expected%:*}
    if check_home_unit login.service activation || [[ $step != "activation-${expected#*:}" ]]; then exit 1; fi
  done
)
(
  root=$scratch/installed
  mkdir -p "$root/etc/gdm" "$root/nix" "$root/other"
  getent() {
    case "$*" in
      'passwd live') return "${live_status_fixture:-2}" ;;
      'group wheel') echo "wheel:x:10:${members:-finite-desktop}" ;;
      *) return 1 ;;
    esac
  }
  check_live_cleanup "$root"
  for path in /etc/sudoers.d/zz-dakota-live /etc/sudoers.d/zz-finite-nix /etc/polkit-1/rules.d/49-dakota-live.rules \
    /var/lib/AccountsService/users/live /etc/systemd/system/user@.service.d/50-finite-nix.conf \
    /etc/systemd/system/multi-user.target.wants/dakota-installer.service; do
    mkdir -p "$(dirname "$root$path")"
    ln -s missing "$root$path"
    if check_live_cleanup "$root"; then exit 1; fi
    unlink "$root$path"
  done
  if live_status_fixture=0 check_live_cleanup "$root" || live_status_fixture=1 check_live_cleanup "$root" ||
    members=finite-desktop,live check_live_cleanup "$root"; then exit 1; fi
  for key in AutomaticLogin TimedLoginDelay InitialSetupEnable; do
    printf '[daemon]\n %s = live\n' "$key" > "$root/etc/gdm/custom.conf"
    if check_live_cleanup "$root"; then exit 1; fi
  done
  echo '#AutomaticLogin=live' > "$root/etc/gdm/custom.conf"
  check_live_cleanup "$root"

  systemctl() { [[ $* == 'is-active --quiet nix.mount' && ${active:-yes} == yes ]]; }
  findmnt() { [[ $* == "-n -o OPTIONS --mountpoint $root/nix" ]] && printf '%s\n' "$mount_options"; }
  mount_options=rw,nosuid,nodev,relatime
  check_native_store "$root/nix" "$root/nix"
  ln -s nix "$root/alias"
  if active=no check_native_store "$root/nix" "$root/nix" ||
    check_native_store "$root/nix" "$root/alias" || check_native_store "$root/nix" "$root/other"; then exit 1; fi
  for mount_options in rw,nodev rw,nosuid ro,nosuid,nodev rw,nosuid,nodev,noexec $'rw,nosuid,nodev\nrw'; do
    if check_native_store "$root/nix" "$root/nix"; then exit 1; fi
  done
)
# A running user manager alone cannot establish a graphical login.
# Drive the real guest predicates with logind and bus fixtures.
(
  uid=1000
  phase=begin
  common=$'Seat=seat0\nType=wayland\nActive=yes\nRemote=no\n'
  greeter=$common$'Class=greeter\nName=gdm-greeter\nUser=61142\nService=gdm-launch-environment'
  desktop=$common$'Class=user\nName=finite-desktop\nUser=1000\nService=gdm-password'
  loginctl() {
    case "$*" in
      'show-seat seat0 -P ActiveSession') echo c3 ;;
      'show-session c3 '*) printf '%s\n' "$fixture" ;;
      *) return 1 ;;
    esac
  }
  session() {
    case "$*" in
      'systemctl --user is-active --quiet graphical-session.target') [[ ${missing:-} != graphical ]] ;;
      'systemctl --user is-active --quiet gnome-session.target') [[ ${missing:-} != gnome ]] ;;
      'busctl --user call org.freedesktop.DBus /org/freedesktop/DBus org.freedesktop.DBus GetConnectionUnixProcessID s org.gnome.Shell')
        printf '%s\n' "${bus:-u 7654}" ;;
      *) return 1 ;;
    esac
  }
  shell_store() {
    [[ $1 == 7654 && ${missing:-} != store ]]
  }
  owned_executable() {
    case "$*" in
      '7654 1000 /usr/bin/gnome-shell') [[ ${missing:-} != shell ]] ;;
      *' 61142 /usr/bin/gnome-shell') [[ ${missing:-} != greeter ]] ;;
      *) return 1 ;;
    esac
  }
  fixture=$greeter greeter_running
  fixture=${greeter/gdm-greeter/gdm-greeter-2} greeter_running
  if fixture=$greeter missing=greeter greeter_running || fixture=$desktop greeter_running; then exit 1; fi
  for fixture in "${greeter/Active=yes/Active=no}" "${greeter/Remote=no/Remote=yes}" "${greeter/wayland/tty}" \
    "${greeter/greeter/user}" "${greeter/gdm-greeter/gnome-initial-setup}" "${greeter/gdm-launch-environment/gdm-password}" "${greeter/61142/61143}"; do
    if greeter_running; then exit 1; fi
  done
  fixture=$desktop desktop_running
  if fixture=${desktop/password/autologin} desktop_running || [[ $step != login-service ]]; then exit 1; fi
  phase=desktop
  fixture=$desktop desktop_running
  for fixture in "$greeter" "${desktop/Active=yes/Active=no}" "${desktop/seat0/seat1}" \
    "${desktop/Remote=no/Remote=yes}" "${desktop/wayland/tty}" "${desktop/1000/1001}" \
    "${desktop/finite-desktop/another}" "${desktop/password/autologin}" "${desktop/gdm-password/login}"; do
    if desktop_running; then exit 1; fi
  done
  fixture=$desktop
  for missing in graphical gnome shell store; do
    if desktop_running; then exit 1; fi
  done
  unset missing
  for bus in 'u 7655' 'u 0' 'u 7654 extra'; do
    if desktop_running; then exit 1; fi
  done
)
share=$scratch/share
bundle=$scratch/bundle
mkdir -p "$share/foundation/scripts" "$bundle/scripts"
for file in home.py password_manager_requirements.py password-manager-setup; do
  echo "$file" > "$share/foundation/scripts/$file"
  cp "$share/foundation/scripts/$file" "$bundle/scripts/"
done
check_foundation_bundle "$bundle" "$share/foundation"
helper=$bundle/scripts/password-manager-setup
echo changed > "$helper"
if check_foundation_bundle "$bundle" "$share/foundation"; then exit 1; fi
rm "$helper"
if check_foundation_bundle "$bundle" "$share/foundation"; then exit 1; fi
ln -s "$share/foundation/scripts/password-manager-setup" "$helper"
if check_foundation_bundle "$bundle" "$share/foundation"; then exit 1; fi
template=$share/home-manager-template
consumer=$scratch/home-manager
rev=0123456789abcdef0123456789abcdef01234567
mkdir -p "$template/modules"
for file in customize.nix finite-template.json modules/local.nix; do
  echo '{}' > "$template/$file"
done
echo '{"schema":4,"foundation":"bluefin-gnomeos","identity":{"username":"finite-desktop","homeDirectory":"/var/home/finite-desktop"}}' > "$template/profile.json"
pin_consumer() {
  local ref=$1
  jq -cn --arg rev "$rev" --arg ref "$ref" '
    {rev:$rev,narHash:"sha256-example",version:"0.6.0"} +
    (if $ref == "main" then {} elif $ref == "v0.6.0" then {releaseTag:$ref} else {upstreamBranch:$ref} end)' \
    > "$share/foundation-source.json"
  cp "$share/foundation-source.json" "$template/foundation.json"
  jq --arg ref "$ref" '
    {type:"github",owner:"closure-labs",repo:"foundation"} as $repo |
    {root:"r",nodes:{r:{inputs:{foundation:"source"}},source:{
      locked:($repo + {rev,narHash}),original:($repo + {ref:$ref})}}}' \
    "$template/foundation.json" > "$template/flake.lock"
  printf '{\n  inputs = {\n    foundation.url = "github:closure-labs/foundation/%s";\n  };\n}\n' "$ref" > "$template/flake.nix"
  cp -R "$template/." "$consumer"
}
verify_consumer() {
  bash -peuo pipefail -c "$(declare -f check_foundation_pin check_consumer)"$'\ncheck_consumer "$@"' \
    check "$consumer" "$share" "$1" "${2:-/var/home/finite-desktop}" >/dev/null
}
for ref in main v0.6.0 release-0.6; do
  pin_consumer "$ref"
  check_foundation_pin "$template" "$share/foundation-source.json" "$rev"
  verify_consumer "$rev"
done
# Reproduce a broken export as well as an identical installed copy. Comparing
# those files to each other alone would accept a silent switch back to main.
for error in url ref both comment duplicate metadata revision; do
  pin_consumer release-0.6
  case "$error" in
    url|both) sed -i 's|/release-0.6|/main|' "$template/flake.nix" ;;
    comment) sed -i 's/foundation.url/# foundation.url/' "$template/flake.nix" ;;
    duplicate) echo 'foundation.url = "github:closure-labs/foundation/main";' >> "$template/flake.nix" ;;
    metadata) jq 'del(.upstreamBranch)' "$share/foundation-source.json" > "$template/foundation.json" ;;
    revision) sed -i "s/$rev/${rev//0/a}/" "$template/flake.lock" ;;
  esac
  if [[ $error == ref || $error == both ]]; then
    sed -i 's/release-0.6/main/' "$template/flake.lock"
  fi
  cp -R "$template/." "$consumer"
  if check_foundation_pin "$template" "$share/foundation-source.json" "$rev" || verify_consumer "$rev"; then exit 1; fi
done
pin_consumer release-0.6
verify_consumer "$rev"
if verify_consumer "$rev" /home/finite-desktop; then exit 1; fi
jq '.identity.homeDirectory = "/home/finite-desktop"' "$template/profile.json" > "$consumer/profile.json"
verify_consumer "$rev" /home/finite-desktop
if verify_consumer "$rev"; then exit 1; fi
cp "$template/profile.json" "$consumer/profile.json"
if verify_consumer "${rev//0/a}"; then exit 1; fi
for invalid in '.identity.username="root"' '.identity.homeDirectory="/root"' '.foundation="wrong"'; do
  jq "$invalid" "$template/profile.json" > "$consumer/profile.json"
  if verify_consumer "$rev"; then exit 1; fi
done
cp "$template/profile.json" "$consumer/profile.json"
for invalid in '.rev="another"' '.narHash="different"' '.owner="different"'; do
  jq ".nodes.source.locked |= ($invalid)" "$template/flake.lock" > "$consumer/flake.lock"
  if verify_consumer "$rev"; then exit 1; fi
done
cp "$template/flake.lock" "$consumer/flake.lock"
ln -sf "$template/modules/local.nix" "$consumer/modules/local.nix"
if verify_consumer "$rev"; then exit 1; fi
