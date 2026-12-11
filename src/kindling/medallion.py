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
from typing import Any

from tinderbox.knowledge import (
    TIER_RANK,
    AuthorityError,
    AuthorityTier,
    Entity,
    EntityVersion,
    Knowledge,
    RecordStatus,
)
from tinderbox.service import KnowledgeService

MEDALLION_TYPES: frozenset[str] = frozenset({"Component", "Document", "Section", "Convention", "PassNote"})
BINDING_TIERS: frozenset[AuthorityTier] = frozenset({"gold", "silver"})
DEFAULT_TIER_BY_TYPE: dict[str, AuthorityTier] = {
    "Component": "gold",
    "Document": "gold",
    "Section": "gold",
    "Convention": "silver",
    "PassNote": "bronze",
}

DEFAULT_BRONZE_TTL = timedelta(days=7)
DEFAULT_SILVER_TTL = timedelta(days=30)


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
) -> EntityVersion:
    """Promote an active medallion record to ``silver`` or ``gold`` via Tinderbox's native bi-temporal store.

    - Promoting to ``gold`` requires ``is_operator=True`` (guarded by ``knowledge.gold:write`` over HTTP).
    - Promoting to ``silver`` requires non-empty empirical ``grounding`` and sets a re-verification TTL by default.
    """
    if entity_type not in MEDALLION_TYPES:
        raise AuthorityError(f"entity type '{entity_type}' does not participate in medallion tiers")
    kb = _kb(knowledge)
    valid_to = iso_utc(now + ttl) if (now is not None and ttl is not None and target_tier != "gold") else None
    return await kb.promote(
        entity_type,
        entity_id,
        tier=target_tier,
        actor=actor,
        allow_gold=is_operator,
        grounding=grounding,
        valid_to=valid_to,
        ttl=ttl if valid_to is None else None,
    )


async def revoke_record(
    knowledge: Knowledge | KnowledgeService,
    entity_type: str,
    entity_id: str,
    *,
    actor: str,
    reason: str | None = None,
    superseded_by: str | None = None,
    now: datetime | None = None,
) -> EntityVersion:
    """Immediately revoke or supersede a medallion record in valid time via Tinderbox's native bi-temporal store."""
    if entity_type not in MEDALLION_TYPES:
        raise AuthorityError(f"entity type '{entity_type}' does not participate in medallion tiers")
    kb = _kb(knowledge)
    return await kb.revoke(
        entity_type,
        entity_id,
        actor=actor,
        reason=reason,
        superseded_by=superseded_by,
        valid_to=iso_utc(now) if now is not None else None,
    )

