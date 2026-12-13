"""Tier 1 offline harness evaluation runner over frozen multi-repo benchmark tasks.

Each ``BenchmarkTask`` in ``evals/corpus.yml`` pins a real git repository's
``base_commit`` and ``fix_commit`` along with hidden grading ``test_files`` and
a targeted ``test_cmd``. For every task, the runner:

1. Clones ``repo`` into an isolated temporary repository on branch ``eval`` at
   ``base_commit`` (leaving the real checkout untouched).
2. Grades candidate commits by copying hidden ``test_files`` from ``fix_commit``
   into an isolated grading checkout and running ``test_cmd`` deterministically.
3. Supports both fast task verification (``verify_task``: confirms ``base_commit``
   fails and ``fix_commit`` passes) and full isolated Kindling deployment runs
   (``run_eval``) that write Meta-Harness archives under ``evals/iter-NNN/``.
"""

from __future__ import annotations

import asyncio
import json
import os
try:
    import resource
except ImportError:  # pragma: no cover - non-POSIX
    resource = None  # type: ignore[assignment]
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

import yaml
from charter.engine import Engine
from firebox import Entry, Kernel, plugins
from pydantic import BaseModel, ConfigDict, Field

from tinderbox.knowledge import Ontology, Ref
from tinderbox.log import Log, SqliteLog
from tinderbox.runtime import AgentEvent, Runtime
from tinderbox.service import KnowledgeService
from tinderbox.trajectory import SqliteTrajectories

from kindling.makeup import NoSuchDocument, find_makeup_file, sync_makeup_to_knowledge
from kindling.workshop import pass_id as make_pass_id

from kindling.eval.diagnostics import (
    DiagnosticReport,
    EnactmentReport,
    analyze_stores,
    export_archive,
    format_report,
    summarize_enactments,
    write_task_traces,
)


class BenchmarkTask(BaseModel):
    """One frozen coding task in ``evals/corpus.yml``."""

    model_config = ConfigDict(extra="forbid")

    id: str
    split: Literal["train", "held_out"]
    difficulty: Literal["easy", "medium", "hard"] = "medium"
    repo: str
    base_commit: str
    fix_commit: str = ""
    title: str
    brief: str
    test_files: list[str] = Field(default_factory=list)
    test_patch: str | None = None
    gold_patch: str | None = None
    test_cmd: str
    image: str | None = None
    version: str | None = None
    created_at: str | None = None
    repo_check: str | None = None
    fast_check: str | None = None
    scoped_check: str | None = None


class Corpus(BaseModel):
    """Validated benchmark corpus file."""

    model_config = ConfigDict(extra="forbid")

    tasks: list[BenchmarkTask]


@dataclass(frozen=True)
class GradeResult:
    """Deterministic grading outcome for a single workspace revision."""

    passed: bool
    returncode: int
    duration_s: float
    stdout: str
    stderr: str


@dataclass(frozen=True)
class VerifyResult:
    """Sanity check proving a corpus task fails at ``base_commit`` and passes at ``fix_commit``."""

    task_id: str
    base_failed: bool
    fix_passed: bool
    base_grade: GradeResult
    fix_grade: GradeResult

    @property
    def valid(self) -> bool:
        return self.base_failed and self.fix_passed


@dataclass
class TaskEvalResult:
    """Combined grading and workflow outcome for one evaluated benchmark task."""

    task_id: str
    split: str
    passed: bool
    returncode: int
    grade_duration_s: float
    enactment_outcome: str
    passes: int
    harness_hashes: list[str] = field(default_factory=list)
    tokens_in: int = 0
    tokens_out: int = 0
    commit: str = ""
    stderr_tail: str = ""


@dataclass
class EvalRunResult:
    """Summary of a full Tier 1 evaluation iteration."""

    iteration_dir: Path
    split: str
    total: int
    passed: int
    pass_rate: float
    tasks: list[TaskEvalResult]
    report: DiagnosticReport


def load_corpus(
    corpus_path: str | Path,
    *,
    split: Literal["train", "held_out", "all"] = "all",
    task_ids: Sequence[str] | None = None,
) -> list[BenchmarkTask]:
    """Load and filter benchmark tasks from ``corpus_path``."""
    path = Path(corpus_path)
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    corpus = Corpus.model_validate(raw)
    tasks = corpus.tasks
    if split != "all":
        tasks = [t for t in tasks if t.split == split]
    if task_ids is not None:
        wanted = set(task_ids)
        tasks = [t for t in tasks if t.id in wanted]
        missing = sorted(wanted - {t.id for t in tasks})
        if missing:
            raise ValueError(f"unknown task id(s) in {path}: {', '.join(missing)}")
    return tasks


def resolve_repo(task: BenchmarkTask, root: Path) -> Path:
    """Resolve ``task.repo`` relative to ``root``."""
    return (root / task.repo).resolve()


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    )


def _git_show_bytes(repo: Path, rev: str, rel_path: str) -> bytes:
    proc = subprocess.run(
        ["git", "-C", str(repo), "show", f"{rev}:{rel_path}"],
        check=True,
        capture_output=True,
    )
    return proc.stdout


def _checkout_archive(source_repo: Path, commit: str, dest: Path) -> None:
    """Materialize ``source_repo`` at ``commit`` into ``dest`` as a clean git repo on branch ``eval``."""
    dest.mkdir(parents=True, exist_ok=True)
    # Extract commit tree without mutating the source repository's index or worktree.
    archive = subprocess.Popen(
        ["git", "-C", str(source_repo), "archive", commit],
        stdout=subprocess.PIPE,
    )
    assert archive.stdout is not None
    try:
        subprocess.run(["tar", "-x", "-C", str(dest)], stdin=archive.stdout, check=True)
    finally:
        archive.stdout.close()
        rc = archive.wait()
        if rc != 0:
            raise subprocess.CalledProcessError(rc, ["git", "archive", commit])
    _git(dest, "init", "-q", "-b", "eval")
    _git(dest, "config", "user.name", "eval")
    _git(dest, "config", "user.email", "eval@example.invalid")
    _git(dest, "add", "-A")
    _git(dest, "commit", "-q", "-m", f"base {commit[:7]}")


def _find_docker() -> str:
    return shutil.which("docker") or str(Path.home() / ".docker" / "bin" / "docker")


