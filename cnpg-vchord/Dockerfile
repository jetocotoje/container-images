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

FROM ghcr.io/cloudnative-pg/postgresql:${PG_VERSION}-${FLAVOUR}-${OS}@${PG_DIGEST}

USER root

RUN --mount=type=bind,from=vchord,target=/tmp/vchord \
    cd /tmp/vchord \
    && sha256sum --check --strict ./*.sha256 \
    && dpkg --install ./*.deb

USER 26

RUN --mount=type=bind,source=test-vchord.sh,target=/tmp/test-vchord.sh \
    bash /tmp/test-vchord.sh
