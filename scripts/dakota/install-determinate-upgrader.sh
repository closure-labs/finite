#!/usr/bin/bash
# Run from a trusted checkout or from the authenticated GNOME provisioning kit.
set -euo pipefail
umask 022
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)
stage() {
    local file
    for file in scripts/dakota/{determinate_{activate,stable,upgrade}.py,determinate-runtime.nix,provision-nix.sh,install-determinate-upgrader.sh} \
            lib/native-nix-backport.nix \
            patches/nix/{completed-resume-416,determinate-completed-resume-416,determinate-required-userns,determinate-required-userns-split,rejected-import-lock,determinate-rejected-import-lock}.patch; do
        install -D -m 0644 -- "$root/$file" "$1/$file"
    done
    chmod 0755 "$1/scripts/dakota/determinate_upgrade.py"
}
if [[ $# == 2 && $1 == --stage ]]; then
    stage "$2"
    exit
fi

export PATH=/usr/bin:/bin
state=/var/lib/finite-nix
if [[ $EUID != 0 || $(id -g) != 0 || -e /usr/libexec/finite-nix-prepare-executables ||
      ! /nix -ef /var/home/nix || ! -f /nix/.finite-provider || $(< /nix/.finite-provider) != determinate ]]; then
    echo 'Requires root on an installed Finite GNOME Determinate system with the native Nix mount.' >&2
    exit 1
fi
trusted_directory() {
    local directory=$1
    [[ -d $directory && ! -L $directory && $(stat -c %u "$directory") == 0 ]] || return 1
    (( (8#$(stat -c %a "$directory") & 022) == 0 ))
}
for directory in /var /var/lib "$state" "$state/bin" "$state/control"; do
    trusted_directory "$directory"
done
if [[ $# == 0 ]]; then
    [[ -f $state/control/ready && ! -L $state/.provision.lock ]]
    exec 9>"$state/.provision.lock"
elif [[ $# != 1 || $1 != --provision || ! /proc/self/fd/9 -ef $state/.provision.lock ]]; then
    echo 'Usage: sudo bash scripts/dakota/install-determinate-upgrader.sh' >&2
    exit 2
fi
# During initial provisioning fd 9 already owns this lock.
flock -n 9 || { echo 'Another Finite Nix operation is in progress.' >&2; exit 1; }
tmp=$(mktemp -d "$state/.upgrader.XXXXXXXX")
trap 'rm -rf -- "$tmp"' EXIT
stage "$tmp/upgrader"
target=$state/bin/determinate-nixd
entry=../upgrader/scripts/dakota/determinate_upgrade.py
if [[ -e $target || -L $target ]]; then
    [[ -L $target && $(readlink "$target") == "$entry" ]] || { echo "Refusing to replace $target" >&2; exit 1; }
fi
if [[ -e $state/upgrader || -L $state/upgrader ]]; then
    trusted_directory "$state/upgrader"
    [[ -f $state/upgrader/scripts/dakota/install-determinate-upgrader.sh ]]
    mv -T "$state/upgrader" "$tmp/previous"
fi
if ! mv -T "$tmp/upgrader" "$state/upgrader"; then
    if [[ -d $tmp/previous ]]; then mv -T "$tmp/previous" "$state/upgrader"; fi
    exit 1
fi
ln -sfnT "$entry" "$target"
# The standard sudo search path often includes /usr/local/bin. Leave host
# policy, read-only deployments and any existing unrelated program alone.
install_local_link() {
    local directory destination
    destination=$(realpath -m /usr/local/bin) || return 1
    directory=$destination
    while [[ $directory != / ]]; do
        if [[ -e $directory ]]; then trusted_directory "$directory" || return 1; fi
        directory=${directory%/*}
        directory=${directory:-/}
    done
    mkdir -p "$destination" && ln -sT "$target" "$destination/determinate-nixd"
}
if [[ ! /usr/local/bin/determinate-nixd -ef $target ]] && ! install_local_link; then
    echo "Use sudo $target upgrade on this deployment." >&2
fi
echo "Installed the Finite Determinate upgrade command at $target"
