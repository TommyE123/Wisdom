# syntax=docker/dockerfile:1@sha256:572cebbc2b15e6f84c077742952674889cb63cd5e9b80abdffcbe587b6f19183
# check=error=true

# The OpenCodeReview binary, at the version engine/package-lock.json pins.
FROM node:26-slim@sha256:a74d637856659a6f5bb7e8e815a0c9c0be1901711ae0d0279c1e8a53e8d0c27e AS engine
WORKDIR /engine
COPY engine/package.json engine/package-lock.json ./
RUN npm ci --ignore-scripts

FROM astral/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f AS uv

# Same base as the final stage, so the virtual environment works there.
FROM python:3.15-slim@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_PROJECT_ENVIRONMENT=/opt/wisdom/venv UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy
WORKDIR /build
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY src ./src
RUN uv sync --locked --no-default-groups --no-editable --no-cache

FROM python:3.15-slim@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a
LABEL org.opencontainers.image.title="Wisdom" \
      org.opencontainers.image.description="Many minds. One considered verdict." \
      org.opencontainers.image.source="https://github.com/TommyE123/wisdom" \
      org.opencontainers.image.licenses="MIT"

# Wisdom and the engine read repositories through git. The mounted repository usually belongs to
# another user, which git refuses unless told that the directory is safe.
RUN apt-get update \
    && apt-get install --yes --no-install-recommends "git=1:2.*" \
    && rm -rf /var/lib/apt/lists/* \
    && git config --system --add safe.directory /repo \
    && useradd --uid 10001 --create-home wisdom

COPY --from=engine /engine /opt/wisdom/engine
COPY --from=build /opt/wisdom/venv /opt/wisdom/venv
ENV PATH="/opt/wisdom/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    WISDOM_ENGINE_DIR=/opt/wisdom/engine

USER 10001
WORKDIR /repo
# A command that runs once and exits has no health to check.
HEALTHCHECK NONE
ENTRYPOINT ["wisdom"]
CMD ["--help"]
