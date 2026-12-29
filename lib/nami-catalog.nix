# The impure ISO preparation step takes one signed snapshot. Upstream keeps
# just two release directories. For an offline rebuild pass the archived
# snapshot directory containing index-vendor-version, index-x86_64-linux.json.xz
# and index-x86_64-linux.json.xz.sig.
{
  pkgs,
  snapshot ? null,
}: let
  menu = "https://namios.dev/menu";
  channel = "${menu}/nixos-unstable";
  file = "index-x86_64-linux.json.xz";
  release = pkgs.lib.removeSuffix "\n" (builtins.readFile (
    if snapshot == null
    then builtins.fetchurl channel
    else snapshot + "/index-vendor-version"
  ));
  source = name:
    if snapshot == null
    then builtins.fetchurl "${menu}/${release}/${name}"
    # Restore the same flat store paths that fetchurl produced.
    else
      builtins.path {
        path = snapshot + "/${name}";
        recursive = false;
      };
  catalog = assert builtins.match "[0-9a-f]{12}" release != null;
    pkgs.runCommand "finite-nami-catalog-${release}" {
      nativeBuildInputs = [pkgs.openssl];
    } ''
      mkdir "$out"
      echo '${release}' > "$out/index-vendor-version"
      install -m0444 ${source file} "$out/${file}"
      install -m0444 ${source "${file}.sig"} "$out/${file}.sig"

      # Nami 0.50 packaging/catalog-keys, nami-catalog-1. Check the upstream
      # Ed25519 signature over the compressed index before publishing an ISO.
      cat > key.pem <<'KEY'
      -----BEGIN PUBLIC KEY-----
      MCowBQYDK2VwAyEACdNvq8KcSwwUjthvsdvhCV7CEE9uDrugyeo+DetSefk=
      -----END PUBLIC KEY-----
      KEY
      sed -n 's/^nami-catalog-1://p' "$out/${file}.sig" | base64 -d > signature
      printf 'tray-catalog-v1:%s' "$(sha256sum "$out/${file}" | cut -d' ' -f1)" > message
      openssl pkeyutl -verify -pubin -inkey key.pem -rawin -in message -sigfile signature
    '';
in
  pkgs.writeShellApplication {
    name = "seed-nami-catalog";
    runtimeInputs = [pkgs.coreutils];
    passthru.snapshot = catalog;
    text = ''
      # Only run as the daemon's pre-start, before it takes the store lock.
      [[ $# == 1 && -x $1 ]]
      umask 022
      root="''${NAMI_ROOT:-}"
      locations=("$root"/{nix/var/nami,nami}/{state/catalog,.})
      for dir in "''${locations[@]}"; do
        if [[ -s $dir/index.json && -s $dir/index-source &&
              $(< "$dir/index-source") != /nix/store/*-finite-nami-catalog-*/${file} ]]; then
          exit 0
        fi
      done

      # A local signed index needs no network. Nami verifies it again with
      # its built-in key and creates the search index, cache and trust state.
      "$1" update --from ${catalog}/${file}
      for dir in "''${locations[@]}"; do
        [[ -s $dir/index.json && -s $dir/index-source &&
          $(< "$dir/index-source") == ${catalog}/${file} ]] || continue
        # Preserve the release URLs for builds and version history. Publish
        # the refresh channel last so a power loss retries the local import.
        record() {
          local tmp
          tmp=$(mktemp "$dir/.seed.XXXXXXXX")
          printf '%s' "$2" > "$tmp"
          chmod 0644 "$tmp"
          mv -Tf "$tmp" "$dir/$1"
        }
        record index-resolved '${menu}/${release}/${file}'
        record drvs-source '${menu}/${release}/drvs'
        record versions-source '${menu}/${release}/versions'
        record index-source '${channel}'
        exit 0
      done
      echo 'Cannot locate the imported Nami catalog' >&2
      exit 1
    '';
  }
