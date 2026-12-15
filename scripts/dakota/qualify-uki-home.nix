# Exercise the pinned Foundation activation offline in both UKI guests. Keep
# the user package selection small. Desktop application QA runs separately.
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
        home.packages = lib.mkForce [pkgs.hello];
        home.file.".finite-qa".text = "foundation";
      })
    ];
  };
in
  assert builtins.elem "home/apparmor" home.config.foundation.featureIds;
  assert home.config.foundation.apparmor.enable && home.config.home.activation ? foundationAppArmor;
    home.activationPackage
