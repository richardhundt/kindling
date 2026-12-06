"""Inference endpoint health probes for Kindling.

    - id: health
      name: kindling.health:InferenceHealth
      config:
        interval: 0            # seconds; 0 = on-demand POST /health/models/probe only
        timeout: 10.0

Auto-discovers every chat (``AgentRole``) and decision (``DecisionRole``) model
endpoint mounted in the same Firebox group—zero YAML duplication—and probes each
with a tiny real inference request (4-token chat completion or 2-option
``/v1/systemone`` choice) rather than trusting ``/v1/models``.

Also listens to ``DispatchFinished`` so a real actor failure (for example, a
context-length refusal on a large prompt) marks that endpoint ``degraded`` until
a subsequent real actor dispatch succeeds—a tiny probe passing never clears a
real actor refusal.

Routes (guarded by ``health.models:read`` / ``health.models:write``):
    GET  /health/models          cached health of all discovered endpoints (never blocks)
    POST /health/models/probe    run live probes now and return fresh health rows
"""

# No ``from __future__ import annotations``: FastAPI reads route annotations at runtime.

import asyncio
import logging
import os
import time
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx
from fastapi import APIRouter, Depends
from firebox import Context, Group, Plugin, PluginConfig
from pydantic import BaseModel, ConfigDict, Field

from tinderbox.gate import Gate
from tinderbox.rest import RestApp
from tinderbox.rest.deps import Caller
from tinderbox.runtime import AgentRole, DecisionRole, DispatchFinished, Runtime

log = logging.getLogger(__name__)

OWNER = "health"
NOUN = f"{OWNER}.models"
"""Gate scope noun guarding health routes: ``health.models:read`` / ``health.models:write``."""

ProbeClass = Literal["ok", "not_found", "auth", "too_large", "rate_limit", "timeout", "unreachable", "error", "unknown"]
HealthStatus = Literal["healthy", "degraded", "down", "unknown"]


class EndpointConfig(BaseModel):
    """Optional explicit inference endpoint declared in YAML."""

    model_config = ConfigDict(extra="forbid")

    name: str
    kind: Literal["chat", "decision"]
    url: str
    model: str
    key_env: str | None = None
    roles: list[str] = []


class HealthConfig(PluginConfig):
    """Configuration for ``InferenceHealth``."""

    interval: float = Field(default=0.0, ge=0.0)
    """Optional background probe interval in seconds (``0`` = on-demand only)."""
    timeout: float = Field(default=10.0, gt=0.0)
    """Per-endpoint HTTP timeout in seconds."""
    endpoints: list[EndpointConfig] = []
    """Optional extra endpoints in addition to those auto-discovered from mounted role plugins."""


class EndpointHealth(BaseModel):
    """Health snapshot of one inference endpoint."""

    id: str
    kind: Literal["chat", "decision"]
    url: str
    model: str
    roles: list[str]
    plugins: list[str]
    status: HealthStatus
    probe_class: ProbeClass
    probe_detail: str | None = None
    latency_ms: int | None = None
    checked_at: float | None = None
    actor_error: str | None = None
    actor_class: ProbeClass | None = None
    actor_failed_at: float | None = None


@dataclass
class _Target:
    id: str
    kind: Literal["chat", "decision"]
    url: str
    model: str
    key_env: str | None
    roles: list[str] = field(default_factory=list)
    plugins: list[str] = field(default_factory=list)


@dataclass
class _Record:
    probe_class: ProbeClass = "unknown"
    probe_detail: str | None = None
    latency_ms: int | None = None
    checked_at: float | None = None
    actor_error: str | None = None
    actor_class: ProbeClass | None = None
    actor_failed_at: float | None = None

    def status(self) -> HealthStatus:
        if self.probe_class == "unknown":
            return "degraded" if self.actor_error is not None else "unknown"
        if self.probe_class != "ok":
            return "down"
        if self.actor_error is not None:
            return "degraded"
        return "healthy"


# -- Classification --------------------------------------------------------------------


def classify_message(text: str) -> ProbeClass:
    """Classify an error body or exception string into a stable probe class."""
    lower = text.lower()
    if any(tok in lower for tok in ("too large", "context length", "maximum context", "max_tokens", "context_length")):
        return "too_large"
    if any(tok in lower for tok in ("not found", "does not exist", "unknown model", "model_not_found", "unloaded")):
        return "not_found"
    if any(tok in lower for tok in ("unauthorized", "invalid api key", "invalid_api_key", "authentication", "forbidden")):
        return "auth"
    if any(tok in lower for tok in ("rate limit", "too many requests", "quota")):
        return "rate_limit"
    if any(tok in lower for tok in ("timed out", "timeout")):
        return "timeout"
    if any(tok in lower for tok in ("connect", "connection refused", "unreachable", "name or service not known")):
        return "unreachable"
    return "error"


