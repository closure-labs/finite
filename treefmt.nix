{
  programs.alejandra.enable = true;
  programs.deadnix.enable = true;

  projectRootFile = "flake.nix";

  settings.global.excludes = [".tack/default.nix"];
  settings.formatter.deadnix.priority = 1;
  settings.formatter.alejandra.priority = 2;
}
