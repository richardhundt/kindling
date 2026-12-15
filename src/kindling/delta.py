"""Typed Delta-Spec contracts (``ADDED`` / ``MODIFIED`` / ``REMOVED`` / ``UNCHANGED``),
disjoint ``targetFiles`` ownership validation for parallel ``Delegate`` fan-outs,
and post-merge bi-temporal KG projection.

Inspired by OpenSpec's brownfield Delta Specs and Uvik's slot-completeness finding:

- **During ``Work`` (Bronze intent):** Optional Delta-Spec slots on ``Delegate``
  child briefs and ``Patch`` summaries specify *only* what shifts relative to
  existing system behavior (everything unmentioned is implicitly ``UNCHANGED``),
  giving ``Work/reviewer`` an exact behavioral oracle without monolithic prose
  specs or Authority Inversion.
- **Parallel ``Delegate`` safety:** ``check_disjoint_target_files`` deterministically
  rejects overlapping ``targetFiles`` across sibling ``builder`` branches before
  spawning children, avoiding merge conflicts without a distributed lock server.
- **Post-merge KG projection (Silver semantic changelog):** Only *after* ``Merged``
  is accepted does ``project_delta_to_kb`` project verified ``ADDED`` / ``MODIFIED``
  / ``REMOVED`` deltas into Tinderbox's bi-temporal ``Convention`` graph (creating
  ``supersedes`` edges and causally revoking obsolete Silver rules while always
  enforcing Gold immunity).
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from tinderbox.knowledge import Grounding, Join, Knowledge, Put, Ref
from tinderbox.service import KnowledgeService

from kindling.profiles import current_scope_epoch, task_ttl_for


class DeltaSpec(BaseModel):
    """Structured behavioral delta contract for a task or delegated child branch."""

    model_config = ConfigDict(extra="ignore")

    added: list[str] = Field(default_factory=list)
    """New behaviors, APIs, or invariants introduced by this change."""
    modified: list[str] = Field(default_factory=list)
    """Existing behaviors or contracts changed (ideally ``before -> after``)."""
    removed: list[str] = Field(default_factory=list)
    """Deprecated or removed behaviors/contracts (prefix ``id:<conv_id>`` to revoke a KB Convention)."""
    unchanged: list[str] = Field(default_factory=list)
    """Protected invariants and existing test contracts that must remain intact."""
    target_files: list[str] = Field(default_factory=list)
    """Explicit file or directory paths owned by a delegated ``builder`` branch."""
    verify_cmd: str = ""
    """Concrete local verification command required before completing."""
    supersedes: list[str] = Field(default_factory=list)
    """Optional explicit active Silver ``Convention`` IDs modified or removed by this change."""

    def is_empty(self) -> bool:
        return not (
            self.added
            or self.modified
            or self.removed
            or self.unchanged
            or self.target_files
            or self.verify_cmd.strip()
            or self.supersedes
        )

    def has_semantic_delta(self) -> bool:
        return bool(self.added or self.modified or self.removed or self.supersedes)

    def slot_count(self) -> int:
        """Count populated structured slots (completeness telemetry)."""
        return sum(
            1
            for filled in (
                bool(self.target_files),
                bool(self.added),
                bool(self.modified),
                bool(self.removed),
                bool(self.unchanged),
                bool(self.verify_cmd.strip()),
            )
            if filled
        )

    def format_brief_section(self) -> str:
        """Render a compact Markdown Delta Contract block for child briefs or review context."""
        if self.is_empty():
            return ""
        lines = ["### Delta Contract"]
        if self.target_files:
            lines.append(f"- **Target Files (exclusive lease):** {', '.join(f'`{p}`' for p in self.target_files)}")
        if self.added:
            lines.append("- **ADDED:**")
            lines.extend(f"  - {item}" for item in self.added)
        if self.modified:
            lines.append("- **MODIFIED:**")
            lines.extend(f"  - {item}" for item in self.modified)
        if self.removed:
            lines.append("- **REMOVED:**")
            lines.extend(f"  - {item}" for item in self.removed)
        if self.unchanged:
            lines.append("- **UNCHANGED (do not break):**")
            lines.extend(f"  - {item}" for item in self.unchanged)
        if self.verify_cmd.strip():
            lines.append(f"- **Verify:** `{self.verify_cmd.strip()}`")
        return "\n".join(lines)


@dataclass(frozen=True)
class TargetFileConflict:
    """Overlap detected between two sibling ``builder`` children's ``targetFiles``."""

    child_a: str
    child_b: str
    path_a: str
    path_b: str


@dataclass(frozen=True)
class DeltaProjectionResult:
    """Summary of post-merge bi-temporal KG mutations applied from a verified ``DeltaSpec``."""

    task_id: str
    commit: str
    added_ids: tuple[str, ...] = ()
    modified_ids: tuple[str, ...] = ()
    revoked_ids: tuple[str, ...] = ()
    superseded_ids: tuple[str, ...] = ()
    skipped_gold_ids: tuple[str, ...] = ()


