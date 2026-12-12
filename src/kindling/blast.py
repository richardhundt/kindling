"""Deterministic ex-post blast-radius assessment and two-stage merge escalation.

Combines ex-ante ``Triage`` risk (estimated from issue text before coding) with
ex-post deterministic blast radius measured at ``Sealed`` / ``Integrate`` time from
git diffs + KB ``Component`` metadata (code roots, ``criticality``, ``sensitive_paths``).
"""

from __future__ import annotations

import fnmatch
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from tinderbox.knowledge import Entity

from kindling.hydration import match_components_by_paths
from kindling.profiles import RISK_RANK, RiskLevel

DEFAULT_SENSITIVE_GLOBS: tuple[str, ...] = (
    "**/migrations/**",
    "migrations/**",
    "**/*migration*.py",
    "**/*auth*",
    "**/*permission*",
    "**/*secret*",
    "**/.github/workflows/**",
    ".github/workflows/**",
    "setup.sh",
    "ontology.yml",
)


@dataclass(frozen=True)
class DiffStats:
    """Deterministic git diff summary between a base revision and a sealed commit."""

    files_changed: tuple[str, ...]
    lines_added: int = 0
    lines_deleted: int = 0
    deleted_files: tuple[str, ...] = ()

    @property
    def churn(self) -> int:
        return self.lines_added + self.lines_deleted


@dataclass(frozen=True)
class BlastAssessment:
    """Structured ex-post blast radius result."""

    radius: RiskLevel
    reason: str
    touched_components: tuple[str, ...] = ()
    spillover_components: tuple[str, ...] = ()
    sensitive_hits: tuple[str, ...] = ()
    critical_components: tuple[str, ...] = ()
    deleted_tests: tuple[str, ...] = ()
    files_count: int = 0
    churn: int = 0


def _norm(path: str) -> str:
    return path.strip().lstrip("./")


def _is_test_path(path: str) -> bool:
    p = _norm(path).lower()
    name = p.rsplit("/", 1)[-1]
    return (
        p.startswith("tests/")
        or "/tests/" in p
        or name.startswith("test_")
        or name.endswith("_test.py")
        or name.endswith(".test.ts")
        or name.endswith(".spec.ts")
    )


def _matches_any_glob(path: str, globs: Sequence[str]) -> bool:
    p = _norm(path)
    for pattern in globs:
        pat = pattern.strip()
        if not pat:
            continue
        if fnmatch.fnmatch(p, pat):
            return True
        if pat.startswith("**/") and fnmatch.fnmatch(p, pat[3:]):
            return True
    return False


def _bump(current: RiskLevel, target: RiskLevel) -> RiskLevel:
    return target if RISK_RANK[target] > RISK_RANK[current] else current


def diff_stats_from_git(repo_dir: Path, base_ref: str, head_ref: str = "HEAD") -> DiffStats:
    """Inspect git numstat and deleted files deterministically."""
    numstat = subprocess.run(
        ["git", "-C", str(repo_dir), "diff", "--numstat", f"{base_ref}..{head_ref}"],
        capture_output=True,
        text=True,
        check=True,
    )
    files: list[str] = []
    added = 0
    deleted = 0
    for line in numstat.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        a_str, d_str, path = parts[0], parts[1], parts[-1]
        if a_str.isdigit():
            added += int(a_str)
        if d_str.isdigit():
            deleted += int(d_str)
        files.append(_norm(path))

    deleted_out = subprocess.run(
        ["git", "-C", str(repo_dir), "diff", "--name-only", "--diff-filter=D", f"{base_ref}..{head_ref}"],
        capture_output=True,
        text=True,
        check=True,
    )
    deleted_files = tuple(_norm(p) for p in deleted_out.stdout.splitlines() if p.strip())
    return DiffStats(
        files_changed=tuple(files),
        lines_added=added,
        lines_deleted=deleted,
        deleted_files=deleted_files,
    )


