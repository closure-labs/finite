# An installed system and the offline kit use the same stable resolution.
# Keep this entry point independent of the Finite flake and Home Manager.
let
  file = builtins.getEnv "FINITE_DETERMINATE_RELEASE";
  release =
    if builtins.substring 0 1 file == "/"
    then builtins.fromJSON (builtins.readFile file)
    else throw "Resolve Determinate stable first and set FINITE_DETERMINATE_RELEASE to its absolute path";
  system = "x86_64-linux";
  source = release.nativeBackport;
  companion = release.determinateNixd;
  ref = {
    type = "github";
    owner = "DeterminateSystems";
    repo = "nix-src";
    rev = source.revision;
    narHash = source.sourceNarHash;
  };
  upstream = builtins.getFlake (builtins.deepSeq ref (builtins.flakeRefToString ref));
  native = import ../../lib/native-nix-backport.nix {
    inherit system;
    inputs.native-nix = upstream;
    pin = release;
    stable = true;
  };
  inherit (native) runtime library;
  pkgs = import upstream.inputs.nixpkgs {inherit system;};
  # Reference the two actual store outputs in the receipt so rooting the
  # upgrade also keeps the complete runtime alive during the switch.
  upgrade =
    pkgs.runCommand "finite-determinate-upgrade-${release.version}" {
      resolution = builtins.toFile "determinate-release.json" (builtins.toJSON release);
      nativeBuildInputs = [pkgs.jq];
    } ''
      mkdir "$out"
      digest() { sha256sum < "$1" | cut -c1-64; }
      jq --arg original "$(digest ${native.transferSource})" \
         --arg patched "$(digest ${native.patchedTransfer})" \
         --arg patch "$(digest ${native.patch})" \
         '.nativeBackport += {originalSourceSha256: $original, patchedSourceSha256: $patched, patchSha256: $patch}' \
         "$resolution" > "$out/determinate-nix.json"
      jq --arg runtime "${runtime}" --arg library "${library}/lib/libnixstore.so" \
         --arg binarySha "$(digest ${runtime}/bin/nix)" \
         --arg librarySha "$(digest ${library}/lib/libnixstore.so)" \
         '{schema: 1, provider: "determinate", version, runtime: $runtime, library: $library,
           binarySha256: $binarySha, librarySha256: $librarySha, companionSha256: .determinateNixd.sha256,
           sourceRevision: .nativeBackport.revision, patchedSourceSha256: .nativeBackport.patchedSourceSha256,
           patchSha256: .nativeBackport.patchSha256}' "$out/determinate-nix.json" > "$out/runtime.json"
    '';
in
  assert release.schema == 1 && release.architecture == system;
  assert builtins.match "[0-9]+[.][0-9]+[.][0-9]+" release.version != null;
  assert builtins.match "[0-9a-f]{40}" source.revision != null;
  assert builtins.match "sha256-[A-Za-z0-9+/]{43}=" source.sourceNarHash != null;
  assert companion.version == release.version;
  assert companion.url == "https://install.determinate.systems/determinate-nixd/tag/v${release.version}/${system}";
  assert builtins.match "[0-9a-f]{64}" companion.sha256 != null;
  assert upstream.narHash == source.sourceNarHash; {
    inherit runtime library upgrade;
    inherit (native) closure;
  }
