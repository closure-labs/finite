#!/usr/bin/env bash
set -euo pipefail

usage() {
	printf '%s\n' 'usage: build.sh --home-payload PATH --output ARCHIVE [--home-tools PATH | --storage-only] [--qualification-overlay PATH]' >&2
	exit 2
}

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
output= payload= tools= qualification= storage_only=false
while (($#)); do
	case "$1" in
	--home-payload) payload=${2:?}; shift 2 ;;
	--home-tools) tools=${2:?}; shift 2 ;;
	--output) output=${2:?}; shift 2 ;;
	--qualification-overlay) qualification=${2:?}; shift 2 ;;
	--storage-only) storage_only=true; shift ;;
	*) usage ;;
	esac
done
[[ -n $payload && -n $output ]] || usage
[[ $storage_only == true && -z $tools || $storage_only == false && -n $tools ]] || usage

payload=$(realpath -e -- "$payload")
output=$(realpath -m -- "$output")
[[ -d ${output%/*} && ! -e $output && ! -L $output ]]
revision=$(git -C "$root" rev-parse HEAD)
[[ $revision =~ ^[0-9a-f]{40}$ ]]
base=$(bash "$root/scripts/dakota/upstream.sh")
[[ $base == ghcr.io/projectbluefin/dakota@sha256:* ]]

context=$(mktemp -d "${output%/*}/dakota-build.XXXXXX")
# Keep the outer scratch directory private and give generated image files
# their normal system permissions, independent of the signing job's umask.
umask 022
cleanup() {
	# The disposable copy preserves read-only Nix directory modes for export.
	find "$context" -type d -exec chmod u+w -- {} +
	rm -rf -- "$context"
}
trap cleanup EXIT
stage=$context/rootfs
mkdir -p -- "$stage/nix"
cp -a -- "$root/files/dakota/common/." "$root/files/dakota/determinate/." "$stage/"
install -d "$stage/usr/lib/bootc/kargs.d"
printf 'kargs = ["rw"]\n' >"$stage/usr/lib/bootc/kargs.d/90-finite-dakota.toml"
bash "$root/scripts/dakota/runtime-payload.sh" determinate "$stage" "$payload"

if [[ $storage_only == false ]]; then
	bash "$root/scripts/bluebuild/dakota-home-overlay.sh" "$payload" "$stage"
	bash "$root/scripts/dakota/kiri-overlay.sh" "$stage"
	tools=$(realpath -e -- "$tools")
	[[ $tools =~ ^/nix/store/[0-9a-z]{32}-finite-dakota-home-tools-payload$ ]]
	data="$stage/usr/lib/finite/dakota-nix/payload"
	read -r tools_root <"$tools/root"
	[[ $tools_root =~ ^/nix/store/[0-9a-z]{32}-finite-dakota-home-tools$ ]]
	for binary in yq zenity; do
		[[ -x $tools/store/${tools_root##*/}/bin/$binary ]]
		ln -s -- "$tools_root/bin/$binary" "$stage/usr/bin/$binary"
	done
	# The copied runtime payload has a read-only store directory. Open only
	# the staging parent so the desktop tool paths can keep their Nix modes.
	chmod u+w -- "$data/store"
	for path in "$tools/store/"*; do
		[[ ${path##*/} =~ ^[0-9a-z]{32}-[0-9A-Za-z+._?=-]+$ ]]
		if [[ ! -e "$data/store/${path##*/}" && ! -L "$data/store/${path##*/}" ]]; then
			cp -a -- "$path" "$data/store/"
		fi
	done
	install -m 0444 -- "$tools/root" "$data/home-tools-root"
	install -m 0444 -- "$tools/registration" "$data/home-tools-registration"
fi

if [[ -n $qualification ]]; then
	# Large NAR transfers over QEMU's user-mode network encountered HTTP/2
	# stream errors. Use HTTP/1.1 and allow more retries in the disposable VM.
	cat >> "$stage/usr/lib/finite/dakota-nix/host.conf" <<'CONFIG'
http2 = false
http-connections = 8
max-substitution-jobs = 8
filetransfer-retry-attempts = 10
CONFIG
	fixture=(
		usr/lib/bootc/kargs.d/99-finite-dakota-qualification.toml
		usr/lib/finite/dakota-qualification/cache-paths
		usr/libexec/finite/dakota-qualify
		usr/lib/systemd/system/finite-dakota-qualification.service
		usr/lib/sysusers.d/finite-dakota-qualification.conf
	)
	qualification=$(realpath -e -- "$qualification")
	if [[ -e $qualification/usr/libexec/finite/dakota-qualify-gnome ]]; then
		fixture+=(
			usr/libexec/finite/dakota-qualify-gnome
			usr/lib/finite/dakota-qualification/qualify-gnome.py
			usr/lib/finite/dakota-qualification/check-gnome-session.py
			usr/lib/finite/dakota-qualification/check-gnome-portals.py
			usr/lib/finite/dakota-qualification/gnome_portal_dialog.py
		)
	fi
	if [[ -e $qualification/usr/libexec/finite/dakota-qualify-lifecycle ]]; then
		fixture+=(usr/libexec/finite/dakota-qualify-lifecycle)
	fi
	if [[ -e $qualification/usr/libexec/finite/dakota-qualify-kiri ]]; then
		fixture+=(
			usr/libexec/finite/dakota-qualify-kiri
			usr/lib/finite/dakota-qualification/kiri/rootfs.tar
			usr/lib/finite/dakota-qualification/kiri/bin/docker
			usr/lib/finite/dakota-qualification/kiri/bin/dockerd
			usr/lib/finite/dakota-qualification/kiri/bin/containerd
			usr/lib/finite/dakota-qualification/kiri/bin/containerd-shim-runc-v2
			usr/lib/finite/dakota-qualification/kiri/bin/runc
			usr/lib/finite/dakota-qualification/kiri/bin/docker-proxy
			usr/lib/finite/dakota-qualification/kiri/bin/docker-init
		)
	fi
	for path in "${fixture[@]}"; do
		[[ -f $qualification/$path && $(realpath -- "$qualification/$path") == "$qualification/$path" ]]
		install -D -m "$(stat -c %a -- "$qualification/$path")" -- "$qualification/$path" "$stage/$path"
	done
	ln -s -- ../finite-dakota-qualification.service \
		"$stage/usr/lib/systemd/system/multi-user.target.wants/finite-dakota-qualification.service"
fi

# Prefer a single complete archive output over a persistent image tag plus a
# second copy. The build can pull the attested base, but RUN is offline.
docker buildx build --platform linux/amd64 --network=none --pull \
	--provenance=false --sbom=false --file "$root/scripts/dakota/Containerfile" \
	--build-arg "BASE_IMAGE=$base" --build-arg "BASE_DIGEST=${base##*@}" \
	--build-arg "FINITE_REVISION=$revision" \
	--output "type=oci,dest=$context/image.oci.tar" "$context"
mv -T -- "$context/image.oci.tar" "$output"