def _patch_touched_files(unified_diff: str) -> tuple[list[str], set[str]]:
    """Return ``(all_paths, new_files)`` touched by a unified git diff."""
    paths: list[str] = []
    new_files: set[str] = set()
    prev_dev_null = False
    for line in unified_diff.splitlines():
        if line.startswith("--- "):
            prev_dev_null = line.strip() == "--- /dev/null"
        elif line.startswith("+++ b/"):
            rel = line[6:].strip()
            if rel and rel not in paths:
                paths.append(rel)
            if prev_dev_null and rel:
                new_files.add(rel)
            prev_dev_null = False
    return paths, new_files


def _apply_unified_patch(tree: Path, unified_diff: str) -> None:
    """Apply *unified_diff* to *tree* using ``git apply``."""
    proc = subprocess.run(
        ["git", "apply", "--whitespace=nowarn", "-"],
        cwd=str(tree),
        input=unified_diff,
        text=True,
        capture_output=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git apply failed ({proc.returncode}): {proc.stderr.strip()}")


def grade_workspace(
    candidate_tree: Path,
    *,
    source_repo: Path,
    fix_commit: str = "",
    test_files: Sequence[str] = (),
    test_cmd: str,
    base_commit: str = "",
    test_patch: str | None = None,
    image: str | None = None,
    docker: str | None = None,
    timeout: float = 120.0,
) -> GradeResult:
    """Overlay hidden ``test_files`` or ``test_patch`` onto a copy of ``candidate_tree`` and run ``test_cmd``.

    When *image* is specified, executes *test_cmd* inside an isolated ``--network none``
    Docker container of *image* so grading is language-agnostic and matches the worker
    sandbox. Otherwise executes *test_cmd* directly via ``/bin/sh -lc`` in the grading tree.
    """
    with tempfile.TemporaryDirectory(prefix="kindling-grade-") as tmp:
        grading = Path(tmp) / "tree"
        shutil.copytree(candidate_tree, grading, ignore=shutil.ignore_patterns(".git", ".venv", "__pycache__", ".pytest_cache"))
        for rel in test_files:
            dest = grading / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(_git_show_bytes(source_repo, fix_commit, rel))

        if test_patch:
            touched, new_files = _patch_touched_files(test_patch)
            if base_commit:
                for rel in touched:
                    dest = grading / rel
                    if rel in new_files:
                        if dest.exists():
                            dest.unlink()
                    else:
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        dest.write_bytes(_git_show_bytes(source_repo, base_commit, rel))
            _apply_unified_patch(grading, test_patch)

        started = time.monotonic()
        try:
            if image:
                docker_bin = docker or _find_docker()
                container_pypath = "/workspace/src:/workspace" if (grading / "src").is_dir() else "/workspace"
                cmd = [
                    docker_bin,
                    "run",
                    "--rm",
                    "--pull",
                    "never",
                    "--network",
                    "none",
                    "--memory",
                    "2g",
                    "--pids-limit",
                    "256",
                    "-v",
                    f"{grading}:/workspace",
                    "-w",
                    "/workspace",
                    "-e",
                    "PYDANTIC_AI_NO_BANNER=1",
                    "-e",
                    f"PYTHONPATH={container_pypath}",
                    image,
                    "sh",
                    "-lc",
                    test_cmd,
                ]
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
            else:
                py_paths = [str(grading)]
                if (grading / "src").is_dir():
                    py_paths.insert(0, str(grading / "src"))
                venv_bin = str(Path(sys.executable).parent)
                env = {
                    **os.environ,
                    "PATH": f"{venv_bin}{os.pathsep}{os.environ.get('PATH', '')}",
                    "PYDANTIC_AI_NO_BANNER": "1",
                    "PYTHONPATH": os.pathsep.join(py_paths),
                }
                proc = subprocess.run(
                    ["/bin/sh", "-lc", test_cmd],
                    cwd=str(grading),
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=timeout,
                )
            elapsed = round(time.monotonic() - started, 3)
            return GradeResult(
                passed=proc.returncode == 0,
                returncode=proc.returncode,
                duration_s=elapsed,
                stdout=proc.stdout[-4000:],
                stderr=proc.stderr[-4000:],
            )
        except subprocess.TimeoutExpired as error:
            elapsed = round(time.monotonic() - started, 3)
            return GradeResult(
                passed=False,
                returncode=124,
                duration_s=elapsed,
                stdout=(error.stdout.decode("utf-8", errors="replace") if isinstance(error.stdout, bytes) else (error.stdout or ""))[-4000:],
                stderr=f"timeout after {timeout:g}s",
            )


def verify_task(task: BenchmarkTask, root: Path, *, timeout: float = 120.0) -> VerifyResult:
    """Verify that ``task`` fails ``test_cmd`` at ``base_commit`` and passes at ``fix_commit`` / ``gold_patch``."""
    repo = resolve_repo(task, root)
    with tempfile.TemporaryDirectory(prefix=f"kindling-verify-{task.id}-") as tmp:
        base_dir = Path(tmp) / "base"
        fix_dir = Path(tmp) / "fix"
        _checkout_archive(repo, task.base_commit, base_dir)
        if task.gold_patch:
            _checkout_archive(repo, task.base_commit, fix_dir)
            _apply_unified_patch(fix_dir, task.gold_patch)
        else:
            _checkout_archive(repo, task.fix_commit, fix_dir)
        base_grade = grade_workspace(
            base_dir,
            source_repo=repo,
            fix_commit=task.fix_commit,
            test_files=task.test_files,
            test_cmd=task.test_cmd,
            base_commit=task.base_commit,
            test_patch=task.test_patch,
            image=task.image,
            timeout=timeout,
        )
        fix_grade = grade_workspace(
            fix_dir,
            source_repo=repo,
            fix_commit=task.fix_commit,
            test_files=task.test_files,
            test_cmd=task.test_cmd,
            base_commit=task.base_commit,
            test_patch=task.test_patch,
            image=task.image,
            timeout=timeout,
        )
    return VerifyResult(
        task_id=task.id,
        base_failed=not base_grade.passed,
        fix_passed=fix_grade.passed,
        base_grade=base_grade,
        fix_grade=fix_grade,
    )


def next_iteration_dir(evals_root: Path) -> Path:
    """Return the next sequential ``evals/iter-NNN`` directory path."""
    evals_root.mkdir(parents=True, exist_ok=True)
    existing = [
        int(p.name.split("-", 1)[1])
        for p in evals_root.iterdir()
        if p.is_dir() and p.name.startswith("iter-") and p.name.split("-", 1)[1].isdigit()
    ]
    nxt = (max(existing) + 1) if existing else 0
    return evals_root / f"iter-{nxt:03d}"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _auto_take_reviewer(turn: Any) -> Any:
    """Deterministic reviewer that accepts any sealed commit (used for Work/worker solo evals)."""
    templates = [t for t in turn["templates"] if t["message"] == "Take"]
    if not templates:
        return None
    template = templates[0]
    commit = template["in"].get("commit", "")
    return Engine.fill(template, {"taken": commit})


def _collect_provenance(root: Path, agent_entries: Sequence[Entry | None]) -> dict[str, Any]:
    """Capture reproducible git and per-role agent configuration metadata for ``manifest.json``."""
    info: dict[str, Any] = {}
    head = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True)
    if head.returncode == 0:
        info["git_commit"] = head.stdout.strip()
        subj = subprocess.run(["git", "-C", str(root), "log", "-1", "--format=%s"], capture_output=True, text=True)
        if subj.returncode == 0:
            info["git_subject"] = subj.stdout.strip()
        status = subprocess.run(["git", "-C", str(root), "status", "--porcelain"], capture_output=True, text=True)
        if status.returncode == 0:
            dirty_lines = [line.strip() for line in status.stdout.splitlines() if line.strip()]
            info["git_dirty"] = bool(dirty_lines)
            if dirty_lines:
                info["git_dirty_files"] = dirty_lines[:40]
    roles: dict[str, dict[str, Any]] = {}
    for entry in agent_entries:
        if entry is None:
            continue
        cfg = dict(entry.config or {})
        role = str(cfg.get("role") or entry.id)
        model_cfg = cfg.get("model")
        model_name = model_cfg.get("name") if isinstance(model_cfg, dict) else (model_cfg if isinstance(model_cfg, str) else None)
        settings = dict(cfg.get("settings") or {})
        roles[role] = {
            "id": entry.id,
            "model": model_name,
            "limits": dict(cfg.get("limits") or {}),
            "settings": {k: v for k, v in settings.items() if k not in ("api_key", "key", "headers")},
        }
    if roles:
        info["roles"] = roles
    return info


