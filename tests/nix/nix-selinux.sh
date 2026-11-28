#!/usr/bin/env bash
set -euo pipefail

temporary=$(mktemp -d)
trap 'rm -rf -- "$temporary"' EXIT
export TEST_POLICY_ROOT="$temporary"
export FINITE_NIX_SELINUX_POLICY="$temporary/nix.pp"
export FINITE_HOME_CONTEXTS_COMMAND="$temporary/bin/fix-home"
printf 'test policy\n' >"$FINITE_NIX_SELINUX_POLICY"
mkdir -p "$temporary/bin" "$temporary/contexts" "$temporary/state"
printf '/home/[^/]+/.+ unconfined_u:object_r:user_home_t:s0\n' >"$temporary/contexts/file_contexts.homedirs"
printf '/var/home /home\n' >"$temporary/contexts/file_contexts.subs_dist"
export TEST_HOME_CONTEXTS_SCRIPT="$PWD/files/system/usr/libexec/finite/fix-home-selinux-contexts"
cat >"$temporary/bin/semodule" <<'MOCK'
printf 'semodule %s\n' "$*" >>"$TEST_POLICY_ROOT/commands"
case $1 in
  -l) [[ ${TEST_MODULE_LIST_FAILURE:-false} != true ]] || exit 43; [[ ! -e "$TEST_POLICY_ROOT/installed" ]] || echo 'nix 1.0' ;;
  -i)
    [[ ${TEST_INSTALL_FAILURE:-false} != true ]] || exit 44
    [[ ${TEST_MISSING_MODULE:-false} != true ]] || exit 0
    touch "$TEST_POLICY_ROOT/installed"
    cp "$2" "$TEST_POLICY_ROOT/installed-policy"
    printf '/var/home/[^/]+/.+ unconfined_u:object_r:user_home_t:s0\n' >"$TEST_POLICY_ROOT/contexts/file_contexts.homedirs"
    ;;
  *) exit 90 ;;
esac
MOCK
cat >"$temporary/bin/semanage" <<'MOCK'
printf 'semanage %s\n' "$*" >>"$TEST_POLICY_ROOT/commands"
[[ $* == 'fcontext -a -e /nix /var/home/nix' ]] || exit 91
if grep -qxF '/var/home /home' "$TEST_POLICY_ROOT/contexts/file_contexts.subs_dist"; then
  echo 'File spec /var/home/nix conflicts with parent equivalency' >&2
  exit 22
fi
if [[ ${TEST_POLICY_FAILURE:-false} == true ]]; then
  echo 'Original semanage transaction failure' >&2
  exit 42
fi
printf '/var/home/nix /nix\n' >"$TEST_POLICY_ROOT/contexts/file_contexts.subs"
MOCK
cat >"$temporary/bin/fix-home" <<'MOCK'
printf 'fix-home\n' >>"$TEST_POLICY_ROOT/commands"
exec "$BASH" "$TEST_HOME_CONTEXTS_SCRIPT" "$TEST_POLICY_ROOT/contexts"
MOCK
for command in "$temporary/bin/"*; do
  { printf '#!%s\nset -euo pipefail\n' "$BASH"; cat "$command"; } >"$command.new"
  mv "$command.new" "$command"
  chmod +x "$command"
done
export PATH="$temporary/bin:$PATH"
script=files/system/usr/libexec/finite/install-determinate-nix-selinux-policy
bash "$script"
bash "$script"
[[ $(grep -c '^semodule -i ' "$temporary/commands") == 2 ]]
cmp "$FINITE_NIX_SELINUX_POLICY" "$temporary/installed-policy"
# Same-named externally changed modules must also be reconciled.
printf 'unexpected installed policy\n' >"$temporary/installed-policy"
bash "$script"
cmp "$FINITE_NIX_SELINUX_POLICY" "$temporary/installed-policy"
cp "$FINITE_NIX_SELINUX_POLICY" "$temporary/old-policy"
printf 'new policy\n' >"$temporary/new-policy"
# Failed upgrade and rollback transactions preserve the previous installed bytes
# and must never continue into context repair or Nix initialization.
for direction in new old; do
  cp "$temporary/installed-policy" "$temporary/before-failure"
  cp "$temporary/$direction-policy" "$FINITE_NIX_SELINUX_POLICY"
  repairs=$(grep -c '^fix-home$' "$temporary/commands")
  status=0
  TEST_INSTALL_FAILURE=true bash "$script" >"$temporary/failure" 2>&1 || status=$?
  [[ $status == 44 ]]
  [[ $(grep -c '^fix-home$' "$temporary/commands") == "$repairs" ]]
  cmp "$temporary/before-failure" "$temporary/installed-policy"
  bash "$script"
  cmp "$FINITE_NIX_SELINUX_POLICY" "$temporary/installed-policy"
