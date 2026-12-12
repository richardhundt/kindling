"""Scoped ``OperatingProfile`` resolution, Gold ceiling clamping, and task-throughput clock.

Control parameters (passes, timeouts, fan-out depth, token budgets, model routing,
and autonomous merge blast-radius caps) live as Medallion entities in the KB:

- **Gold (``is_ceiling: true``)** sets constitutional safety & spend ceilings that
  no calibrated Silver profile can ever exceed.
- **Silver** stores empirically calibrated ``OperatingProfile``s scoped by
  ``(Component | Project, task_kind, risk)``.
- **Task-throughput clock:** drift-sensitive beliefs expire by completed tasks in
  scope (``Project.task_seq`` / ``Component.task_seq``) rather than wall clock alone,
  while ``high`` / ``critical`` Silver beliefs trigger ``on_escalate`` on expiry
  instead of silently disappearing (solving the Prevention Paradox).
"""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from tinderbox.knowledge import Entity, EntityVersion, Knowledge, ParsedQuery, Patch, Ref
from tinderbox.service import KnowledgeService

from kindling.medallion import BINDING_TIERS, active_version_at

RiskLevel = Literal["low", "medium", "high"]
RISK_RANK: dict[str, int] = {"low": 0, "medium": 1, "high": 2}
HIGH_SEVERITIES: frozenset[str] = frozenset({"high", "critical"})

_NUMERIC_BUDGET_FIELDS: tuple[str, ...] = (
    "passes",
    "max_depth",
    "max_children",
    "max_slices",
    "max_repairs",
    "turn_limit",
    "timeout_s",
    "token_budget",
)


@dataclass(frozen=True)
class ResolvedProfile:
    """Effective operating parameters after specificity resolution and Gold clamping."""

    passes: int = 3
    max_depth: int = 2
    max_children: int = 5
    max_slices: int = 20
    max_repairs: int = 2
    turn_limit: int = 30
    timeout_s: int = 600
    token_budget: int = 250_000
    model_tier: str = "default"
    auto_merge_max_blast: RiskLevel | None = "low"
    source_profile_id: str | None = None
    source_tier: str | None = None
    ceiling_profile_id: str | None = None
    clamped_fields: tuple[str, ...] = ()


DEFAULT_PROFILE = ResolvedProfile()


@dataclass(frozen=True)
class EpochSweepResult:
    """Outcome of sweeping Bronze/Silver records against the task-throughput clock."""

    expired: tuple[Ref, ...] = ()
    escalated: tuple[Ref, ...] = ()


EpochEscalateHook = Callable[[Entity, EntityVersion, int], Awaitable[None] | None]


def is_epoch_active(properties: Mapping[str, Any], current_epoch: int | None) -> bool:
    """Return ``True`` if a record has not passed its logical ``valid_until_epoch``."""
    if current_epoch is None:
        return True
    until = properties.get("valid_until_epoch")
    if until is None:
        return True
    return int(current_epoch) < int(until)


def task_ttl_for(knowledge: Knowledge, entity_type: str, tier: str) -> int | None:
    """Read ``bronze_ttl_tasks`` or ``silver_ttl_tasks`` from ``extensions.kindling``."""
    ontology = getattr(knowledge, "ontology", None)
    if ontology is None:
        return None
    try:
        et = ontology.entity_type(entity_type)
    except Exception:
        return None
    ext = et.extensions.get("kindling") if et.extensions else None
    if not isinstance(ext, Mapping):
        return None
    key = "bronze_ttl_tasks" if tier == "bronze" else "silver_ttl_tasks"
    raw = ext.get(key)
    return int(raw) if isinstance(raw, int) and not isinstance(raw, bool) and raw > 0 else None


async def _safe_get(knowledge: Knowledge, entity_type: str, entity_id: str) -> Entity | None:
    try:
        return await knowledge.get(entity_type, entity_id)
    except Exception:
        return None


async def _safe_neighbours(knowledge: Knowledge, ref: Ref, rel: str, *, incoming: bool = False) -> list[Entity]:
    try:
        return await knowledge.neighbours(ref, rel, incoming=incoming)
    except Exception:
        return []


