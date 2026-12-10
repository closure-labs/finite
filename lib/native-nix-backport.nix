{
  inputs,
  system,
  determinatePinFile ? ../sources/determinate-nix.json,
}: let
  # The switch lives in the reviewed source pin. This file must only be
  # imported while sources/determinate-nix.json has a non-null nativeBackport;
  # lib/image-payload.nix never references it once the backport is retired.
  pin = builtins.fromJSON (builtins.readFile determinatePinFile);
  backport = pin.nativeBackport;
  successor = determinatePinFile == ../sources/dakota-determinate-successor.json;
  sourceNarHash = builtins.replaceStrings ["+" "/" "="] ["%2B" "%2F" "%3D"] backport.sourceNarHash;
  upstream =
    if successor
    then builtins.getFlake "github:DeterminateSystems/nix-src/${backport.revision}?narHash=${sourceNarHash}"
    else inputs.native-nix;
  pkgs = import upstream.inputs.nixpkgs {inherit system;};
  originalSourceSha256 = backport.originalSourceSha256 or "92865d00ce339532f7e15ed952479e1985500e02446c1497dd0523699aa0753d";
  patchedSourceSha256 = backport.patchedSourceSha256 or "0f7106c425f195a69f31a602670231b14fc0fa2c0b31bc89506004764e276432";
  patchFile =
    if successor
    then ../patches/nix/completed-resume-416-determinate-3.24.5.patch
    else ../patches/nix/completed-resume-416.patch;
  # Project this one file: a whole-checkout store reference would rebuild Nix
  # after unrelated source changes even when the patch bytes are unchanged.
  patch = builtins.path {
    path = patchFile;
    name = "completed-resume-416.patch";
  };
  components = (upstream.lib.makeComponents {inherit pkgs;}).overrideScope (
    _: previous: {
      nix-store = previous.nix-store.overrideAttrs (old: {
        postPatch =
          (old.postPatch or "")
          + ''
            echo '${originalSourceSha256}  filetransfer.cc' | sha256sum -c -
            patch -p3${
              if successor
              then " --fuzz=0"
              else ""
            } < ${patch}
            echo '${patchedSourceSha256}  filetransfer.cc' | sha256sum -c -
          '';
      });
    }
  );
in
  assert backport != null;
  # The runtime is coupled to one installer release and one source revision.
  # These assertions never enter a derivation; they only refuse a mismatch.
  assert pin.version
  == (
    if successor
    then "3.24.5"
    else "3.24.2"
  );
  assert upstream.rev == backport.revision;
  assert builtins.hashFile "sha256" patchFile == backport.patchSha256; {
    runtime = components.nix-cli;
    library = components.nix-store;
    closure = pkgs.closureInfo {rootPaths = [components.nix-cli];};
    inherit patch patchedSourceSha256;
    inherit (backport) revision;
  }