done
repairs=$(grep -c '^fix-home$' "$temporary/commands")
status=0
TEST_MODULE_LIST_FAILURE=true bash "$script" >"$temporary/failure" 2>&1 || status=$?
[[ $status == 43 ]]
[[ $(grep -c '^fix-home$' "$temporary/commands") == "$repairs" ]]
rm "$temporary/installed"
if TEST_MISSING_MODULE=true bash "$script" >"$temporary/failure" 2>&1; then
  echo 'Accepted installation with missing nix module' >&2; exit 1
fi
bash "$script"
test -e "$temporary/installed"
grep -qxF '/var/home/nix /nix' "$temporary/contexts/file_contexts.subs"
status=0
TEST_POLICY_FAILURE=true bash "$script" >"$temporary/failure" 2>&1 || status=$?
[[ $status == 42 ]]
grep -qF 'Original semanage transaction failure' "$temporary/failure"
if grep -qF 'fcontext -m' "$temporary/commands"; then
  echo 'Unexpected fallback context modification' >&2
  exit 1
fi

cp "$script" "$temporary/state/install-nix-policy"
cp "$temporary/bin/fix-home" "$temporary/state/fix-home-contexts"
fixture=scripts/bluebuild/prepare-vm-predecessor-policy.sh
if TEST_POLICY_FAILURE=true bash "$fixture" "$temporary/state" >/dev/null 2>&1; then
  echo 'Failed predecessor policy preparation was accepted' >&2
  exit 1
fi
test ! -e "$temporary/state/predecessor-labels-prepared"
bash "$fixture" "$temporary/state"
cp "$temporary/commands" "$temporary/once"
bash "$fixture" "$temporary/state"
cmp "$temporary/commands" "$temporary/once"

export FINITE_VM_BREW_PREINSTALL_DIR="$temporary/preinstall.d"
mkdir "$FINITE_VM_BREW_PREINSTALL_DIR"
printf 'brew "ublue-os/experimental-tap/compass"\n' >"$FINITE_VM_BREW_PREINSTALL_DIR/compass.Brewfile"
printf 'brew "fzf"\n' >"$FINITE_VM_BREW_PREINSTALL_DIR/system-cli.Brewfile"
{
  printf '#!%s\nset -euo pipefail\n' "$BASH"
  cat <<'MOCK'
[[ $# == 5 && $1 == --options && $2 == bind,ro && $3 == -- && $5 == "$FINITE_VM_BREW_PREINSTALL_DIR" ]]
test ! -e "$4/compass.Brewfile"
cmp "$4/system-cli.Brewfile" "$5/system-cli.Brewfile"
printf '%s\n' "$4" >"$TEST_POLICY_ROOT/fixture-mounted"
MOCK
} >"$temporary/bin/mount"
chmod +x "$temporary/bin/mount"
rm "$temporary/state/predecessor-labels-prepared"
printf 'different-predecessor\n' >"$temporary/state/predecessor-image"
bash "$fixture" "$temporary/state"
test ! -e "$temporary/fixture-mounted"
rm "$temporary/state/predecessor-labels-prepared"
printf '%s\n' ghcr.io/closure-labs/finite@sha256:feeaed707b57f131ab980cd191631779732638be255549cfa07921b59f572b71 \
  >"$temporary/state/predecessor-image"
bash "$fixture" "$temporary/state"
test -f "$temporary/fixture-mounted"
test -f "$FINITE_VM_BREW_PREINSTALL_DIR/compass.Brewfile"
printf 'Nix SELinux migration and predecessor policy contracts passed\n'
