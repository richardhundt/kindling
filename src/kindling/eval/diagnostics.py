"""Tier 0 deterministic trace diagnostics over ``work.log`` and ``work.trajectories``.

Joins durable host log outcomes (including ``Work/reviewer`` ``Return`` and ``Drop``
rejections) with uncompressed AG-UI trajectory events to surface:

- Workflow & review convergence: ``pass1_take_rate``, ``convergence_rate``,
  ``check_passed_but_returned``, and every ``RejectedReview(fix, patch, prior_fix)``.
- Mechanical harness friction: ``edit_errors``, ``sandbox_denials`` (with requested
  paths), ``command_loops``, ``decide_retries``, ``limit_hits``, and ``parked_turns``.
- Resource usage & provenance: rolled-up ``harness_hash``, token/request/tool-call
  totals, and duration per enactment and per harness version.
- Meta-Harness archive export (``export_archive``): writes uncompressed
  ``traces/<task_id>.jsonl``, ``diagnostics.json``, ``reviews.json``, ``scores.json``,
  and ``manifest.json`` for human or coding-agent inspection.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from tinderbox.actors import HARNESS, REFUSED, USAGE
from tinderbox.host import FORM, PARKED, PROTOCOL_FORM, SENT, TURN_FORM
from tinderbox.log import SqliteLog
from tinderbox.trajectory import Run, SqliteTrajectories

from kindling.workspace import parse_pass_id

USAGE_FIELDS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "requests", "tool_calls")

_SANDBOX_PATTERNS = (
    "is outside the workspace",
    "is git's own",
    "this turn has no container",
    "permission denied",
    "permissiondeniederror",
    "outside workspace",
)
_EDIT_ERROR_PATTERNS = (
    "is no file of the workspace",
    "is a directory of the workspace",
    "target not found",
    "no edits were applied",
    "failed to edit",
    "patch failed",
)
_EXIT_CODE_RE = re.compile(r"(?:exit(?:ed with)?\s+code|status)\s*[:=]?\s*([1-9]\d*)", re.IGNORECASE)


def _empty_usage() -> dict[str, int]:
    return {name: 0 for name in USAGE_FIELDS}


@dataclass
class RejectedReview:
    """One ``Return`` or ``Drop`` rejection recorded in ``work.log``."""

    task_id: str
    pass_id: str
    pass_number: int
    role: str
    kind: str  # "Return" | "Drop"
    check_passed: bool | None
    fix_or_reason: str
    patch_summary: str = ""
    prior_fix: str = ""
    commit: str = ""


@dataclass
class FrictionSummary:
    """Deterministic operational friction counts extracted from trajectories and log."""

    tool_errors: int = 0
    edit_errors: int = 0
    sandbox_denials: int = 0
    sandbox_paths: list[str] = field(default_factory=list)
    command_loops: int = 0
    decide_retries: int = 0
    limit_hits: int = 0
    parked_turns: int = 0
    refused_messages: int = 0

    def add(self, other: FrictionSummary) -> None:
        self.tool_errors += other.tool_errors
        self.edit_errors += other.edit_errors
        self.sandbox_denials += other.sandbox_denials
        self.sandbox_paths.extend(other.sandbox_paths)
        self.command_loops += other.command_loops
        self.decide_retries += other.decide_retries
        self.limit_hits += other.limit_hits
        self.parked_turns += other.parked_turns
        self.refused_messages += other.refused_messages


@dataclass
class EnactmentReport:
    """Aggregated diagnostics for one task (joining all of its passes)."""

    task_id: str
    protocol: str
    outcome: str  # "done" | "dropped" | "exhausted" | "parked" | "in_progress"
    passes: int
    pass1_taken: bool
    final_check_passed: bool | None
    harness_hashes: list[str] = field(default_factory=list)
    usage: dict[str, int] = field(default_factory=_empty_usage)
    duration_s: float = 0.0
    rejected_reviews: list[RejectedReview] = field(default_factory=list)
    friction: FrictionSummary = field(default_factory=FrictionSummary)


@dataclass
class HarnessSummary:
    """Rollup metrics across enactments for one ``harness_hash`` (or ``"overall"``)."""

    harness_hash: str
    enactments: int
    done_count: int
    dropped_count: int
    exhausted_count: int
    in_progress_count: int
    parked_enactments: int
    pass1_take_rate: float
    convergence_rate: float | None
    rejected_review_count: int
    check_passed_but_returned: int
    avg_passes: float
    avg_tokens_in: float
    avg_tokens_out: float
    avg_duration_s: float
    friction: FrictionSummary
    top_sandbox_paths: list[tuple[str, int]] = field(default_factory=list)


@dataclass
class DiagnosticReport:
    """Complete Tier 0 diagnostic report over a deployment's log and trajectories."""

    overall: HarnessSummary
    by_harness: dict[str, HarnessSummary]
    enactments: list[EnactmentReport]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _task_of_keys(protocol_name: str, keys: Mapping[str, Any]) -> tuple[str, str | None, int | None] | None:
    """Resolve ``(task_id, pass_id, pass_number)`` from enactment keys."""
    if protocol_name == "Work" and isinstance(keys.get("passId"), str):
        pass_id = keys["passId"]
        try:
            task_id, pass_number = parse_pass_id(pass_id)
            return task_id, pass_id, pass_number
        except ValueError:
            return pass_id, pass_id, 1
    if (protocol_name == "Slice" or "sliceId" in keys) and isinstance(keys.get("sliceId"), str):
        sid = keys["sliceId"]
        task_id = sid.split(".s0", 1)[0] if ".s0" in sid else sid
        return task_id, sid, 1
    for key in ("taskId", "batchId", "planId", "returnId", "ticketId"):
        if isinstance(keys.get(key), str):
            return keys[key], None, None
    if keys:
        return json.dumps(dict(keys), sort_keys=True), None, None
    return None


