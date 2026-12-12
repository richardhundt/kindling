"""Post-enactment ``Reflector`` proposing Bronze hypotheses in Goldfish or Elephant mode.

Decouples execution, reflection, and ratification:

- Execution actors remain **Goldfish** (fresh context hydrated from Gold + active Silver).
- ``Reflector`` observes finished enactments and proposes **Bronze-only** ``Convention``,
  ``OperatingProfile``, or ``SkillArtifact`` hypotheses linked to witness ``Task``s.
- In ``mode="elephant"``, ``Reflector`` persists a bounded, compacted cross-task memory
  in ``knowledge.marks`` (``reflector:foreman``) so it can spot recurring patterns across
  tasks while remaining structurally unable to self-promote records to Silver or Gold.
"""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from tinderbox.knowledge import Join, Knowledge, Put, Ref
from tinderbox.service import KnowledgeService

from kindling.profiles import (
    DEFAULT_PROFILE,
    ResolvedProfile,
    current_scope_epoch,
    resolve_operating_profile,
    task_ttl_for,
)

ReflectorMode = Literal["goldfish", "elephant"]
StopReason = Literal["completed", "budget_progress", "budget_thrash", "review_exhausted", "dropped", "error"]
ProposalEntityType = Literal["Convention", "OperatingProfile", "SkillArtifact"]


@dataclass(frozen=True)
class EnactmentObservation:
    """Structured telemetry snapshot of one finished enactment."""

    task_id: str
    project_id: str | None = None
    component_ids: tuple[str, ...] = ()
    task_kind: str | None = None
    risk: str | None = None
    outcome: str = "not_done"
    attempts: int = 1
    tokens_used: int = 0
    orchestration_tokens: int = 0
    worker_tokens: int = 0
    stop_reason: StopReason = "completed"
    review_feedback: tuple[str, ...] = ()
    slice_depth: int = 0
    slice_count: int = 0
    slice_conflicts: int = 0
    diff_files: int = 0
    diff_churn: int = 0
    blast_radius: str | None = None
    blast_reason: str = ""
    failing_tests_trajectory: tuple[int, ...] = ()
    commits_made: int = 0
    repeated_error_count: int = 0


@dataclass(frozen=True)
class BronzeProposal:
    """One Bronze-tier hypothesis emitted by ``Reflector``."""

    entity_type: ProposalEntityType
    entity_id: str
    properties: dict[str, Any]
    project_id: str | None = None
    component_ids: tuple[str, ...] = ()
    witness_task_ids: tuple[str, ...] = ()
    reason: str = ""


@dataclass(frozen=True)
class ElephantMemory:
    """Bounded, compacted cross-task rolling memory stored in ``knowledge.marks``."""

    observed_count: int = 0
    recent: tuple[dict[str, Any], ...] = ()
    patterns: tuple[str, ...] = ()

    def to_mark(self) -> dict[str, Any]:
        return {
            "observed_count": self.observed_count,
            "recent": list(self.recent),
            "patterns": list(self.patterns),
        }

    @classmethod
    def from_mark(cls, doc: Mapping[str, Any] | None) -> ElephantMemory:
        if not isinstance(doc, Mapping):
            return cls()
        recent_raw = doc.get("recent")
        recent = tuple(item for item in recent_raw if isinstance(item, dict)) if isinstance(recent_raw, list) else ()
        patterns_raw = doc.get("patterns")
        patterns = tuple(str(p) for p in patterns_raw if isinstance(p, str)) if isinstance(patterns_raw, list) else ()
        count = int(doc.get("observed_count") or 0)
        return cls(observed_count=count, recent=recent, patterns=patterns)


@dataclass(frozen=True)
class ReflectionOutcome:
    """Result returned by ``Reflector.observe()``."""

    task_id: str
    mode: ReflectorMode
    written: tuple[Ref, ...] = ()
    memory: ElephantMemory = field(default_factory=ElephantMemory)


