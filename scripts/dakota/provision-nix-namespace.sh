#!/usr/bin/bash
# Give each client a private /nix while retaining its host identity and home.
set -euo pipefail
state=/var/lib/finite-nix
control=$state/control
data=/var/home/nix
read -r bwrap < "$control/bwrap"
read -r runtime < "$control/runtime"
[[ $bwrap == /usr/bin/bwrap || $bwrap == /usr/libexec/flatpak-bwrap ]]
read -r provider < "$data/.finite-provider"
case $provider in
  determinate) name=determinate-nix ;;
  community) name=nix ;;
  *) exit 1 ;;
esac
[[ $runtime =~ ^/nix/store/[0-9a-z]{32}-$name-[0-9]+\.[0-9]+\.[0-9]+$ ]]

mounts=(
  --die-with-parent
  --ro-bind /usr /usr --ro-bind /etc /etc
  --ro-bind /sys /sys --ro-bind /proc /proc --dev-bind /dev /dev
  --bind /var /var --bind /run /run --bind /tmp /tmp
  --bind "$data" /nix --ro-bind "$control/config" /.finite-nix-config
  --setenv NIX_CONF_DIR /.finite-nix-config
)
for path in /bin /sbin /lib /lib64 /home /media /mnt /opt /srv; do
  if [[ -L $path ]]; then
    mounts+=(--symlink "$(readlink -- "$path")" "$path")
  elif [[ -d $path ]]; then
    mounts+=(--bind "$path" "$path")
  fi
done
if ((EUID == 0)); then
  mounts+=(--bind-try /root /root)
fi

tool=${0##*/}
if [[ $tool == provision-nix-namespace.sh && ${1:-} == seed ]]; then
  [[ $EUID == 0 && $# == 2 ]]
  exec "$bwrap" "${mounts[@]}" --chdir / \
    --ro-bind "$2" /.finite-nix-seed --ro-bind "$control/nix-seed.sh" /.finite-nix-seed.sh \
    --unsetenv NIX_CONFIG --setenv NIX_REMOTE local \
    --setenv FINITE_DAKOTA_NIX_PAYLOAD /.finite-nix-seed \
    --setenv FINITE_DAKOTA_NIX_ROOT /nix -- /usr/bin/bash /.finite-nix-seed.sh
fi

case "$tool" in
  nix|nix-store|nix-build|nix-env|nix-shell|nix-instantiate|nix-collect-garbage)
    command=("$runtime/bin/$tool" "$@")
    ;;
  finite-nix)
    [[ ${1:-} == namespace && $# -gt 1 ]]
    shift
    command=("$@")
    ;;
  *) exit 2 ;;
esac
if ((EUID != 0)); then
  mounts+=(--unshare-user --uid "$EUID" --gid "$(id -g)")
fi
exec "$bwrap" "${mounts[@]}" --chdir "$(pwd -P)" --setenv NIX_REMOTE daemon -- "${command[@]}"
