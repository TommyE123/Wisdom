FROM astral/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f AS uv

FROM node:26-slim@sha256:a74d637856659a6f5bb7e8e815a0c9c0be1901711ae0d0279c1e8a53e8d0c27e AS node

FROM mcr.microsoft.com/devcontainers/python:3.15-trixie@sha256:6e261c4a01a94ab86485a6b9d08083c3e968ea51440c0c24b6efaa771c33312d
# renovate: datasource=npm depName=markdownlint-cli2
ARG MARKDOWNLINT_CLI2_VERSION=0.25.0
# renovate: datasource=npm depName=pyright
ARG PYRIGHT_VERSION=1.1.414
COPY --from=uv /uv /uvx /usr/local/bin/
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
    && npm install --global --ignore-scripts --no-audit \
        "markdownlint-cli2@${MARKDOWNLINT_CLI2_VERSION}" \
        "pyright@${PYRIGHT_VERSION}" \
    && apt-get update \
    && apt-get install --yes --no-install-recommends "gh=2.*" \
    && rm -rf /var/lib/apt/lists/*

# The vscode user of the base image.
USER 1000
# A new volume copies this ownership, so the saved gh and Claude logins are writable.
RUN mkdir -p /home/vscode/.config/gh /home/vscode/.claude
# A development shell has no health to check.
HEALTHCHECK NONE
