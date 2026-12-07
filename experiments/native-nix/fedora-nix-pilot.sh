#!/usr/bin/env bash
# BlueBuild module staged into the local pilot context by prepare.py.
set -euo pipefail
export PATH=/usr/sbin:/usr/bin
profile=finite-native-fedora-nix-pilot
[[ ${IMAGE_NAME:-} == "$profile" ]]
[[ $(rpm -qf --qf '%{NAME}' /usr/bin/nix-daemon) == nix-daemon ]]
[[ $(rpm -qf --qf '%{NAME}' /usr/bin/nix) == nix-core ]]

units=/usr/lib/systemd/system
policy=/usr/lib/finite/fedora-nix-pilot
install -d -m 0755 "$policy" "$units/finite-nix-runtime.service.d" \
  /usr/lib/systemd/user/finite-home-first-login.service.d
cat >"$policy/nix.conf" <<'EOF'
experimental-features = nix-command flakes
build-users-group = nixbld
sandbox = true
require-sigs = true
trusted-users = root
substituters = https://cache.nixos.org/
trusted-public-keys = cache.nixos.org-1:6NCHdD59X431o0gWypbMrAURkbJ16ZPMQFGspcDShjY=
EOF

# Keep the late Finite socket and encrypted bind mount. Replace the daemon
# unit in full so the Determinate socket is no longer a dependency.
cat >"$units/nix-daemon.service" <<'EOF'
[Unit]
Description=Fedora Nix daemon for the Finite pilot
Requires=nix-daemon.socket finite-nix-runtime.service
After=nix-daemon.socket finite-nix-runtime.service
RequiresMountsFor=/nix/store /nix/var/nix/db
ConditionPathIsReadWrite=/nix/var/nix/daemon-socket

[Service]
Environment=PATH=/usr/sbin:/usr/bin
Environment=NIX_CONF_DIR=/usr/lib/finite/fedora-nix-pilot
Environment=NIX_USER_CONF_FILES=
UnsetEnvironment=NIX_CONFIG
ExecStart=/usr/bin/nix-daemon
KillMode=process
LimitNOFILE=1048576
LimitSTACK=64M
TasksMax=1048576
EOF
cat >"$units/finite-nix-runtime.service.d/90-fedora-nix-pilot.conf" <<'EOF'
[Service]
ExecStart=
ExecStart=/usr/bin/test -d /nix/store
EOF
# Foundation invokes nix through PATH. Use the same RPM and policy as the
# daemon, regardless of the preceding deployment's default profile.
cat >/usr/lib/systemd/user/finite-home-first-login.service.d/90-fedora-nix-pilot.conf <<'EOF'
[Service]
Environment=FINITE_NIX_PROVIDER=fedora
Environment=PATH=/usr/bin:/usr/sbin
Environment=NIX_CONF_DIR=/usr/lib/finite/fedora-nix-pilot
Environment=NIX_USER_CONF_FILES=
Environment=NIX_REMOTE=daemon
UnsetEnvironment=NIX_CONFIG
EOF
rm -- "$units/multi-user.target.wants/determinate-nixd.socket" "$units/determinate-nixd.socket"
sed -i -e '/^RequiredBy=determinate-nixd\.socket$/d' "$units/nix.mount"
sed -i -e 's/^Description=Determinate Nix Daemon Socket$/Description=Fedora Nix Daemon Socket/' \
  "$units/nix-daemon.socket"

# The common module prepared the compatibility seed and SELinux policy. The
# pilot keeps the seed and existing state, while only the RPM daemon runs.
rm -- /usr/bin/determinate-nixd /usr/share/finite/update-image
printf '%s\n' "$profile" >/usr/share/finite/build-profile
jq --arg profile "$profile" '.profile = $profile | .channel = "local-validation"' \
  /usr/share/finite/profile.json >"$policy/profile.json"
install -m 0644 "$policy/profile.json" /usr/share/finite/profile.json
rm -- "$policy/profile.json"
bootc container lint
