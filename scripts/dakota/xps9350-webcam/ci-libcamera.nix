# Build a single Dakota ABI library. No Nix store paths may be needed at runtime.
let
  lock = builtins.fromJSON (builtins.readFile ../../../flake.lock);
  nixpkgs = builtins.fetchTree lock.nodes.${lock.nodes.${lock.root}.inputs.nixpkgs}.locked;
  pkgs = import ../../../lib/mk-pkgs.nix {inherit nixpkgs;} "x86_64-linux";
  camera = pkgs.fetchurl {
    url = "https://codeload.github.com/libcamera-org/libcamera/tar.gz/refs/tags/v0.8.0";
    sha256 = "5ecea748d40d531ba1c977f56aab7180ce81871f6267e672968c7ace2a8dfdfd";
  };
  # Match the commit in libcamera's subprojects/libyuv.wrap. Dakota has no
  # shared libyuv. Meson compiles its virtual pipeline dependency as PIC.
  yuv = pkgs.fetchurl {
    url = "https://codeload.github.com/lemenkov/libyuv/tar.gz/500f45652c459cfccd20f83f297eb66cb7b015cb";
    sha256 = "78a865376b58515f3325b918ba35aecd4ff74714855ce0675c5092e3bc18f683";
  };
in
  pkgs.runCommandCC "finite-dakota-libcamera-0.8.0-stop29065" {
    nativeBuildInputs = with pkgs; [
      meson
      ninja
      pkg-config
      cmake
      patchelf
      python3
      python3Packages.jinja2
      python3Packages.pyyaml
      python3Packages.ply
    ];
    buildInputs = with pkgs; [libjpeg libyaml gnutls udev libglvnd];
    strictDeps = true;
    NIX_NO_SELF_RPATH = 1;
    allowedReferences = [];
    dontFixup = true;
  } ''
    tar xzf ${camera}
    cd libcamera-0.8.0
    patch --batch --fuzz=0 -p1 < ${./patches/libcamera-0.8.0-stop.patch}
    echo '0.8.0+finite-stop29065' > .tarball-version
    mkdir subprojects/libyuv
    tar xzf ${yuv} --strip-components=1 -C subprojects/libyuv
    patchShebangs utils/ src/
    meson setup build --prefix=/usr --libdir=lib/x86_64-linux-gnu \
      --libexecdir=libexec --sysconfdir=/etc --buildtype=release --wrap-mode=nodownload \
      -Dauto_features=disabled -Dpipelines=auto -Dipas=ipu3,softisp \
      -Dudev=enabled -Dsoftisp-gpu=enabled -Dlibdw=disabled
    export NIX_DONT_SET_RPATH_x86_64_unknown_linux_gnu=1
    ninja -j"$NIX_BUILD_CORES" -C build src/libcamera/libcamera.so.0.8.0
    target=$out/libcamera.so.0.8
    install -Dm755 build/src/libcamera/libcamera.so.0.8.0 "$target"
    patchelf --remove-rpath "$target"
    test "$(patchelf --print-soname "$target")" = libcamera.so.0.8
  ''