AnalyzerResult = Sequence[BronzeProposal] | tuple[Sequence[BronzeProposal], Sequence[str]]
ReflectionAnalyzer = Callable[
    [EnactmentObservation, ElephantMemory, ResolvedProfile],
    AnalyzerResult | Awaitable[AnalyzerResult],
]


def classify_stop_reason(
    *,
    outcome: str,
    hit_budget_cap: bool = False,
    failing_tests_trajectory: Sequence[int] = (),
    commits_made: int = 0,
    repeated_error_count: int = 0,
    exhausted_review_passes: bool = False,
    dropped: bool = False,
    errored: bool = False,
) -> StopReason:
    """Distinguish ``budget_progress`` (miscalibrated budget) from ``budget_thrash`` (stuck)."""
    if outcome == "done":
        return "completed"
    if dropped:
        return "dropped"
    if errored:
        return "error"
    if exhausted_review_passes:
        return "review_exhausted"
    if hit_budget_cap:
        # Progress means failing tests strictly shrank OR real commits landed without thrashing.
        shrinking_failures = len(failing_tests_trajectory) >= 2 and failing_tests_trajectory[-1] < failing_tests_trajectory[0]
        if repeated_error_count >= 3 and not shrinking_failures:
            return "budget_thrash"
        if shrinking_failures or (commits_made > 0 and repeated_error_count < 2):
            return "budget_progress"
        return "budget_thrash"
    return "error"


def deterministic_proposals(
    obs: EnactmentObservation,
    current_profile: ResolvedProfile = DEFAULT_PROFILE,
    *,
    current_epoch: int | None = None,
    bronze_ttl_tasks: int = 5,
) -> list[BronzeProposal]:
    """Emit zero-LLM Bronze ``OperatingProfile`` hypotheses from objective telemetry."""
    proposals: list[BronzeProposal] = []
    scope_slug = obs.component_ids[0] if obs.component_ids else (obs.project_id or "global")
    kind_slug = obs.task_kind or "any"
    risk_slug = obs.risk or "any"
    epoch_props: dict[str, Any] = {}
    if current_epoch is not None:
        epoch_props["created_epoch"] = current_epoch
        epoch_props["valid_until_epoch"] = current_epoch + bronze_ttl_tasks

    # 1. Progress-clipped budget exhaustion -> propose a measured budget bump (clamped by Gold ceiling)
    if obs.stop_reason == "budget_progress":
        pid = f"cal:{scope_slug}:{kind_slug}:{risk_slug}:budget"
        props: dict[str, Any] = {
            "profile_id": pid,
            "passes": current_profile.passes + 1,
            "turn_limit": int(round(current_profile.turn_limit * 1.5)),
            "timeout_s": int(round(current_profile.timeout_s * 1.5)),
            "token_budget": int(round(current_profile.token_budget * 1.5)),
            "notes": f"Proposed after budget_progress clip on {obs.task_id}.",
            **epoch_props,
        }
        if obs.task_kind:
            props["task_kind"] = obs.task_kind
        if obs.risk:
            props["risk"] = obs.risk
        proposals.append(
            BronzeProposal(
                entity_type="OperatingProfile",
                entity_id=pid,
                properties=props,
                project_id=obs.project_id,
                component_ids=obs.component_ids,
                witness_task_ids=(obs.task_id,),
                reason=f"budget_progress on {obs.task_id}",
            )
        )

    # 2. Decomposer too fine: sibling conflicts or orchestration tokens > worker tokens
    too_fine = obs.slice_conflicts > 0 or (
        obs.slice_count >= 2 and obs.worker_tokens > 0 and obs.orchestration_tokens > obs.worker_tokens
    )
    if too_fine and (current_profile.max_depth > 0 or current_profile.max_children > 2):
        pid = f"cal:{scope_slug}:{kind_slug}:{risk_slug}:granularity"
        props = {
            "profile_id": pid,
            "max_depth": max(0, current_profile.max_depth - 1),
            "max_children": max(2, current_profile.max_children - 1),
            "notes": f"Tightened slice granularity after conflicts={obs.slice_conflicts}, orch={obs.orchestration_tokens} vs work={obs.worker_tokens} on {obs.task_id}.",
            **epoch_props,
        }
        if obs.task_kind:
            props["task_kind"] = obs.task_kind
        if obs.risk:
            props["risk"] = obs.risk
        proposals.append(
            BronzeProposal(
                entity_type="OperatingProfile",
                entity_id=pid,
                properties=props,
                project_id=obs.project_id,
                component_ids=obs.component_ids,
                witness_task_ids=(obs.task_id,),
                reason=f"over-sliced enactment {obs.task_id}",
            )
        )

    # 3. Decomposer too coarse: failed multi-file run with zero decomposition
    too_coarse = obs.outcome != "done" and obs.slice_depth == 0 and obs.diff_files >= 8
    if too_coarse:
        pid = f"cal:{scope_slug}:{kind_slug}:{risk_slug}:granularity"
        props = {
            "profile_id": pid,
            "max_depth": max(1, current_profile.max_depth),
            "notes": f"Enabled slicing after un-sliced failure touching {obs.diff_files} files on {obs.task_id}.",
            **epoch_props,
        }
        if obs.task_kind:
            props["task_kind"] = obs.task_kind
        if obs.risk:
            props["risk"] = obs.risk
        proposals.append(
            BronzeProposal(
                entity_type="OperatingProfile",
                entity_id=pid,
                properties=props,
                project_id=obs.project_id,
                component_ids=obs.component_ids,
                witness_task_ids=(obs.task_id,),
                reason=f"under-sliced failure on {obs.task_id}",
            )
        )

    return proposals


