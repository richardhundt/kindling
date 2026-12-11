"""Medallion epistemic authority tiers (Bronze / Silver / Gold) and valid-time governance.

Enforces three structural invariants across Kindling's knowledge base:

1. **Bronze (ephemeral / agent-inferred):** Short TTL (``DEFAULT_BRONZE_TTL``).
   Never hydrated as binding conventions or rules.
2. **Silver (empirically grounded):** Promotion to ``silver`` mechanically requires
   non-empty empirical ``grounding`` (commit SHA, test command, independent review
   merge pass, or eval iteration) and carries a re-verification TTL by default.
3. **Gold (system-of-record / human canon):** Strictly restricted to Git-synced
   ``primitives.yaml`` manifests and explicit human operator promotion. No autonomous
   agent role may promote a record to ``gold``.
"""

# Omit ``from __future__ import annotations`` so FastAPI evaluates route annotations at runtime.

from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from firebox import Context, Plugin, PluginConfig
from pydantic import BaseModel, Field
from tinderbox.gate import Gate
from tinderbox.knowledge import Entity, Knowledge, NotFoundError, Ref
from tinderbox.rest import RestApp
from tinderbox.rest.deps import Caller
from tinderbox.service import KnowledgeService

AuthorityTier = Literal["gold", "silver", "bronze"]
RecordStatus = Literal["active", "superseded", "revoked", "expired"]

MEDALLION_TYPES: frozenset[str] = frozenset({"Component", "Document", "Section", "Convention", "PassNote"})
BINDING_TIERS: frozenset[AuthorityTier] = frozenset({"gold", "silver"})
TIER_RANK: dict[str, int] = {"gold": 0, "silver": 1, "bronze": 2}
DEFAULT_TIER_BY_TYPE: dict[str, AuthorityTier] = {
    "Component": "gold",
    "Document": "gold",
    "Section": "gold",
    "Convention": "silver",
    "PassNote": "bronze",
}

DEFAULT_BRONZE_TTL = timedelta(days=7)
DEFAULT_SILVER_TTL = timedelta(days=30)

_SUPERSEDES_REL: dict[str, str] = {
    "Convention": "supersedes",
    "Document": "supersedes_document",
}


class AuthorityError(ValueError):
    """Raised when a medallion tier transition violates authority or grounding rules."""


def utc_now() -> datetime:
    """Return the current timezone-aware UTC timestamp."""
    return datetime.now(timezone.utc)


def iso_utc(dt: datetime) -> str:
    """Format *dt* as canonical ISO-8601 UTC string with trailing ``Z``."""
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_iso_utc(raw: Any) -> datetime | None:
    """Parse an ISO-8601 timestamp string into timezone-aware UTC, or ``None``."""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def entity_tier(entity: Entity, *, default: AuthorityTier | None = None) -> AuthorityTier:
    """Return *entity*'s authority tier, falling back to its type default."""
    raw = entity.properties.get("tier")
    if raw in ("gold", "silver", "bronze"):
        return raw
    if default is not None:
        return default
    return DEFAULT_TIER_BY_TYPE.get(entity.type, "bronze")


def effective_status(entity: Entity, *, as_of: datetime | None = None) -> RecordStatus:
    """Evaluate *entity*'s effective status at *as_of* (default: now UTC)."""
    raw = str(entity.properties.get("status") or "active").strip().lower()
    if raw in ("revoked", "superseded", "expired"):
        return raw  # type: ignore[return-value]
    check_time = as_of or utc_now()
    valid_to = parse_iso_utc(entity.properties.get("valid_to"))
    if valid_to is not None and valid_to <= check_time:
        return "expired"
    return "active"


def is_valid_at(entity: Entity, *, as_of: datetime | None = None) -> bool:
    """Return whether *entity* is active and within ``[valid_from, valid_to)`` at *as_of*."""
    check_time = as_of or utc_now()
    raw = str(entity.properties.get("status") or "active").strip().lower()
    if raw not in ("", "active"):
        return False
    valid_from = parse_iso_utc(entity.properties.get("valid_from"))
    if valid_from is not None and valid_from > check_time:
        return False
    valid_to = parse_iso_utc(entity.properties.get("valid_to"))
    if valid_to is not None and valid_to <= check_time:
        return False
    return True


