# Use the same pinned Foundation aspect for image assembly and live UKI QA.
let
  inherit (import ../../../.tack) foundation;
  inherit ((import ../../../lib/project-policy.nix).platform) system;
  packages = foundation.packages.${system};
in {
  overlay = packages.dakota-apparmor;
  # Before the installer has created /nix, the guest runs the generated
  # verifier with /usr/bin/bash and Dakota's coreutils. Keep the live root.
  verifier = packages.dakota-apparmor-verify.override {coreutils = "/usr";};
  check = foundation.checks.${system}.apparmor-aspect;
}
