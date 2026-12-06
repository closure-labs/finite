FROM registry.fedoraproject.org/fedora@sha256:89fe812033e4b10bb8b05bd573fce914e7a11c2337772ede441c9382f874717b AS builder
SHELL ["/bin/bash", "-euo", "pipefail", "-c"]

ADD https://dl.fedoraproject.org/pub/fedora/linux/updates/45/Everything/source/tree/Packages/n/nix-2.35.6-1.fc45.src.rpm /tmp/fedora-nix.src.rpm
COPY fedora-nix-2.35.6-completed-resume.patch /tmp/
RUN set -eu; \
    sha256sum -c <<<'068a3699d90ed680a86ddae2338021fe198ed369c59f5f64d2347ae55855f919  /tmp/fedora-nix.src.rpm'; \
    test "$(rpm --eval '%fedora')" = 45; \
    key=/usr/share/pki/rpm-gpg/RPM-GPG-KEY-fedora-45-primary; \
    rpmkeys --import "$key"; \
    signature=$(rpmkeys --checksig --verbose /tmp/fedora-nix.src.rpm); \
    grep -F 'key fingerprint: 4f50a6114cd5c6976a7f1179655a4b02f577861e: OK' <<<"$signature"; \
    test "$(rpm -qp --qf '%{NAME} %{VERSION} %{RELEASE} %{SOURCEPACKAGE}' /tmp/fedora-nix.src.rpm)" = 'nix 2.35.6 1.fc45 1'; \
    chmod 0644 /tmp/fedora-nix.src.rpm; \
    dnf -y install 'dnf5-command(builddep)' rpm-build redhat-rpm-config file findutils patch; \
    install -d -o nobody -g nobody /tmp/rpmbuild /out

ENV HOME=/tmp/rpmbuild
USER nobody:nobody
RUN --network=none rpm -i --define '_topdir /tmp/rpmbuild' /tmp/fedora-nix.src.rpm && \
    cd /tmp/rpmbuild && \
    cp /tmp/fedora-nix-2.35.6-completed-resume.patch SOURCES/ && \
    sed -i '/^Release:/c\Release:        1.fc45.finite.1' SPECS/nix.spec && \
    sed -i '/^Patch9:/a\Patch10:        fedora-nix-2.35.6-completed-resume.patch' SPECS/nix.spec && \
    grep -Fx 'Patch10:        fedora-nix-2.35.6-completed-resume.patch' SPECS/nix.spec

# Resolve the spec for this x86-64 builder. The source RPM's recorded
# dependencies omit busybox and libcpuid-devel for this architecture.
USER root
RUN dnf -y builddep /tmp/rpmbuild/SPECS/nix.spec && dnf clean all

USER nobody:nobody
RUN --network=none cd /tmp/rpmbuild && \
    rpmbuild -bb --define '_topdir /tmp/rpmbuild' --define '_smp_ncpus_max 2' SPECS/nix.spec && \
    cp RPMS/x86_64/{nix,nix-core,nix-libs}-2.35.6-1.fc45.finite.1.x86_64.rpm \
       RPMS/noarch/{nix-daemon,nix-filesystem,nix-legacy,nix-system}-2.35.6-1.fc45.finite.1.noarch.rpm /out/ && \
    cd /out && sha256sum -- *.rpm >SHA256SUMS && \
    rpm -qa --qf '%{NAME} %{EPOCHNUM}:%{VERSION}-%{RELEASE}.%{ARCH}\n' | LC_ALL=C sort >build-dependencies.txt

FROM scratch AS packages
COPY --from=builder /out/ /
