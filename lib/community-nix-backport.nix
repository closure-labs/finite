# Build the upstream release with its own pinned dependencies and the local
# file transfer fix and UKI sandbox controls. The independent
# installer trial uses the original binary.
{system}: let
  pin = builtins.fromJSON (builtins.readFile ../sources/dakota-community-nix.json);
  backport = pin.nativeBackport;
  src = builtins.fetchTree {
    type = "github";
    owner = "NixOS";
    repo = "nix";
    rev = backport.revision;
    narHash = backport.sourceNarHash;
  };
  lock = builtins.fromJSON (builtins.readFile "${src}/flake.lock");
  pkgs = import (builtins.fetchTree lock.nodes.${lock.nodes.${lock.root}.inputs.nixpkgs}.locked) {inherit system;};
  scopes = import "${src}/packaging/scopes.nix" {
    inherit src;
    inherit (pkgs) lib;
    officialRelease = true;
  };
  patch = builtins.path {
    path = ../patches/nix/community-completed-resume-416.patch;
    name = "community-completed-resume-416.patch";
  };
  userNamespacePatch = builtins.path {
    path = ../patches/nix/community-required-userns.patch;
    name = "community-required-userns.patch";
  };
  importLockPatch = builtins.path {
    path = ../patches/nix/rejected-import-lock.patch;
    name = "rejected-import-lock.patch";
  };
  importPathPatch = builtins.path {
    path = ../patches/nix/community-rejected-import-lock.patch;
    name = "community-rejected-import-lock.patch";
  };
  components = (scopes.packageSetsFor {inherit pkgs;}).nixComponents.overrideScope (
    _: previous: {
      # The optional BLAKE3 parallel backend initializes oneTBB even on
      # daemon startup, probing /proc/sys/vm/nr_hugepages before main().
      nix-util = previous.nix-util.override {
        libblake3 = pkgs.libblake3.override {useTBB = false;};
      };
      nix-store = previous.nix-store.overrideAttrs (old: {
        postPatch =
          (old.postPatch or "")
          + ''
            echo '${backport.originalSourceSha256}  filetransfer.cc' | sha256sum -c -
            patch -p3 --fuzz=0 < ${patch}
            echo '${backport.patchedSourceSha256}  filetransfer.cc' | sha256sum -c -
            patch -p3 --fuzz=0 < ${userNamespacePatch}
            patch -p3 --fuzz=0 < ${importLockPatch}
            patch -p3 --fuzz=0 < ${importPathPatch}
            # Nix probes KVM before loading nix.conf. Do not advertise a
            # device that is forbidden to the UKI service and its builders.
            echo '${pin.ukiKvmProbe.originalSha256}  globals.cc' | sha256sum -c -
            substituteInPlace globals.cc --replace-fail \
              'if (access("/dev/kvm", R_OK | W_OK) == 0)' \
              'if (getEnv("FINITE_DAKOTA_NO_KVM") != "1" && access("/dev/kvm", R_OK | W_OK) == 0)'
            echo '${pin.ukiKvmProbe.patchedSha256}  globals.cc' | sha256sum -c -
          '';
      });
    }
  );
in
  assert pin.architecture == system;
  assert components.nix-cli.outPath == pin.runtime;
  assert pin.runtime != pin.installer.runtime;
  assert pkgs.lib.fileContents "${src}/.version" == pin.version;
  assert builtins.hashFile "sha256" "${src}/src/libstore/filetransfer.cc" == backport.originalSourceSha256;
  assert builtins.hashFile "sha256" userNamespacePatch == pin.ukiUserNamespace.patchSha256;
  assert builtins.hashFile "sha256" importLockPatch == "4f9077c07818f155f845a76c9dd4712b2cae2328169e84b0baabd2f8f9d67b0b";
  assert builtins.hashFile "sha256" importPathPatch == "8722c4c221881e4a2d654269b32ec5bf0d0858d58ec3a6d8e4845a680192bfed";
  assert builtins.hashFile "sha256" patch == backport.patchSha256; {
    runtime = components.nix-cli;
    library = components.nix-store;
    closure = pkgs.closureInfo {rootPaths = [components.nix-cli];};
    inherit patch;
  }
