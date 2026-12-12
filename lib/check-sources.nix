# Each check receives its declared inputs. The aggregate still requires every
# check; a controller edit no longer changes firmware or home test derivations.
{lib}: let
  source = paths:
    lib.fileset.toSource {
      root = ../.;
      fileset = lib.fileset.unions paths;
    };
  system = [../files/system ../files/scripts ../files/dnf ../recipes ../sources];
  nixInputs = [../flake.nix ../flake.lock ../devenv.lock ../.tack ../sources];
in {
  home-contracts = source [../tests/home ../scripts/home ../files/system];
  nix-lifecycle = source ([../tests/nix ../scripts/bluebuild ../tests/bluebuild/nix-readiness.sh ../tests/bluebuild/wifi-power.py ../tests/bluebuild/vm-predecessor-home.sh ../tests/bluebuild/native-nix-runtime.py] ++ system);
  vm-iso-layout = source [../tests/bluebuild/vm-iso.sh ../scripts/bluebuild/prepare-vm-iso.sh];
  vm-firmware = source [../tests/bluebuild/vm-firmware.sh ../scripts/bluebuild/prepare-vm-firmware.sh];
  dependency-update-contracts = source ([../tests/automation ../scripts/ci/http-get.py] ++ nixInputs);
  dependency-locks = source nixInputs;
  workflow-lint = source [../.github ../sources/cosign-runtime.json ../experiments/containerfile/build.sh ../lib/bluebuild-checks.nix ../scripts/ci/lint-workflows.py ../tests/ci/workflow-lint.py ../tests/ci/cosign-download.py ../scripts/ci/impact.py ../scripts/ci/image_identity.py ../scripts/ci/vm-selection.py ../files/scripts ../files/installer ../files/system/usr/libexec/finite/check-initramfs ../scripts/bluebuild ../scripts/workstation/capture-recovery.sh ../scripts/workstation/backup-local.sh ../scripts/native-installer];
  repository-security = source [../automation/github ../tests/automation/repository-security.sh ../tests/fixtures/repository-security ../scripts/ci/repository-security-audit.py];
}
