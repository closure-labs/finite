#!/usr/bin/env bash
# Execute in the pinned OS. Verify the SONAME, dependency set, patch and
# relocation against stock libcamera-base without enumerating real cameras.
set -euo pipefail
export LC_ALL=C
unset LD_LIBRARY_PATH LD_PRELOAD
# Refuse an image that the installer and early boot ABI guards would reject.
sha256sum --check <<'EOF'
9afb50fe1a932cba63357807a3f334e290d02387e1df9118135c91b61f3279de  /usr/lib/x86_64-linux-gnu/libcamera.so.0.8
91a44e54c2187412d8f348f5ba1590b9055ea0108c1d57f76e2adfe549ec54ff  /usr/lib/x86_64-linux-gnu/libcamera-base.so.0.8
EOF
stock=/usr/lib/x86_64-linux-gnu/libcamera.so.0.8
candidate=${1:?candidate directory required}/libcamera.so.0.8
dynamic=$(readelf -dW "$candidate")
[[ $dynamic == *'Library soname: [libcamera.so.0.8]'* && $dynamic != *'(RUNPATH)'* && $dynamic != *'(RPATH)'* ]]
needed() { readelf -dW "$1" | sed -n '/(NEEDED)/s/.*\[\([^]]*\)\].*/\1/p' | sort; }
diff -u <(needed "$stock") <(needed "$candidate")
nm -D --defined-only --demangle "$candidate" |
    grep -F ' libcamera::SimpleCameraData::completePendingRequests()' >/dev/null
dependencies=$(LD_LIBRARY_PATH="$1" ldd -r "$candidate")
if grep -Eq 'not found|undefined symbol:' <<< "$dependencies"; then
    echo "$dependencies" >&2
    exit 1
fi
[[ $(LD_LIBRARY_PATH="$1" /usr/bin/cam --version) == 'libcamera version v0.8.0+finite-stop29065' ]]
