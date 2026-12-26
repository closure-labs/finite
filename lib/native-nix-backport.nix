{
  inputs,
  system,
  pin ? builtins.fromJSON (builtins.readFile ../sources/determinate-nix.json),
  stable ? false,
}: let
  # Keep existing cache entries for the legacy image and identical source
  # files. Other stable releases are checked against their own source tree.
  originalSourceSha256 = "1e788850ec16d1427675246080a2201f71e7886b02efb5ff67716d207f8972e1";
  patchedSourceSha256 = "5db950d3c17467d0ea9c8420be3dadafe96b2e2400cfa4a5ba629d5c22f8e687";
  # Keep the opt-out in the same cached derivation. Only the Dakota UKI
  # sets it. Other profiles retain automatic KVM discovery.
  originalGlobalsSha256 = "731bbe8000ad94fd8ca6aa52450a1072b430bf3713a0942199270b8c1143019c";
  patchedGlobalsSha256 = "6e460710ca3e5f829670ae7ba7f4a0411cbe575c1db53f26c3f85475e5eb39fc";
  upstream = inputs.native-nix;
  pkgs = import upstream.inputs.nixpkgs {inherit system;};
  store = "${upstream}/src/libstore";
  split = stable && builtins.pathExists "${store}/unix/build/unix-derivation-builder.cc";
  reuse =
    !stable
    || (!split
      && builtins.hashFile "sha256" "${store}/filetransfer.cc" == originalSourceSha256
      && builtins.hashFile "sha256" "${store}/globals.cc" == originalGlobalsSha256);
  backport =
    pin.nativeBackport
    // pkgs.lib.optionalAttrs stable {
      patchSha256 =
        if split
        then "2bda2d201fe61497d531b8292bbf5c412bbbff57ea246d732df11da4a9a76693"
        else "f60866887fb95bf11d65d47464882d4601c375ec491a3a5ef52c1e3ad731ae25";
    };
  # Project this one file: a whole-checkout store reference would rebuild Nix
  # after unrelated source changes even when the patch bytes are unchanged.
  patch = builtins.path {
    path =
      if split
      then ../patches/nix/determinate-completed-resume-416.patch
      else ../patches/nix/completed-resume-416.patch;
    name = "completed-resume-416.patch";
  };
  userNamespacePatch = builtins.path {
    path =
      if split
      then ../patches/nix/determinate-required-userns-split.patch
      else ../patches/nix/determinate-required-userns.patch;
    name = "determinate-required-userns.patch";
  };
  importLockPatch = builtins.path {
    path = ../patches/nix/rejected-import-lock.patch;
    name = "rejected-import-lock.patch";
  };
  importPathPatch = builtins.path {
    path = ../patches/nix/determinate-rejected-import-lock.patch;
    name = "determinate-rejected-import-lock.patch";
  };
  transferSource = builtins.path {
    path = "${store}/filetransfer.cc";
    name = "filetransfer.cc";
    recursive = false;
  };
  # The receipt hashes exactly the file passed to the compiler. Failed or
  # reversed hunks require review, even if upstream now contains a similar fix.
  patchedTransfer = pkgs.runCommand "finite-filetransfer.cc" {} ''
    cp ${transferSource} filetransfer.cc
    patch --forward --batch -p3 --fuzz=0 < ${patch}
    mv filetransfer.cc "$out"
  '';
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
          + (
            if reuse
            then ''
              echo '${originalSourceSha256}  filetransfer.cc' | sha256sum -c -
              patch -p3 --fuzz=0 < ${patch}
              echo '${patchedSourceSha256}  filetransfer.cc' | sha256sum -c -
            ''
            else ''
              cmp filetransfer.cc ${transferSource}
              cp ${patchedTransfer} filetransfer.cc
            ''
          )
          + ''
            patch -p3 --fuzz=0 < ${userNamespacePatch}
            patch -p3 --fuzz=0 < ${importLockPatch}
            patch -p3 --fuzz=0 < ${importPathPatch}
            # Nix probes KVM before loading nix.conf.
          ''
          + pkgs.lib.optionalString reuse ''
            echo '${originalGlobalsSha256}  globals.cc' | sha256sum -c -
          ''
          + ''
            substituteInPlace globals.cc --replace-fail \
              'if (access("/dev/kvm", R_OK | W_OK) == 0)' \
              'if (getEnv("FINITE_DAKOTA_NO_KVM") != "1" && access("/dev/kvm", R_OK | W_OK) == 0)'
          ''
          + pkgs.lib.optionalString reuse ''
            echo '${patchedGlobalsSha256}  globals.cc' | sha256sum -c -
          '';
      });
    }
  );
in
  assert pin.nativeBackport != null;
  assert upstream.rev == backport.revision;
  assert pkgs.lib.fileContents "${upstream}/.version-determinate" == pin.version;
  assert components.nix-cli.version == pin.version && components.nix-store.version == pin.version;
  assert builtins.hashFile "sha256" ../patches/nix/determinate-required-userns.patch == "e8e954d51d2c7a53c074791944ec953e3d20e54bad5b62264a783b1b5adf731e";
  assert !split || builtins.hashFile "sha256" userNamespacePatch == "8b20f748624f15ede6340694a778cdbd3cbf579e84545568fb815587ebe8385a";
  assert builtins.hashFile "sha256" importLockPatch == "4f9077c07818f155f845a76c9dd4712b2cae2328169e84b0baabd2f8f9d67b0b";
  assert builtins.hashFile "sha256" importPathPatch == "8ede7c47b38c5fa14275a8694401bb726333c8ab6b00e0d4f4b7b1ff1454b2c7";
  assert builtins.hashFile "sha256" patch == backport.patchSha256;
    {
      runtime = components.nix-cli;
      library = components.nix-store;
      closure = pkgs.closureInfo {rootPaths = [components.nix-cli];};
      inherit patch patchedTransfer transferSource;
      inherit (backport) revision;
    }
    // pkgs.lib.optionalAttrs (!stable) {inherit patchedSourceSha256 originalSourceSha256;}