def _raise_fd_limit(target: int = 8192) -> None:
    """Best-effort bump of POSIX soft ``RLIMIT_NOFILE`` so concurrent eval jobs
    don't exhaust macOS's default 256-FD limit across MCP/SQLite/HTTP handles."""
    if resource is None:
        return
    try:
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        desired = target if hard == resource.RLIM_INFINITY else min(target, hard)
        if soft < desired:
            resource.setrlimit(resource.RLIMIT_NOFILE, (desired, hard))
    except (OSError, ValueError):
        pass


def _reserve_port(reserved: set[int]) -> int:
    """Return an unused loopback TCP port not currently reserved by another concurrent eval task."""
    for _ in range(64):
        port = _free_port()
        if port not in reserved:
            reserved.add(port)
            return port
    port = _free_port()
    reserved.add(port)
    return port


async def _seed_eval_kb(
    knowledge: Any,
    *,
    project_id: str,
    clone_dir: Path,
    source_repo: Path,
    root: Path,
) -> dict[str, int] | None:
    """Seed an ephemeral eval KB with a repo's ``primitives.yaml`` makeup if available."""
    makeup_path = find_makeup_file(clone_dir)
    if makeup_path is None:
        fallback = root / "evals" / "makeups" / f"{source_repo.name}.primitives.yaml"
        if fallback.is_file():
            makeup_path = fallback
    if makeup_path is None:
        return None
    try:
        return await sync_makeup_to_knowledge(knowledge, makeup_path, project_id, project_id, root=clone_dir)
    except NoSuchDocument as exc:
        print(f"  [eval:kb] skipped makeup for {project_id}: {exc}", flush=True)
        return None