def is_binding_convention(entity: Entity, *, as_of: datetime | None = None) -> bool:
    """Return whether a ``Convention`` may be hydrated as binding agent guidance.

    Bronze conventions are structurally excluded so unverified agent notes can
    never self-promote into canon.
    """
    if not is_valid_at(entity, as_of=as_of):
        return False
    return entity_tier(entity, default="silver") in BINDING_TIERS


def stamp_gold(*, authored_by: str, grounding: str | None = None) -> dict[str, Any]:
    """Deterministic Gold metadata properties (no wall-clock fields so makeup sync stays idempotent)."""
    props: dict[str, Any] = {
        "tier": "gold",
        "status": "active",
        "authored_by": authored_by,
    }
    if grounding:
        props["grounding"] = grounding
    return props


def stamp_bronze(
    *,
    authored_by: str,
    ttl: timedelta = DEFAULT_BRONZE_TTL,
    now: datetime | None = None,
    grounding: str | None = None,
) -> dict[str, Any]:
    """Ephemeral Bronze metadata properties with explicit valid-time TTL window."""
    ts = now or utc_now()
    props: dict[str, Any] = {
        "tier": "bronze",
        "status": "active",
        "valid_from": iso_utc(ts),
        "valid_to": iso_utc(ts + ttl),
        "authored_by": authored_by,
    }
    if grounding:
        props["grounding"] = grounding
    return props


def _kb(knowledge: Knowledge | KnowledgeService) -> Knowledge:
    return knowledge.knowledge if isinstance(knowledge, KnowledgeService) else knowledge


async def promote_record(
    knowledge: Knowledge | KnowledgeService,
    entity_type: str,
    entity_id: str,
    *,
    target_tier: AuthorityTier,
    actor: str,
    is_operator: bool = False,
    grounding: str | None = None,
    ttl: timedelta | None = DEFAULT_SILVER_TTL,
    now: datetime | None = None,
) -> Entity:
    """Promote an active medallion record to ``silver`` or ``gold`` with structural gates.

    - Promoting to ``gold`` requires ``is_operator=True`` (no autonomous agent role).
    - Promoting to ``silver`` requires non-empty empirical ``grounding`` (commit, test,
      independent review pass, or eval iteration) and sets a re-verification TTL by default.
    """
    if entity_type not in MEDALLION_TYPES:
        raise AuthorityError(f"entity type '{entity_type}' does not participate in medallion tiers")
    kb = _kb(knowledge)
    entity = await kb.get(entity_type, entity_id)
    raw_status = str(entity.properties.get("status") or "active").strip().lower()
    if raw_status in ("revoked", "superseded"):
        raise AuthorityError(f"cannot promote {entity_type}/{entity_id} with status '{raw_status}'")

    if target_tier == "gold" and not is_operator:
        raise AuthorityError("only human operators or Git makeup sync may promote records to gold")

    eff_grounding = (grounding or str(entity.properties.get("grounding") or "")).strip()
    if target_tier == "silver" and not eff_grounding:
        raise AuthorityError(
            "promoting to silver requires empirical grounding (e.g. commit:<sha>, test:<cmd>, pass:<id>, or eval:<iter>)"
        )

    ts = now or utc_now()
    patch: dict[str, Any] = {
        "tier": target_tier,
        "status": "active",
        "authored_by": actor,
    }
    if not entity.properties.get("valid_from"):
        patch["valid_from"] = iso_utc(ts)
    if eff_grounding:
        patch["grounding"] = eff_grounding
    if target_tier == "gold":
        patch["valid_to"] = None
    elif target_tier == "silver":
        patch["valid_to"] = iso_utc(ts + ttl) if ttl is not None else None
    elif target_tier == "bronze":
        patch["valid_to"] = iso_utc(ts + (ttl or DEFAULT_BRONZE_TTL))

    return await kb.patch(entity_type, entity_id, patch)