def _is_sandbox_denial(text: str) -> bool:
    lower = text.lower()
    return any(marker in lower for marker in _SANDBOX_PATTERNS)


def _is_edit_error(tool_name: str, text: str) -> bool:
    lower = text.lower()
    if any(marker in lower for marker in _EDIT_ERROR_PATTERNS):
        return True
    if ("write" in tool_name or "edit" in tool_name) and ("error" in lower or "refused" in lower):
        return True
    return False


def _is_tool_error(tool_name: str, text: str) -> bool:
    if _is_sandbox_denial(text) or _is_edit_error(tool_name, text):
        return True
    stripped = text.strip()
    lower = stripped.lower()
    if lower.startswith(("error:", "toolerror:", "refused:", "traceback (most recent call last)")):
        return True
    if _EXIT_CODE_RE.search(stripped):
        return True
    return False


def _extract_target_path(tool_name: str, raw_args: str) -> str:
    try:
        parsed = json.loads(raw_args) if raw_args else {}
    except ValueError:
        return raw_args[:120]
    if isinstance(parsed, Mapping):
        for key in ("path", "file", "command"):
            if isinstance(parsed.get(key), str) and parsed[key].strip():
                return f"{tool_name}:{parsed[key].strip()[:120]}"
    return tool_name


def _analyze_run(run: Run) -> tuple[str | None, dict[str, int], float, FrictionSummary]:
    """Extract ``(harness_hash, usage, duration_s, friction)`` from one trajectory ``Run``."""
    friction = FrictionSummary()
    usage = _empty_usage()
    harness_hash: str | None = None

    outcome = run.outcome or {}
    if isinstance(outcome.get("harness_hash"), str):
        harness_hash = outcome["harness_hash"]
    if isinstance(outcome.get("usage"), Mapping):
        for field_name in USAGE_FIELDS:
            val = outcome["usage"].get(field_name)
            if isinstance(val, int) and not isinstance(val, bool):
                usage[field_name] = val
    if outcome.get("error") == "UsageLimitExceeded":
        friction.limit_hits += 1
    if "refused" in outcome:
        friction.refused_messages += 1

    # Track tool calls by toolCallId so tool results can be paired with tool name & args.
    calls: dict[str, tuple[str, str]] = {}
    failed_signatures: Counter[tuple[str, str]] = Counter()
    saw_outcome_usage = isinstance(outcome.get("usage"), Mapping)
    in_work_step = False
    last_work_activity: str | None = None
    counted_limit = friction.limit_hits > 0

    for stored in run.events:
        ev = stored.event
        kind = ev.get("type")
        if kind == "STEP_STARTED" and ev.get("stepName") in ("work", "implement"):
            in_work_step = True
            last_work_activity = None
        elif kind == "STEP_FINISHED" and ev.get("stepName") in ("work", "implement"):
            if in_work_step and last_work_activity == "tool_result" and not counted_limit:
                friction.limit_hits += 1
                counted_limit = True
            in_work_step = False
        elif kind == "TEXT_MESSAGE_START" and in_work_step and ev.get("role") == "assistant":
            last_work_activity = "assistant_text"
        elif kind == "CUSTOM":
            name = ev.get("name")
            value = ev.get("value")
            if name == REFUSED:
                friction.decide_retries += 1
            elif name == HARNESS and isinstance(value, Mapping) and isinstance(value.get("harness_hash"), str):
                harness_hash = harness_hash or value["harness_hash"]
            elif name == USAGE and not saw_outcome_usage and isinstance(value, Mapping):
                for field_name in USAGE_FIELDS:
                    val = value.get(field_name)
                    if isinstance(val, int) and not isinstance(val, bool):
                        usage[field_name] += val
        elif kind == "TOOL_CALL_START":
            cid = ev.get("toolCallId")
            tname = ev.get("toolCallName")
            if isinstance(cid, str) and isinstance(tname, str):
                calls[cid] = (tname, "")
        elif kind == "TOOL_CALL_ARGS":
            cid = ev.get("toolCallId")
            delta = ev.get("delta")
            if isinstance(cid, str) and cid in calls and isinstance(delta, str):
                tname, prev = calls[cid]
                calls[cid] = (tname, prev + delta)
        elif kind == "TOOL_CALL_RESULT":
            if in_work_step:
                last_work_activity = "tool_result"
            cid = ev.get("toolCallId")
            content = ev.get("content")
            if not isinstance(content, str):
                continue
            tname, raw_args = calls.get(cid, ("unknown", "")) if isinstance(cid, str) else ("unknown", "")
            sandbox = _is_sandbox_denial(content)
            edit_err = _is_edit_error(tname, content)
            tool_err = _is_tool_error(tname, content)
            if sandbox:
                friction.sandbox_denials += 1
                friction.sandbox_paths.append(_extract_target_path(tname, raw_args))
            if edit_err:
                friction.edit_errors += 1
            if tool_err:
                friction.tool_errors += 1
                sig = (tname, raw_args.strip())
                failed_signatures[sig] += 1
                if failed_signatures[sig] == 2:
                    friction.command_loops += 1

    duration_s = max(0.0, (run.ended - run.began)) if run.ended is not None else 0.0
    return harness_hash, usage, duration_s, friction


