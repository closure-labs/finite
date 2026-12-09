{
  pkgs,
  lib,
  catalog,
  homeScaffold,
  version,
  foundation,
  inputs,
  releaseInfo,
  determinatePinFile ? ../sources/determinate-nix.json,
}: let
  determinate = builtins.fromJSON (builtins.readFile determinatePinFile);
  # sources/determinate-nix.json owns the switch: an object keeps the patched
  # runtime, null retires it. Nix is lazy and `native` is referenced only from
  # nativeRuntime below, so a retired payload never imports the backport and
  # never evaluates or builds the native-nix input.
  native = import ./native-nix-backport.nix {
    inherit inputs determinatePinFile;
    system = pkgs.stdenv.hostPlatform.system;
  };
  nativeRuntime = lib.optionalString (determinate.nativeBackport != null) ''
    mkdir -p "$out/nix-runtime/store"
    cp ${native.closure}/registration "$out/nix-runtime/registration"
    cp ${native.closure}/store-paths "$out/nix-runtime/store-paths"
    while IFS= read -r path; do
      cp -a "$path" "$out/nix-runtime/store/"
    done < ${native.closure}/store-paths
    ${pkgs.python3}/bin/python3 - "$out/nix-runtime/runtime.json" <<'PY'
    import hashlib, json, pathlib, sys
    digest = lambda p: hashlib.sha256(pathlib.Path(p).read_bytes()).hexdigest()
    pathlib.Path(sys.argv[1]).write_text(json.dumps({
      "schema": 1, "runtime": "${native.runtime}",
      "binarySha256": digest("${native.runtime}/bin/nix"),
      "library": "${native.library}/lib/libnixstore.so",
      "librarySha256": digest("${native.library}/lib/libnixstore.so"),
      "sourceRevision": "${native.revision}",
      "patchedSourceSha256": "${native.patchedSourceSha256}",
      "patchSha256": digest("${native.patch}")
    }, indent=2) + "\n")
    PY
  '';
  fetch = asset: pkgs.fetchurl {inherit (asset) url sha256;};
  homeCatalog = pkgs.writeText "home-profile-catalog.json" (
    builtins.toJSON (
      import ./home-catalog.nix {
        domainCatalog = catalog;
        inherit lib version foundation;
      }
    )
  );
  payload = pkgs.runCommand "finite-image-payload-${version}" {} ''
    mkdir -p "$out/home-manager-template"
    cp -R ${homeScaffold}/. "$out/home-manager-template/"
    cp ${homeCatalog} "$out/home-profile-catalog.json"
    cp -R ${foundation}/. "$out/foundation/"
    cp ${pkgs.writeText "foundation-source.json" (builtins.toJSON releaseInfo)} "$out/foundation-source.json"
    cp ${../VERSION} "$out/version"
    cp ${determinatePinFile} "$out/determinate-nix.json"
    cp ${fetch determinate.installer} "$out/determinate-nix-installer"
    cp ${fetch determinate.selinuxPolicy} "$out/determinate-nix.pp"
    cp ${fetch determinate.selinuxFileContexts} "$out/nix.fc"
    chmod 0555 "$out/determinate-nix-installer"
    ${nativeRuntime}
  '';
in {
  inherit payload homeCatalog;
}