def classify_response(status_code: int, body_text: str) -> tuple[ProbeClass, str | None]:
    """Classify an HTTP response (including 200s that wrap an ``error`` object)."""
    snippet = body_text.strip()[:300]
    if status_code in (401, 403):
        return ("auth", f"HTTP {status_code}: {snippet}" if snippet else f"HTTP {status_code}")
    if status_code == 404:
        return ("not_found", f"HTTP 404: {snippet}" if snippet else "HTTP 404")
    if status_code == 413:
        return ("too_large", f"HTTP 413: {snippet}" if snippet else "HTTP 413")
    if status_code == 429:
        return ("rate_limit", f"HTTP 429: {snippet}" if snippet else "HTTP 429")
    if status_code >= 400:
        inferred = classify_message(snippet)
        return (inferred, f"HTTP {status_code}: {snippet}" if snippet else f"HTTP {status_code}")
    # Status 2xx: check for wrapped error payloads returned with HTTP 200.
    try:
        parsed = httpx.Response(200, text=body_text).json()
    except Exception:
        return ("error", f"invalid JSON response: {snippet}")
    if isinstance(parsed, dict) and parsed.get("error"):
        err = parsed["error"]
        detail = str(err.get("message") if isinstance(err, dict) else err)[:300]
        return (classify_message(detail), detail)
    return ("ok", None)


async def run_probe(target: _Target, timeout: float) -> tuple[ProbeClass, str | None, int]:
    """Execute one lightweight real inference request against *target*."""
    headers: dict[str, str] = {"Accept": "application/json", "Content-Type": "application/json"}
    if target.key_env:
        token = os.environ.get(target.key_env)
        if token:
            headers["Authorization"] = f"Bearer {token}"
    base = target.url.rstrip("/")
    if target.kind == "chat":
        url = f"{base}/chat/completions"
        payload: dict[str, Any] = {
            "model": target.model,
            "messages": [{"role": "user", "content": "ping"}],
            "max_tokens": 4,
            "temperature": 0,
        }
    else:
        url = f"{base}/systemone"
        payload = {
            "model": target.model,
            "state": "Health check.",
            "questions": {
                "ok": {
                    "type": "choice",
                    "instructions": "Pick yes.",
                    "criteria": {"yes": "Healthy", "no": "Unhealthy"},
                }
            },
        }
    started = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.post(url, headers=headers, json=payload)
        elapsed_ms = int((time.monotonic() - started) * 1000)
        pclass, detail = classify_response(response.status_code, response.text)
        return (pclass, detail, elapsed_ms)
    except httpx.TimeoutException:
        elapsed_ms = int((time.monotonic() - started) * 1000)
        return ("timeout", f"timed out after {timeout:g}s", elapsed_ms)
    except httpx.HTTPError as error:
        elapsed_ms = int((time.monotonic() - started) * 1000)
        return ("unreachable", f"{type(error).__name__}: {error}"[:300], elapsed_ms)


# -- Discovery -------------------------------------------------------------------------


def discover_targets(home: Group, extra: list[EndpointConfig]) -> list[_Target]:
    """Discover unique inference endpoints from mounted ``AgentRole`` and
    ``DecisionRole`` plugins in *home*, plus any explicit *extra* endpoints."""
    by_key: dict[tuple[str, str, str], _Target] = {}

    for plugin_id, plugin in home.plugins.items():
        kind: Literal["chat", "decision"] | None = None
        if isinstance(plugin, AgentRole):
            kind = "chat"
        elif isinstance(plugin, DecisionRole):
            kind = "decision"
        if kind is None:
            continue
        model_cfg = plugin.config.model
        if not model_cfg.url:
            continue
        url = model_cfg.url.rstrip("/")
        key = (kind, url, model_cfg.name)
        target = by_key.get(key)
        if target is None:
            target = _Target(
                id=f"{kind}:{model_cfg.name}@{url}",
                kind=kind,
                url=url,
                model=model_cfg.name,
                key_env=model_cfg.key_env,
            )
            by_key[key] = target
        if plugin.config.role not in target.roles:
            target.roles.append(plugin.config.role)
        if plugin_id not in target.plugins:
            target.plugins.append(plugin_id)

    for cfg in extra:
        url = cfg.url.rstrip("/")
        key = (cfg.kind, url, cfg.model)
        target = by_key.get(key)
        if target is None:
            target = _Target(
                id=cfg.name,
                kind=cfg.kind,
                url=url,
                model=cfg.model,
                key_env=cfg.key_env,
                roles=list(cfg.roles),
                plugins=[],
            )
            by_key[key] = target
        else:
            for r in cfg.roles:
                if r not in target.roles:
                    target.roles.append(r)

    return list(by_key.values())