def _summarize_group(label: str, items: list[EnactmentReport]) -> HarnessSummary:
    total = len(items)
    done_count = sum(1 for r in items if r.outcome == "done")
    dropped_count = sum(1 for r in items if r.outcome == "dropped")
    exhausted_count = sum(1 for r in items if r.outcome == "exhausted")
    in_progress_count = sum(1 for r in items if r.outcome == "in_progress")
    parked_enactments = sum(1 for r in items if r.outcome == "parked" or r.friction.parked_turns > 0)

    pass1_take_rate = (sum(1 for r in items if r.pass1_taken) / total) if total else 0.0
    returned_enactments = [r for r in items if any(rev.kind == "Return" for rev in r.rejected_reviews)]
    convergence_rate = (
        sum(1 for r in returned_enactments if r.outcome == "done") / len(returned_enactments)
        if returned_enactments
        else None
    )
    all_reviews = [rev for r in items for rev in r.rejected_reviews]
    check_passed_but_returned = sum(1 for rev in all_reviews if rev.kind == "Return" and rev.check_passed is True)

    agg_friction = FrictionSummary()
    for r in items:
        agg_friction.add(r.friction)
    top_paths = Counter(agg_friction.sandbox_paths).most_common(10)

    return HarnessSummary(
        harness_hash=label,
        enactments=total,
        done_count=done_count,
        dropped_count=dropped_count,
        exhausted_count=exhausted_count,
        in_progress_count=in_progress_count,
        parked_enactments=parked_enactments,
        pass1_take_rate=round(pass1_take_rate, 4),
        convergence_rate=None if convergence_rate is None else round(convergence_rate, 4),
        rejected_review_count=len(all_reviews),
        check_passed_but_returned=check_passed_but_returned,
        avg_passes=round(sum(r.passes for r in items) / total, 2) if total else 0.0,
        avg_tokens_in=round(sum(r.usage["input_tokens"] for r in items) / total, 1) if total else 0.0,
        avg_tokens_out=round(sum(r.usage["output_tokens"] for r in items) / total, 1) if total else 0.0,
        avg_duration_s=round(sum(r.duration_s for r in items) / total, 3) if total else 0.0,
        friction=agg_friction,
        top_sandbox_paths=top_paths,
    )


