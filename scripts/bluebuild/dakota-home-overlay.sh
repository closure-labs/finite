#!/usr/bin/env bash
set -euo pipefail

payload=$(realpath "${1:?image payload directory required}")
target=$(realpath "${2:?staging root required}")
profile=${FINITE_DAKOTA_IMAGE_TARGET:-finite-gnomeos}
source_root=$(cd "$(dirname "$0")/../.." && pwd)
system_files="$source_root/files/system"
case "$profile" in
finite-gnomeos | finite-gnomeos-community) ;;
*) echo "Unsupported Dakota image target: $profile" >&2; exit 2 ;;
esac

foundation=bluefin-gnomeos
hardware=generic-x86_64
metadata="$payload/foundation-source.json"
catalog="$payload/home-profile-catalog.json"
approved="$source_root/sources/foundation.json"

# A path override can evaluate profiles, but the system initializer re-roots
# a published Foundation Git lock. Only the reviewed image pin can ship it.
jq -e --slurpfile approved "$approved" '
  .schema == 1 and .compatibility == 1 and
  (.rev | strings | test("^[0-9a-f]{40}$")) and
  (.narHash | strings | test("^sha256-[A-Za-z0-9+/]{43}=$")) and
  .rev == $approved[0].rev and .narHash == $approved[0].narHash and
  .version == $approved[0].version
' "$metadata" >/dev/null || {
	echo 'The Dakota home overlay needs the CI-qualified Foundation revision from sources/foundation.json.' >&2
	exit 1
}
jq -e --arg foundation "$foundation" --arg hardware "$hardware" '
  .profileSchema == 3 and (.foundations[$foundation].hardware | index($hardware) != null)
' "$catalog" >/dev/null || {
	echo "Advance the qualified Foundation pin to a revision that provides $foundation." >&2
	exit 1
}
test -s "$payload/foundation/scripts/home.py"
test -s "$payload/foundation/flake.lock"
test -s "$payload/home-manager-template/flake.nix"

share="$target/usr/share/finite"
install -d "$share/foundation" "$share/home-manager-template"
cp -a "$payload/foundation/." "$share/foundation/"
cp -a "$payload/home-manager-template/." "$share/home-manager-template/"
install -m 0644 "$metadata" "$catalog" "$payload/version" "$share/"
printf '%s\n' "$profile" >"$share/build-profile"
jq -n --arg profile "$profile" --arg foundation "$foundation" --arg hardware "$hardware" \
	'{schema: 1, profile: $profile, foundation: $foundation, hardware: $hardware, channel: $profile}' >"$share/profile.json"

for command in home-first-login home-init; do
	install -Dm0755 "$system_files/usr/libexec/finite/$command" "$target/usr/libexec/finite/$command"
done
for command in finite-app-status finite-home-migrate finite-home-update; do
	install -Dm0755 "$system_files/usr/bin/$command" "$target/usr/bin/$command"
done

units="$target/usr/lib/systemd/user"
install -d "$units/graphical-session.target.wants"
cat >"$units/finite-home-first-login.service" <<'UNIT'
[Unit]
Description=Configure Finite Home Manager on first graphical login
DefaultDependencies=no
After=graphical-session.target
PartOf=graphical-session.target
Before=shutdown.target
Conflicts=shutdown.target

[Service]
Type=exec
Environment=FINITE_NIX_PROVIDER=dakota
ExecStart=/usr/libexec/finite/home-first-login

[Install]
WantedBy=graphical-session.target
UNIT
ln -s ../finite-home-first-login.service "$units/graphical-session.target.wants/finite-home-first-login.service"
