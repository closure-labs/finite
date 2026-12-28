let
  lock = builtins.fromJSON (builtins.readFile ../../flake.lock);
  nixpkgs = builtins.fetchTree lock.nodes.${lock.nodes.${lock.root}.inputs.nixpkgs}.locked;
  system = (import ../../lib/project-policy.nix).platform.system;
  pkgs = import ../../lib/mk-pkgs.nix {inherit nixpkgs;} system;

  determinate = import ./determinate-runtime.nix;
  communityPin = ../../sources/dakota-community-nix.json;
  community = import ../../lib/community-nix-backport.nix {inherit system;};
  mkPayload = name: closure: receipts:
    pkgs.runCommand "finite-dakota-${name}-payload" {} ''
      mkdir -p "$out/nix-runtime/store"
      cp ${closure}/registration "$out/nix-runtime/registration"
      cp ${closure}/store-paths "$out/nix-runtime/store-paths"
      while IFS= read -r path; do
        cp -a "$path" "$out/nix-runtime/store/"
      done < ${closure}/store-paths
      ${receipts}
    '';
in {
  # Keep host tools and the community runtime evaluable without a resolution.
  inherit (determinate) runtime library upgrade;
  communityRuntime = community.runtime;
  communityLibrary = community.library;
  filesystem-tools = pkgs.e2fsprogs.bin;
  iso-host-tools = pkgs.just;

  payload = mkPayload "nix" determinate.closure ''
    cp ${determinate.upgrade}/determinate-nix.json "$out/"
    cp ${determinate.upgrade}/runtime.json "$out/nix-runtime/"
  '';
  communityPayload = let
    inherit (community) runtime closure patch;
    libraryPath = "${community.library}/lib/libnixstore.so";
    source = (builtins.fromJSON (builtins.readFile communityPin)).nativeBackport;
  in
    mkPayload "community-nix" closure ''
      cp ${communityPin} "$out/community-nix.json"
      ${pkgs.python3}/bin/python3 - "$out/nix-runtime/runtime.json" <<'PY'
      import hashlib, json, pathlib, sys
      digest = lambda p: hashlib.sha256(pathlib.Path(p).read_bytes()).hexdigest()
      pathlib.Path(sys.argv[1]).write_text(json.dumps({
        "schema": 1, "runtime": "${runtime}",
        "binarySha256": digest("${runtime}/bin/nix"),
        "library": "${libraryPath}",
        "librarySha256": digest("${libraryPath}"),
        "sourceRevision": "${source.revision}",
        "patchedSourceSha256": "${source.patchedSourceSha256}",
        "patchSha256": digest("${patch}")
      }, indent=2) + "\n")
      PY
    '';
}
