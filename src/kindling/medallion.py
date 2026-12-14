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

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from typing import Any

from firebox import Context, Plugin
from pydantic import Field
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
    Ref,
)
from tinderbox.promotion import (
    AllOfPromoter,
    CorroborationPromoter,
    GatedPromoter,
    PromoterConfig,
    PromoterPlugin,
    PromotionClassifier,
    PromotionDecision,
    WitnessPromoter,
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


DEFAULT_FAST_CHECK_KINDS: tuple[str, ...] = ("test", "gate", "lint")


class TypedConventionPromoter:
    """Evidence-routed Medallion promoter implementing the Track B v2 blueprint.

    - **Two-stage critical safety escalation:** a ``Convention`` with ``severity="critical"``
      grounded by a ``done`` witness task whose ex-post ``blast_radius == "high"`` fires
      ``PromotionDecision(action="escalate", target_tier="gold")`` on incident #1 so rare
      catastrophes never silently expire in Bronze/Silver (Prevention Paradox).
    - **Deterministic CI fast-path:** ``check_kind`` in ``fast_check_kinds`` (``test``,
      ``gate``, ``lint``) promotes Bronze -> Silver on 1 verified ``done`` witness task
      via ``WitnessPromoter``.
    - **Soft prose corroboration gate:** ``check_kind="prose"`` (or unknown) requires
      ``>= min_prose_sources`` distinct ``done`` witness tasks via ``CorroborationPromoter``
      + ``WitnessPromoter``, filtering out 1-off noisy reviewer comments.
    """

    def __init__(
        self,
        *,
        min_prose_sources: int = 2,
        distinct_authors: bool = False,
        fast_check_kinds: Sequence[str] = DEFAULT_FAST_CHECK_KINDS,
        ttl: timedelta | None = DEFAULT_SILVER_TTL,
    ) -> None:
        self.min_prose_sources = min_prose_sources
        self.distinct_authors = distinct_authors
        self.fast_check_kinds = frozenset(k.strip().lower() for k in fast_check_kinds if k.strip())
        self.ttl = ttl
        self._ci_witness = WitnessPromoter(
            link_type="grounded_by",
            target_property="outcome",
            expected_value="done",
            ttl=ttl,
        )
        self._prose_corroborated = AllOfPromoter(
            [
                CorroborationPromoter(
                    min_sources=min_prose_sources,
                    distinct_authors=distinct_authors,
                    ttl=ttl,
                ),
                self._ci_witness,
            ],
            ttl=ttl,
        )

    async def evaluate(
        self,
        version: EntityVersion,
        knowledge: Knowledge,
        *,
        signals: Mapping[str, Any] | None = None,
    ) -> PromotionDecision:
        try:
            entity = await knowledge.get(version.type, version.id)
        except Exception:
            return PromotionDecision(action="keep_bronze", reason="entity not found")

        props = entity.properties
        kind = str(props.get("kind") or "convention").strip().lower()
        severity = str(props.get("severity") or "medium").strip().lower()
        check_kind = str(props.get("check_kind") or "prose").strip().lower()

        witnesses = await knowledge.neighbours(version.ref, "grounded_by", incoming=False)
        all_witness_refs: list[Ref] = [w.ref for w in witnesses]
        done_tasks = [w for w in witnesses if w.properties.get("outcome") == "done"]
        done_refs: list[Ref] = [w.ref for w in done_tasks]

        # 1. Two-stage Prevention Paradox escalation: critical severity AND high-blast witness -> Gold review
        high_blast_refs = [
            w.ref for w in done_tasks if str(w.properties.get("blast_radius") or "").strip().lower() == "high"
        ]
        if severity == "critical" and high_blast_refs:
            return PromotionDecision(
                action="escalate",
                target_tier="gold",
                ttl=None,
                grounding=Grounding(
                    scheme="escalate",
                    summary=f"critical severity on high-blast witness ({high_blast_refs[0].id})",
                    refs=high_blast_refs,
                ),
                reason="critical severity on high-blast task requires operator Gold ratification",
            )

        merged_signals: dict[str, Any] = dict(signals or {})
        if done_refs and "refs" not in merged_signals:
            merged_signals["refs"] = done_refs

        # 2. Corroborated pitfalls: >= min_prose_sources distinct witness tasks (including deterministic
        #    CI failures) promote Bronze -> Silver, while a single unverified failure stays Bronze.
        if kind == "pitfall" and len(all_witness_refs) >= self.min_prose_sources:
            return PromotionDecision(
                action="promote",
                target_tier="silver",
                ttl=self.ttl,
                grounding=Grounding(
                    scheme="corroboration",
                    summary=f"pitfall corroborated across {len(all_witness_refs)} tasks",
                    refs=all_witness_refs,
                ),
                reason=f"pitfall corroborated by {len(all_witness_refs)} distinct witness tasks",
            )

        # 3. Deterministic CI / lint / gate contracts promote in 1 verified done witness
        if check_kind in self.fast_check_kinds:
            return await self._ci_witness.evaluate(version, knowledge, signals=merged_signals)

        # 4. Soft prose conventions require corroborated witnesses to reject 1-off noise
        return await self._prose_corroborated.evaluate(version, knowledge, signals=merged_signals)


class KindlingPromoterConfig(PromoterConfig):
    """Configuration for ``KindlingPromoterPlugin`` adding typed-promoter routing parameters."""

    min_prose_sources: int = Field(default=2, ge=1)
    distinct_authors: bool = False
    fast_check_kinds: list[str] = Field(default_factory=lambda: list(DEFAULT_FAST_CHECK_KINDS))
    escalations_mark: str = "adaptive:escalations"


class _EscalatingGatedPromoter(GatedPromoter):
    """``GatedPromoter`` subclass recording Gold escalations under a KB mark."""

    def __init__(
        self,
        service: KnowledgeService,
        role: str,
        types: Sequence[str],
        classifier: PromotionClassifier,
        *,
        name: str,
        idle: float,
        batch: int,
        escalations_mark: str,
        requires_gold: bool = False,
    ) -> None:
        super().__init__(
            service,
            role,
            types,
            classifier,
            name=name,
            idle=idle,
            batch=batch,
            requires_gold=requires_gold,
        )
        self._escalations_mark = escalations_mark

    async def on_escalate(self, version: EntityVersion, decision: PromotionDecision) -> None:
        kb = await self.get_knowledge()
        cur = await kb.mark(self._escalations_mark)
        items = list(cur.get("items", [])) if isinstance(cur, Mapping) else []
        entry = {
            "type": version.type,
            "id": version.id,
            "tier": version.tier,
            "target_tier": decision.target_tier,
            "reason": decision.reason,
        }
        if not any(isinstance(i, dict) and i.get("type") == entry["type"] and i.get("id") == entry["id"] for i in items):
            items.append(entry)
            await kb.apply([], mark=(self._escalations_mark, {"items": items[-50:]}))


class KindlingPromoterPlugin(PromoterPlugin, Plugin[KindlingPromoterConfig]):
    """Firebox promoter plugin wiring ``TypedConventionPromoter`` and Prevention-Paradox escalation marks."""

    config: KindlingPromoterConfig  # type: ignore[assignment]

    def build_classifier(self) -> PromotionClassifier:
        return TypedConventionPromoter(
            min_prose_sources=self.config.min_prose_sources,
            distinct_authors=self.config.distinct_authors,
            fast_check_kinds=self.config.fast_check_kinds,
        )

    def promoter(self, service: KnowledgeService, mark_name: str) -> GatedPromoter:
        return _EscalatingGatedPromoter(
            service,
            self.config.role,
            self.config.types,
            self.build_classifier(),
            name=mark_name,
            idle=self.config.idle,
            batch=self.config.batch,
            escalations_mark=self.config.escalations_mark,
            requires_gold=False,
        )


__all__ = [
    "AuthorityError",
    "AuthorityTier",
    "BINDING_TIERS",
    "DEFAULT_FAST_CHECK_KINDS",
    "DEFAULT_SILVER_TTL",
    "EntityVersion",
    "Grounding",
    "KindlingPromoterConfig",
    "KindlingPromoterPlugin",
    "MEDALLION_TYPES",
    "RecordStatus",
    "TIER_RANK",
    "TypedConventionPromoter",
    "active_version_at",
    "iso_utc",
    "promote_record",
    "revoke_record",
    "utc_now",
]
