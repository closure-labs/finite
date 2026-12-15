#!/usr/bin/env bash
# Query the kernel's loaded SELinux policy. Works in permissive and enforcing mode.
# Run on the Dakota policy candidate with permission to query selinuxfs.
set -euo pipefail

selinuxfs=/sys/fs/selinux
[[ -r "$selinuxfs/class/process/index" ]] || {
  echo 'The loaded SELinux policy is unavailable.' >&2
  exit 1
}

query() {
  local operation=$1 source=$2 target=$3 class=$4 fd reply
  local index
  index=$(< "$selinuxfs/class/$class/index")
  # selinuxfs transactions return the response on the same descriptor.
  exec {fd}<>"$selinuxfs/$operation" || return 1
  local request="$source $target $index"
  if [[ $# == 5 ]]; then
    request+=" $5"
  fi
  printf '%s' "$request" >&"$fd" || return 1
  IFS= read -r -d '' reply <&"$fd" || [[ -n "$reply" ]] || return 1
  exec {fd}>&-
  printf '%s\n' "$reply"
}

transition() {
  local domain=$1 entrypoint=$2 expected=$3 context
  context=$(query create "system_u:system_r:$domain:s0" "system_u:object_r:$entrypoint:s0" process)
  [[ "$context" == "system_u:system_r:$expected:s0" ]] || {
    printf 'Expected %s executing %s to enter %s, got %s\n' "$domain" "$entrypoint" "$expected" "$context" >&2
    exit 1
  }
}

permission() {
  local expected=$1 domain=$2 target=$3 class=$4 perm=$5
  local reply allowed flags bit actual=deny
  local source="system_u:system_r:$domain:s0"
  if [[ "$domain" == *:* ]]; then
    source=$domain
  fi
  local target_context="system_u:$target:s0"
  if [[ "$target" == *:*:*:* ]]; then
    target_context=$target
  fi
  reply=$(query access "$source" "$target_context" "$class")
  read -r allowed _ _ _ _ flags <<< "$reply"
  [[ "$allowed" =~ ^[0-9a-fA-F]+$ && "$flags" =~ ^[0-9a-fA-F]+$ ]]
  bit=$(< "$selinuxfs/class/$class/perms/$perm")
  if (( (16#$allowed >> (bit - 1)) & 1 )); then
    actual=allow
  fi
  # A permissive domain could perform operations outside the returned access vector.
  if [[ "$actual" != "$expected" ]] || (( 16#$flags & 1 )); then
    printf '%s %s:%s %s expected %s, got %s (domain flags %s)\n' \
      "$domain" "$target" "$class" "$perm" "$expected" "$actual" "$flags" >&2
    exit 1
  fi
}

for manager in init_t kernel_t; do
  transition "$manager" finite_nix_daemon_exec_t finite_nix_supervisor_t
  transition "$manager" finite_nix_worker_exec_t finite_nix_daemon_t
  transition "$manager" finite_nix_community_exec_t "$manager"
  permission allow "$manager" system_r:finite_nix_supervisor_t process transition
  permission allow "$manager" system_r:finite_nix_daemon_t process transition
done
transition finite_nix_supervisor_t finite_nix_runtime_exec_t finite_nix_daemon_t
transition finite_nix_daemon_t bin_t finite_nix_build_t
transition finite_nix_daemon_t finite_nix_store_file_t finite_nix_build_t
transition finite_nix_daemon_t finite_nix_runtime_exec_t finite_nix_build_t
transition finite_nix_daemon_t finite_nix_community_exec_t finite_nix_build_t
transition finite_nix_daemon_t finite_nix_worker_exec_t finite_nix_daemon_t
permission allow finite_nix_daemon_t object_r:finite_nix_worker_exec_t file execute_no_trans
permission deny finite_nix_daemon_t object_r:finite_nix_worker_exec_t file write
for perm in execute entrypoint write; do
  permission deny finite_nix_build_t object_r:finite_nix_worker_exec_t file "$perm"
done
transition finite_nix_daemon_t finite_nix_hook_exec_t finite_nix_daemon_t
permission allow finite_nix_daemon_t object_r:finite_nix_hook_exec_t file execute_no_trans
permission deny finite_nix_build_t object_r:finite_nix_hook_dir_t dir search
permission deny finite_nix_build_t object_r:finite_nix_hook_exec_t file execute
permission deny finite_nix_build_t object_r:finite_nix_hook_exec_t file entrypoint
permission deny finite_nix_build_t object_r:finite_nix_store_t dir add_name
# Confine the activation manager before executing either Nix client.
activation=user_u:user_r:user_t:s0
permission allow init_t system_r:init_t process setexec
permission allow init_t "$activation" process transition
permission allow init_t "$activation" process2 nnp_transition
permission allow "$activation" object_r:bin_t file entrypoint
permission allow "$activation" object_r:init_exec_t file execute_no_trans
permission allow "$activation" object_r:finite_nix_config_t file read
permission deny "$activation" object_r:finite_nix_config_t file write
permission deny "$activation" object_r:finite_nix_state_t file read
permission deny init_t object_r:finite_nix_socket_t sock_file write
permission deny init_t object_r:finite_nix_config_t file read
client=unconfined_u:unconfined_r:unconfined_t:s0
for type in finite_nix_runtime_exec_t finite_nix_community_exec_t; do
  permission deny init_t "object_r:$type" file execute
  permission allow "$activation" "object_r:$type" file execute_no_trans
  permission deny "$activation" "object_r:$type" file write
  [[ $(query create "$activation" "system_u:object_r:$type:s0" process) == "$activation" ]]
  client_context=$(query create "$client" "system_u:object_r:$type:s0" process)
  [[ "$client_context" == "$client" ]] || { echo "Ordinary client would enter $client_context" >&2; exit 1; }
done

check_named_type() {
  local creator=$1 parent=$2 class=$3 name=$4 expected=$5 context
  context=$(query create "system_u:system_r:$creator:s0" "system_u:object_r:$parent:s0" "$class" "$name")
  [[ "$context" == "system_u:object_r:$expected:s0" ]] || { echo "$name would receive $context" >&2; exit 1; }
}

for creator in init_t kernel_t; do
  check_named_type "$creator" finite_nix_companion_state_t sock_file determinate-nixd.socket finite_nix_socket_t
done
check_named_type finite_nix_supervisor_t finite_nix_companion_state_t sock_file determinate-nixd-logger.socket finite_nix_logger_socket_t
check_named_type finite_nix_daemon_t finite_nix_state_root_t file gc.lock finite_nix_state_t
for entry in active-builds temproots userpool; do
  check_named_type finite_nix_daemon_t finite_nix_state_root_t dir "$entry" finite_nix_state_t
done
check_named_type finite_nix_daemon_t finite_nix_state_root_t dir gc-socket finite_nix_gc_socket_dir_t
check_named_type finite_nix_daemon_t finite_nix_gc_socket_dir_t sock_file socket finite_nix_gc_socket_t
check_named_type finite_nix_daemon_t finite_nix_gc_socket_dir_t sock_file other finite_nix_gc_socket_dir_t
for perm in bind listen accept connectto; do
  permission allow finite_nix_daemon_t system_r:finite_nix_daemon_t unix_stream_socket "$perm"
done
for peer in finite_nix_build_t finite_nix_supervisor_t user_u:user_r:user_t:s0; do
  permission deny "$peer" system_r:finite_nix_daemon_t unix_stream_socket connectto
done
for perm in create setattr unlink write; do
  permission allow finite_nix_daemon_t object_r:finite_nix_gc_socket_t sock_file "$perm"
  permission deny finite_nix_daemon_t object_r:finite_nix_gc_socket_dir_t sock_file "$perm"
  permission deny finite_nix_daemon_t object_r:finite_nix_state_root_t sock_file "$perm"
  for peer in finite_nix_build_t finite_nix_supervisor_t user_u:user_r:user_t:s0; do
    permission deny "$peer" object_r:finite_nix_gc_socket_t sock_file "$perm"
  done
done
permission allow finite_nix_daemon_t object_r:finite_nix_store_t dir lock
permission deny finite_nix_build_t object_r:finite_nix_store_t dir lock
permission deny finite_nix_supervisor_t object_r:finite_nix_store_t dir lock
permission deny finite_nix_daemon_t object_r:ephemeral_port_t tcp_socket name_connect
check_named_type finite_nix_daemon_t finite_nix_state_root_t dir gcroots finite_nix_gcroot_t
check_named_type finite_nix_daemon_t finite_nix_gcroot_t dir auto finite_nix_auto_gcroot_t
check_named_type finite_nix_daemon_t finite_nix_gcroot_t dir per-user finite_nix_user_root_index_t
for perm in getattr open read search; do
  permission allow finite_nix_daemon_t object_r:finite_nix_runtime_gcroot_t dir "$perm"
  permission allow finite_nix_daemon_t object_r:finite_nix_user_root_index_t dir "$perm"
  permission allow user_u:user_r:user_t:s0 object_r:finite_nix_user_root_index_t dir "$perm"
done
permission deny finite_nix_daemon_t object_r:var_t dir read
permission deny finite_nix_supervisor_t object_r:finite_nix_user_root_index_t dir read
permission deny finite_nix_build_t object_r:finite_nix_user_root_index_t dir read
for subject in finite_nix_daemon_t finite_nix_build_t finite_nix_supervisor_t user_u:user_r:user_t:s0; do
  for perm in add_name remove_name write rmdir; do
    permission deny "$subject" object_r:finite_nix_runtime_gcroot_t dir "$perm"
    permission deny "$subject" object_r:finite_nix_user_root_index_t dir "$perm"
  done
done
permission allow finite_nix_daemon_t object_r:finite_nix_logger_socket_t sock_file write
permission allow user_u:user_r:user_t:s0 object_r:finite_nix_socket_t sock_file write
permission deny user_u:user_r:user_t:s0 object_r:finite_nix_logger_socket_t sock_file write

permission allow finite_nix_supervisor_t system_r:finite_nix_daemon_t process transition
# The store daemon discovers runtime GC roots. Its supervisor must not
# acquire access to other services' procfs entries to take system snapshots.
for peer in init_t kernel_t unconfined_service_t; do
  permission deny finite_nix_supervisor_t "system_r:$peer" dir search
  permission deny finite_nix_supervisor_t "system_r:$peer" file read
  permission deny finite_nix_supervisor_t "system_r:$peer" lnk_file read
done
for type in finite_nix_state_t finite_nix_cache_t; do
  for perm in lock map open create unlink write; do
    permission allow finite_nix_daemon_t "object_r:$type" file "$perm"
  done
done
permission allow finite_nix_daemon_t object_r:finite_nix_gcroot_t dir add_name
for perm in create rename unlink; do
  permission allow finite_nix_daemon_t object_r:finite_nix_auto_gcroot_t lnk_file "$perm"
done
for client_domain in user_u:user_r:user_t:s0 finite_nix_build_t; do
  permission deny "$client_domain" object_r:finite_nix_auto_gcroot_t lnk_file create
  permission deny "$client_domain" object_r:finite_nix_build_log_t file write
done
permission allow finite_nix_daemon_t object_r:finite_nix_build_log_t file create
permission allow finite_nix_daemon_t object_r:finite_nix_build_log_t file write
permission allow user_u:user_r:user_t:s0 object_r:finite_nix_build_log_t file read
permission allow finite_nix_daemon_t object_r:finite_nix_socket_t sock_file write
# A build gets its inherited log descriptor, never a login terminal.
pty=$(query create system_u:system_r:finite_nix_daemon_t:s0 system_u:object_r:devpts_t:s0 chr_file)
[[ $pty == system_u:object_r:finite_nix_pty_t:s0 ]]
permission allow finite_nix_daemon_t object_r:ptmx_t chr_file open
permission allow finite_nix_daemon_t object_r:finite_nix_pty_t chr_file setattr
permission allow system_u:object_r:finite_nix_pty_t:s0 object_r:devpts_t filesystem associate
permission allow finite_nix_build_t object_r:finite_nix_pty_t chr_file read
permission allow finite_nix_build_t object_r:finite_nix_pty_t chr_file write
permission deny finite_nix_build_t object_r:finite_nix_pty_t chr_file open
permission deny finite_nix_build_t object_r:finite_nix_pty_t chr_file ioctl
permission deny finite_nix_build_t object_r:ptmx_t chr_file open
permission allow finite_nix_daemon_t object_r:devtty_t chr_file getattr
for terminal in devpts_t user_devpts_t tty_device_t console_device_t device_t; do
  for subject in finite_nix_daemon_t finite_nix_supervisor_t finite_nix_build_t; do
    for perm in open read write ioctl setattr; do
      permission deny "$subject" "object_r:$terminal" chr_file "$perm"
    done
  done
done
permission allow init_t object_r:finite_nix_rootfs_t dir mounton
permission deny init_t object_r:finite_nix_rootfs_t dir add_name
permission deny init_t object_r:finite_nix_rootfs_t file write
permission deny init_t object_r:finite_nix_rootfs_t lnk_file read
permission allow init_t object_r:finite_nix_os_release_link_t lnk_file read
permission deny user_u:user_r:user_t:s0 object_r:finite_nix_os_release_link_t lnk_file read
for subject in init_t finite_nix_daemon_t finite_nix_supervisor_t finite_nix_build_t; do
  for perm in create write unlink link rename setattr; do
    permission deny "$subject" object_r:finite_nix_os_release_link_t lnk_file "$perm"
  done
done
permission allow finite_nix_daemon_t object_r:finite_nix_store_t dir remove_name
permission allow finite_nix_daemon_t object_r:finite_nix_store_file_t file read
permission allow finite_nix_daemon_t object_r:finite_nix_store_file_t file unlink
permission deny finite_nix_daemon_t object_r:finite_nix_store_file_t file execute_no_trans
permission deny finite_nix_daemon_t object_r:usr_t file unlink
for perm in read execute execute_no_trans; do
  permission allow user_u:user_r:user_t:s0 object_r:finite_nix_store_file_t file "$perm"
done
for domain in finite_nix_build_t finite_nix_supervisor_t user_u:user_r:user_t:s0; do
  permission deny "$domain" object_r:finite_nix_store_file_t file unlink
done
permission allow finite_nix_daemon_t object_r:finite_nix_store_unit_t file read
permission allow finite_nix_daemon_t object_r:finite_nix_store_unit_t dir search
permission deny init_t object_r:finite_nix_store_unit_t file write
permission deny finite_nix_daemon_t object_r:finite_nix_store_unit_t file unlink
permission deny finite_nix_daemon_t object_r:systemd_unit_file_t file read
permission deny finite_nix_daemon_t object_r:systemd_unit_file_t dir search
for domain in finite_nix_daemon_t finite_nix_build_t finite_nix_supervisor_t; do
  for perm in create write append setattr link rename; do
    permission deny "$domain" object_r:finite_nix_store_file_t file "$perm"
  done
  permission deny "$domain" object_r:finite_nix_store_unit_t file write
  permission deny "$domain" object_r:finite_nix_store_unit_t file execute
  permission deny "$domain" object_r:systemd_unit_file_t file write
done
for service in finite_nix_daemon_t finite_nix_supervisor_t; do
  permission deny "$service" system_r:init_t process ptrace
  permission deny "$service" "system_r:$service" capability sys_ptrace
  permission deny "$service" "system_r:$service" capability sys_admin
  permission allow "$service" system_r:kernel_t fd use
  permission allow "$service" system_r:kernel_t unix_stream_socket accept
  permission allow "$service" object_r:http_port_t tcp_socket name_connect
  permission deny "$service" object_r:device_t chr_file open
  permission deny "$service" object_r:kvm_device_t chr_file open
  permission deny "$service" object_r:ssh_port_t tcp_socket name_connect
done
permission allow finite_nix_build_t object_r:finite_nix_build_tmp_t file write
permission deny finite_nix_build_t object_r:http_port_t tcp_socket name_connect
permission deny finite_nix_build_t object_r:kvm_device_t chr_file open
# access(R_OK | W_OK) probes read and write permissions before any open.
for subject in finite_nix_daemon_t finite_nix_supervisor_t finite_nix_build_t user_u:user_r:user_t:s0; do
  permission deny "$subject" object_r:kvm_device_t chr_file read
  permission deny "$subject" object_r:kvm_device_t chr_file write
done
for type in var_t var_lib_t unlabeled_t bin_t; do
  permission deny finite_nix_daemon_t "object_r:$type" file write
done
permission deny init_t object_r:var_t file map
for type in finite_nix_state_t finite_nix_cache_t finite_nix_companion_state_t finite_nix_store_t finite_nix_runtime_exec_t finite_nix_community_exec_t finite_nix_daemon_exec_t; do
  permission deny finite_nix_build_t "object_r:$type" file write
done
permission deny finite_nix_build_t system_r:finite_nix_daemon_t process transition
permission deny finite_nix_daemon_t object_r:sysctl_t file read
permission deny finite_nix_daemon_t object_r:sysctl_vm_t file read
permission deny finite_nix_daemon_t object_r:shadow_t file read
permission deny finite_nix_daemon_t object_r:shadow_t file write

# The policy queries alone do not prove that the live inodes received these
# labels. Check both views of a provisioned store after socket activation.
check_label() {
  local path=$1 type=$2 actual
  shift 2
  actual=$(getfattr "$@" --absolute-names --only-values -n security.selinux "$path" | tr -d '\000')
  [[ "$actual" == *":object_r:$type:"* ]] || {
    printf 'Expected %s on %s, got %s\n' "$type" "$path" "$actual" >&2
    exit 1
  }
}

receipt=/var/lib/finite-nix/control/runtime.json
if [[ -f $receipt ]]; then
  rootfs=/var/lib/finite-nix/rootfs
  check_label "$rootfs/.os-release-stage" finite_nix_rootfs_t
  check_label "$rootfs/os-release" finite_nix_os_release_link_t -h
  [[ $(readlink "$rootfs/os-release") == .os-release-stage/os-release ]]
  # Verify the actual read-only bind in the daemon namespace, not just
  # the dormant mount point on disk. The host Toolbox link stays intact.
  [[ $(readlink /run/host) == ../ ]]
  manager_pid=$(systemctl show --property=MainPID --value finite-nix-daemon.service)
  [[ $manager_pid =~ ^[1-9][0-9]*$ ]]
  grep -Eq ' /[.]os-release-stage ro,' "/proc/$manager_pid/mountinfo"
  cmp "/proc/$manager_pid/root/run/host/os-release" /usr/lib/os-release
  check_label /dev/null null_device_t
  check_label /dev/full null_device_t
  check_label /dev/zero zero_device_t
  check_label /dev/tty devtty_t
  check_label /dev/random random_device_t
  if [[ ! -L /dev/ptmx ]]; then check_label /dev/ptmx ptmx_t; fi
  check_label /dev/urandom urandom_device_t
  mountpoint -q /nix
  [[ /nix -ef /var/home/nix ]]
  runtime=$(jq -er .runtime "$receipt")
  provider=$(jq -er .provider "$receipt")
  [[ $provider == "$(< /nix/.finite-provider)" ]]
  case "$provider" in
    determinate)
      runtime_type=finite_nix_runtime_exec_t
      check_label /var/lib/finite-nix/control/determinate-nixd finite_nix_daemon_exec_t ;;
    community)
      runtime_type=finite_nix_community_exec_t
      private=/var/lib/finite-nix/control/build-hook
      check_label "$private" finite_nix_hook_dir_t
      check_label "$private/nix-daemon" finite_nix_worker_exec_t
      check_label "$private/nix" finite_nix_hook_exec_t
      [[ $(stat -c '%u:%g:%a' "$private") == 0:0:700 ]]
      [[ $(stat -c '%u:%g:%a:%h' "$private/nix-daemon") == 0:0:500:1 ]]
      [[ ! "$private/nix-daemon" -ef "$private/nix" && ! "$private/nix-daemon" -ef "$runtime/bin/nix" ]]
      cmp "$private/nix-daemon" "$runtime/bin/nix" ;;
    *) exit 1 ;;
  esac
  for prefix in /nix /var/home/nix; do
    check_label "$prefix/${runtime#/nix/}/bin/nix" "$runtime_type"
    units=$prefix/${runtime#/nix/}/lib/systemd/system
    if [[ -d $units && ! -L $units ]]; then
      check_label "$units" finite_nix_store_unit_t
    fi
    check_label "$prefix/var/nix/db" finite_nix_state_t
    check_label "$prefix/var/nix/gc.lock" finite_nix_state_t
    check_label "$prefix/var/nix/gcroots/per-user" finite_nix_user_root_index_t
    check_label "$prefix/var/nix/gcroots/finite-dakota-runtimes" finite_nix_runtime_gcroot_t
    check_label "$prefix/var/nix/daemon-socket/socket" finite_nix_socket_t
  done
fi

echo 'SELinux Nix transition and access checks passed.'
