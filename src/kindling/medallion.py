"""Medallion epistemic authority helpers over Tinderbox 0.5.0 native ``entity_versions``.

All Medallion metadata (``tier``, ``status``, ``valid_from``, ``valid_to``,
``authored_by``, ``grounding``) lives exclusively in Tinderbox's ``entity_versions``
table — never duplicated into domain entity ``attributes``:

1. **Bronze (ephemeral / agent-inferred):** Default tier for ``Convention`` and
   ``PassNote`` (7-day ``bronze_ttl`` configured via ``ontology.yml``
   ``extensions.tinderbox``). Never hydrated as binding rules.
2. **Silver (empirically grounded):** Promoted via Tinderbox's pluggable
   ``PromoterPlugin`` (holding ``knowledge.silver:write``) or an operator with
   empirical ``Grounding``, carrying a 30-day re-verification TTL.
3. **Gold (system-of-record / human canon):** Default tier for ``Component``,
   ``Document``, and ``Section`` (written by ``operator`` / ``makeup`` holding
   ``knowledge.gold:write``), or explicitly promoted by an operator.
"""

from datetime import datetime, timedelta, timezone

from tinderbox.knowledge import (
    DEFAULT_SILVER_TTL,
    TIER_RANK,
    AuthorityError,
    AuthorityTier,
    EntityVersion,
    Grounding,
    Knowledge,
    NotFoundError,
    RecordStatus,
)
from tinderbox.service import KnowledgeService

MEDALLION_TYPES: frozenset[str] = frozenset({"Component", "Document", "Section", "Convention", "PassNote"})
BINDING_TIERS: frozenset[AuthorityTier] = frozenset({"gold", "silver"})


def utc_now() -> datetime:
    """Return the current timezone-aware UTC timestamp."""
    return datetime.now(timezone.utc)


def iso_utc(dt: datetime) -> str:
    """Format *dt* as canonical ISO-8601 UTC string with microsecond precision."""
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _kb(knowledge: Knowledge | KnowledgeService) -> Knowledge:
    return knowledge.knowledge if isinstance(knowledge, KnowledgeService) else knowledge


async def active_version_at(
    knowledge: Knowledge | KnowledgeService,
    entity_type: str,
    entity_id: str,
    *,
    as_of: datetime | None = None,
) -> EntityVersion | None:
    """Return the active valid-time ``EntityVersion`` of ``(entity_type, entity_id)`` at *as_of*, or ``None``."""
    kb = _kb(knowledge)
    vt = iso_utc(as_of or utc_now())
    try:
        version = await kb.at(entity_type, entity_id, valid_at=vt)
    except (NotFoundError, PermissionError, Exception):
        return None
    if version.status != "active":
        return None
    return version


async def promote_record(
    knowledge: Knowledge | KnowledgeService,
    entity_type: str,
    entity_id: str,
    *,
    target_tier: AuthorityTier,
    actor: str,
    is_operator: bool = False,
    grounding: Grounding | str | None = None,
    ttl: timedelta | None = DEFAULT_SILVER_TTL,
    now: datetime | None = None,
) -> EntityVersion:
    """Promote an active medallion record to ``silver`` or ``gold`` via Tinderbox's native ``entity_versions``."""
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
    """Immediately revoke or supersede a medallion record in valid time via Tinderbox's native ``entity_versions``."""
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


__all__ = [
    "AuthorityError",
    "AuthorityTier",
    "BINDING_TIERS",
    "DEFAULT_SILVER_TTL",
    "EntityVersion",
    "Grounding",
    "MEDALLION_TYPES",
    "RecordStatus",
    "TIER_RANK",
    "active_version_at",
    "iso_utc",
    "promote_record",
    "revoke_record",
    "utc_now",
]
