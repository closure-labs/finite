ARG NATIVE_ROOT
FROM $NATIVE_ROOT
LABEL io.finite.validation-only="true" io.finite.production-eligible="false" \
      io.finite.qualification-scope="encrypted-nix-roundtrip"
COPY roundtrip-guest.py serial_records.py probe.sh check-native-nix-nars.py /usr/libexec/finite/nix-roundtrip/
COPY --chmod=0755 first-login-fixture.sh /usr/libexec/finite/nix-roundtrip/
COPY first-login-profile.json /usr/libexec/finite/nix-roundtrip/
COPY roundtrip-guest.service /usr/lib/systemd/system/
RUN set -eu; case "$(cat /usr/share/finite/build-profile)" in \
      finite-native|finite-native-fedora-nix-pilot) ;; *) exit 1 ;; esac; \
    test ! -e /usr/lib/systemd/system/multi-user.target.wants/validation-guest.service; \
    printf '%s\n' 'kargs = ["rw", "console=ttyS0,115200n8", "rd.plymouth=0", "plymouth.enable=0"]' \
      > /usr/lib/bootc/kargs.d/00-finite-native.toml; \
    systemctl enable roundtrip-guest.service
