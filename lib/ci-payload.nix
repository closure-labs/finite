# Select the existing locked payload without composing Finite's Den outputs.
# Resolve Foundation through the same Tack pin as the public payload output.
{inputs ? (builtins.getFlake (toString ../.)).inputs}: let
  project = import ./project-policy.nix;
  pkgs = import ./mk-pkgs.nix {inherit (inputs) nixpkgs;} project.platform.system;
  lib = inputs.nixpkgs.lib;
  inherit (import ../.tack) foundation;
  catalog = import ./domain-catalog.nix {homeCatalog = foundation.lib.catalog;};
  releaseInfo = import ./foundation-release-info.nix {inherit foundation;};
  homeScaffold = import ./render-home-scaffold.nix {inherit pkgs foundation releaseInfo;};
  version = lib.removeSuffix "\n" (builtins.readFile ../VERSION);
in
  import ./image-payload.nix {
    inherit
      pkgs
      lib
      foundation
      catalog
      homeScaffold
      version
      inputs
      releaseInfo
      ;
  }
