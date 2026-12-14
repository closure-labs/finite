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
  inherit (checked) runtime closure patch;
  libraryPath = "${checked.library}/lib/libnixstore.so";
in {
  # The cache writer evaluates only the runtime and its required store library.
  inherit (checked) runtime library;
  filesystem-tools = pkgs.e2fsprogs.bin;
  iso-host-tools = pkgs.just;

  payload = pkgs.runCommand "finite-dakota-nix-payload" {} ''
    mkdir -p "$out/nix-runtime/store"
    cp ${pinFile} "$out/determinate-nix.json"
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
      "sourceRevision": "${backport.revision}",
      "patchedSourceSha256": "${backport.patchedSourceSha256}",
      "patchSha256": digest("${patch}")
    }, indent=2) + "\n")
    PY
  '';
}
