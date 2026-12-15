# syntax=docker/dockerfile:1@sha256:572cebbc2b15e6f84c077742952674889cb63cd5e9b80abdffcbe587b6f19183

ARG BAZARR_VERSION=1.6.3@sha256:5afbb62d26aab61e98f0e238176d0d0e06618c17f48e02a7c201262de2bfe1a9

FROM ghcr.io/home-operations/bazarr:${BAZARR_VERSION}

USER root

COPY requirements.txt test-certifi.py /tmp/

RUN PYTHONPATH=/app/bin/libs python -m pip --disable-pip-version-check uninstall --yes certifi \
    && python -m pip install \
        --no-cache-dir \
        --no-deps \
        --disable-pip-version-check \
        --require-hashes \
        --upgrade \
        --target /app/bin/libs \
        -r /tmp/requirements.txt \
    && python /tmp/test-certifi.py \
    && rm /tmp/requirements.txt /tmp/test-certifi.py

USER nobody:nogroup

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:6767/', timeout=4).close()"]
