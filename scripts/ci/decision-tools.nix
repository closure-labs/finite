# The authority worker reads existing evidence. It never builds or scans images.
let
  lock = builtins.fromJSON (builtins.readFile ../../flake.lock);
  nixpkgs = builtins.fetchTree lock.nodes.${lock.nodes.${lock.root}.inputs.nixpkgs}.locked;
  system = (import ../../lib/project-policy.nix).platform.system;
  pkgs = import ../../lib/mk-pkgs.nix {inherit nixpkgs;} system;
in
  pkgs.buildEnv {
    name = "finite-decision-tools";
    paths =
      (with pkgs; [curl gh oras])
      ++ [(pkgs.python3.withPackages (packages: [packages.pyyaml]))];
    pathsToLink = ["/bin"];
  }