async def run_eval_with_actor(
    tasks: Sequence[BenchmarkTask],
    *,
    root: Path,
    out_dir: Path,
    split: str,
    worker_entry: Entry,
    specifier_entry: Entry | None = None,
    explorer_entry: Entry | None = None,
    challenger_entry: Entry | None = None,
    readiness_entry: Entry | None = None,
    reviewer_entry: Entry | None = None,
    extra_entries: Sequence[Entry] = (),
    workshop_overrides: dict[str, Any] | None = None,
    passes: int = 1,
    jobs: int = 1,
    seed_kb: bool = True,
    timeout_per_task: float = 300.0,
    stream: bool = False,
    harness_patch_text: str | None = None,
    manifest_extra: dict[str, Any] | None = None,
) -> EvalRunResult:
    """Execute ``tasks`` in isolated ephemeral Kindling deployments and export a Meta-Harness archive.

    Each task runs against a clean git clone at ``base_commit`` with its own
    isolated ``Workshop`` workspace, then is graded by overlaying hidden
    ``test_files`` from ``fix_commit`` and running ``test_cmd``.
    """
    _raise_fd_limit()
    out_dir.mkdir(parents=True, exist_ok=True)
    traces_dir = out_dir / "traces"
    traces_dir.mkdir(parents=True, exist_ok=True)
    work_proto = (root / "protocols" / "work.protocol.json").resolve()
    work_proto_json = json.loads(work_proto.read_text(encoding="utf-8"))
    ontology_path = (root / "ontology.yml").resolve()
    ontology_data = yaml.safe_load(ontology_path.read_text(encoding="utf-8"))
    ontology = Ontology.model_validate(ontology_data)

    specifier = specifier_entry or Entry(
        id="specifier",
        name="function",
        config={"role": "Work/specifier", "function": "kindling.worker:specifier"},
    )
    explorer = explorer_entry or Entry(
        id="explorer",
        name="function",
        config={"role": "Work/explorer", "function": "kindling.worker:explorer"},
    )
    challenger = challenger_entry or Entry(
        id="challenger",
        name="function",
        config={"role": "Work/challenger", "function": "kindling.worker:challenger"},
    )
    readiness = readiness_entry or Entry(
        id="readiness",
        name="function",
        config={"role": "Work/readiness", "function": "kindling.worker:readiness"},
    )
    reviewer = reviewer_entry or Entry(
        id="reviewer",
        name="function",
        config={"role": "Work/reviewer", "function": f"{__name__}:_auto_take_reviewer"},
    )

    all_enactments: list[EnactmentReport] = []
    task_results: list[TaskEvalResult] = []

    max_jobs = max(1, jobs)
    sem = asyncio.Semaphore(max_jobs)
    reserved_ports: set[int] = set()

    with tempfile.TemporaryDirectory(prefix="kindling-eval-run-") as tmp:
        run_root = Path(tmp)
        repos_dir = run_root / "repos"
        repos_dir.mkdir()

        async def _run_one(task: BenchmarkTask) -> tuple[list[EnactmentReport], TaskEvalResult]:
            async with sem:
                # Each task gets its own isolated repo clone, KB, SQLite stores,
                # port, Docker container, and Kernel so a timeout on one task can
                # never starve or leak state into the next task.
                source_repo = resolve_repo(task, root)
                clone_dir = repos_dir / task.id
                await asyncio.to_thread(_checkout_archive, source_repo, task.base_commit, clone_dir)
                repo_map = {task.id: {"path": str(clone_dir), "branch": "eval"}}

                task_root = run_root / "tasks" / task.id
                data_dir = task_root / "data"
                data_dir.mkdir(parents=True)
                kb_dir = data_dir / "kb"

                with KnowledgeService.create(kb_dir, ontology) as service:
                    asyncio.get_running_loop()  # ensure loop active
                    await service.administration.load(work_proto_json)
                    for scope in ("Project:read", "Project:write", "Component:read", "Task:read", "Task:write", "AcceptanceCriterion:read", "AcceptanceCriterion:write", "PassNote:read", "PassNote:write", "Convention:read", "Convention:write", "knowledge.marks:read", "knowledge.marks:write"):
                        await service.administration.grant("bridge", scope)
                    for scope in ("Project:read", "Component:read", "Document:read", "Section:read", "Task:read", "AcceptanceCriterion:read", "AcceptanceCriterion:write", "PassNote:read", "PassNote:write", "Convention:read"):
                        await service.administration.grant("Work/specifier", scope)
                        await service.administration.grant("Work/explorer", scope)
                        await service.administration.grant("Work/challenger", scope)
                        await service.administration.grant("Work/readiness", scope)
                        await service.administration.grant("Work/worker", scope)
                    for scope in ("Project:read", "Component:read", "Document:read", "Section:read", "Task:read", "AcceptanceCriterion:read", "AcceptanceCriterion:write", "PassNote:read", "Convention:read", "Convention:write"):
                        await service.administration.grant("Work/reviewer", scope)
                    await service.knowledge.put("Project", {"project_id": task.id, "name": task.id, "branch": "eval"})
                    if seed_kb:
                        await _seed_eval_kb(service.knowledge, project_id=task.id, clone_dir=clone_dir, source_repo=source_repo, root=root)
                    await service.knowledge.put(
                        "Task",
                        {"task_id": task.id, "title": task.title, "brief": task.brief},
                    )
                    await service.knowledge.link(Ref(type="Task", id=task.id), "of_project", Ref(type="Project", id=task.id))

                port = _reserve_port(reserved_ports)
                entries = [
                    Entry(id="log", name="sqlite-log", config={"file": "data/work.log"}),
                    Entry(id="state", name="sqlite-state", config={"file": "data/work.state"}),
                    Entry(id="knowledge", name="knowledge-server", config={"directory": "data/kb"}),
                    Entry(id="runtime", name="runtime", config={"protocols": [str(work_proto)]}),
                    Entry(id="trajectory", name="trajectory", config={"file": "data/work.trajectories"}),
                    Entry(id="rest", name="rest", config={"title": "Kindling Eval"}),
                    Entry(id="turns", name="runtime-routes"),
                    Entry(id="webserver", name="webserver", config={"host": "127.0.0.1", "port": port}),
                    Entry(
                        id="workshop",
                        name="kindling.workshop:Workshop",
                        config={
                            "role": "Work/workshop",
                            "directory": "data/workspaces",
                            "repositories": repo_map,
                            "passes": passes,
                            "containers": 1,
                            **(workshop_overrides or {}),
                            **({"image": task.image} if task.image else {}),
                        },
                    ),
                    Entry(id="knowledge-tools", name="knowledge-tools", config={"roles": ["Work/specifier", "Work/explorer", "Work/challenger", "Work/worker", "Work/reviewer"]}),
                    Entry(
                        id="bridge",
                        name="bridge",
                        config={
                            "as": "bridge",
                            "facts": {
                                "Work": {
                                    "Assign": [{"entity": "Task", "id": "taskId", "set": {"pass_id": "passId", "attempt": "attempt", "assigned_by": "assignedBy"}}],
                                    "Specified": [{"entity": "Task", "id": "taskId", "set": {"spec": "spec"}}],
                                    "Mapped": [{"entity": "Task", "id": "taskId", "set": {"dossier": "dossier"}}],
                                    "Patch": [{"entity": "Task", "id": "taskId", "set": {"patch": "patch"}}],
                                    "PatchAfterExplore": [{"entity": "Task", "id": "taskId", "set": {"patch": "patch"}}],
                                    "Checkpointed": [
                                        {"entity": "Task", "id": "taskId", "set": {"commit": "commit", "fix": "checkpoint", "outcome": "outcome"}},
                                        {"entity": "PassNote", "id": "passId", "set": {"attempt": "attempt", "commit": "commit", "remaining": "checkpoint"}},
                                        {"link": "note_of", "from": {"PassNote": "passId"}, "to": {"Task": "taskId"}},
                                    ],
                                    "Sealed": [{"entity": "Task", "id": "taskId", "set": {"commit": "commit", "check": "check"}}],
                                    "Returned": [{"entity": "Task", "id": "taskId", "set": {"fix": "fix", "outcome": "outcome"}}],
                                    "Dropped": [{"entity": "Task", "id": "taskId", "set": {"reason": "dropReason", "outcome": "outcome"}}],
                                    "Merged": [{"entity": "Task", "id": "taskId", "set": {"merge": "merge", "outcome": "outcome"}}],
                                    "MergeFailed": [{"entity": "Task", "id": "taskId", "set": {"reason": "reason", "outcome": "outcome"}}],
                                }
                            },
                        },
                    ),
                    Entry(id="shell-readonly", name="kindling.shell:ShellMcp", config={"roles": ["Work/specifier", "Work/explorer", "Work/challenger"], "module": "kindling.shell", "prefix": "shell", "read_only": True, "run_limit": 30}),
                    Entry(id="shell", name="kindling.shell:ShellMcp", config={"roles": ["Work/worker"], "module": "kindling.shell", "prefix": "shell", "run_limit": 30}),
                    *(
                        [Entry(id="role-directory", name="kindling.roles:RoleDirectoryPlugin", config={})]
                        if not any(e.id == "role-directory" for e in extra_entries)
                        else []
                    ),
                    *(
                        [Entry(id="enactment-memory", name="kindling.memory:EnactmentMemoryPlugin", config={"directory": "data/sessions"})]
                        if not any(e.id == "enactment-memory" for e in extra_entries)
                        else []
                    ),
                    *(
                        [Entry(id="review", name="kindling.review:ReviewMcp", config={"roles": ["Work/reviewer"], "module": "kindling.review", "prefix": "review"})]
                        if reviewer_entry is not None
                        else []
                    ),
                    specifier,
                    explorer,
                    challenger,
                    readiness,
                    worker_entry,
                    reviewer,
                    *extra_entries,
                ]

                task_timed_out = False
                kernel = Kernel(plugins(entries), root=task_root)
                last_activity = time.monotonic()

                def _on_agent_event(ev: AgentEvent) -> None:
                    nonlocal last_activity
                    last_activity = time.monotonic()
                    if not stream:
                        return
                    payload = ev.event
                    etype = payload.get("type")
                    role_name = ev.turn["role"] if isinstance(ev.turn, dict) else getattr(ev.turn, "role", "?")
                    if etype == "STEP_STARTED":
                        print(f"  [stream {task.id}/{role_name}] >>> {payload.get('stepName')}", flush=True)
                    elif etype == "STEP_FINISHED":
                        print(f"  [stream {task.id}/{role_name}] <<< {payload.get('stepName')}", flush=True)
                    elif etype == "TOOL_CALL_START":
                        print(f"  [stream {task.id}/{role_name}] tool {payload.get('toolCallName')}", flush=True)
                    elif etype == "CUSTOM" and payload.get("name") == "usage":
                        u = payload.get("value") or {}
                        print(
                            f"  [stream {task.id}/{role_name}] usage({u.get('step')}): "
                            f"reqs={u.get('requests')} tools={u.get('tool_calls')} "
                            f"tok={u.get('input_tokens')}/{u.get('output_tokens')}",
                            flush=True,
                        )

                kernel.events.on(AgentEvent, _on_agent_event)
                await kernel.start(strict=True)
                try:
                    runtime = kernel.get(Runtime)
                    log = kernel.get(Log)
                    lead = runtime.acting("Work/lead")

                    opening = lead.opening()
                    assert opening is not None
                    pid = make_pass_id(task.id, 1)
                    tx = Engine.fill(
                        opening["templates"][0],
                        {
                            "passId": pid,
                            "taskId": task.id,
                            "projectId": task.id,
                            "title": task.title,
                            "brief": task.brief,
                            "assignedBy": "eval",
                            "attempt": 1,
                            "priorCommit": "",
                            "priorFix": "",
                        },
                    )
                    t0 = time.monotonic()
                    last_activity = t0
                    seen_attempt = 1
                    seen_entries = 0
                    print(f"[eval] starting {task.id} ({task.repo}@{task.base_commit[:7]})...", flush=True)
                    submitted = lead.submit(tx, by="eval")
                    if submitted["outcome"]["outcome"] != "accepted":
                        raise RuntimeError(f"eval Assign refused for {task.id}: {submitted['outcome']}")

                    while True:
                        entries_so_far = log.read(0, 10000)
                        finished = False
                        max_attempt = seen_attempt
                        if len(entries_so_far) > seen_entries:
                            last_activity = time.monotonic()
                            seen_entries = len(entries_so_far)
                        for kept in entries_so_far:
                            val = kept.value
                            if val.get("form") == "host.entry/1" and val.get("kind") == "sent":
                                msg = val["message"]
                                seen_pid = (msg.get("keys") or {}).get("passId", "")
                                if seen_pid.startswith(f"{task.id}.p"):
                                    mname = msg.get("message")
                                    out = msg.get("out") or {}
                                    if mname == "Assign":
                                        att = out.get("attempt")
                                        if isinstance(att, int) and att > max_attempt:
                                            max_attempt = att
                                    if mname in ("Merged", "Dropped", "MergeFailed", "Unavailable") or (mname in ("Returned", "Checkpointed") and out.get("outcome") in ("exhausted", "not_done")):
                                        finished = True
                                        break
                            elif val.get("form") == "host.turn/1" and val.get("kind") == "parked":
                                seen_pid = (val.get("keys") or {}).get("passId", "")
                                if seen_pid.startswith(f"{task.id}.p"):
                                    finished = True
                                    break
                        if max_attempt > seen_attempt:
                            seen_attempt = max_attempt
                            last_activity = time.monotonic()
                            print(f"[eval] {task.id} advanced to pass {seen_attempt}", flush=True)
                        if finished:
                            print(f"[eval] finished {task.id} in {time.monotonic() - t0:.1f}s ({seen_attempt} pass(es))", flush=True)
                            break
                        if (time.monotonic() - last_activity) >= timeout_per_task:
                            task_timed_out = True
                            print(f"[eval] STALLED {task.id} on pass {seen_attempt} after {timeout_per_task:g}s without activity (preserving partial traces)", flush=True)
                            break
                        await asyncio.sleep(0.05)
                finally:
                    await kernel.stop()
                    reserved_ports.discard(port)

                # Analyze, export raw trace, and grade this task immediately.
                with SqliteLog.open(data_dir / "work.log") as log_store, SqliteTrajectories.open(data_dir / "work.trajectories") as traj_store:
                    task_report = analyze_stores(log_store, traj_store)
                    write_task_traces(traces_dir, log_store, traj_store)
                    rep = next((r for r in task_report.enactments if r.task_id == task.id), None)

                head_sha = _git(clone_dir, "rev-parse", "HEAD").stdout.strip()
                grade = await asyncio.to_thread(
                    grade_workspace,
                    clone_dir,
                    source_repo=source_repo,
                    fix_commit=task.fix_commit,
                    test_files=task.test_files,
                    test_cmd=task.test_cmd,
                    base_commit=task.base_commit,
                    test_patch=task.test_patch,
                    image=task.image,
                )
                outcome_label = "timeout" if task_timed_out else (rep.outcome if rep else "missing")
                status_tag = "PASS" if grade.passed else "FAIL"
                tok_in = rep.usage["input_tokens"] if rep else 0
                tok_out = rep.usage["output_tokens"] if rep else 0
                print(f"[eval] [{status_tag}] {task.id} outcome={outcome_label} tok={tok_in}/{tok_out} grade={grade.duration_s:.1f}s", flush=True)
                return list(task_report.enactments), TaskEvalResult(
                    task_id=task.id,
                    split=task.split,
                    passed=grade.passed,
                    returncode=grade.returncode,
                    grade_duration_s=grade.duration_s,
                    enactment_outcome=outcome_label,
                    passes=rep.passes if rep else 0,
                    harness_hashes=list(rep.harness_hashes) if rep else [],
                    tokens_in=tok_in,
                    tokens_out=tok_out,
                    commit=head_sha,
                    stderr_tail=(grade.stderr or grade.stdout)[-600:],
                )

        completed = await asyncio.gather(*(_run_one(task) for task in tasks))
        for task_enactments, task_result in completed:
            all_enactments.extend(task_enactments)
            task_results.append(task_result)

        report = summarize_enactments(all_enactments)
        passed_count = sum(1 for r in task_results if r.passed)
        pass_rate = round(passed_count / len(task_results), 4) if task_results else 0.0
        scores_doc = {
            "split": split,
            "total": len(task_results),
            "passed": passed_count,
            "pass_rate": pass_rate,
            "pass1_take_rate": report.overall.pass1_take_rate,
            "convergence_rate": report.overall.convergence_rate,
            "parked_enactments": report.overall.parked_enactments,
            "avg_tokens_in": report.overall.avg_tokens_in,
            "avg_tokens_out": report.overall.avg_tokens_out,
            "tasks": [asdict(r) for r in task_results],
        }
        manifest_doc = {
            "split": split,
            "mode": "work",
            "jobs": max_jobs,
            "task_ids": [t.id for t in tasks],
            "passes": passes,
            "created_at": time.time(),
            **_collect_provenance(root, [specifier_entry, explorer_entry, challenger_entry, readiness_entry, worker_entry, reviewer_entry]),
            **(manifest_extra or {}),
        }
        export_archive(
            out_dir,
            log=None,
            trajectories=None,
            report=report,
            scores=scores_doc,
            manifest=manifest_doc,
            harness_patch=harness_patch_text,
        )

    return EvalRunResult(
        iteration_dir=out_dir,
        split=split,
        total=len(task_results),
        passed=passed_count,
        pass_rate=pass_rate,
        tasks=task_results,
        report=report,
    )


