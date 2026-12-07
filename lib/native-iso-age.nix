let
  lock = builtins.fromJSON (builtins.readFile ../flake.lock);
  nixpkgs = builtins.fetchTree lock.nodes.${lock.nodes.${lock.root}.inputs.nixpkgs}.locked;
  project = import ./project-policy.nix;
  pkgs = import ./mk-pkgs.nix {inherit nixpkgs;} project.platform.system;
in
  pkgs.age
