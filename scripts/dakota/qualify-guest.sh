#!/usr/bin/bash
# Runs only in the dedicated VM, never in a release image or on the runner.
check_secure_boot() {
  local secure_boot=$1 lockdown=$2 efi_bytes flag kernel_log
  # The EFI attributes precede the one-byte Secure Boot value.
  if [[ -r $secure_boot ]] && efi_bytes=$(od -An -tu1 -N5 < "$secure_boot") &&
      read -r _ _ _ _ flag <<< "$efi_bytes" && [[ -n $flag ]]; then
    [[ $flag == 1 ]] || return 1
  else
    # x86 records the EFI Secure Boot state even if runtime reads fail.
    kernel_log=$(journalctl -k -b --no-pager -o cat) || return 1
    grep -Fxq 'Secure boot enabled' <<< "$kernel_log" || return 1
  fi
  grep -Eq '\[(integrity|confidentiality)\]' "$lockdown"
}

type1_boot_evidence() {
  local status=$1 cmdline=$2 evidence digest argument composefs_argument=
  local -a arguments=()
  # bootc serializes the BootType enum as Bls, independently of its CLI spelling.
  evidence=$(jq -ce '
    .status.booted.composefs
    | select(.bootloader == "systemd" and .bootType == "Bls" and .missingVerityAllowed == false)
    | select(.verity | strings | test("^[0-9a-f]{128}$"))
    | {bootType, bootloader, missingVerityAllowed, rootVerity: .verity}
  ' <<< "$status") || return 1
  digest=$(jq -er .rootVerity <<< "$evidence") || return 1
  read -r -a arguments <<< "$cmdline"
  for argument in "${arguments[@]}"; do
    [[ $argument == composefs.digest=* ]] || continue
    [[ -z $composefs_argument ]] || return 1
    composefs_argument=$argument
  done
  [[ $composefs_argument == "composefs.digest=v1-sha512-12:$digest" ]] || return 1
  printf '%s\n' "$evidence"
}

# Local fixtures source the checks without entering the VM service.
if [[ ${BASH_SOURCE[0]} != "$0" ]]; then
  return
fi

set -Eeuo pipefail
[[ $(systemd-detect-virt --vm) =~ ^(qemu|kvm)$ ]]
[[ $(cat /sys/class/dmi/id/product_name) == 'Finite Dakota Qualification' ]]
grep -qw 'finite.dakota.qualify=1' /proc/cmdline

failed() {
  rc=$?
  echo "FINITE_DAKOTA_QUALIFICATION_FAILED line=$1 status=$rc" >&2
  journalctl -b --no-pager -n 120 -u nix.mount -u nix-daemon.socket \
    -u determinate-nixd.socket -u nix-daemon.service -u finite-dakota-nix-state.service \
    -u finite-dakota-nix-runtime.service >&2 || true
  systemctl --no-block poweroff || true
  exit "$rc"
}
trap 'failed "$LINENO"' ERR

payload=/usr/lib/finite/dakota-nix/payload
persistent=/var/lib/finite/nix
work=/var/lib/finite/dakota-qualification
marker=$work/persistence
provider=$(cat "$payload/provider")
runtime=$(cat "$payload/runtime")
phase=standard
if [[ -x /usr/libexec/finite/dakota-qualify-gnome ]]; then
  read -r serial < /sys/class/dmi/id/product_serial
  [[ $serial =~ ^finite-dakota-(baseline|reboot|stage|updated|rolled-back)$ ]]
  phase=${BASH_REMATCH[1]}
fi
[[ $provider == determinate ]]
[[ $runtime =~ ^/nix/store/[0-9a-z]{32}-determinate-nix-[[:alnum:].+-]+$ ]]
check_secure_boot /sys/firmware/efi/efivars/SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c \
  /sys/kernel/security/lockdown

status=$(bootc status --json)
boot_evidence=$(type1_boot_evidence "$status" "$(< /proc/cmdline)")
mountpoint -q /nix
[[ $(stat -c '%d:%i' /nix) == "$(stat -c '%d:%i' "$persistent")" ]]
[[ $(stat -c '%u:%g' "$persistent") == 0:0 && $(cat /nix/.finite-provider) == "$provider" ]]
[[ $(stat -c '%u:%G:%a' /nix/store) == 0:nixbld:1775 ]]
[[ $(readlink "/nix/var/nix/gcroots/finite-dakota-runtimes/${runtime##*/}") == "$runtime" ]]
systemctl is-active --quiet nix-daemon.socket
systemctl is-active --quiet determinate-nixd.socket

install -d -m 0755 "$work"
mapfile -t samples < /usr/lib/finite/dakota-qualification/cache-paths
[[ ${#samples[@]} == 2 && ${samples[0]} =~ ^/nix/store/[0-9a-z]{32}-bash-[A-Za-z0-9+._-]+$ ]]
initial=true
if [[ -e $marker ]]; then
  read -r earlier_boot < "$marker"
  [[ $earlier_boot =~ ^[0-9a-f-]{36}$ && $earlier_boot != "$(cat /proc/sys/kernel/random/boot_id)" ]]
  initial=false
fi
if [[ $phase != standard ]]; then
  [[ ( $phase == baseline && $initial == true ) || ( $phase != baseline && $initial == false ) ]]
fi

# The sandboxed build passes a Nix expression containing literal dollar signs.
user_service=(systemd-run --quiet --wait --pipe --collect --expand-environment=no)

qualify_home_user() {
  local selection=$1 user=$2 expected_uid=$3 home
  home=$(getent passwd "$user" | cut -d: -f6)
  [[ $home == "/var/home/$user" ]]
  local profile=$work/$user.profile.json
  local config=$home/.config/home-manager session=/run/user/$expected_uid
  local generation zsh tool
  local developer_tools='[]'
  local -a roles=()
  local -a user_session=("${user_service[@]}" --uid="$user" --gid="$user" env -i
    "HOME=$home" "USER=$user" PATH=/usr/bin:/bin
    "LOGNAME=$user" "XDG_RUNTIME_DIR=$session"
    "DBUS_SESSION_BUS_ADDRESS=unix:path=$session/bus")
  if [[ $selection == developer ]]; then roles=(developer); fi
  local role_json
  role_json=$(jq -cn '$ARGS.positional' --args "${roles[@]}")

  if [[ $initial == true && ( $phase != baseline || $selection != minimal ) ]]; then
    [[ ! -e $config && ! -L $config ]]
    jq -n --argjson roles "$role_json" \
      '{schema:3,foundation:"bluefin-gnomeos",hardware:"generic-x86_64",roles:$roles,packages:[],capabilities:[],identity:{}}' > "$profile"
    chmod 0644 "$profile"

    # The initializer runs a real systemd user scope. Enable a test account's
    # user manager for this boot without setting GDM or altering login policy.
    systemctl start "user@$expected_uid.service"
    # The wait shell receives the runtime directory as its first argument.
    # shellcheck disable=SC2016
    timeout 30 bash -c 'until [[ -S $1/bus ]]; do sleep 1; done' -- "$session"
    "${user_session[@]}" systemctl --user show-environment > /dev/null
    "${user_session[@]}" "FINITE_PROVISIONED_PROFILE_PATH=$profile" FINITE_NIX_PROVIDER=dakota \
      FOUNDATION_BUILD_MEMORY_MAX=3G \
      timeout --kill-after=30 3900 /usr/libexec/finite/home-first-login < /dev/null >&2
  fi

  for name in flake.nix flake.lock profile.json customize.nix; do
    [[ -f $config/$name && $(stat -c %u "$config/$name") == "$expected_uid" ]]
  done
  cmp -- "$config/profile.json" "$home/.config/finite/profile.json"
  jq -e --argjson roles "$role_json" --arg name "$user" --arg home "$home" '
    .schema == 3 and .foundation == "bluefin-gnomeos" and .roles == $roles
    and .identity.username == $name and .identity.homeDirectory == $home
  ' "$config/profile.json" > /dev/null
  jq -e --arg rev "$foundation_rev" --arg hash "$foundation_hash" '
    . as $lock | $lock.nodes[$lock.nodes[$lock.root].inputs.foundation].locked
    | .owner == "closure-labs" and .repo == "foundation" and .rev == $rev and .narHash == $hash
  ' "$config/flake.lock" > /dev/null

  generation=$(readlink -e "$home/.local/state/home-manager/gcroots/current-home")
  [[ $generation =~ ^/nix/store/[0-9a-z]{32}-[[:alnum:]._+-]+$ && -x $generation/activate ]]
  [[ -x $generation/home-path/bin/foundation ]]
  grep -Fxq 'UnsetEnvironment=GDK_BACKEND' \
    "$home/.config/systemd/user/xdg-desktop-portal-gnome.service.d/20-display-backend.conf"
  if [[ $selection == developer ]]; then
    [[ -x /usr/bin/ghostty && ! -e $generation/home-path/bin/ghostty ]]
    zsh=$(sed -nE 's/^command[[:space:]]*=[[:space:]]*(\/nix\/store\/[a-z0-9]{32}-[^[:space:]]+\/bin\/zsh)[[:space:]]*$/\1/p' \
      "$home/.config/ghostty/config.ghostty")
    [[ -n $zsh && -x $zsh ]]
  fi
  if jq -e '.packages | has("devcontainer")' /usr/share/finite/home-profile-catalog.json >/dev/null; then
    for tool in devcontainer podman-compose just uv; do
      if [[ $selection == developer ]]; then
        [[ -x $generation/home-path/bin/$tool ]]
      else
        [[ ! -e $generation/home-path/bin/$tool ]]
      fi
    done
    if [[ $selection == developer ]]; then
      developer_tools='["devcontainer","podman-compose","just","uv"]'
    fi
  fi

  jq -cn --arg selection "$selection" --arg account "$user" --arg generation "$generation" \
    --argjson developerTools "$developer_tools" \
    --arg profile "$(sha256sum "$config/profile.json" | cut -d' ' -f1)" \
    --arg lock "$(sha256sum "$config/flake.lock" | cut -d' ' -f1)" \
    --arg customization "$(sha256sum "$config/customize.nix" | cut -d' ' -f1)" \
    '{selection:$selection,account:$account,generation:$generation,profileSha256:$profile,
      lockSha256:$lock,customizationSha256:$customization,portalConfiguration:true,
      developerTools:$developerTools}'
}

home_evidence=null
if [[ -e /usr/share/finite/profile.json ]]; then
  jq -e '.schema == 1 and .profile == "finite-gnome" and .foundation == "bluefin-gnomeos"' \
    /usr/share/finite/profile.json > /dev/null
  metadata=/usr/share/finite/foundation-source.json
  foundation_rev=$(jq -er '.rev | select(test("^[0-9a-f]{40}$"))' "$metadata")
  foundation_hash=$(jq -er '.narHash | select(test("^sha256-[A-Za-z0-9+/]{43}=$"))' "$metadata")
  home_evidence=$(jq -cn --arg rev "$foundation_rev" --arg hash "$foundation_hash" \
    '{revision:$rev,narHash:$hash,users:[]}')
fi

accounts=(finite-qa-a finite-qa-b)
for index in "${!accounts[@]}"; do
  user=${accounts[$index]}
  expected_uid=$((39901 + index))
  [[ $(id -u "$user") == "$expected_uid" ]]
  [[ $(id -nG "$user") == "$user" ]]
  home=/var/home/$user
  install -d -o "$user" -g "$user" -m 0700 "$home"
  run_as_user=("${user_service[@]}" --uid="$user" --gid="$user" env -i
    "HOME=$home" "USER=$user" PATH=/usr/bin:/bin)
  [[ $("${run_as_user[@]}" id -u) == "$expected_uid" ]]
  [[ $("${run_as_user[@]}" bash -c 'command -v nix') == /usr/bin/nix ]]
  # No cache access or flakes are needed for this handshake.
  "${run_as_user[@]}" timeout 60 nix store ping --store daemon
  sample=${samples[$index]}
  [[ $sample =~ ^/nix/store/[0-9a-z]{32}-[A-Za-z0-9+._-]+$ ]]
  if [[ $initial == true ]]; then
    # A cold direct store request with zero build jobs must substitute. Keep
    # the shipped cache signature policy and default ordinary-user privileges.
    [[ ! -e $sample ]]
    "${run_as_user[@]}" timeout 300 nix-store --max-jobs 0 --realise "$sample"
  fi
  [[ -e $sample ]]
  build_result=$work/$user.result
  if [[ $initial == true ]]; then
    expr=$(cat <<EXPR
let
  bash = builtins.storePath "${samples[0]}";
  check = builtins.toFile "finite-dakota-sandbox-check.sh" ''
    test ! -e "\$hostSentinel" || exit 91
    # Nix maps the sandbox UID to its allocated build user on the host.
    while read -r inside outside count; do
      if (( EUID >= inside && EUID - inside < count )); then
        printf '%s\n' "\$((outside + EUID - inside))" > "\$out"
        exit 0
      fi
    done < /proc/self/uid_map
    exit 92
  '';
in derivation {
  name = "finite-dakota-qualification-$user";
  system = builtins.currentSystem;
  builder = "\${bash}/bin/bash";
  args = [ check ];
  hostSentinel = "$work/host-only";
}
EXPR
)
    touch "$work/host-only"
    output=$("${run_as_user[@]}" timeout 300 nix build --print-out-paths --no-link --no-substitute --impure --expr "$expr")
    [[ $output =~ ^/nix/store/[0-9a-z]{32}-finite-dakota-qualification-$user$ ]]
    printf '%s\n' "$output" > "$build_result"
  fi
  read -r output < "$build_result"
  read -r builder_uid < "$output"
  if [[ ! $builder_uid =~ ^300(0[1-9]|10)$ ]]; then
    printf 'Sandbox build for %s used unexpected host UID %s\n' "$user" "$builder_uid" >&2
    exit 1
  fi

done

gnome_evidence=null
if [[ $home_evidence != null ]]; then
  # Both cold cache probes must complete before the first Home Manager
  # generation has a chance to fetch either sample as a dependency.
  if [[ $phase == baseline ]]; then
    gnome_evidence=$(/usr/libexec/finite/dakota-qualify-gnome initialize)
  fi
  qualify_home_user minimal finite-qa-a 39901 > "$work/minimal.evidence.json"
  qualify_home_user developer finite-qa-b 39902 > "$work/developer.evidence.json"
  home_evidence=$(jq -c --slurpfile minimal "$work/minimal.evidence.json" \
    --slurpfile developer "$work/developer.evidence.json" '.users = [$minimal[0],$developer[0]]' <<< "$home_evidence")
fi

lifecycle_evidence=null
case "$phase" in
  stage|updated|rolled-back)
    lifecycle_evidence=$(/usr/libexec/finite/dakota-qualify-lifecycle "$phase")
    ;;
esac

if [[ $initial == true ]]; then
  cat /proc/sys/kernel/random/boot_id > "$marker"
fi
receipt=$(jq -cn --arg provider "$provider" --arg runtime "$runtime" --argjson boot "$boot_evidence" \
  --arg bootID "$(cat /proc/sys/kernel/random/boot_id)" --argjson initial "$initial" \
  --arg phase "$phase" --argjson home "$home_evidence" --argjson gnome "$gnome_evidence" \
  --argjson lifecycle "$lifecycle_evidence" \
  '{marker:"FINITE_DAKOTA_QUALIFICATION",value:{schema:1,provider:$provider,runtime:$runtime,
    bootID:$bootID,firstBoot:$initial,secureBoot:true,persistentStore:true,ordinaryUsers:2,coldSubstitutions:$initial,sandboxBuilds:$initial}}
    | .value += $boot
    | if $home == null then . else .value.home = $home end
    | if $phase == "standard" then . else .value.phase = $phase end
    | if $gnome == null then . else .value.gnome = $gnome end
    | if $lifecycle == null then . else .value.lifecycle = $lifecycle end')
printf '%s\n' "$receipt" > /dev/virtio-ports/org.finite.qualification
echo FINITE_DAKOTA_QUALIFICATION_COMPLETE
systemctl --no-block poweroff