async def run_eval_with_slice(
    tasks: Sequence[BenchmarkTask],
    *,
    root: Path,
    out_dir: Path,
    split: str,
    slice_worker_entry: Entry,
    slice_reducer_entry: Entry,
    slice_specifier_entry: Entry | None = None,
    extra_entries: Sequence[Entry] = (),
    workshop_overrides: dict[str, Any] | None = None,
    max_depth: int = 2,
    max_children: int = 5,
    max_slices: int = 20,
    max_repairs: int = 2,
    max_parallel_slices: int = 0,
    force_root_decompose: bool = False,
    specify_root: bool = True,
    seed_kb: bool = True,
    jobs: int = 1,
    timeout_per_slice: float = 600.0,
    stream: bool = False,
    harness_patch_text: str | None = None,
    manifest_extra: dict[str, Any] | None = None,
) -> EvalRunResult:
    """Execute ``tasks`` via the recursive ``Slice`` protocol (A/B testable across
    ``max_depth=0``, up-front DAG ``max_depth=1``, and dynamic recursive ``max_depth>=2``)."""
    from kindling.slice import base_slice_id, root_slice_id, spec_slice_id

    _raise_fd_limit()
    out_dir.mkdir(parents=True, exist_ok=True)
    traces_dir = out_dir / "traces"
    traces_dir.mkdir(parents=True, exist_ok=True)
    work_proto = (root / "protocols" / "work.protocol.json").resolve()
    slice_proto = (root / "protocols" / "slice.protocol.json").resolve()
    work_proto_json = json.loads(work_proto.read_text(encoding="utf-8"))
    slice_proto_json = json.loads(slice_proto.read_text(encoding="utf-8"))
    ontology = Ontology.model_validate(yaml.safe_load((root / "ontology.yml").resolve().read_text(encoding="utf-8")))

    all_enactments: list[EnactmentReport] = []
    task_results: list[TaskEvalResult] = []

    max_jobs = max(1, jobs)
    sem = asyncio.Semaphore(max_jobs)
    reserved_ports: set[int] = set()

    with tempfile.TemporaryDirectory(prefix="kindling-slice-eval-") as tmp:
        run_root = Path(tmp)
        repos_dir = run_root / "repos"
        repos_dir.mkdir()

        async def _run_one(task: BenchmarkTask) -> tuple[list[EnactmentReport], TaskEvalResult]:
            async with sem:
                source_repo = resolve_repo(task, root)
                clone_dir = repos_dir / task.id
                await asyncio.to_thread(_checkout_archive, source_repo, task.base_commit, clone_dir)
                base_sha = _git(clone_dir, "rev-parse", "HEAD").stdout.strip()
                repo_entry: dict[str, Any] = {"path": str(clone_dir), "branch": "eval"}
                if task.image:
                    repo_entry["image"] = task.image
                if task.repo_check:
                    repo_entry["check"] = task.repo_check
                if task.scoped_check:
                    repo_entry["scoped_check"] = task.scoped_check
                if task.fast_check:
                    repo_entry["fast_check"] = task.fast_check
                repo_map = {task.id: repo_entry}

                task_root = run_root / "tasks" / task.id
                data_dir = task_root / "data"
                data_dir.mkdir(parents=True)
                kb_dir = data_dir / "kb"

                with KnowledgeService.create(kb_dir, ontology) as service:
                    await service.administration.load(work_proto_json)
                    await service.administration.load(slice_proto_json)
                    for scope in ("Project:read", "Component:read", "Document:read", "Section:read", "Task:read", "AcceptanceCriterion:read", "AcceptanceCriterion:write", "PassNote:read", "Convention:read"):
                        await service.administration.grant("Slice/specifier", scope)
                    for scope in ("Project:read", "Component:read", "Document:read", "Section:read", "Task:read", "AcceptanceCriterion:read", "AcceptanceCriterion:write", "PassNote:read", "PassNote:write", "Convention:read"):
                        await service.administration.grant("Slice/worker", scope)
                    for scope in ("Project:read", "Component:read", "Document:read", "Section:read", "Task:read", "AcceptanceCriterion:read", "AcceptanceCriterion:write", "PassNote:read", "Convention:read"):
                        await service.administration.grant("Slice/reducer", scope)
                    await service.knowledge.put("Project", {"project_id": task.id, "name": task.id, "branch": "eval"})
                    if seed_kb:
                        await _seed_eval_kb(service.knowledge, project_id=task.id, clone_dir=clone_dir, source_repo=source_repo, root=root)
                    await service.knowledge.put("Task", {"task_id": task.id, "title": task.title, "brief": task.brief})
                    await service.knowledge.link(Ref(type="Task", id=task.id), "of_project", Ref(type="Project", id=task.id))

                port = _reserve_port(reserved_ports)
                entries = [
                    Entry(id="log", name="sqlite-log", config={"file": "data/work.log"}),
                    Entry(id="state", name="sqlite-state", config={"file": "data/work.state"}),
                    Entry(id="knowledge", name="knowledge-server", config={"directory": "data/kb"}),
                    Entry(id="runtime", name="runtime", config={"protocols": [str(work_proto), str(slice_proto)]}),
                    Entry(id="trajectory", name="trajectory", config={"file": "data/work.trajectories"}),
                    Entry(id="rest", name="rest", config={"title": "Kindling Slice Eval"}),
                    Entry(id="turns", name="runtime-routes"),
                    Entry(id="webserver", name="webserver", config={"host": "127.0.0.1", "port": port}),
                    Entry(
                        id="workshop",
                        name="kindling.workshop:Workshop",
                        config={
                            "role": "Work/workshop",
                            "directory": "data/workspaces",
                            "repositories": repo_map,
                            "passes": 1,
                            "containers": 2,
                            **(workshop_overrides or {}),
                            **({"image": task.image} if task.image else {}),
                        },
                    ),
                    Entry(
                        id="slice-coordinator",
                        name="kindling.slice:SliceCoordinator",
                        config={
                            "role": "Slice/coordinator",
                            "max_depth": max_depth,
                            "max_children": max_children,
                            "max_slices": max_slices,
                            "max_repairs": max_repairs,
                            "max_parallel_slices": max_parallel_slices,
                            "force_root_decompose": force_root_decompose,
                            "specify_root": specify_root and slice_specifier_entry is not None,
                            "merge_root_to_target": True,
                        },
                    ),
                    Entry(id="knowledge-tools", name="knowledge-tools", config={"roles": ["Slice/specifier", "Slice/worker"]}),
                    Entry(id="shell-readonly", name="kindling.shell:ShellMcp", config={"roles": ["Slice/specifier"], "module": "kindling.shell", "prefix": "shell", "read_only": True, "run_limit": 30}),
                    Entry(id="shell", name="kindling.shell:ShellMcp", config={"roles": ["Slice/worker"], "module": "kindling.shell", "prefix": "shell", "run_limit": 30}),
                    Entry(id="review", name="kindling.review:ReviewMcp", config={"roles": ["Slice/reducer"], "module": "kindling.review", "prefix": "review"}),
                    *(
                        [Entry(id="role-directory", name="kindling.roles:RoleDirectoryPlugin", config={})]
                        if not any(e.id == "role-directory" for e in extra_entries)
                        else []
                    ),
                    *(
                        [Entry(id="enactment-memory", name="kindling.memory:EnactmentMemoryPlugin", config={"directory": "data/sessions"})]
                        if not any(e.id == "enactment-memory" for e in extra_entries)
                        else []
                    ),
                    slice_specifier_entry or Entry(id="slice-specifier", name="function", config={"role": "Slice/specifier", "call": "kindling.slice:slice_specifier"}),
                    slice_worker_entry,
                    slice_reducer_entry,
                    *extra_entries,
                ]

                task_timed_out = False
                root_id = root_slice_id(task.id)
                kernel = Kernel(plugins(entries), root=task_root)
                last_activity = time.monotonic()

                def _on_agent_event(ev: AgentEvent) -> None:
                    nonlocal last_activity
                    last_activity = time.monotonic()
                    if not stream:
                        return
                    payload = ev.event
                    etype = payload.get("type")
                    role_name = ev.turn["role"] if isinstance(ev.turn, dict) else getattr(ev.turn, "role", "?")
                    keys_d = ev.turn.get("keys") if isinstance(ev.turn, dict) else getattr(ev.turn, "keys", {})
                    sid_tag = (keys_d or {}).get("sliceId", task.id)
                    if etype == "STEP_STARTED":
                        print(f"  [stream {sid_tag}/{role_name}] >>> {payload.get('stepName')}", flush=True)
                    elif etype == "STEP_FINISHED":
                        print(f"  [stream {sid_tag}/{role_name}] <<< {payload.get('stepName')}", flush=True)
                    elif etype == "TOOL_CALL_START":
                        print(f"  [stream {sid_tag}/{role_name}] tool {payload.get('toolCallName')}", flush=True)
                    elif etype == "CUSTOM" and payload.get("name") == "usage":
                        u = payload.get("value") or {}
                        print(
                            f"  [stream {sid_tag}/{role_name}] usage({u.get('step')}): "
                            f"reqs={u.get('requests')} tools={u.get('tool_calls')} "
                            f"tok={u.get('input_tokens')}/{u.get('output_tokens')}",
                            flush=True,
                        )

                kernel.events.on(AgentEvent, _on_agent_event)
                await kernel.start(strict=True)
                try:
                    runtime = kernel.get(Runtime)
                    log = kernel.get(Log)
                    lead = runtime.acting("Slice/lead")
                    opening = lead.opening()
                    assert opening is not None
                    [tpl] = [t for t in opening["templates"] if t["message"] == "AssignSlice"]
                    use_specifier = specify_root and slice_specifier_entry is not None
                    opening_slice_id = spec_slice_id(root_id) if use_specifier else root_id
                    opening_round = -1 if use_specifier else 0
                    tx = Engine.fill(
                        tpl,
                        {
                            "sliceId": opening_slice_id,
                            "taskId": task.id,
                            "projectId": task.id,
                            "parentId": "",
                            "depth": 0,
                            "round": opening_round,
                            "baseCommit": base_sha,
                            "goal": f"{task.title}\n\n{task.brief}",
                            "targetFiles": [],
                            "contract": "",
                            "priorContext": "",
                            "parentSpec": "",
                        },
                    )
                    t0 = time.monotonic()
                    last_activity = t0
                    seen_events = 0
                    slice_count = 1
                    print(
                        f"[eval:slice] starting {task.id} (depth={max_depth}, specify={use_specifier}, "
                        f"force_root={force_root_decompose}, {task.repo}@{task.base_commit[:7]})...",
                        flush=True,
                    )
                    submitted = lead.submit(tx, by="eval")
                    if submitted["outcome"]["outcome"] != "accepted":
                        raise RuntimeError(f"eval AssignSlice refused for {task.id}: {submitted['outcome']}")

                    while True:
                        entries_so_far = log.read(0, 20000)
                        finished = False
                        if len(entries_so_far) > seen_events:
                            last_activity = time.monotonic()
                            for kept in entries_so_far[seen_events:]:
                                val = kept.value
                                if val.get("form") == "host.entry/1" and val.get("kind") == "sent":
                                    msg = val["message"]
                                    sid = (msg.get("keys") or {}).get("sliceId", "")
                                    mname = msg.get("message", "")
                                    out = msg.get("out") or {}
                                    if sid.startswith(root_id):
                                        if mname == "AssignSlice" and sid not in (root_id, opening_slice_id):
                                            slice_count += 1
                                        if stream and mname in (
                                            "AssignSlice",
                                            "SliceSpecified",
                                            "Decomposed",
                                            "DecomposeFailed",
                                            "SliceDone",
                                            "ReadyToReduce",
                                            "SliceSealed",
                                            "SliceRepaired",
                                            "SliceFailed",
                                        ):
                                            print(f"  [slice] {sid} -> {mname} ({out.get('outcome') or out.get('check') or out.get('combinedCheck') or ''})", flush=True)
                                        is_root_key = base_slice_id(sid) == root_id
                                        is_spec_unavail = sid == spec_slice_id(root_id) and mname == "Unavailable"
                                        if is_spec_unavail or (
                                            is_root_key
                                            and (
                                                mname in ("SliceDone", "SliceSealed", "SliceFailed", "DecomposeFailed", "Unavailable")
                                                or (mname == "SliceRepaired" and out.get("outcome") == "failed")
                                            )
                                        ):
                                            finished = True
                                            break
                                elif val.get("form") == "host.turn/1" and val.get("kind") == "parked":
                                    sid = (val.get("keys") or {}).get("sliceId", "")
                                    if sid.startswith(root_id):
                                        finished = True
                                        break
                            seen_events = len(entries_so_far)
                        if finished:
                            print(f"[eval:slice] finished {task.id} in {time.monotonic() - t0:.1f}s ({slice_count} slice(s))", flush=True)
                            break
                        if (time.monotonic() - last_activity) >= timeout_per_slice:
                            task_timed_out = True
                            print(f"[eval:slice] STALLED {task.id} after {timeout_per_slice:g}s without activity", flush=True)
                            break
                        await asyncio.sleep(0.05)
                finally:
                    await kernel.stop()
                    reserved_ports.discard(port)

                with SqliteLog.open(data_dir / "work.log") as log_store, SqliteTrajectories.open(data_dir / "work.trajectories") as traj_store:
                    task_report = analyze_stores(log_store, traj_store)
                    write_task_traces(traces_dir, log_store, traj_store)
                    rep = next((r for r in task_report.enactments if r.task_id == task.id), None)

                head_sha = _git(clone_dir, "rev-parse", "HEAD").stdout.strip()
                grade = await asyncio.to_thread(
                    grade_workspace,
                    clone_dir,
                    source_repo=source_repo,
                    fix_commit=task.fix_commit,
                    test_files=task.test_files,
                    test_cmd=task.test_cmd,
                    base_commit=task.base_commit,
                    test_patch=task.test_patch,
                    image=task.image,
                )
                outcome_label = "timeout" if task_timed_out else (rep.outcome if rep else "missing")
                status_tag = "PASS" if grade.passed else "FAIL"
                tok_in = rep.usage["input_tokens"] if rep else 0
                tok_out = rep.usage["output_tokens"] if rep else 0
                print(f"[eval:slice] [{status_tag}] {task.id} outcome={outcome_label} slices={slice_count} tok={tok_in}/{tok_out} grade={grade.duration_s:.1f}s", flush=True)
                if not grade.passed:
                    tail_line = (grade.stderr or grade.stdout).strip().splitlines()
                    if tail_line:
                        print(f"  [grade tail] {tail_line[-1][:200]}", flush=True)
                return list(task_report.enactments), TaskEvalResult(
                    task_id=task.id,
                    split=task.split,
                    passed=grade.passed,
                    returncode=grade.returncode,
                    grade_duration_s=grade.duration_s,
                    enactment_outcome=outcome_label,
                    passes=slice_count,
                    harness_hashes=list(rep.harness_hashes) if rep else [],
                    tokens_in=tok_in,
                    tokens_out=tok_out,
                    commit=head_sha,
                    stderr_tail=(grade.stderr or grade.stdout)[-600:],
                )

        completed = await asyncio.gather(*(_run_one(task) for task in tasks))
        for task_enactments, task_result in completed:
            all_enactments.extend(task_enactments)
            task_results.append(task_result)

        report = summarize_enactments(all_enactments)
        passed_count = sum(1 for r in task_results if r.passed)
        pass_rate = round(passed_count / len(task_results), 4) if task_results else 0.0
        scores_doc = {
            "split": split,
            "mode": "slice",
            "max_depth": max_depth,
            "force_root_decompose": force_root_decompose,
            "total": len(task_results),
            "passed": passed_count,
            "pass_rate": pass_rate,
            "pass1_take_rate": report.overall.pass1_take_rate,
            "convergence_rate": report.overall.convergence_rate,
            "parked_enactments": report.overall.parked_enactments,
            "avg_tokens_in": report.overall.avg_tokens_in,
            "avg_tokens_out": report.overall.avg_tokens_out,
            "tasks": [asdict(r) for r in task_results],
        }
        manifest_doc = {
            "split": split,
            "mode": "slice",
            "jobs": max_jobs,
            "max_depth": max_depth,
            "max_children": max_children,
            "max_slices": max_slices,
            "max_repairs": max_repairs,
            "force_root_decompose": force_root_decompose,
            "specify_root": specify_root and slice_specifier_entry is not None,
            "task_ids": [t.id for t in tasks],
            "created_at": time.time(),
            **_collect_provenance(root, [slice_specifier_entry, slice_worker_entry, slice_reducer_entry]),
            **(manifest_extra or {}),
        }
        export_archive(
            out_dir,
            log=None,
            trajectories=None,
            report=report,
            scores=scores_doc,
            manifest=manifest_doc,
            harness_patch=harness_patch_text,
        )

    return EvalRunResult(
        iteration_dir=out_dir,
        split=split,
        total=len(task_results),
        passed=passed_count,
        pass_rate=pass_rate,
        tasks=task_results,
        report=report,
    )


def format_eval_result(result: EvalRunResult) -> str:
    """Render a concise terminal summary of an ``EvalRunResult``."""
    lines = [
        f"Eval archive: {result.iteration_dir}",
        f"Split: {result.split}  Passed: {result.passed}/{result.total} ({result.pass_rate * 100:.1f}%)",
        "",
    ]
    for t in result.tasks:
        mark = "PASS" if t.passed else "FAIL"
        lines.append(
            f"  [{mark}] {t.task_id:24s} outcome={t.enactment_outcome:11s} passes={t.passes} "
            f"grade={t.grade_duration_s:5.1f}s tok={t.tokens_in}/{t.tokens_out}"
        )
    lines.append("")
    lines.append(format_report(result.report))
    return "\n".join(lines)