async def current_scope_epoch(
    knowledge: Knowledge | KnowledgeService,
    *,
    project_id: str | None = None,
    component_ids: Sequence[str] = (),
) -> int | None:
    """Return the current task-throughput epoch for ``component_ids`` or ``project_id``."""
    kb = knowledge.knowledge if isinstance(knowledge, KnowledgeService) else knowledge
    epochs: list[int] = []
    for cid in component_ids:
        comp = await _safe_get(kb, "Component", cid)
        if comp is not None and comp.properties.get("task_seq") is not None:
            epochs.append(int(comp.properties["task_seq"]))
    if epochs:
        return max(epochs)
    if project_id:
        proj = await _safe_get(kb, "Project", project_id)
        if proj is not None and proj.properties.get("task_seq") is not None:
            return int(proj.properties["task_seq"])
    return None


async def advance_task_epoch(
    knowledge: Knowledge | KnowledgeService,
    *,
    project_id: str | None = None,
    component_ids: Sequence[str] = (),
    actor: str = "epoch-clock",
) -> dict[str, int]:
    """Increment ``task_seq`` by 1 on ``project_id`` and each touched ``component_id``."""
    kb = knowledge.knowledge if isinstance(knowledge, KnowledgeService) else knowledge
    changes: list[Patch] = []
    updated: dict[str, int] = {}

    if project_id:
        proj = await _safe_get(kb, "Project", project_id)
        if proj is not None:
            nxt = int(proj.properties.get("task_seq") or 0) + 1
            changes.append(Patch(type="Project", id=project_id, properties={"task_seq": nxt}, authored_by=actor))
            updated[f"Project:{project_id}"] = nxt

    for cid in dict.fromkeys(component_ids):
        comp = await _safe_get(kb, "Component", cid)
        if comp is not None:
            nxt = int(comp.properties.get("task_seq") or 0) + 1
            ver = await active_version_at(kb, "Component", cid)
            changes.append(
                Patch(
                    type="Component",
                    id=cid,
                    properties={"task_seq": nxt},
                    tier=ver.tier if ver is not None else None,
                    authored_by=actor,
                )
            )
            updated[f"Component:{cid}"] = nxt

    if changes:
        await kb.apply(changes)
    return updated


async def _entity_scope_epoch(kb: Knowledge, entity: Entity) -> int | None:
    """Look up the governing task_seq for a Convention, OperatingProfile, or SkillArtifact."""
    comp_rels = {
        "Convention": "applies_to",
        "OperatingProfile": "profile_for_component",
        "SkillArtifact": "skill_for_component",
    }
    proj_rels = {
        "Convention": "applies_to_project",
        "OperatingProfile": "profile_for_project",
        "SkillArtifact": "skill_for_project",
    }
    c_rel = comp_rels.get(entity.type)
    if c_rel:
        comps = await _safe_neighbours(kb, entity.ref, c_rel, incoming=False)
        comp_epochs = [int(c.properties["task_seq"]) for c in comps if c.properties.get("task_seq") is not None]
        if comp_epochs:
            return max(comp_epochs)
    p_rel = proj_rels.get(entity.type)
    if p_rel:
        projs = await _safe_neighbours(kb, entity.ref, p_rel, incoming=False)
        proj_epochs = [int(p.properties["task_seq"]) for p in projs if p.properties.get("task_seq") is not None]
        if proj_epochs:
            return max(proj_epochs)
    return None


async def _list_all(kb: Knowledge, entity_type: str) -> list[Entity]:
    """Paginate through all entities of ``entity_type`` respecting Tinderbox's page limit (<= 100)."""
    out: list[Entity] = []
    offset = 0
    while True:
        batch = await kb.find(entity_type, ParsedQuery(limit=100, offset=offset))
        out.extend(batch)
        if len(batch) < 100:
            break
        offset += 100
    return out