def _norm_str_list(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        stripped = raw.strip()
        return [stripped] if stripped else []
    if isinstance(raw, Sequence):
        out: list[str] = []
        for item in raw:
            if isinstance(item, str) and item.strip():
                out.append(item.strip())
        return out
    return []


def _norm_path(raw: str) -> str:
    cleaned = raw.strip().replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned.strip("/")


def parse_delta_from_mapping(raw: Mapping[str, Any]) -> DeltaSpec:
    """Extract a ``DeltaSpec`` from a delegation item dict (supports camelCase, snake_case, or nested ``delta``)."""
    nested = raw.get("delta") if isinstance(raw.get("delta"), Mapping) else {}
    merged: dict[str, Any] = {**nested, **raw}
    target_files = [_norm_path(p) for p in _norm_str_list(merged.get("targetFiles") or merged.get("target_files"))]
    target_files = [p for p in target_files if p]
    verify = str(merged.get("verifyCmd") or merged.get("verify_cmd") or "").strip()
    return DeltaSpec(
        added=_norm_str_list(merged.get("added")),
        modified=_norm_str_list(merged.get("modified")),
        removed=_norm_str_list(merged.get("removed")),
        unchanged=_norm_str_list(merged.get("unchanged")),
        target_files=target_files,
        verify_cmd=verify,
        supersedes=_norm_str_list(merged.get("supersedes")),
    )


_DELTA_HEADING_RE = re.compile(
    r"^\s*(?:[-*]\s*)?(?:\*\*)?(ADDED|MODIFIED|REMOVED|UNCHANGED|SUPERSEDES|VERIFY)(?:\*\*)?\s*:\s*(.*)$",
    re.IGNORECASE,
)


def parse_delta_from_text(text: str) -> DeltaSpec:
    """Parse optional Markdown ``ADDED:`` / ``MODIFIED:`` / ``REMOVED:`` / ``UNCHANGED:`` /
    ``SUPERSEDES:`` lines or bulleted blocks from a ``Patch`` summary."""
    if not text or not text.strip():
        return DeltaSpec()
    buckets: dict[str, list[str]] = {
        "added": [],
        "modified": [],
        "removed": [],
        "unchanged": [],
        "supersedes": [],
        "verify": [],
    }
    active_key: str | None = None
    for line in text.splitlines():
        m = _DELTA_HEADING_RE.match(line)
        if m:
            active_key = m.group(1).lower()
            rest = m.group(2).strip()
            if rest and rest.lower() not in ("none", "n/a", "-", "[]"):
                if active_key == "supersedes":
                    for tok in re.split(r"[,\s]+", rest):
                        clean = tok.strip("` '\"")
                        if clean:
                            buckets["supersedes"].append(clean)
                else:
                    buckets[active_key].append(rest)
            continue
        if active_key is not None:
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                active_key = None
                continue
            if stripped.startswith(("- ", "* ")):
                item = stripped[2:].strip()
                if item and item.lower() not in ("none", "n/a"):
                    if active_key == "supersedes":
                        for tok in re.split(r"[,\s]+", item):
                            clean = tok.strip("` '\"")
                            if clean:
                                buckets["supersedes"].append(clean)
                    else:
                        buckets[active_key].append(item)
            elif re.match(r"^\*\*[A-Za-z ]+\*\*:", stripped):
                active_key = None

    return DeltaSpec(
        added=buckets["added"],
        modified=buckets["modified"],
        removed=buckets["removed"],
        unchanged=buckets["unchanged"],
        supersedes=list(dict.fromkeys(buckets["supersedes"])),
        verify_cmd=buckets["verify"][0].strip("`") if buckets["verify"] else "",
    )


def _paths_overlap(a: str, b: str) -> bool:
    na = _norm_path(a)
    nb = _norm_path(b)
    if not na or not nb:
        return False
    return na == nb or na.startswith(nb + "/") or nb.startswith(na + "/")


def check_disjoint_target_files(items: Sequence[Mapping[str, Any]]) -> list[TargetFileConflict]:
    """Verify that sibling ``builder`` delegations declare disjoint ``targetFiles`` ownership.

    Read-only ``scout`` children are exempt because they never mutate files.
    Detects both exact path collisions (``a/b.py`` == ``a/b.py``) and directory
    prefix containment (``a/`` overlaps ``a/b.py``).
    """
    builders: list[tuple[str, list[str]]] = []
    for idx, item in enumerate(items, start=1):
        mode = str(item.get("mode") or "scout").strip().lower()
        if mode != "builder":
            continue
        label = str(item.get("title") or f"child-{idx}").strip()
        raw_files = item.get("target_files") if "target_files" in item else item.get("targetFiles")
        paths = [_norm_path(p) for p in _norm_str_list(raw_files)]
        paths = [p for p in paths if p]
        if paths:
            builders.append((label, paths))

    conflicts: list[TargetFileConflict] = []
    for i in range(len(builders)):
        label_a, paths_a = builders[i]
        for j in range(i + 1, len(builders)):
            label_b, paths_b = builders[j]
            for pa in paths_a:
                for pb in paths_b:
                    if _paths_overlap(pa, pb):
                        conflicts.append(TargetFileConflict(child_a=label_a, child_b=label_b, path_a=pa, path_b=pb))
    return conflicts


def _delta_convention_id(prefix: str, task_id: str, text: str) -> str:
    slug_src = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:36] or "rule"
    digest = hashlib.sha256(f"{task_id}:{prefix}:{text}".encode("utf-8")).hexdigest()[:8]
    return f"delta_{prefix}_{slug_src}_{digest}"


