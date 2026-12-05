{pkgs}:
pkgs.writeShellApplication {
  name = "finite-update-foundation";
  # Exact-tree resolution uses the host's Nix, as in the other lock updater.
  runtimeInputs = with pkgs; [python3 gh curl];
  text = ''
    exec python3 ${../../scripts/ci}/update-foundation.py "$@"
  '';
}