def _read_all_runs(trajectories: SqliteTrajectories | None) -> list[Run]:
    """Load every recorded ``Run`` (with its events) from ``trajectories``."""
    if trajectories is None:
        return []
    # Read all events across the store and group by turn so we use only public Trajectories methods.
    seen_turns: dict[str, Any] = {}
    cursor = 0
    while True:
        batch = trajectories.read(cursor, 500)
        if not batch:
            break
        for stored in batch:
            seen_turns.setdefault(stored.turn.thread, stored.turn)
        cursor = batch[-1].place + 1
    runs: list[Run] = []
    for turn in seen_turns.values():
        runs.extend(trajectories.runs(turn))
    return runs


def analyze_stores(log: SqliteLog, trajectories: SqliteTrajectories | None = None) -> DiagnosticReport:
    """Compute a complete Tier 0 ``DiagnosticReport`` from an open ``SqliteLog`` and optional ``SqliteTrajectories``."""
    # Map protocol content hash -> human protocol name from host.protocol/1 entries.
    protocol_names: dict[str, str] = {}
    entries: list[dict[str, Any]] = []
    cursor = 0
    while True:
        batch = log.read(cursor, 500)
        if not batch:
            break
        for kept in batch:
            val = kept.value
            if isinstance(val, Mapping):
                entries.append(dict(val))
                if val.get("form") == PROTOCOL_FORM:
                    proto_hash = val.get("protocol")
                    body = val.get("body")
                    if isinstance(proto_hash, str) and isinstance(body, Mapping) and isinstance(body.get("name"), str):
                        protocol_names[proto_hash] = body["name"]
        cursor = batch[-1].offset + 1

    # Track per-pass metadata and per-task state.
    pass_meta: dict[str, dict[str, Any]] = {}
    tasks: dict[str, EnactmentReport] = {}

    def _ensure_task(task_id: str, proto_name: str) -> EnactmentReport:
        if task_id not in tasks:
            tasks[task_id] = EnactmentReport(
                task_id=task_id,
                protocol=proto_name,
                outcome="in_progress",
                passes=0,
                pass1_taken=False,
                final_check_passed=None,
            )
        return tasks[task_id]

    for entry in entries:
        form = entry.get("form")
        kind = entry.get("kind")
        if form == TURN_FORM and kind == PARKED:
            proto_hash = str(entry.get("protocol", ""))
            proto_name = protocol_names.get(proto_hash, "Work")
            resolved = _task_of_keys(proto_name, entry.get("keys") or {})
            if resolved is not None:
                task_id, _, _ = resolved
                rep = _ensure_task(task_id, proto_name)
                rep.friction.parked_turns += 1
                if rep.outcome == "in_progress":
                    rep.outcome = "parked"
            continue
        if form != FORM or kind != SENT:
            continue

        msg = entry.get("message")
        if not isinstance(msg, Mapping):
            continue
        proto_hash = str(msg.get("protocol", ""))
        proto_name = protocol_names.get(proto_hash, "Work" if "passId" in (msg.get("keys") or {}) else proto_hash)
        keys = msg.get("keys") or {}
        resolved = _task_of_keys(proto_name, keys)
        if resolved is None:
            continue
        task_id, pass_id, pass_num = resolved
        rep = _ensure_task(task_id, proto_name)
        msg_name = str(msg.get("message", ""))
        values = {**(msg.get("keys") or {}), **(msg.get("in") or {}), **(msg.get("out") or {})}

        if pass_id is not None and pass_num is not None:
            rep.passes = max(rep.passes, pass_num)
            pinfo = pass_meta.setdefault(pass_id, {"pass_number": pass_num})
            if msg_name == "Assign":
                if isinstance(values.get("priorFix"), str):
                    pinfo["prior_fix"] = values["priorFix"]
            elif msg_name == "Patch":
                if isinstance(values.get("patch"), str):
                    pinfo["patch"] = values["patch"]
            elif msg_name == "Sealed":
                check_val = values.get("check")
                check_passed: bool | None = None
                if isinstance(check_val, bool):
                    check_passed = check_val
                elif isinstance(check_val, str):
                    lower = check_val.strip().lower()
                    if lower.startswith("pass") or lower == "ok" or lower == "true":
                        check_passed = True
                    elif lower.startswith("fail") or lower == "false":
                        check_passed = False
                pinfo["check_passed"] = check_passed
                rep.final_check_passed = check_passed
                if isinstance(values.get("commit"), str):
                    pinfo["commit"] = values["commit"]
            elif msg_name == "Take":
                if pass_num == 1:
                    rep.pass1_taken = True
                rep.outcome = "done"
            elif msg_name in ("Merged", "ChildDone"):
                rep.outcome = "done"
            elif msg_name == "Return":
                fix = str(values.get("fix", ""))
                rep.rejected_reviews.append(
                    RejectedReview(
                        task_id=task_id,
                        pass_id=pass_id,
                        pass_number=pass_num,
                        role=str(entry.get("role", "reviewer")),
                        kind="Return",
                        check_passed=pinfo.get("check_passed"),
                        fix_or_reason=fix,
                        patch_summary=str(pinfo.get("patch", "")),
                        prior_fix=str(pinfo.get("prior_fix", "")),
                        commit=str(pinfo.get("commit", "")),
                    )
                )
            elif msg_name in ("Returned", "Checkpointed"):
                if values.get("outcome") in ("exhausted", "not_done"):
                    rep.outcome = "exhausted"
            elif msg_name == "Unavailable":
                rep.outcome = "dropped"
            elif msg_name == "Drop":
                why = str(values.get("dropReason", values.get("why", "")))
                rep.rejected_reviews.append(
                    RejectedReview(
                        task_id=task_id,
                        pass_id=pass_id,
                        pass_number=pass_num,
                        role=str(entry.get("role", "reviewer")),
                        kind="Drop",
                        check_passed=pinfo.get("check_passed"),
                        fix_or_reason=why,
                        patch_summary=str(pinfo.get("patch", "")),
                        prior_fix=str(pinfo.get("prior_fix", "")),
                        commit=str(pinfo.get("commit", "")),
                    )
                )
                rep.outcome = "dropped"
            elif msg_name == "Dropped":
                rep.outcome = "dropped"
            elif msg_name in ("SliceDone", "SliceSealed"):
                if not values.get("parentId"):
                    rep.outcome = "done" if values.get("outcome") == "sealed" else "exhausted"
            elif msg_name in ("SliceFailed", "DecomposeFailed"):
                if not values.get("parentId"):
                    rep.outcome = "dropped"
            elif msg_name == "SliceRepaired":
                if not values.get("parentId") and values.get("outcome") == "failed":
                    rep.outcome = "exhausted"

    # Join trajectory runs onto tasks.
    for run in _read_all_runs(trajectories):
        proto_name = protocol_names.get(run.turn.protocol, "Work" if "passId" in run.turn.keys else run.turn.protocol)
        resolved = _task_of_keys(proto_name, run.turn.keys)
        if resolved is None:
            continue
        task_id, _, pass_num = resolved
        rep = _ensure_task(task_id, proto_name)
        if pass_num is not None:
            rep.passes = max(rep.passes, pass_num)
        harness_hash, usage, duration_s, friction = _analyze_run(run)
        if harness_hash and harness_hash not in rep.harness_hashes:
            rep.harness_hashes.append(harness_hash)
        for field_name in USAGE_FIELDS:
            rep.usage[field_name] += usage[field_name]
        rep.duration_s = round(rep.duration_s + duration_s, 3)
        rep.friction.add(friction)

    return summarize_enactments(list(tasks.values()))


