# The installed session uses the same pinned source, schema writer and
# editable consumer as other Finite desktops. Keep Dakota's full catalog.
{namiSnapshot ? null}: let
  inherit (import ../../.tack) foundation;
  system = (import ../../lib/project-policy.nix).platform.system;
  pkgs = foundation.lib.inputs.nixpkgs.legacyPackages.${system};
  host = import ../../lib/nami-host.nix {
    inherit pkgs foundation;
    snapshot =
      if namiSnapshot == null
      then null
      else /. + namiSnapshot;
  };
  releaseInfo = import ../../lib/foundation-release-info.nix {inherit foundation;};
  applications = foundation.lib.mkApplications {inherit pkgs releaseInfo;};
  template = foundation.lib.mkConsumerTemplate {inherit pkgs releaseInfo;};
  profile = pkgs.writeText "finite-dakota-profile.json" (builtins.toJSON {
    profile = "finite";
    foundation = "bluefin-gnomeos";
    hardware = "generic-x86_64";
  });
  nh = foundation.lib.inputs.nixpkgs-weekly.legacyPackages.${system}.nh;
in
  pkgs.runCommand "finite-dakota-home-tools" {} ''
    mkdir -p "$out/bin" "$out/share/finite"
    ln -s ${host.nami}/bin/nami "$out/bin/"
    printf '%s\n' ${pkgs.lib.escapeShellArg host.nami.version} > "$out/share/finite/nami-version"
    ln -s ${host.catalog}/bin/seed-nami-catalog "$out/bin/"
    ln -s ${host.catalog.snapshot} "$out/share/finite/nami-catalog"
    ln -s ${host.rules} "$out/share/finite/nix-system-graphics.conf"
    ln -s ${applications.foundation}/bin/foundation "$out/bin/"
    ln -s ${applications.configure}/bin/foundation-configure "$out/bin/"
    ln -s foundation-configure "$out/bin/finite-configure"
    ln -s ${applications.homeUpdate}/bin/foundation-home-update "$out/bin/finite-home-update"
    ln -s ${applications.homeInit}/bin/foundation-home-init "$out/bin/"
    ln -s ${nh}/bin/nh "$out/bin/"
    # Use the same patched dependencies as the installed Foundation commands.
    ln -s ${applications.yq}/bin/yq "$out/bin/"
    ln -s ${pkgs.jq}/bin/jq "$out/bin/"
    ln -s ${applications.zenity}/bin/zenity "$out/bin/"
    ln -s ${foundation} "$out/share/finite/foundation"
    ln -s ${template} "$out/share/finite/home-manager-template"
    ln -s ${template}/foundation.json "$out/share/finite/foundation-source.json"
    ln -s ${applications.profileCatalog} "$out/share/finite/home-profile-catalog.json"
    ln -s ${profile} "$out/share/finite/profile.json"
  ''
