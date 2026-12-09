# Polyglot Rust sandbox toolchain for Kindling.
#
# Build:
#   docker build -f docker/rust.Dockerfile -t kindling-rust:1.85 .
ARG BASE_IMAGE=rust:1.85-slim-bookworm
FROM ${BASE_IMAGE}

RUN apt-get update && apt-get install -y --no-install-recommends \
      git \
      ripgrep \
      jq \
      pkg-config \
      ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && rustup component add clippy rustfmt

LABEL kindling.tools="cargo rustc clippy rustfmt git rg jq"
