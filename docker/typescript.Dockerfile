# Polyglot Node / TypeScript sandbox toolchain for Kindling.
#
# Build:
#   docker build -f docker/typescript.Dockerfile -t kindling-ts:22 .
ARG BASE_IMAGE=node:22-bookworm-slim
FROM ${BASE_IMAGE}

RUN apt-get update && apt-get install -y --no-install-recommends \
      git \
      ripgrep \
      jq \
      ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && corepack enable \
    && npm install -g --no-audit --no-fund \
         typescript \
         tsx \
         eslint \
         vitest \
         pnpm

LABEL kindling.tools="node npm pnpm npx tsc tsx eslint vitest git rg jq"
