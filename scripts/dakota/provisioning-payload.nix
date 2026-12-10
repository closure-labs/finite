let
  lock = builtins.fromJSON (builtins.readFile ../../flake.lock);
  nixpkgs = builtins.fetchTree lock.nodes.${lock.nodes.${lock.root}.inputs.nixpkgs}.locked;
  system = (import ../../lib/project-policy.nix).platform.system;
  pkgs = import ../../lib/mk-pkgs.nix {inherit nixpkgs;} system;

  pinFile = ../../sources/dakota-determinate-successor.json;
  pin = builtins.fromJSON (builtins.readFile pinFile);
  backport = pin.nativeBackport;
  sourceNarHash = builtins.replaceStrings ["+" "/" "="] ["%2B" "%2F" "%3D"] backport.sourceNarHash;
  upstream = builtins.getFlake "github:DeterminateSystems/nix-src/${backport.revision}?narHash=${sourceNarHash}";
  runtimePkgs = import upstream.inputs.nixpkgs {inherit system;};

  patchFile = ../../patches/nix/completed-resume-416-determinate-3.24.5.patch;
  patch = builtins.path {
    path = patchFile;
    name = "completed-resume-416.patch";
  };
  components = (upstream.lib.makeComponents {pkgs = runtimePkgs;}).overrideScope (
    _: previous: {
      nix-store = previous.nix-store.overrideAttrs (old: {
        postPatch =
          (old.postPatch or "")
          + ''
            echo '${backport.originalSourceSha256}  filetransfer.cc' | sha256sum -c -
            patch -p3 --fuzz=0 < ${patch}
            echo '${backport.patchedSourceSha256}  filetransfer.cc' | sha256sum -c -
          '';
      });
    }
  );
  runtime = components.nix-cli;
  library = "${components.nix-store}/lib/libnixstore.so";
  closure = runtimePkgs.closureInfo {rootPaths = [runtime];};
in {
  filesystem-tools = pkgs.e2fsprogs.bin;
  iso-host-tools = pkgs.just;

  payload =
    assert backport != null;
    assert pin.version == "3.24.5";
    assert upstream.rev == backport.revision;
    assert builtins.hashFile "sha256" patchFile == backport.patchSha256;
      pkgs.runCommand "finite-dakota-nix-payload" {} ''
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
          "library": "${library}",
          "librarySha256": digest("${library}"),
          "sourceRevision": "${backport.revision}",
          "patchedSourceSha256": "${backport.patchedSourceSha256}",
          "patchSha256": digest("${patch}")
        }, indent=2) + "\n")
        PY
      '';
}