def summarize_enactments(enactments: Sequence[EnactmentReport]) -> DiagnosticReport:
    """Build a ``DiagnosticReport`` from a collection of per-task ``EnactmentReport``s."""
    enactment_list = sorted(enactments, key=lambda r: r.task_id)
    overall = _summarize_group("overall", enactment_list)
    grouped: dict[str, list[EnactmentReport]] = {}
    for rep in enactment_list:
        key = rep.harness_hashes[0] if len(rep.harness_hashes) == 1 else ("mixed" if len(rep.harness_hashes) > 1 else "untracked")
        grouped.setdefault(key, []).append(rep)
    by_harness = {key: _summarize_group(key, group) for key, group in sorted(grouped.items())}
    return DiagnosticReport(overall=overall, by_harness=by_harness, enactments=enactment_list)


def analyze_deployment(
    data_dir: str | Path,
    *,
    log_file: str = "work.log",
    trajectories_file: str = "work.trajectories",
) -> DiagnosticReport:
    """Open ``work.log`` and ``work.trajectories`` under ``data_dir`` and return a ``DiagnosticReport``."""
    root = Path(data_dir)
    log_path = root / log_file
    traj_path = root / trajectories_file
    with SqliteLog.open(log_path) as log:
        if traj_path.exists():
            with SqliteTrajectories.open(traj_path) as traj:
                return analyze_stores(log, traj)
        return analyze_stores(log, None)


