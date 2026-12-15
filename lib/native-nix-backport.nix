{
  inputs,
  system,
  pin ? builtins.fromJSON (builtins.readFile ../sources/determinate-nix.json),
}: let
  # The standard image and the Dakota kit share the same patched derivation.
  # Each caller still controls retirement through its own reviewed pin.
  originalSourceSha256 = "1e788850ec16d1427675246080a2201f71e7886b02efb5ff67716d207f8972e1";
  patchedSourceSha256 = "5db950d3c17467d0ea9c8420be3dadafe96b2e2400cfa4a5ba629d5c22f8e687";
  backport = pin.nativeBackport;
  upstream = inputs.native-nix;
  pkgs = import upstream.inputs.nixpkgs {inherit system;};
  # Project this one file: a whole-checkout store reference would rebuild Nix
  # after unrelated source changes even when the patch bytes are unchanged.
  patch = builtins.path {
    path = ../patches/nix/completed-resume-416.patch;
    name = "completed-resume-416.patch";
  };
  importLockPatch = builtins.path {
    path = ../patches/nix/rejected-import-lock.patch;
    name = "rejected-import-lock.patch";
  };
  importPathPatch = builtins.path {
    path = ../patches/nix/determinate-rejected-import-lock.patch;
    name = "determinate-rejected-import-lock.patch";
  };
  components = (upstream.lib.makeComponents {inherit pkgs;}).overrideScope (
    _: previous: {
      nix-store = previous.nix-store.overrideAttrs (old: {
        postPatch =
          (old.postPatch or "")
          + ''
            echo '${originalSourceSha256}  filetransfer.cc' | sha256sum -c -
            patch -p3 --fuzz=0 < ${patch}
            echo '${patchedSourceSha256}  filetransfer.cc' | sha256sum -c -
            patch -p3 --fuzz=0 < ${importLockPatch}
            patch -p3 --fuzz=0 < ${importPathPatch}
          '';
      });
    }
  );
in
  assert backport != null;
  # The runtime is coupled to one installer release and one source revision.
  # These assertions never enter a derivation; they only refuse a mismatch.
  assert pin.version == "3.25.0";
  assert upstream.rev == backport.revision;
  assert builtins.hashFile "sha256" importLockPatch == "4f9077c07818f155f845a76c9dd4712b2cae2328169e84b0baabd2f8f9d67b0b";
  assert builtins.hashFile "sha256" importPathPatch == "8ede7c47b38c5fa14275a8694401bb726333c8ab6b00e0d4f4b7b1ff1454b2c7";
  assert builtins.hashFile "sha256" ../patches/nix/completed-resume-416.patch == backport.patchSha256; {
    runtime = components.nix-cli;
    library = components.nix-store;
    closure = pkgs.closureInfo {rootPaths = [components.nix-cli];};
    inherit patch patchedSourceSha256 originalSourceSha256;
    inherit (backport) revision;
  }
