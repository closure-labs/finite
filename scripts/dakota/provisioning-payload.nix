let
  lock = builtins.fromJSON (builtins.readFile ../../flake.lock);
  nixpkgs = builtins.fetchTree lock.nodes.${lock.nodes.${lock.root}.inputs.nixpkgs}.locked;
  system = (import ../../lib/project-policy.nix).platform.system;
  pkgs = import ../../lib/mk-pkgs.nix {inherit nixpkgs;} system;

  pinFile = ../../sources/dakota-determinate-successor.json;
  pin = builtins.fromJSON (builtins.readFile pinFile);
  backport = pin.nativeBackport;
  inputs = (builtins.getFlake (toString ../..)).inputs;
  native = import ../../lib/native-nix-backport.nix {
    inherit inputs system pin;
  };
  checked = assert inputs.native-nix.narHash == backport.sourceNarHash;
  assert native.originalSourceSha256 == backport.originalSourceSha256;
  assert native.patchedSourceSha256 == backport.patchedSourceSha256; native;
  communityPin = ../../sources/dakota-community-nix.json;
  community = import ../../lib/community-nix-backport.nix {inherit system;};
  mkPayload = name: manifest: file: components: let
    inherit (components) runtime closure patch;
    libraryPath = "${components.library}/lib/libnixstore.so";
    source = (builtins.fromJSON (builtins.readFile file)).nativeBackport;
  in
    pkgs.runCommand "finite-dakota-${name}-payload" {} ''
      mkdir -p "$out/nix-runtime/store"
      cp ${file} "$out/${manifest}.json"
      cp ${closure}/registration "$out/nix-runtime/registration"
      cp ${closure}/store-paths "$out/nix-runtime/store-paths"
      while IFS= read -r path; do
        cp -a "$path" "$out/nix-runtime/store/"
      done < ${closure}/store-paths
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
in {
  # Keep each patched pair independently evaluable by the cache workflow.
  inherit (checked) runtime library;
  communityRuntime = community.runtime;
  communityLibrary = community.library;
  filesystem-tools = pkgs.e2fsprogs.bin;
  iso-host-tools = pkgs.just;

  payload = mkPayload "nix" "determinate-nix" pinFile checked;
  communityPayload = mkPayload "community-nix" "community-nix" communityPin community;
}