async def sweep_expired_epochs(
    knowledge: Knowledge | KnowledgeService,
    *,
    entity_types: Sequence[str] = ("Convention", "OperatingProfile", "SkillArtifact"),
    actor: str = "epoch-sweeper",
    as_of: datetime | None = None,
    on_escalate: EpochEscalateHook | None = None,
) -> EpochSweepResult:
    """Expire Bronze/Silver records past ``valid_until_epoch``; escalate high-severity Silver.

    Gold records never expire. High/critical Silver records fire ``on_escalate``
    rather than silently disappearing so rare safety guardrails survive quiet spells.
    """
    kb = knowledge.knowledge if isinstance(knowledge, KnowledgeService) else knowledge
    expired: list[Ref] = []
    escalated: list[Ref] = []

    for label in entity_types:
        entities = await _list_all(kb, label)
        for entity in entities:
            ver = await active_version_at(kb, entity.type, entity.id, as_of=as_of)
            if ver is None or ver.tier == "gold":
                continue
            until = entity.properties.get("valid_until_epoch")
            if until is None:
                continue
            epoch = await _entity_scope_epoch(kb, entity)
            if epoch is None or epoch < int(until):
                continue

            severity = str(entity.properties.get("severity") or "low").lower()
            if ver.tier == "silver" and severity in HIGH_SEVERITIES:
                escalated.append(entity.ref)
                if on_escalate is not None:
                    res = on_escalate(entity, ver, epoch)
                    if inspect.isawaitable(res):
                        await res
                continue

            await kb.revoke(
                entity.type,
                entity.id,
                actor=actor,
                reason=f"expired: task epoch {epoch} reached valid_until_epoch {until}",
            )
            expired.append(entity.ref)

    return EpochSweepResult(expired=tuple(expired), escalated=tuple(escalated))


def _matches_selector(props: Mapping[str, Any], task_kind: str | None, risk: str | None) -> bool:
    p_kind = props.get("task_kind")
    p_risk = props.get("risk")
    if p_kind is not None and p_kind != task_kind:
        return False
    if p_risk is not None and p_risk != risk:
        return False
    return True


def _selector_rank(scope_rank: int, props: Mapping[str, Any], tier: str) -> tuple[int, int, int, int]:
    """Higher tuple wins: component > project > global, exact kind, exact risk, silver > gold default."""
    kind_rank = 1 if props.get("task_kind") is not None else 0
    risk_rank = 1 if props.get("risk") is not None else 0
    # Empirical Silver calibration overrides Gold default (and is clamped by Gold ceilings).
    tier_rank = 1 if tier == "silver" else 0
    return (scope_rank, kind_rank, risk_rank, tier_rank)


