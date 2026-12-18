# Build the unsigned driver in a sandbox, before any signing material exists.
{image}: let
  lock = builtins.fromJSON (builtins.readFile ../../../flake.lock);
  nixpkgs = builtins.fetchTree lock.nodes.${lock.nodes.${lock.root}.inputs.nixpkgs}.locked;
  pkgs = import ../../../lib/mk-pkgs.nix {inherit nixpkgs;} "x86_64-linux";
  verifier = builtins.fromJSON (builtins.readFile ../../../sources/dakota-uki-verifier.json);
  release = verifier.kernelRelease;
  # Keep unrelated bootc, initramfs, and base digest updates out of this derivation.
  releaseFile = builtins.toFile "dakota-kernel-release.json" (builtins.toJSON {kernelRelease = release;});
  # kernel.org calls the initial x.y.0 release linux-x.y.
  sourceVersion = pkgs.lib.removeSuffix ".0" release;
  major = pkgs.lib.versions.major release;
  input = name: sha256:
    if builtins.hashFile "sha256" "${image}/${name}" != sha256
    then throw "Review the new Dakota kernel input ${name} before rebuilding the webcam module"
    else
      builtins.path {
        inherit name sha256;
        path = /. + "${image}/${name}";
        recursive = false;
      };
  config = input "config" verifier.xps9350.configSha256;
  kernel = input "vmlinuz" verifier.bootFiles."usr/lib/modules/${release}/vmlinuz";
  bridge = input "ipu-bridge.ko.zst" verifier.xps9350.bridgeSha256;
in
  assert builtins.match "[0-9]+[.][0-9]+[.][0-9]+" release != null;
    pkgs.gcc16Stdenv.mkDerivation {
      pname = "finite-intel-cvs";
      version = release;
      inherit (verifier.xps9350) btfSha256;
      src = pkgs.fetchurl {
        url = "https://cdn.kernel.org/pub/linux/kernel/v${major}.x/linux-${sourceVersion}.tar.xz";
        sha256 = verifier.xps9350.kernelSourceSha256;
      };
      nativeBuildInputs = with pkgs; [
        bc
        bison
        flex
        pkg-config
        file
        pahole
        kmod
        jq
        zstd
        (python3.withPackages (p: [p.pyelftools]))
      ];
      buildInputs = with pkgs; [openssl elfutils zlib];
      hardeningDisable = ["all"];
      dontFixup = true;
      buildPhase = ''
        patchShebangs scripts/bpf_doc.py scripts/extract-vmlinux
        export KBUILD_BUILD_USER=finite KBUILD_BUILD_HOST=ci
        export KBUILD_BUILD_TIMESTAMP='Thu Nov 10 15:00:00 UTC 2011'
        test "$(gcc -dumpfullversion)" = 16.2.0
        mkdir ../headers
        cp ${config} ../headers/.config
        chmod u+w ../headers/.config
        make O="$PWD/../headers" olddefconfig
        make -j"$NIX_BUILD_CORES" O="$PWD/../headers" modules_prepare

        # Dakota ships no headers or Module.symvers. This specific release has
        # CONFIG_MODVERSIONS=n, so its real export tables suffice for modpost.
        grep -Fx '# CONFIG_MODVERSIONS is not set' ../headers/.config
        scripts/extract-vmlinux ${kernel} > ../vmlinux
        zstd -dc ${bridge} > ../ipu-bridge.ko
        python3 ${./ci-kernel-exports.py} ../vmlinux ../ipu-bridge.ko "$btfSha256" > ../headers/Module.symvers
        bash ${./source-build-intel-cvs.sh} "$PWD" "$PWD/../headers" "$PWD/../intel_cvs.ko" ${releaseFile}
        # The linker build ID hashes debug paths in the randomized external
        # build directory. Drop it with those paths before signing.
        strip --strip-debug --remove-section=.note.gnu.build-id ../intel_cvs.ko
        test "$(modinfo -F name ../intel_cvs.ko)" = intel_cvs
        test "$(modinfo -F vermagic ../intel_cvs.ko)" = "$version SMP preempt mod_unload "
        test "$(modinfo -F depends ../intel_cvs.ko)" = ipu_bridge
        modinfo -F alias ../intel_cvs.ko | grep -Fx 'acpi*:INTC10DE:*'
        # Kernel module loader rejects a mismatched struct module layout.
        size() { objdump -h "$1" | awk '$2 == ".gnu.linkonce.this_module" { print $3 }'; }
        test -n "$(size ../intel_cvs.ko)"
        test "$(size ../intel_cvs.ko)" = "$(size ../ipu-bridge.ko)"
        test -z "$(modinfo -F signer ../intel_cvs.ko)"
      '';
      installPhase = ''
        mkdir "$out"
        install -m 0644 ../intel_cvs.ko "$out/"
        install -m 0755 ../headers/scripts/sign-file "$out/"
      '';
    }