def _compact_observation_entry(obs: EnactmentObservation) -> dict[str, Any]:
    return {
        "task_id": obs.task_id,
        "components": list(obs.component_ids),
        "kind": obs.task_kind,
        "risk": obs.risk,
        "outcome": obs.outcome,
        "attempts": obs.attempts,
        "stop_reason": obs.stop_reason,
        "tokens": obs.tokens_used,
        "blast": obs.blast_radius,
        "slices": obs.slice_count,
        "conflicts": obs.slice_conflicts,
        "feedback": [fb[:160] for fb in obs.review_feedback[:3]],
    }


def _scope_links_for(proposal: BronzeProposal) -> list[Join]:
    ref = Ref(type=proposal.entity_type, id=proposal.entity_id)
    comp_rel = {
        "Convention": "applies_to",
        "OperatingProfile": "profile_for_component",
        "SkillArtifact": "skill_for_component",
    }[proposal.entity_type]
    proj_rel = {
        "Convention": "applies_to_project",
        "OperatingProfile": "profile_for_project",
        "SkillArtifact": "skill_for_project",
    }[proposal.entity_type]
    witness_rel = {
        "Convention": "grounded_by",
        "OperatingProfile": "profile_grounded_by",
        "SkillArtifact": "skill_grounded_by",
    }[proposal.entity_type]

    links: list[Join] = []
    for cid in dict.fromkeys(proposal.component_ids):
        links.append(Join(source=ref, type=comp_rel, target=Ref(type="Component", id=cid)))
    if proposal.project_id:
        links.append(Join(source=ref, type=proj_rel, target=Ref(type="Project", id=proposal.project_id)))
    for tid in dict.fromkeys(proposal.witness_task_ids):
        links.append(Join(source=ref, type=witness_rel, target=Ref(type="Task", id=tid)))
    return links


