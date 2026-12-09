# Polyglot Python 3.13 sandbox toolchain for Kindling.
#
# Build:
#   docker build -f docker/python.Dockerfile -t kindling-python:3.13 .
#
# Pass EXTRA_PACKAGES to layer project-specific runtime dependencies on top
# (or set BASE_IMAGE=kindling-python:3.13 to extend an existing image).
ARG BASE_IMAGE=python:3.13-slim
FROM ${BASE_IMAGE}

ARG EXTRA_PACKAGES=""

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYRIGHT_PYTHON_CACHE_DIR=/opt/pyright-cache

RUN apt-get update && apt-get install -y --no-install-recommends \
      git \
      ripgrep \
      jq \
      ca-certificates \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir \
      pytest \
      pytest-asyncio \
      ruff \
      mypy \
      "pyright[nodejs]" \
      pyyaml \
      pydantic \
      jsonschema \
      watchfiles \
      typer \
      ${EXTRA_PACKAGES} \
    && mkdir -p /opt/pyright-cache \
    && python -m pyright --version \
    && chmod -R a+rX /opt/pyright-cache

LABEL kindling.tools="python3 pytest ruff mypy pyright git rg jq"