# -- Plugin ----------------------------------------------------------------------------


class InferenceHealth(Plugin[HealthConfig]):
    """Monitors chat and decision model endpoints via lightweight real probes
    and live ``DispatchFinished`` failure tracking."""

    needs = (Runtime, RestApp, Gate)

    async def mount(self, ctx: Context) -> None:
        home = ctx.home
        runtime = ctx.get(Runtime)
        gate = ctx.get(Gate)
        records: dict[str, _Record] = {}

        await ctx.enter(gate.own(OWNER, ["models"]))

        def snapshot() -> list[EndpointHealth]:
            out: list[EndpointHealth] = []
            for target in discover_targets(home, self.config.endpoints):
                rec = records.setdefault(target.id, _Record())
                out.append(
                    EndpointHealth(
                        id=target.id,
                        kind=target.kind,
                        url=target.url,
                        model=target.model,
                        roles=list(target.roles),
                        plugins=list(target.plugins),
                        status=rec.status(),
                        probe_class=rec.probe_class,
                        probe_detail=rec.probe_detail,
                        latency_ms=rec.latency_ms,
                        checked_at=rec.checked_at,
                        actor_error=rec.actor_error,
                        actor_class=rec.actor_class,
                        actor_failed_at=rec.actor_failed_at,
                    )
                )
            return out

        async def probe_all() -> list[EndpointHealth]:
            targets = discover_targets(home, self.config.endpoints)

            async def one(target: _Target) -> None:
                pclass, detail, latency_ms = await run_probe(target, self.config.timeout)
                rec = records.setdefault(target.id, _Record())
                rec.probe_class = pclass
                rec.probe_detail = detail
                rec.latency_ms = latency_ms
                rec.checked_at = time.time()

            if targets:
                await asyncio.gather(*(one(t) for t in targets))
            return snapshot()

        def on_dispatch_finished(event: DispatchFinished) -> None:
            result = event.result
            role_name = runtime.name(result["protocol"], result["role"])
            targets = [t for t in discover_targets(home, self.config.endpoints) if role_name in t.roles]
            if not targets:
                return
            failed = result["failed"]
            for target in targets:
                rec = records.setdefault(target.id, _Record())
                if failed is None:
                    # Only a real actor dispatch succeeding clears a prior actor failure.
                    rec.actor_error = None
                    rec.actor_class = None
                    rec.actor_failed_at = None
                else:
                    msg = f"{failed['error']}: {failed['why']}"[:300]
                    rec.actor_error = msg
                    rec.actor_class = classify_message(msg)
                    rec.actor_failed_at = time.time()

        ctx.on(DispatchFinished, on_dispatch_finished)

        if self.config.interval > 0:
            interval = self.config.interval

            async def loop() -> None:
                await probe_all()
                while True:
                    await asyncio.sleep(interval)
                    try:
                        await probe_all()
                    except Exception:
                        log.exception("inference health background probe failed")

            ctx.ready(lambda: ctx.spawn(loop))

        router = APIRouter(tags=["health"])

        async def can_read(caller: Caller) -> None:
            (await gate.effective_scopes_for(caller.roles)).require("read", NOUN)

        async def can_write(caller: Caller) -> None:
            (await gate.effective_scopes_for(caller.roles)).require("write", NOUN)

        @router.get("/health/models", dependencies=[Depends(can_read)])
        async def list_health() -> list[EndpointHealth]:
            """Return cached health status of every configured inference endpoint without probing."""
            return snapshot()

        @router.post("/health/models/probe", dependencies=[Depends(can_write)])
        async def probe_now() -> list[EndpointHealth]:
            """Run lightweight real inference probes against every discovered endpoint now."""
            return await probe_all()

        await ctx.enter(ctx.get(RestApp).include(router))