def _extract_id_refs(removed_items: Sequence[str]) -> list[str]:
    refs: list[str] = []
    for item in removed_items:
        for m in re.finditer(r"\bid:([A-Za-z0-9_.:-]+)", item):
            refs.append(m.group(1))
    return list(dict.fromkeys(refs))


async def project_delta_to_kb(
    knowledge: Knowledge | KnowledgeService,
    *,
    task_id: str,
    commit: str,
    delta: DeltaSpec,
    project_id: str | None = None,
    component_ids: Sequence[str] = (),
    actor: str = "delta-projector",
) -> DeltaProjectionResult:
    """Project a post-merge verified ``DeltaSpec`` into Tinderbox's bi-temporal ``Convention`` graph.

    Must ONLY be called after ``Merged`` is accepted so unmerged Bronze intent
    never pollutes Silver canon. Enforces Gold immunity on all revocations.
    """
    if not delta.has_semantic_delta():
        return DeltaProjectionResult(task_id=task_id, commit=commit)

    kb = knowledge.knowledge if isinstance(knowledge, KnowledgeService) else knowledge
    cur_epoch = await current_scope_epoch(kb, project_id=project_id, component_ids=component_ids)
    silver_ttl = task_ttl_for(kb, "Convention", "silver") or 15
    short_sha = commit[:12] if commit else "merged"
    grounding = Grounding(
        scheme="merge_delta",
        summary=f"post-merge delta {task_id}@{short_sha}",
        refs=[Ref(type="Task", id=task_id)],
    )

    added_ids: list[str] = []
    modified_ids: list[str] = []
    changes: list[Put | Join] = []

    def _enqueue_convention(prefix: str, summary_text: str, bucket: list[str]) -> str:
        cid = _delta_convention_id(prefix, task_id, summary_text)
        props: dict[str, Any] = {
            "convention_id": cid,
            "kind": "invariant",
            "summary": " ".join(summary_text.split()).strip()[:260],
            "source": f"delta:{task_id}@{short_sha}",
            "severity": "medium",
            "check_kind": "test",
            "target_roles": ["Work/worker", "Work/reviewer"],
        }
        if cur_epoch is not None:
            props["created_epoch"] = cur_epoch
            props["valid_until_epoch"] = cur_epoch + silver_ttl
        changes.append(Put(type="Convention", properties=props, tier="silver", authored_by=actor, grounding=grounding))
        conv_ref = Ref(type="Convention", id=cid)
        for comp_id in dict.fromkeys(component_ids):
            changes.append(Join(source=conv_ref, type="applies_to", target=Ref(type="Component", id=comp_id)))
        if project_id:
            changes.append(Join(source=conv_ref, type="applies_to_project", target=Ref(type="Project", id=project_id)))
        changes.append(Join(source=conv_ref, type="grounded_by", target=Ref(type="Task", id=task_id)))
        bucket.append(cid)
        return cid

    for item in delta.added:
        _enqueue_convention("add", item, added_ids)
    for item in delta.modified:
        _enqueue_convention("mod", item, modified_ids)

    if changes:
        await kb.apply(changes)

    # Causally supersede or revoke obsolete Silver conventions (strictly enforcing Gold immunity).
    target_revocations = list(dict.fromkeys([*delta.supersedes, *_extract_id_refs(delta.removed)]))
    replacement_id = modified_ids[0] if modified_ids else (added_ids[0] if (added_ids and not delta.removed) else None)
    revoked_ids: list[str] = []
    superseded_ids: list[str] = []
    skipped_gold_ids: list[str] = []

    for old_id in target_revocations:
        try:
            ver = await kb.at("Convention", old_id)
        except Exception:
            continue
        if ver.status != "active":
            continue
        if ver.tier == "gold":
            skipped_gold_ids.append(old_id)
            continue
        use_sup = replacement_id if (old_id in delta.supersedes and replacement_id is not None) else None
        await kb.revoke(
            "Convention",
            old_id,
            actor=actor,
            reason=f"post-merge delta {task_id}@{short_sha}",
            superseded_by=use_sup,
        )
        if use_sup is not None:
            superseded_ids.append(old_id)
        else:
            revoked_ids.append(old_id)

    return DeltaProjectionResult(
        task_id=task_id,
        commit=commit,
        added_ids=tuple(added_ids),
        modified_ids=tuple(modified_ids),
        revoked_ids=tuple(revoked_ids),
        superseded_ids=tuple(superseded_ids),
        skipped_gold_ids=tuple(skipped_gold_ids),
    )


__all__ = [
    "DeltaProjectionResult",
    "DeltaSpec",
    "TargetFileConflict",
    "check_disjoint_target_files",
    "parse_delta_from_mapping",
    "parse_delta_from_text",
    "project_delta_to_kb",
]
