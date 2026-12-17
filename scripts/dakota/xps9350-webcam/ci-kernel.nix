# Build the unsigned driver in a sandbox, before any signing material exists.
{image}: let
  lock = builtins.fromJSON (builtins.readFile ../../../flake.lock);
  nixpkgs = builtins.fetchTree lock.nodes.${lock.nodes.${lock.root}.inputs.nixpkgs}.locked;
  pkgs = import ../../../lib/mk-pkgs.nix {inherit nixpkgs;} "x86_64-linux";
  input = name: sha256:
    if builtins.hashFile "sha256" "${image}/${name}" != sha256
    then throw "Review the new Dakota kernel input ${name} before rebuilding the webcam module"
    else
      builtins.path {
        inherit name sha256;
        path = /. + "${image}/${name}";
        recursive = false;
      };
  config = input "config" "ea29d54209efc07ed6a865b4532afe2f3983a024555f798a19dd2e78e6264004";
  kernel = input "vmlinuz" "5a32ae9b932fbb7082d046321c715c349d85687ba4aa1fdb11c3f420238bb020";
  bridge = input "ipu-bridge.ko.zst" "aa3b3350a0a4b8ccc6b15714aeed8efafd4c053f2ee8fb915bb21ac494596912";
in
  pkgs.gcc16Stdenv.mkDerivation {
    pname = "finite-intel-cvs";
    version = "7.3.8";
    src = pkgs.fetchurl {
      url = "https://cdn.kernel.org/pub/linux/kernel/v7.x/linux-7.3.8.tar.xz";
      sha256 = "92e118f37ec9971bb20f91144cc5907fac4af7899f60109681ce2462e0e22eec";
    };
    nativeBuildInputs = with pkgs; [
      bc
      bison
      flex
      pkg-config
      file
      pahole
      kmod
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
      python3 ${./ci-kernel-exports.py} ../vmlinux ../ipu-bridge.ko > ../headers/Module.symvers
      bash ${./source-build-intel-cvs.sh} "$PWD" "$PWD/../headers" "$PWD/../intel_cvs.ko"
      # The linker build ID hashes debug paths in the randomized external
      # build directory. Drop it with those paths before signing.
      strip --strip-debug --remove-section=.note.gnu.build-id ../intel_cvs.ko
      test "$(modinfo -F name ../intel_cvs.ko)" = intel_cvs
      test "$(modinfo -F vermagic ../intel_cvs.ko)" = '7.3.8 SMP preempt mod_unload '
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
