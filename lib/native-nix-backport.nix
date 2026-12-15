{
  inputs,
  system,
  pin ? builtins.fromJSON (builtins.readFile ../sources/determinate-nix.json),
}: let
  # The standard image and the Dakota kit share the same patched derivation.
  # Each caller still controls retirement through its own reviewed pin.
  originalSourceSha256 = "1e788850ec16d1427675246080a2201f71e7886b02efb5ff67716d207f8972e1";
  patchedSourceSha256 = "5db950d3c17467d0ea9c8420be3dadafe96b2e2400cfa4a5ba629d5c22f8e687";
  # Keep the opt-out in the same cached derivation. Only the Dakota UKI
  # sets it. Other profiles retain automatic KVM discovery.
  originalGlobalsSha256 = "731bbe8000ad94fd8ca6aa52450a1072b430bf3713a0942199270b8c1143019c";
  patchedGlobalsSha256 = "6e460710ca3e5f829670ae7ba7f4a0411cbe575c1db53f26c3f85475e5eb39fc";
  backport = pin.nativeBackport;
  upstream = inputs.native-nix;
  pkgs = import upstream.inputs.nixpkgs {inherit system;};
  # Project this one file: a whole-checkout store reference would rebuild Nix
  # after unrelated source changes even when the patch bytes are unchanged.
  patch = builtins.path {
    path = ../patches/nix/completed-resume-416.patch;
    name = "completed-resume-416.patch";
  };
  userNamespacePatch = builtins.path {
    path = ../patches/nix/determinate-required-userns.patch;
    name = "determinate-required-userns.patch";
  };
  components = (upstream.lib.makeComponents {inherit pkgs;}).overrideScope (
    _: previous: {
      # As with community Nix, avoid initializing oneTBB for every
      # command. It reads nr_hugepages before Nix parses configuration.
      nix-util = previous.nix-util.override {
        libblake3 = pkgs.libblake3.override {useTBB = false;};
      };
      nix-store = previous.nix-store.overrideAttrs (old: {
        postPatch =
          (old.postPatch or "")
          + ''
            echo '${originalSourceSha256}  filetransfer.cc' | sha256sum -c -
            patch -p3 --fuzz=0 < ${patch}
            echo '${patchedSourceSha256}  filetransfer.cc' | sha256sum -c -
            patch -p3 --fuzz=0 < ${userNamespacePatch}
            # Nix probes KVM before loading nix.conf.
            echo '${originalGlobalsSha256}  globals.cc' | sha256sum -c -
            substituteInPlace globals.cc --replace-fail \
              'if (access("/dev/kvm", R_OK | W_OK) == 0)' \
              'if (getEnv("FINITE_DAKOTA_NO_KVM") != "1" && access("/dev/kvm", R_OK | W_OK) == 0)'
            echo '${patchedGlobalsSha256}  globals.cc' | sha256sum -c -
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
  assert builtins.hashFile "sha256" ../patches/nix/determinate-required-userns.patch == "e8e954d51d2c7a53c074791944ec953e3d20e54bad5b62264a783b1b5adf731e";
  assert builtins.hashFile "sha256" ../patches/nix/completed-resume-416.patch == backport.patchSha256; {
    runtime = components.nix-cli;
    library = components.nix-store;
    closure = pkgs.closureInfo {rootPaths = [components.nix-cli];};
    inherit patch patchedSourceSha256 originalSourceSha256;
    inherit (backport) revision;
  }