async def resolve_operating_profile(
    knowledge: Knowledge | KnowledgeService,
    *,
    project_id: str | None = None,
    component_ids: Sequence[str] = (),
    task_kind: str | None = None,
    risk: str | None = None,
    base: ResolvedProfile = DEFAULT_PROFILE,
    as_of: datetime | None = None,
) -> ResolvedProfile:
    """Resolve the most specific active ``OperatingProfile`` and clamp against Gold ceilings."""
    kb = knowledge.knowledge if isinstance(knowledge, KnowledgeService) else knowledge
    epoch = await current_scope_epoch(kb, project_id=project_id, component_ids=component_ids)

    # Collect candidate profiles with their scope specificity rank:
    # 2 = component-scoped, 1 = project-scoped, 0 = global (unlinked)
    candidates: list[tuple[int, Entity, EntityVersion]] = []
    seen_ids: set[str] = set()

    for cid in component_ids:
        for prof in await _safe_neighbours(kb, Ref(type="Component", id=cid), "profile_for_component", incoming=True):
            if prof.id in seen_ids:
                continue
            ver = await active_version_at(kb, prof.type, prof.id, as_of=as_of)
            if ver is not None and ver.tier in BINDING_TIERS and is_epoch_active(prof.properties, epoch):
                seen_ids.add(prof.id)
                candidates.append((2, prof, ver))

    if project_id:
        for prof in await _safe_neighbours(kb, Ref(type="Project", id=project_id), "profile_for_project", incoming=True):
            if prof.id in seen_ids:
                continue
            ver = await active_version_at(kb, prof.type, prof.id, as_of=as_of)
            if ver is not None and ver.tier in BINDING_TIERS and is_epoch_active(prof.properties, epoch):
                seen_ids.add(prof.id)
                candidates.append((1, prof, ver))

    # Global fallback profiles (unlinked to any specific project or component)
    all_profiles = await _list_all(kb, "OperatingProfile")
    for prof in all_profiles:
        if prof.id in seen_ids:
            continue
        linked_p = await _safe_neighbours(kb, prof.ref, "profile_for_project", incoming=False)
        linked_c = await _safe_neighbours(kb, prof.ref, "profile_for_component", incoming=False)
        if linked_p or linked_c:
            continue
        ver = await active_version_at(kb, prof.type, prof.id, as_of=as_of)
        if ver is not None and ver.tier in BINDING_TIERS and is_epoch_active(prof.properties, epoch):
            seen_ids.add(prof.id)
            candidates.append((0, prof, ver))

    ceilings: list[tuple[int, Entity, EntityVersion]] = []
    operating: list[tuple[int, Entity, EntityVersion]] = []
    for scope_rank, prof, ver in candidates:
        if not _matches_selector(prof.properties, task_kind, risk):
            continue
        if bool(prof.properties.get("is_ceiling")):
            # Only Gold records can act as constitutional safety ceilings.
            if ver.tier == "gold":
                ceilings.append((scope_rank, prof, ver))
        else:
            operating.append((scope_rank, prof, ver))

    values: dict[str, Any] = {
        "passes": base.passes,
        "max_depth": base.max_depth,
        "max_children": base.max_children,
        "max_slices": base.max_slices,
        "max_repairs": base.max_repairs,
        "turn_limit": base.turn_limit,
        "timeout_s": base.timeout_s,
        "token_budget": base.token_budget,
        "model_tier": base.model_tier,
        "auto_merge_max_blast": base.auto_merge_max_blast,
    }

    source_id: str | None = None
    source_tier: str | None = None
    if operating:
        operating.sort(key=lambda item: (_selector_rank(item[0], item[1].properties, item[2].tier), item[1].id), reverse=True)
        _, best, best_ver = operating[0]
        source_id = best.id
        source_tier = best_ver.tier
        for field in _NUMERIC_BUDGET_FIELDS:
            if best.properties.get(field) is not None:
                values[field] = int(best.properties[field])
        if best.properties.get("model_tier") is not None:
            values["model_tier"] = str(best.properties["model_tier"])
        if "auto_merge_max_blast" in best.properties:
            values["auto_merge_max_blast"] = best.properties["auto_merge_max_blast"]

    ceiling_id: str | None = None
    clamped: list[str] = []
    if ceilings:
        ceilings.sort(key=lambda item: (_selector_rank(item[0], item[1].properties, item[2].tier), item[1].id), reverse=True)
        _, ceil, _ = ceilings[0]
        ceiling_id = ceil.id
        for field in _NUMERIC_BUDGET_FIELDS:
            cap = ceil.properties.get(field)
            if cap is not None and values[field] > int(cap):
                values[field] = int(cap)
                clamped.append(field)
        if "auto_merge_max_blast" in ceil.properties:
            ceil_blast = ceil.properties["auto_merge_max_blast"]
            cur_blast = values["auto_merge_max_blast"]
            if ceil_blast is None and cur_blast is not None:
                values["auto_merge_max_blast"] = None
                clamped.append("auto_merge_max_blast")
            elif ceil_blast is not None and cur_blast is not None:
                if RISK_RANK.get(cur_blast, 9) > RISK_RANK.get(ceil_blast, 0):
                    values["auto_merge_max_blast"] = ceil_blast
                    clamped.append("auto_merge_max_blast")

    return ResolvedProfile(
        passes=values["passes"],
        max_depth=values["max_depth"],
        max_children=values["max_children"],
        max_slices=values["max_slices"],
        max_repairs=values["max_repairs"],
        turn_limit=values["turn_limit"],
        timeout_s=values["timeout_s"],
        token_budget=values["token_budget"],
        model_tier=values["model_tier"],
        auto_merge_max_blast=values["auto_merge_max_blast"],
        source_profile_id=source_id,
        source_tier=source_tier,
        ceiling_profile_id=ceiling_id,
        clamped_fields=tuple(clamped),
    )


__all__ = [
    "DEFAULT_PROFILE",
    "EpochEscalateHook",
    "EpochSweepResult",
    "HIGH_SEVERITIES",
    "RISK_RANK",
    "ResolvedProfile",
    "RiskLevel",
    "advance_task_epoch",
    "current_scope_epoch",
    "is_epoch_active",
    "resolve_operating_profile",
    "sweep_expired_epochs",
    "task_ttl_for",
]