async def revoke_record(
    knowledge: Knowledge | KnowledgeService,
    entity_type: str,
    entity_id: str,
    *,
    actor: str,
    reason: str | None = None,
    superseded_by: str | None = None,
    now: datetime | None = None,
) -> Entity:
    """Immediately revoke or supersede a medallion record in valid time.

    Setting ``valid_to = now`` and ``status = "revoked" | "superseded"`` removes
    the record instantaneously from every subsequent agent hydration turn while
    preserving the entity (and optional ``supersedes`` audit edge) for forensics.
    """
    if entity_type not in MEDALLION_TYPES:
        raise AuthorityError(f"entity type '{entity_type}' does not participate in medallion tiers")
    kb = _kb(knowledge)
    entity = await kb.get(entity_type, entity_id)
    ts = now or utc_now()
    new_status: RecordStatus = "superseded" if superseded_by else "revoked"
    patch: dict[str, Any] = {
        "status": new_status,
        "valid_to": iso_utc(ts),
        "authored_by": actor,
    }
    if reason:
        prev_grounding = str(entity.properties.get("grounding") or "").strip()
        note = f"retracted: {reason.strip()}"
        patch["grounding"] = f"{prev_grounding}; {note}" if prev_grounding else note
    updated = await kb.patch(entity_type, entity_id, patch)
    if superseded_by:
        rel = _SUPERSEDES_REL.get(entity_type)
        if rel:
            await kb.link(
                Ref(type=entity_type, id=superseded_by),
                rel,
                Ref(type=entity_type, id=entity_id),
            )
    return updated


# -- HTTP routes (Firebox plugin) ------------------------------------------------------


class PromoteRequest(BaseModel):
    """Request body for ``POST /medallion/{entity_type}/{entity_id}/promote``."""

    target_tier: AuthorityTier
    grounding: str | None = None
    ttl_days: int | None = Field(default=30, ge=1, le=3650)


class RevokeRequest(BaseModel):
    """Request body for ``POST /medallion/{entity_type}/{entity_id}/revoke``."""

    reason: str | None = None
    superseded_by: str | None = None


class MedallionRoutes(Plugin[PluginConfig]):
    """Mount operator-guarded promote and revoke endpoints for medallion KB governance."""

    needs = (KnowledgeService, RestApp, Gate)

    async def mount(self, ctx: Context) -> None:
        service = ctx.get(KnowledgeService)
        gate = ctx.get(Gate)
        router = APIRouter(tags=["medallion"])

        @router.post("/medallion/{entity_type}/{entity_id}/promote")
        async def promote_endpoint(entity_type: str, entity_id: str, body: PromoteRequest, caller: Caller) -> dict[str, Any]:
            if entity_type not in MEDALLION_TYPES:
                raise HTTPException(status_code=400, detail=f"entity type '{entity_type}' does not support medallion tiers")
            (await gate.effective_scopes_for(caller.roles)).require("write", entity_type)
            is_operator = "operator" in caller.roles
            ttl = timedelta(days=body.ttl_days) if body.ttl_days is not None else None
            try:
                updated = await promote_record(
                    service,
                    entity_type,
                    entity_id,
                    target_tier=body.target_tier,
                    actor=caller.principal,
                    is_operator=is_operator,
                    grounding=body.grounding,
                    ttl=ttl,
                )
            except NotFoundError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
            except AuthorityError as exc:
                status = 403 if "operator" in str(exc) else 422
                raise HTTPException(status_code=status, detail=str(exc)) from exc
            return updated.model_dump()

        @router.post("/medallion/{entity_type}/{entity_id}/revoke")
        async def revoke_endpoint(entity_type: str, entity_id: str, body: RevokeRequest, caller: Caller) -> dict[str, Any]:
            if entity_type not in MEDALLION_TYPES:
                raise HTTPException(status_code=400, detail=f"entity type '{entity_type}' does not support medallion tiers")
            (await gate.effective_scopes_for(caller.roles)).require("write", entity_type)
            try:
                updated = await revoke_record(
                    service,
                    entity_type,
                    entity_id,
                    actor=caller.principal,
                    reason=body.reason,
                    superseded_by=body.superseded_by,
                )
            except NotFoundError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
            except AuthorityError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            return updated.model_dump()

        await ctx.enter(ctx.get(RestApp).include(router))

