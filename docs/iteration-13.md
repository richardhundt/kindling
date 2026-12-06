# Iteration 13: Inference Endpoint Health Probes & `kindling` CLI

## Goal

Give Kindling operators real inference-endpoint observability and a fast terminal CLI over the HTTP API:
1. **Inference health plugin (`src/kindling/health.py:InferenceHealth`, mounted in `tinderbox.yml`):**
   - Auto-discovers mounted `AgentRole` (`chat`) and `DecisionRole` (`decision`) plugins from `ctx.home.plugins` with zero YAML duplication (plus optional explicit `endpoints` overrides).
   - Probes each unique `(kind, url, model)` with a tiny real inference request (4-token `/v1/chat/completions` or 2-option `/v1/systemone` choice) rather than trusting `/v1/models`, classifying HTTP errors, timeouts, network failures, and HTTP 200 responses that wrap an `error` object (`ok`, `not_found`, `auth`, `too_large`, `rate_limit`, `timeout`, `unreachable`, `error`).
   - Listens to `DispatchFinished` so real actor failures mark the endpoint `degraded` with `actor_error`/`actor_class`; a passing tiny probe never clears a real actor failure—only a subsequent successful real actor dispatch clears it.
   - Exposes `GET /health/models` (instant cached read, `health.models:read`) and `POST /health/models/probe` (live probe on demand, `health.models:write`).
2. **`kindling` CLI (`src/kindling/cli.py`, `python -m kindling`, console script `kindling`):**
   - Typer CLI authenticating via principal key files (`--key` / `KINDLING_KEY_FILE` / `.data/keys/<principal>`, never plaintext CLI flags, never printing keys).
   - Commands: `status`, `models [--probe]`, `projects`, `tasks`, `ready`, `show`, `create [--triage]`, `dep add`, `triage`, `assign`, `sync`, `pr`, all with `--json` output for scripting.

## Done means

- [x] `src/kindling/health.py` wired into `tinderbox.yml` (`interval: 0`) and `setup.sh` (`health.models:read`/`write`).
- [x] `src/kindling/cli.py` + `__main__.py` + `pyproject.toml` `kindling` script installed cleanly.
- [x] `tests/test_health.py` verifies classification (including wrapped-200 errors), scope checks, non-blocking `GET /health/models`, live chat + decision probes, `degraded` persistence across passing probes until a real actor succeeds, and `down` on wrapped errors.
- [x] `tests/test_cli.py` exercises `status`, `models`, `projects`, `create --triage`, `dep add`, `tasks`, `ready`, `show`, and `assign` end-to-end against a live deployment.
- [x] Verified live `kindling models --probe` and `kindling status` against `gpu-1:8000` (`qwen3.8-flash-next`) and `dev-1:8001` (`vllm-d3-Q4_K_M`).
- [x] `pyright` reports 0 errors across `apps/kindling/src` and `apps/kindling/tests`.