def evaluate_blast_radius(
    diff: DiffStats,
    *,
    expected_component_ids: Sequence[str] = (),
    all_components: Sequence[Entity] = (),
    sensitive_globs: Sequence[str] = DEFAULT_SENSITIVE_GLOBS,
    medium_files: int = 5,
    high_files: int = 12,
    medium_churn: int = 200,
    high_churn: int = 600,
) -> BlastAssessment:
    """Compute deterministic ex-post ``blast_radius`` from a sealed diff and KB components."""
    norm_files = tuple(_norm(p) for p in diff.files_changed if p.strip())
    matched_comps = match_components_by_paths(all_components, norm_files)
    touched_ids = tuple(c.id for c in matched_comps)
    expected_set = set(expected_component_ids)
    spillover = tuple(cid for cid in touched_ids if expected_set and cid not in expected_set)

    # Combine global sensitive globs with per-component sensitive_paths
    comp_globs: list[str] = list(sensitive_globs)
    critical_comps: list[str] = []
    high_crit_comps: list[str] = []
    for comp in matched_comps:
        raw_paths = comp.properties.get("sensitive_paths")
        if isinstance(raw_paths, list):
            comp_globs.extend(str(g) for g in raw_paths if isinstance(g, str))
        crit = str(comp.properties.get("criticality") or "low").lower()
        if crit == "critical":
            critical_comps.append(comp.id)
        elif crit == "high":
            high_crit_comps.append(comp.id)

    sensitive_hits = tuple(p for p in norm_files if _matches_any_glob(p, comp_globs))
    deleted_tests = tuple(p for p in diff.deleted_files if _is_test_path(p))

    radius: RiskLevel = "low"
    reasons: list[str] = []

    if deleted_tests:
        radius = _bump(radius, "high")
        reasons.append(f"deleted test file(s): {', '.join(deleted_tests[:3])}")
    if sensitive_hits:
        radius = _bump(radius, "high")
        reasons.append(f"touched sensitive path(s): {', '.join(sensitive_hits[:3])}")
    if critical_comps:
        radius = _bump(radius, "high")
        reasons.append(f"touched critical component(s): {', '.join(critical_comps)}")
    if high_crit_comps:
        radius = _bump(radius, "medium")
        reasons.append(f"touched high-criticality component(s): {', '.join(high_crit_comps)}")
    if len(spillover) >= 2:
        radius = _bump(radius, "high")
        reasons.append(f"spilled into {len(spillover)} outside components: {', '.join(spillover[:3])}")
    elif len(spillover) == 1:
        radius = _bump(radius, "medium")
        reasons.append(f"spilled into outside component: {spillover[0]}")

    n_files = len(norm_files)
    if n_files >= high_files or diff.churn >= high_churn:
        radius = _bump(radius, "high")
        reasons.append(f"large diff ({n_files} files, {diff.churn} LOC churn)")
    elif n_files >= medium_files or diff.churn >= medium_churn:
        radius = _bump(radius, "medium")
        reasons.append(f"moderate diff ({n_files} files, {diff.churn} LOC churn)")

    summary = "; ".join(reasons) if reasons else f"within scoped low blast radius ({n_files} files, {diff.churn} LOC)"
    return BlastAssessment(
        radius=radius,
        reason=summary,
        touched_components=touched_ids,
        spillover_components=spillover,
        sensitive_hits=sensitive_hits,
        critical_components=tuple(critical_comps),
        deleted_tests=deleted_tests,
        files_count=n_files,
        churn=diff.churn,
    )


def should_escalate_merge(
    assessment: BlastAssessment,
    *,
    ex_ante_risk: str | None = None,
    auto_merge_max_blast: RiskLevel | None = "low",
) -> tuple[bool, str]:
    """Combine ex-ante Triage risk and ex-post blast radius to gate autonomous merge."""
    if ex_ante_risk == "high":
        return True, f"ex-ante risk is high (ex-post blast_radius={assessment.radius}: {assessment.reason})"
    if auto_merge_max_blast is None:
        return True, f"policy requires human review (ex-post blast_radius={assessment.radius}: {assessment.reason})"
    if RISK_RANK[assessment.radius] > RISK_RANK[auto_merge_max_blast]:
        return (
            True,
            f"ex-post blast_radius={assessment.radius} exceeds auto_merge_max_blast={auto_merge_max_blast} ({assessment.reason})",
        )
    return False, f"cleared for autonomous merge (blast_radius={assessment.radius} <= {auto_merge_max_blast})"


__all__ = [
    "BlastAssessment",
    "DEFAULT_SENSITIVE_GLOBS",
    "DiffStats",
    "diff_stats_from_git",
    "evaluate_blast_radius",
    "should_escalate_merge",
]