def write_task_traces(
    traces_dir: str | Path,
    log: SqliteLog,
    trajectories: SqliteTrajectories | None,
) -> None:
    """Write ``<traces_dir>/<task_id>.jsonl`` combining raw log entries and AG-UI trajectory events."""
    out_traces = Path(traces_dir)
    out_traces.mkdir(parents=True, exist_ok=True)

    protocol_names: dict[str, str] = {}
    per_task: dict[str, list[dict[str, Any]]] = {}

    cursor = 0
    while True:
        batch = log.read(cursor, 500)
        if not batch:
            break
        for kept in batch:
            val = kept.value
            if not isinstance(val, Mapping):
                continue
            if val.get("form") == PROTOCOL_FORM:
                proto_hash = val.get("protocol")
                body = val.get("body")
                if isinstance(proto_hash, str) and isinstance(body, Mapping) and isinstance(body.get("name"), str):
                    protocol_names[proto_hash] = body["name"]
                continue
            msg = val.get("message") if isinstance(val.get("message"), Mapping) else None
            keys = (msg.get("keys") if msg is not None else val.get("keys")) or {}
            proto_hash = str((msg.get("protocol") if msg is not None else val.get("protocol")) or "")
            proto_name = protocol_names.get(proto_hash, "Work" if "passId" in keys else proto_hash)
            resolved = _task_of_keys(proto_name, keys)
            if resolved is not None:
                task_id, _, _ = resolved
                per_task.setdefault(task_id, []).append({"source": "log", "offset": kept.offset, "entry": dict(val)})
        cursor = batch[-1].offset + 1

    for run in _read_all_runs(trajectories):
        proto_name = protocol_names.get(run.turn.protocol, "Work" if "passId" in run.turn.keys else run.turn.protocol)
        resolved = _task_of_keys(proto_name, run.turn.keys)
        if resolved is None:
            continue
        task_id, _, _ = resolved
        bucket = per_task.setdefault(task_id, [])
        for stored in run.events:
            bucket.append(
                {
                    "source": "trajectory",
                    "place": stored.place,
                    "run": run.run,
                    "role": run.turn.role,
                    "keys": dict(run.turn.keys),
                    "event": dict(stored.event),
                }
            )

    for task_id, lines in sorted(per_task.items()):
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", task_id)
        text = "\n".join(json.dumps(line, ensure_ascii=False) for line in lines) + ("\n" if lines else "")
        (out_traces / f"{safe}.jsonl").write_text(text, encoding="utf-8")


