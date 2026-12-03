#!/usr/bin/bash
set -euo pipefail

usage() {
	printf 'Usage: sudo %s [--repair] [--requirement /nix/store/…-foundation-password-managers.json]\n' "$0" >&2
	exit 2
}

repair=false
requirement=
while (($#)); do
	case "$1" in
	--repair) repair=true; shift ;;
	--requirement) (($# >= 2)) || usage; requirement=$2; shift 2 ;;
	*) usage ;;
	esac
done
[[ $EUID == 0 && ${SUDO_UID:-0} != 0 && ${SUDO_GID:-} ]] || usage

repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
aspect="$repo/files/system/usr/libexec/finite/bootloader-aspect"
rule="$repo/files/system/usr/lib/tmpfiles.d/finite-state.conf"

if ! "$aspect" systemd-boot-uki || "$aspect" grub; then
	printf 'Expected the systemd-boot UKI aspect and an inactive GRUB aspect. Detected %s.\n' "$("$aspect")" >&2
	exit 1
fi
/usr/bin/bootc status --json | /usr/bin/jq -e \
	'.status.booted.composefs | .bootloader == "systemd" and .bootType == "Uki"' >/dev/null
printf 'The active bootc deployment uses a UKI with systemd-boot. The GRUB condition declines this boot.\n'

if "$repair"; then
	/usr/bin/systemd-tmpfiles --create "$rule"
fi
if [[ $(/usr/bin/stat -c '%u:%g:%a' /var/lib/finite) != 0:0:711 ]]; then
	printf 'Expected root:root with mode 0711 on /var/lib/finite. Use --repair on the existing deployment.\n' >&2
	exit 1
fi
if [[ -d /var/lib/finite/efi-updates && $(/usr/bin/stat -c '%u:%a' /var/lib/finite/efi-updates) != 0:700 ]]; then
	printf 'Expected a root-owned EFI recovery journal directory with mode 0700.\n' >&2
	exit 1
fi
as_user=(/usr/bin/setpriv --reuid "$SUDO_UID" --regid "$SUDO_GID" --clear-groups --)
"${as_user[@]}" /usr/bin/test -x /var/lib/finite
printf 'The invoking user can traverse /var/lib/finite.\n'

if [[ -n $requirement ]]; then
	status=$(/usr/libexec/finite/password-manager-setup status --requirement "$requirement") || {
		printf '%s\n' "$status" >&2
		printf 'Review the exact helper requested by foundation home apply and install it if needed.\n' >&2
		exit 1
	}
	host_path=$(/usr/bin/jq -er '.hostPath' <<<"$status")
	"${as_user[@]}" /usr/bin/test -r "$host_path"
	"${as_user[@]}" /usr/bin/test -x "$host_path"
	printf 'The selected 1Password helper passed host status and is readable and executable by the invoking user.\n'
fi
