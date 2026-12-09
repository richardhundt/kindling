"""Reproducible experiment ledger correlating ``evals/iter-*`` archives with git history.

Walks every iteration archive (both completed runs with ``scores.json``/``manifest.json``
and partial runs that only wrote ``traces/*.jsonl``), resolves the exact git commit
(from ``manifest.git_commit`` when recorded, or by matching ``created_at`` / file mtime
against ``git log`` for earlier runs), and renders Markdown and CSV tables suitable for
analysis and publication.
"""

from __future__ import annotations

import csv
import io
import json
import subprocess
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


@dataclass
class TaskLedgerRow:
    task_id: str
    passed: bool | None
    outcome: str
    passes: int
    tokens_in: int
    tokens_out: int


@dataclass
class IterationLedgerRow:
    iteration: str
    timestamp_iso: str
    git_commit: str
    git_dirty: bool | None
    git_subject: str
    mode: str
    flags: str
    passed: int | None
    total: int
    pass_rate: float | None
    avg_tokens_in: float | None
    avg_tokens_out: float | None
    decide_retries: int | None
    edit_errors: int | None
    status: str  # complete | partial
    tasks: list[TaskLedgerRow] = field(default_factory=list)


def _git_commits(repo_root: Path) -> list[tuple[int, str, str]]:
    """Return ``[(unix_ts, short_hash, subject), ...]`` sorted oldest-first."""
    proc = subprocess.run(
        ["git", "-C", str(repo_root), "log", "--format=%ct\t%h\t%s"],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return []
    commits: list[tuple[int, str, str]] = []
    for line in proc.stdout.splitlines():
        parts = line.split("\t", 2)
        if len(parts) == 3 and parts[0].isdigit():
            commits.append((int(parts[0]), parts[1], parts[2]))
    commits.sort(key=lambda item: item[0])
    return commits


def _match_commit(ts: float, commits: list[tuple[int, str, str]]) -> tuple[str, str]:
    """Return the latest commit at or before *ts* (falls back to earliest commit)."""
    if not commits:
        return ("-", "")
    chosen = commits[0]
    for c_ts, short_hash, subject in commits:
        if c_ts <= ts:
            chosen = (c_ts, short_hash, subject)
        else:
            break
    return (chosen[1], chosen[2])


def _summarize_partial_traces(traces_dir: Path) -> tuple[str, list[TaskLedgerRow]]:
    """Extract per-task token usage and outcomes directly from ``traces/*.jsonl``."""
    mode = "work"
    rows: list[TaskLedgerRow] = []
    for trace_file in sorted(traces_dir.glob("*.jsonl")):
        task_id = trace_file.stem
        tok_in = 0
        tok_out = 0
        passes = 0
        outcome = "partial"
        seen_runs: set[int] = set()
        for line in trace_file.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            src = rec.get("source")
            if src == "log":
                entry = rec.get("entry") or {}
                if entry.get("kind") == "sent":
                    msg = entry.get("message") or {}
                    mname = msg.get("message", "")
                    out = msg.get("out") or {}
                    if mname in ("AssignSlice", "SliceSpecified", "Decomposed", "DecomposeFailed", "SliceDone", "SliceSealed", "SliceFailed"):
                        mode = "slice"
                    if mname in ("Assign", "AssignSlice"):
                        passes += 1
                    if "outcome" in out and out["outcome"]:
                        outcome = str(out["outcome"])
            elif src == "trajectory":
                run_id = rec.get("run")
                if isinstance(run_id, int):
                    seen_runs.add(run_id)
                ev = rec.get("event") or {}
                if ev.get("type") == "CUSTOM" and ev.get("name") == "usage":
                    val = ev.get("value") or {}
                    tok_in += int(val.get("input_tokens") or 0)
                    tok_out += int(val.get("output_tokens") or 0)
        rows.append(
            TaskLedgerRow(
                task_id=task_id,
                passed=None,
                outcome=outcome,
                passes=passes or len(seen_runs),
                tokens_in=tok_in,
                tokens_out=tok_out,
            )
        )
    return mode, rows


def _format_flags(manifest: dict[str, Any]) -> str:
    parts: list[str] = []
    mode = manifest.get("mode", "work")
    if mode == "slice":
        if "max_depth" in manifest:
            parts.append(f"depth={manifest['max_depth']}")
        if manifest.get("specify_root") is not None:
            parts.append(f"specify={manifest['specify_root']}")
        if manifest.get("force_root_decompose") is not None:
            parts.append(f"force_root={manifest['force_root_decompose']}")
        if "max_children" in manifest:
            parts.append(f"max_ch={manifest['max_children']}")
        if "max_slices" in manifest:
            parts.append(f"max_sl={manifest['max_slices']}")
        if manifest.get("no_thinking") is True:
            parts.append("no_thinking")
        if manifest.get("request_limit") is not None:
            parts.append(f"req_lim={manifest['request_limit']}")
    else:
        if "passes" in manifest:
            parts.append(f"passes={manifest['passes']}")
        if manifest.get("with_reviewer"):
            parts.append("reviewer")
        if manifest.get("baseline"):
            parts.append(f"evolve({manifest['baseline']})")
    return ", ".join(parts) if parts else "-"


def build_experiment_ledger(evals_dir: Path, *, repo_root: Path | None = None) -> list[IterationLedgerRow]:
    """Build a chronological list of ``IterationLedgerRow`` records for all ``iter-*`` archives."""
    root = (repo_root or evals_dir.resolve().parent).resolve()
    commits = _git_commits(root)
    rows: list[IterationLedgerRow] = []

    for it_dir in sorted(evals_dir.glob("iter-*")):
        if not it_dir.is_dir():
            continue
        manifest_path = it_dir / "manifest.json"
        scores_path = it_dir / "scores.json"
        report_path = it_dir / "report.json"
        traces_dir = it_dir / "traces"

        manifest: dict[str, Any] = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else {}
        scores: dict[str, Any] = json.loads(scores_path.read_text(encoding="utf-8")) if scores_path.is_file() else {}
        report: dict[str, Any] = json.loads(report_path.read_text(encoding="utf-8")) if report_path.is_file() else {}

        ts = float(manifest.get("created_at") or it_dir.stat().st_mtime)
        ts_iso = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

        if manifest.get("git_commit"):
            commit_short = str(manifest["git_commit"])[:7]
            subject = str(manifest.get("git_subject") or "")
            dirty: bool | None = bool(manifest.get("git_dirty")) if "git_dirty" in manifest else None
        else:
            commit_short, subject = _match_commit(ts, commits)
            dirty = None

        overall = report.get("overall") or {}
        decide_retries = overall.get("decide_retries")
        edit_errors = overall.get("edit_errors")

        if scores and "tasks" in scores:
            mode = str(manifest.get("mode") or scores.get("mode") or "work")
            tasks = [
                TaskLedgerRow(
                    task_id=str(t["task_id"]),
                    passed=bool(t["passed"]),
                    outcome=str(t.get("enactment_outcome") or ""),
                    passes=int(t.get("passes") or 0),
                    tokens_in=int(t.get("tokens_in") or 0),
                    tokens_out=int(t.get("tokens_out") or 0),
                )
                for t in scores["tasks"]
            ]
            rows.append(
                IterationLedgerRow(
                    iteration=it_dir.name,
                    timestamp_iso=ts_iso,
                    git_commit=commit_short,
                    git_dirty=dirty,
                    git_subject=subject,
                    mode=mode,
                    flags=_format_flags(manifest),
                    passed=int(scores["passed"]),
                    total=int(scores["total"]),
                    pass_rate=float(scores["pass_rate"]),
                    avg_tokens_in=float(scores["avg_tokens_in"]) if scores.get("avg_tokens_in") is not None else None,
                    avg_tokens_out=float(scores["avg_tokens_out"]) if scores.get("avg_tokens_out") is not None else None,
                    decide_retries=int(decide_retries) if decide_retries is not None else None,
                    edit_errors=int(edit_errors) if edit_errors is not None else None,
                    status="complete",
                    tasks=tasks,
                )
            )
        else:
            partial_mode, partial_tasks = _summarize_partial_traces(traces_dir) if traces_dir.is_dir() else ("work", [])
            avg_in = sum(t.tokens_in for t in partial_tasks) / len(partial_tasks) if partial_tasks else None
            avg_out = sum(t.tokens_out for t in partial_tasks) / len(partial_tasks) if partial_tasks else None
            rows.append(
                IterationLedgerRow(
                    iteration=it_dir.name,
                    timestamp_iso=ts_iso,
                    git_commit=commit_short,
                    git_dirty=dirty,
                    git_subject=subject,
                    mode=str(manifest.get("mode") or partial_mode),
                    flags=_format_flags(manifest),
                    passed=None,
                    total=len(partial_tasks),
                    pass_rate=None,
                    avg_tokens_in=avg_in,
                    avg_tokens_out=avg_out,
                    decide_retries=None,
                    edit_errors=None,
                    status="partial",
                    tasks=partial_tasks,
                )
            )
    return rows


def format_ledger_markdown(rows: list[IterationLedgerRow]) -> str:
    """Render an experiment ledger as a GitHub-flavored Markdown report."""
    lines = [
        "# Kindling Experiment Ledger",
        "",
        "| Iter | Timestamp | Commit | Mode | Flags | Pass | Avg In | Avg Out | Commit Subject |",
        "|---|---|---|---|---|---:|---:|---:|---|",
    ]
    for r in rows:
        dirty_mark = "*" if r.git_dirty else ""
        pass_col = f"{r.passed}/{r.total}" if r.passed is not None else f"partial ({r.total})"
        avg_in = f"{r.avg_tokens_in:,.0f}" if r.avg_tokens_in is not None else "-"
        avg_out = f"{r.avg_tokens_out:,.0f}" if r.avg_tokens_out is not None else "-"
        subj = r.git_subject.replace("|", "\\|")[:72]
        lines.append(
            f"| `{r.iteration}` | {r.timestamp_iso} | `{r.git_commit}{dirty_mark}` | {r.mode} | {r.flags} | {pass_col} | {avg_in} | {avg_out} | {subj} |"
        )
    lines.append("")
    lines.append("## Per-Task Breakdown")
    lines.append("")
    lines.append("| Iter | Task | Status | Outcome | Passes/Slices | Tokens In | Tokens Out |")
    lines.append("|---|---|---|---|---:|---:|---:|")
    for r in rows:
        for t in r.tasks:
            st = "PASS" if t.passed is True else ("FAIL" if t.passed is False else "partial")
            lines.append(
                f"| `{r.iteration}` | `{t.task_id}` | {st} | {t.outcome} | {t.passes} | {t.tokens_in:,} | {t.tokens_out:,} |"
            )
    lines.append("")
    return "\n".join(lines)


def format_ledger_csv(rows: list[IterationLedgerRow]) -> str:
    """Render per-task rows joined with iteration metadata as CSV for plotting/analysis."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "iteration",
            "timestamp_utc",
            "git_commit",
            "git_dirty",
            "mode",
            "flags",
            "status",
            "iter_passed",
            "iter_total",
            "task_id",
            "task_passed",
            "task_outcome",
            "task_passes",
            "task_tokens_in",
            "task_tokens_out",
            "git_subject",
        ]
    )
    for r in rows:
        for t in r.tasks:
            writer.writerow(
                [
                    r.iteration,
                    r.timestamp_iso,
                    r.git_commit,
                    "" if r.git_dirty is None else str(r.git_dirty),
                    r.mode,
                    r.flags,
                    r.status,
                    "" if r.passed is None else r.passed,
                    r.total,
                    t.task_id,
                    "" if t.passed is None else str(t.passed),
                    t.outcome,
                    t.passes,
                    t.tokens_in,
                    t.tokens_out,
                    r.git_subject,
                ]
            )
    return buf.getvalue()


def ledger_as_json(rows: list[IterationLedgerRow]) -> str:
    return json.dumps([asdict(r) for r in rows], indent=2)
