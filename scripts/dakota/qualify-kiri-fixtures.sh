#!/usr/bin/env bash
# Prepare the independent Docker engine and a small, offline test rootfs.
set -euo pipefail
output=${1:?new fixture directory required}
busybox=${2:?locked static BusyBox required}
[[ $# == 2 && $busybox == /nix/store/*/bin/busybox && -x $busybox ]]
version=29.1.2
digest=4422c550a6583fedfa790e00e7d51c1ee494e5c3f2dffc0a74145417fb9a7a6f
url="https://download.docker.com/linux/static/stable/x86_64/docker-$version.tgz"
mkdir -m 0700 -- "$output"
archive="$output/docker.tgz"
curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' \
  --connect-timeout 10 --max-time 180 --retry 2 --output "$archive" "$url"
printf '%s  %s\n' "$digest" "$archive" | sha256sum --check --status
install -d -m 0755 "$output/bin" "$output/rootfs/bin"
docker_tools=(docker dockerd containerd containerd-shim-runc-v2 runc docker-proxy docker-init)
tar -xzf "$archive" -C "$output/bin" --strip-components=1 --no-same-owner --no-same-permissions \
  -- "${docker_tools[@]/#/docker/}"
install -m 0755 -- "$busybox" "$output/rootfs/bin/busybox"
tar --format=ustar --sort=name --mtime=@0 --owner=0 --group=0 --numeric-owner \
  -C "$output/rootfs" -cf "$output/rootfs.tar" -- bin
rootfs_hash=$(sha256sum "$output/rootfs.tar" | cut -d' ' -f1)
rm -r -- "$archive" "$output/rootfs"
jq -n --arg version "$version" --arg url "$url" --arg digest "$digest" \
  --arg busybox "$busybox" --arg rootfs "$rootfs_hash" \
  '{schema:1,docker:{version:$version,url:$url,sha256:$digest},busybox:$busybox,rootfsSha256:$rootfs}'
