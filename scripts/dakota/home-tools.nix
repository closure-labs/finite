{
  inputs ? (builtins.getFlake (toString ../..)).inputs,
}: let
  system = "x86_64-linux";
  pkgs = import ../../lib/mk-pkgs.nix {inherit (inputs) nixpkgs;} system;
  tools = pkgs.symlinkJoin {
    name = "finite-dakota-home-tools";
    paths = [pkgs.yq-go pkgs.zenity];
  };
  closure = pkgs.closureInfo {rootPaths = [tools];};
in
  pkgs.runCommand "finite-dakota-home-tools-payload" {} ''
    mkdir -p "$out/store"
    cp ${closure}/registration "$out/registration"
    printf '%s\n' ${tools} > "$out/root"
    while IFS= read -r store_path; do
      cp -a "$store_path" "$out/store/"
    done < ${closure}/store-paths
  ''
