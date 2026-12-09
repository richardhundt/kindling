# Kindling Sandbox Images

Kindling runs worker shell commands and mechanical verification checks inside
offline (`--network none`), read-only-root Docker containers. Each repository
in `kindling.patch.yml` can select its own image, resource caps, environment
variables, and offline startup steps — so Python, Rust, and TypeScript projects
can coexist cleanly in one deployment without bloating every image.

## Building the starter images

```sh
# Python 3.13 (pytest, ruff, mypy, pyright, git, rg, jq)
docker build -f docker/python.Dockerfile -t kindling-python:3.13 .

# Rust 1.85 (cargo, rustc, clippy, rustfmt, git, rg, jq)
docker build -f docker/rust.Dockerfile -t kindling-rust:1.85 .

# TypeScript / Node 22 (node, npm, pnpm, tsc, tsx, eslint, vitest, git, rg, jq)
docker build -f docker/typescript.Dockerfile -t kindling-ts:22 .
```

To extend an existing project image with extra Python packages:

```sh
docker build -f docker/python.Dockerfile \
  --build-arg BASE_IMAGE=kindling-python:3.13 \
  --build-arg EXTRA_PACKAGES="httpx fastapi" \
  -t kindling-python:3.13 .
```

## Self-describing toolchains (`kindling.tools`)

Every image can declare `LABEL kindling.tools="..."`. At startup `Workshop`
inspects each configured image once and injects a one-line summary
(`[SANDBOX ENVIRONMENT: image=... | tools=... | network=disabled]`) into agent
turns, merged with any per-repository `tools:` list in `kindling.patch.yml`.

## Example polyglot `kindling.patch.yml`

```yaml
- id: workshop
  config:
    docker: docker
    image: kindling-python:3.13
    repositories:
      py-service:
        path: ../py-service
        branch: main
        image: kindling-python:3.13
        check: "python -m pytest -q"
        scoped_check: "python -m pytest -q {test_files}"
        fast_check: "python -m compileall -q src"
      rust-core:
        path: ../rust-core
        branch: main
        image: kindling-rust:1.85
        memory: 2g
        processes: 512
        check: "cargo test --offline"
        fast_check: "cargo check --tests --offline"
      web-ui:
        path: ../web-ui
        branch: main
        image: kindling-ts:22
        memory: 2g
        env: {NODE_ENV: test}
        check: "npm test"
        scoped_check: "npx vitest run {test_files}"
        fast_check: "npx tsc --noEmit"
```