class Reflector:
    """Post-enactment observer emitting Bronze-only hypotheses (Goldfish or Elephant mode)."""

    def __init__(
        self,
        knowledge: Knowledge | KnowledgeService,
        *,
        mode: ReflectorMode = "goldfish",
        actor: str = "reflector",
        mark_name: str = "reflector:foreman",
        max_memory_items: int = 12,
        max_patterns: int = 12,
        include_deterministic: bool = True,
        analyzer: ReflectionAnalyzer | None = None,
    ) -> None:
        self.knowledge = knowledge.knowledge if isinstance(knowledge, KnowledgeService) else knowledge
        self.mode: ReflectorMode = mode
        self.actor = actor
        self.mark_name = mark_name
        self.max_memory_items = max_memory_items
        self.max_patterns = max_patterns
        self.include_deterministic = include_deterministic
        self.analyzer = analyzer

    async def load_memory(self) -> ElephantMemory:
        if self.mode != "elephant":
            return ElephantMemory()
        return ElephantMemory.from_mark(await self.knowledge.mark(self.mark_name))

    async def observe(self, obs: EnactmentObservation) -> ReflectionOutcome:
        """Analyze one finished enactment and write Bronze proposals (+ Elephant mark)."""
        memory = await self.load_memory()
        epoch = await current_scope_epoch(
            self.knowledge,
            project_id=obs.project_id,
            component_ids=obs.component_ids,
        )
        profile = await resolve_operating_profile(
            self.knowledge,
            project_id=obs.project_id,
            component_ids=obs.component_ids,
            task_kind=obs.task_kind,
            risk=obs.risk,
        )

        proposals: list[BronzeProposal] = []
        if self.include_deterministic:
            ttl_tasks = task_ttl_for(self.knowledge, "OperatingProfile", "bronze") or 5
            proposals.extend(
                deterministic_proposals(
                    obs,
                    profile,
                    current_epoch=epoch,
                    bronze_ttl_tasks=ttl_tasks,
                )
            )

        updated_patterns = list(memory.patterns)
        if self.analyzer is not None:
            raw = self.analyzer(obs, memory, profile)
            analyzed = await raw if inspect.isawaitable(raw) else raw
            if (
                isinstance(analyzed, tuple)
                and len(analyzed) == 2
                and not isinstance(analyzed[0], BronzeProposal)
            ):
                extra_proposals, new_patterns = analyzed
                proposals.extend(extra_proposals)
                updated_patterns = [str(p) for p in new_patterns][-self.max_patterns :]
            else:
                proposals.extend(analyzed)  # type: ignore[arg-type]

        # Write each hypothesis strictly at Bronze tier (enforced by Gate on the reflector role)
        written: list[Ref] = []
        changes: list[Put | Join] = []
        for prop in proposals:
            props = dict(prop.properties)
            if epoch is not None:
                props.setdefault("created_epoch", epoch)
                if "valid_until_epoch" not in props:
                    ttl_tasks = task_ttl_for(self.knowledge, prop.entity_type, "bronze")
                    if ttl_tasks is not None:
                        props["valid_until_epoch"] = epoch + ttl_tasks
            changes.append(Put(type=prop.entity_type, properties=props, tier="bronze", authored_by=self.actor))
            changes.extend(_scope_links_for(prop))
            written.append(Ref(type=prop.entity_type, id=prop.entity_id))

        new_memory = memory
        mark_arg: tuple[str, dict[str, Any]] | None = None
        if self.mode == "elephant":
            recent = (*memory.recent, _compact_observation_entry(obs))[-self.max_memory_items :]
            new_memory = ElephantMemory(
                observed_count=memory.observed_count + 1,
                recent=recent,
                patterns=tuple(updated_patterns[-self.max_patterns :]),
            )
            mark_arg = (self.mark_name, new_memory.to_mark())

        if changes or mark_arg is not None:
            await self.knowledge.apply(changes, mark=mark_arg)

        return ReflectionOutcome(
            task_id=obs.task_id,
            mode=self.mode,
            written=tuple(written),
            memory=new_memory,
        )


__all__ = [
    "BronzeProposal",
    "ElephantMemory",
    "EnactmentObservation",
    "ProposalEntityType",
    "ReflectionAnalyzer",
    "ReflectionOutcome",
    "Reflector",
    "ReflectorMode",
    "StopReason",
    "classify_stop_reason",
    "deterministic_proposals",
]