def export_archive(
    target_dir: str | Path,
    *,
    log: SqliteLog | None,
    trajectories: SqliteTrajectories | None,
    report: DiagnosticReport,
    scores: Mapping[str, Any] | None = None,
    manifest: Mapping[str, Any] | None = None,
    harness_patch: str | None = None,
) -> Path:
    """Export an uncompressed Meta-Harness iteration archive to ``target_dir``.

    Writes:
        - ``manifest.json``
        - ``scores.json``
        - ``diagnostics.json``
        - ``reviews.json``
        - ``harness.patch`` (when supplied)
        - ``traces/<task_id>.jsonl`` (all log entries and raw AG-UI events per task, when ``log`` is provided)
    """
    out = Path(target_dir)
    traces_dir = out / "traces"
    traces_dir.mkdir(parents=True, exist_ok=True)

    (out / "manifest.json").write_text(json.dumps(dict(manifest or {}), indent=2, sort_keys=True), encoding="utf-8")
    (out / "scores.json").write_text(json.dumps(dict(scores or {}), indent=2, sort_keys=True), encoding="utf-8")
    (out / "diagnostics.json").write_text(json.dumps(report.to_dict(), indent=2, sort_keys=True), encoding="utf-8")

    reviews = [asdict(rev) for rep in report.enactments for rev in rep.rejected_reviews]
    (out / "reviews.json").write_text(json.dumps(reviews, indent=2, sort_keys=True), encoding="utf-8")
    if harness_patch is not None:
        (out / "harness.patch").write_text(harness_patch, encoding="utf-8")

    if log is not None:
        write_task_traces(traces_dir, log, trajectories)

    return out


def format_report(report: DiagnosticReport) -> str:
    """Render a concise terminal summary of ``report``."""
    s = report.overall
    conv = "n/a" if s.convergence_rate is None else f"{s.convergence_rate * 100:.0f}%"
    lines = [
        f"Enactments: {s.enactments}  (done={s.done_count}, dropped={s.dropped_count}, exhausted={s.exhausted_count}, parked={s.parked_enactments}, in_progress={s.in_progress_count})",
        f"Reviews:    pass1_take={s.pass1_take_rate * 100:.0f}%  rejected={s.rejected_review_count}  check_passed_but_returned={s.check_passed_but_returned}  convergence={conv}",
        f"Efficiency: avg_passes={s.avg_passes:.2f}  avg_tokens_in={s.avg_tokens_in:.0f}  avg_tokens_out={s.avg_tokens_out:.0f}  avg_duration={s.avg_duration_s:.1f}s",
        (
            f"Friction:   tool_errors={s.friction.tool_errors}  edit_errors={s.friction.edit_errors}  "
            f"sandbox_denials={s.friction.sandbox_denials}  loops={s.friction.command_loops}  "
            f"decide_retries={s.friction.decide_retries}  limit_hits={s.friction.limit_hits}"
        ),
    ]
    if s.top_sandbox_paths:
        formatted = ", ".join(f"{path} ({count})" for path, count in s.top_sandbox_paths[:5])
        lines.append(f"Top sandbox paths: {formatted}")
    if len(report.by_harness) > 1 or (len(report.by_harness) == 1 and "untracked" not in report.by_harness):
        lines.append("By harness_hash:")
        for key, group in report.by_harness.items():
            short = key[:19] + "…" if len(key) > 20 else key
            lines.append(
                f"  {short:22s} n={group.enactments:<3d} done={group.done_count:<3d} "
                f"pass1={group.pass1_take_rate * 100:3.0f}% tok_in={group.avg_tokens_in:7.0f} "
                f"err={group.friction.tool_errors} sandbox={group.friction.sandbox_denials}"
            )
    return "\n".join(lines)
