# Both UKI guests activate a real Foundation profile without networking.
# An empty Nami selection needs no catalog. The stock ISO exercises the
# signed catalog, desktop apps and graphics in a separate installed guest.
let
  inherit (import ../../.tack) foundation;
  home = foundation.lib.mkHomeConfiguration {
    profile = {
      schema = 4;
      foundation = "bluefin-gnomeos";
      hardware = "generic-x86_64";
      roles = [];
      packages = [];
      capabilities = [];
      identity = {
        username = "finite-qa";
        homeDirectory = "/var/home/finite-qa";
      };
    };
    modules = [
      ({
        lib,
        pkgs,
        ...
      }: {
        home.packages = lib.mkForce [pkgs.hello foundation.packages.${pkgs.stdenv.hostPlatform.system}.nami];
        foundation.nami = lib.genAttrs ["nixpkgs" "formula" "flathub" "nami"] (_: lib.mkForce []);
        home.file.".finite-qa".text = "foundation";
      })
    ];
  };
in
  assert builtins.elem "home/apparmor" home.config.foundation.featureIds;
  assert home.config.foundation.apparmor.enable && home.config.home.activation ? foundationAppArmor;
  assert home.config.home.activation ? checkFoundationNami && home.config.home.activation ? foundationNami;
  assert builtins.all (packages: packages == []) (builtins.attrValues home.config.foundation.nami.manifest.sources);
    home.activationPackage
