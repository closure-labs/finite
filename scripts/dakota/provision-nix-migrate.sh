#!/usr/bin/bash
# Sourced under the provisioning lock. Leave the original store intact for recovery.
migrate_storage() {
  local state=$1 data=$2 units=$3 receipt=$4 runtime=$5 stage unit
  local backup=$state/legacy-storage old=$state/data control=$state/control
  local sockets=(finite-nix-daemon.socket finite-nix-companion.socket)
  check_directory "$old"
  check_directory "$control"
  [[ ! -e $backup && ! -L $backup && ! -e $data && ! -L $data ]] ||
    die 'the new store or storage backup already exists; inspect it before retrying'
  [[ -f $control/ready && -s $old/var/nix/db/db.sqlite && -f $old/.finite-provider &&
     ! -L $old/.finite-provider && $(< "$old/.finite-provider") == determinate ]] ||
    die 'expected an initialized legacy Determinate store'
  jq -e --arg target "$runtime" '
    .schema == 1 and (.provider // "determinate") == "determinate" and
    (.runtime == $target or .runtime == "/nix/store/xlzb95npcsv33fav24xl5pgkrwd2l968-determinate-nix-3.24.5")
  ' "$control/runtime.json" >/dev/null || die 'unrecognized legacy runtime'
  if mountpoint -q /nix; then
    [[ /nix -ef $old ]] || die 'unrelated /nix mount'
  fi
  for unit in finite-nix-daemon.service "${sockets[@]}"; do
    [[ -f $units/$unit && ! -L $units/$unit ]] || die "missing legacy unit $unit"
  done
  systemctl stop "${sockets[@]}" finite-nix-daemon.service
  if [[ -f /usr/lib/systemd/system/finite-nix-relabel.service ]]; then systemctl stop finite-nix-relabel.service; fi
  if mountpoint -q /nix; then systemctl stop nix.mount; fi
  if mountpoint -q /nix || mountpoint -q "$old"; then die 'legacy store is still mounted'; fi
  stage=$(mktemp -d "${data%/*}/.nix-migration.XXXXXXXX")
  # Stay on the target filesystem, preserving ownership, hard links, ACLs and labels.
  cp -a --preserve=xattr --reflink=auto -- "$old" "$stage/data"
  cmp -- "$old/var/nix/db/db.sqlite" "$stage/data/var/nix/db/db.sqlite"
  install -d -m 0700 "$backup"
  cp -a -- "$units/finite-nix-daemon.service" "$units/finite-nix-daemon.socket" \
    "$units/finite-nix-companion.socket" "$backup/"
  mv -- "$old" "$control" "$backup/"
  install -d -m 0755 "$control"
  install -m 0444 "$receipt" "$control/runtime.json"
  mv -T -- "$stage/data" "$data"
  rmdir "$stage"
  printf 'Original Nix store, control files and units retained in %s\n' "$backup" >&2
}
