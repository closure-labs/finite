# Reuse the selected Foundation's Nixpkgs for both graphics architectures.
# The installed OS owns systemd, so consume the upstream module's tmpfiles
# rules directly and keep all referenced drivers in the exported closure.
{
  foundation,
  pkgs,
  snapshot ? null,
}: let
  inherit (pkgs) lib;
  system = pkgs.stdenv.hostPlatform.system;
  evaluated = lib.evalModules {
    specialArgs = {inherit pkgs;};
    modules = [
      foundation.lib.inputs.nix-system-graphics.systemModules.default
      {
        options = {
          assertions = lib.mkOption {type = lib.types.listOf lib.types.attrs;};
          system-manager.preActivationAssertions = lib.mkOption {type = lib.types.attrs;};
          systemd.tmpfiles.rules = lib.mkOption {type = lib.types.listOf lib.types.str;};
        };
        config.system-graphics = {
          enable = true;
          enable32Bit = true;
          package = pkgs.mesa;
          package32 = pkgs.pkgsi686Linux.mesa;
        };
      }
    ];
  };
in
  assert system == "x86_64-linux";
  assert lib.all (check: lib.assertMsg check.assertion check.message) evaluated.config.assertions; {
    nami = foundation.packages.${system}.nami;
    catalog = import ./nami-catalog.nix {inherit pkgs snapshot;};
    rules =
      pkgs.writeText "nix-system-graphics.conf"
      (lib.concatMapStrings (line: line + "\n") evaluated.config.systemd.tmpfiles.rules);
  }
