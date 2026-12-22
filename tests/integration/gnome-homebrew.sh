#!/usr/bin/env bash
# Run `bash tests/integration/gnome-homebrew.sh` as an ordinary desktop user
# on installed x86_64 Finite GNOME. Allow about 512 MiB of free memory.
# Exercise the image's Homebrew seed, a local tap, install, link and execution.
# This does not test the persistent prefix, remote bottles or AppArmor mode.
# Bubblewrap isolates the whole test even if Brew reports that its own
# per-build sandbox is unavailable.
set -euo pipefail
export PATH=/usr/bin:/bin

fail() {
  printf 'Homebrew smoke test failed. %s\n' "$1" >&2
  exit 1
}

(( $# == 0 )) || fail 'Run without arguments.'
(( UID != 0 && EUID == UID )) || fail 'Run as a regular desktop user.'
[[ $(uname -m) == x86_64 && -x /usr/bin/bwrap ]] || fail 'Expected x86_64 and Bubblewrap.'
seed=/usr/share/homebrew.tar.zst
[[ -f $seed && -s $seed && ! -L $seed ]] ||
  fail 'The installed image must provide its Homebrew seed.'
host_net=$(readlink /proc/self/ns/net)
gid=$(id -g)

# Keep the canonical Linuxbrew path inside a fresh mount namespace. Only
# read-only system paths are shared. All writable trees disappear on exit.
# Resolve the private hostname locally without exposing the host resolver.
# Homebrew's Landlock sandbox resolves Dir.home(USER) from passwd. Keep
# that lookup inside the private home, even on hosts using /var/home.
/usr/bin/bwrap --die-with-parent --new-session --unshare-all --unshare-user --unshare-net \
  --ro-bind /usr /usr --ro-bind /bin /bin --ro-bind-try /sbin /sbin \
  --ro-bind /lib /lib --ro-bind /lib64 /lib64 \
  --ro-bind-data 6 /etc/passwd --ro-bind-data 7 /etc/group \
  --ro-bind /etc/os-release /etc/os-release --ro-bind-try /etc/ld.so.cache /etc/ld.so.cache \
  --ro-bind-try /etc/alternatives /etc/alternatives \
  --hostname localhost --ro-bind-data 3 /etc/nsswitch.conf --ro-bind-data 4 /etc/hosts \
  --proc /proc --dev /dev --tmpfs /tmp --tmpfs /var --dir /var/tmp --tmpfs /home \
  --dir /home/qa --chdir /home/qa --clearenv --setenv PATH /usr/bin:/bin \
  --setenv LC_ALL C.UTF-8 --setenv HOME /home/qa --setenv USER finite-qa \
  --ro-bind-data 5 /probe /usr/bin/bash /probe "$host_net" "$UID" </dev/null \
  3<<<'hosts: files' 4<<<$'127.0.0.1 localhost\n::1 localhost' \
  6<<<"finite-qa:x:$UID:$gid::/home/qa:/usr/bin/bash" 7<<<"finite-qa:x:$gid:" 5<<'PROBE'
set -euo pipefail
# The VM observer translates these exit codes to fixed stage names. Never
# forward the command, its output or any account details to CI.
failure=41
trap 'exit "$failure"' ERR
network=$(readlink /proc/self/ns/net)
[[ $UID == "$2" && $EUID == "$UID" && $UID != 0 && -n $network && $network != "$1" ]]
[[ $(id -un) == "$USER" && $(getent passwd "$USER") == "$USER:x:$UID:$(id -g)::$HOME:/usr/bin/bash" ]]
[[ ! -e /home/linuxbrew ]]
umask 022
failure=42
tar --zstd --no-same-owner -xf /usr/share/homebrew.tar.zst -C / home/linuxbrew/.linuxbrew
prefix=/home/linuxbrew/.linuxbrew
brew=$prefix/bin/brew
[[ -O $prefix && -x $brew ]]

# Even dependency-free Linux formulae consult core for optional build tools.
# Give this temporary installation an empty local catalog and only file URLs.
failure=43
export HOMEBREW_NO_AUTO_UPDATE=1 HOMEBREW_NO_ANALYTICS=1 HOMEBREW_NO_INSTALL_FROM_API=1
export HOMEBREW_NO_ENV_HINTS=1 HOMEBREW_NO_INSTALL_CLEANUP=1
export HOMEBREW_CORE_GIT_REMOTE=file:///tmp/catalog GIT_ALLOW_PROTOCOL=file
git init -q -b main /tmp/catalog
git -C /tmp/catalog -c user.name=Finite -c user.email=probe@example.invalid commit -qm empty --allow-empty
"$brew" --version
actual=$("$brew" --prefix)
[[ $actual == "$prefix" ]]
# Brew may consult core during a source build. Populate it before Landlock
# restricts the build's writes to the Homebrew repository.
"$brew" tap homebrew/core "$HOMEBREW_CORE_GIT_REMOTE"

failure=44
mkdir finite-probe-1.0
printf '#!/bin/sh\necho finite-brew-ok\n' >finite-probe-1.0/finite-probe
chmod +x finite-probe-1.0/finite-probe
tar -czf /tmp/finite-probe-1.0.tar.gz finite-probe-1.0
checksum=$(sha256sum </tmp/finite-probe-1.0.tar.gz)
tap=/tmp/finite-tap
mkdir -p "$tap/Formula"
cat >"$tap/Formula/finite-probe.rb" <<FORMULA
class FiniteProbe < Formula
  desc "Local installation test for Finite GNOME"
  homepage "https://github.com/closure-labs/finite"
  url "file:///tmp/finite-probe-1.0.tar.gz"
  sha256 "${checksum%% *}"

  def install
    bin.install "finite-probe"
  end
end
FORMULA
git init -q -b main "$tap"
git -C "$tap" add -- Formula/finite-probe.rb
git -C "$tap" -c user.name=Finite -c user.email=probe@example.invalid commit -qm local
"$brew" tap finite/probe "file://$tap"
command_path=$prefix/bin/finite-probe
[[ ! -e $command_path && ! -L $command_path ]]
failure=45
"$brew" install --formula finite/probe/finite-probe
failure=46
keg=$prefix/Cellar/finite-probe/1.0
installed=$("$brew" list --versions finite/probe/finite-probe)
[[ $installed == 'finite-probe 1.0' ]]
[[ -s $keg/INSTALL_RECEIPT.json && -L $command_path && $command_path -ef $keg/bin/finite-probe ]]
output=$("$command_path")
[[ $output == finite-brew-ok ]]
PROBE
printf 'Installed and ran finite-probe offline in a disposable Homebrew prefix.\n'
