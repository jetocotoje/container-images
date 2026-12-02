# syntax=docker/dockerfile:1@sha256:572cebbc2b15e6f84c077742952674889cb63cd5e9b80abdffcbe587b6f19183

ARG PG_VERSION
ARG FLAVOUR
ARG OS
ARG PG_DIGEST

# renovate: datasource=github-releases depName=pgsty/vchord
ARG VCHORD_VERSION=1.5.0

FROM scratch AS vchord

ARG PG_MAJOR
ARG VCHORD_VERSION
ARG TARGETARCH

ADD https://github.com/pgsty/vchord/releases/download/${VCHORD_VERSION}/postgresql-${PG_MAJOR}-vchord_${VCHORD_VERSION}-1_${TARGETARCH}.deb \
    https://github.com/pgsty/vchord/releases/download/${VCHORD_VERSION}/postgresql-${PG_MAJOR}-vchord_${VCHORD_VERSION}-1_${TARGETARCH}.deb.sha256 \
    /

FROM ghcr.io/cloudnative-pg/postgresql:${PG_VERSION}-${FLAVOUR}-${OS}@${PG_DIGEST} AS tested

ARG PG_MAJOR

USER root

RUN --mount=type=bind,from=vchord,target=/tmp/vchord \
    cd /tmp/vchord \
    && sha256sum --check --strict ./*.sha256 \
    && dpkg-deb --extract ./*.deb /tmp/deb \
    && mkdir -p /extensions/vchord/lib /extensions/vchord/share/extension /extensions/vchord/licenses/vchord \
    && cp /tmp/deb/usr/lib/postgresql/${PG_MAJOR}/lib/vchord.so /extensions/vchord/lib/ \
    && cp /tmp/deb/usr/share/postgresql/${PG_MAJOR}/extension/vchord* /extensions/vchord/share/extension/ \
    && cp /tmp/deb/usr/share/doc/postgresql-${PG_MAJOR}-vchord/copyright /extensions/vchord/licenses/vchord/

USER 26

RUN --mount=type=bind,source=test-vchord.sh,target=/tmp/test-vchord.sh \
    bash /tmp/test-vchord.sh

FROM scratch

COPY --from=tested /extensions/vchord/ /

USER 65532:65532
