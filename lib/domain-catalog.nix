# Foundation owns Home Manager choices; Finite owns their image mapping.
{homeCatalog}: let
  imageProfiles = {
    bluefin = {
      name = "finite-vintage";
      order = 40;
    };
    bluefin-dx = {
      name = "finite-vintage-dev";
      order = 30;
    };
    bluefin-gnomeos = {
      name = "finite-gnome";
      order = 20;
    };
  };
  foundations = map (entry:
    entry
    // {
      profiles =
        if builtins.hasAttr entry.name imageProfiles
        then {generic-x86_64 = imageProfiles.${entry.name};}
        else {};
    }) (builtins.filter
    (entry: entry.name == "finite" || builtins.hasAttr entry.name imageProfiles)
    homeCatalog.foundations);
  hardware = map (entry: entry // {bootc = entry.name == "generic-x86_64";}) homeCatalog.hardware;
  toAttrs = entries:
    builtins.listToAttrs (map (entry: {
        inherit (entry) name;
        value = entry;
      })
      entries);
  profiles = builtins.sort (a: b: a.order < b.order) (map (entry: {
      inherit (entry.profiles.generic-x86_64) name order;
      foundation = entry.name;
      hardware = "generic-x86_64";
    })
    (builtins.filter (entry: entry.profiles ? generic-x86_64) foundations));
in
  homeCatalog
  // {
    inherit foundations hardware;
    foundationNames = map (entry: entry.name) foundations;
    templateNames = map (entry: entry.template) foundations;
    foundationsByName = toAttrs foundations;
    hardwareByName = toAttrs hardware;
    profilesByName = toAttrs profiles;
    bootcHardwareNames = ["generic-x86_64"];
    profileOrder = map (entry: entry.name) profiles;
  }
