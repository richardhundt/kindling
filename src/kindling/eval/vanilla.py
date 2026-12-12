"""Minimal single-seat vanilla coding agent anchor (``V0``) for apples-to-apples evaluation.

Runs a bare ReAct loop (single ``bash`` tool inside the same ``--network none`` Docker
sandbox container, no Specifier, no Reviewer, no Charter protocol, no Knowledge Base,
no Skills) against the exact same model, reasoning effort, corpus, and ``grade_workspace``
grader as Kindling so factory baselines (``B0``..``B5``) are anchored honestly against a
vanilla single-seat harness.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import tempfile
import time
import uuid
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from pydantic_ai import Agent, RunContext
from pydantic_ai.models.openai import OpenAIChatModel, OpenAIChatModelSettings
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.usage import UsageLimits

from kindling.eval.runner import (
    BenchmarkTask,
    _checkout_archive,
    grade_workspace,
    resolve_repo,
)

VANILLA_SYSTEM_PROMPT = """\
You are a software engineer resolving a real bug or feature request in a git repository mounted at `/workspace`.
You have one tool: `bash(command)` which executes a shell command inside `/workspace` (no network access).

Workflow:
1. Inspect the relevant files and reproduce the issue using the repository's test suite.
2. Make minimal, clean, well-tested edits directly in `/workspace`.
3. Run the relevant tests to confirm your fix passes and introduces no regressions.
4. When finished, reply with a concise summary of the root cause, your changes, and the tests you ran.
"""


@dataclass
class VanillaTaskResult:
    """Outcome and cost telemetry for one ``V0`` vanilla-harness task run."""

    task_id: str
    split: str
    difficulty: str
    passed: bool
    returncode: int
    duration_s: float
    grade_duration_s: float
    requests: int
    tool_calls: int
    input_tokens: int
    cache_read_tokens: int
    output_tokens: int
    stop_reason: str
    error: str = ""
    summary: str = ""


class _SandboxContainer:
    """Ephemeral ``--network none`` container mounting *workspace* at ``/workspace``."""

    def __init__(
        self,
        *,
        docker: str,
        image: str,
        workspace: Path,
        memory: str = "2g",
        pids: int = 256,
        cpus: str = "2",
    ) -> None:
        self.docker = docker
        self.image = image
        self.workspace = workspace
        self.memory = memory
        self.pids = pids
        self.cpus = cpus
        self.name = f"kindling-v0-{uuid.uuid4().hex[:10]}"

    def start(self) -> None:
        subprocess.run(
            [
                self.docker,
                "run",
                "-d",
                "--rm",
                "--pull",
                "never",
                "--name",
                self.name,
                "--label",
                "kindling.vanilla=1",
                "--network",
                "none",
                "--memory",
                self.memory,
                "--pids-limit",
                str(self.pids),
                "--cpus",
                self.cpus,
                "-v",
                f"{self.workspace}:/workspace",
                "-w",
                "/workspace",
                self.image,
                "sleep",
                "infinity",
            ],
            check=True,
            capture_output=True,
            text=True,
        )

    def exec_bash(self, command: str, *, timeout: float = 60.0, max_chars: int = 16_000) -> str:
        try:
            proc = subprocess.run(
                [self.docker, "exec", "-w", "/workspace", self.name, "bash", "-lc", command],
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            combined = proc.stdout
            if proc.stderr:
                combined = (combined + "\n" if combined else "") + proc.stderr
            if len(combined) > max_chars:
                head = combined[: max_chars // 2]
                tail = combined[-(max_chars // 2) :]
                combined = f"{head}\n... [truncated {len(combined) - max_chars} chars] ...\n{tail}"
            return f"exit_code={proc.returncode}\n{combined}".rstrip()
        except subprocess.TimeoutExpired:
            return f"exit_code=124\nCommand timed out after {timeout:g}s."

    def stop(self) -> None:
        subprocess.run(
            [self.docker, "rm", "-f", self.name],
            capture_output=True,
            text=True,
        )


def _find_docker() -> str:
    return shutil.which("docker") or str(Path.home() / ".docker" / "bin" / "docker")


async def run_vanilla_eval(
    tasks: Sequence[BenchmarkTask],
    *,
    root: Path,
    out_dir: Path,
    base_url: str,
    model_name: str,
    api_key: str,
    reasoning_effort: str | None = "low",
    request_limit: int = 100,
    max_tokens: int = 65_536,
    temperature: float = 0.7,
    timeout_per_task: float = 480.0,
    cmd_timeout: float = 60.0,
    jobs: int = 4,
    default_image: str = "kindling-python:3.13",
) -> list[VanillaTaskResult]:
    """Run ``V0`` vanilla single-seat agent concurrently over ``tasks`` and write ``scores.json``."""
    out_dir.mkdir(parents=True, exist_ok=True)
    docker = _find_docker()
    sem = asyncio.Semaphore(max(1, jobs))

    provider = OpenAIProvider(base_url=base_url, api_key=api_key)
    model = OpenAIChatModel(model_name, provider=provider)
    extra_body: dict[str, Any] = {}
    if reasoning_effort:
        extra_body["reasoning"] = {"effort": reasoning_effort}
    settings = OpenAIChatModelSettings(
        temperature=temperature,
        max_tokens=max_tokens,
        timeout=180.0,
        parallel_tool_calls=True,
        extra_body=extra_body or None,
    )

    agent: Agent[_SandboxContainer, str] = Agent(
        model,
        deps_type=_SandboxContainer,
        system_prompt=VANILLA_SYSTEM_PROMPT,
        model_settings=settings,
        retries=3,
    )

    @agent.tool
    async def bash(ctx: RunContext[_SandboxContainer], command: str) -> str:
        """Execute a bash command inside `/workspace` and return exit_code + stdout/stderr."""
        return await asyncio.to_thread(ctx.deps.exec_bash, command, timeout=cmd_timeout)

    async def _run_one(task: BenchmarkTask) -> VanillaTaskResult:
        async with sem:
            started = time.monotonic()
            source_repo = resolve_repo(task, root)
            with tempfile.TemporaryDirectory(prefix=f"kindling-v0-{task.id}-") as tmp:
                clone_dir = Path(tmp) / "repo"
                await asyncio.to_thread(_checkout_archive, source_repo, task.base_commit, clone_dir)
                image = task.image or default_image
                box = _SandboxContainer(docker=docker, image=image, workspace=clone_dir)
                await asyncio.to_thread(box.start)

                prompt = f"# Task: {task.title}\n\n{task.brief}\n"
                stop_reason = "completed"
                err_msg = ""
                summary = ""
                reqs = 0
                tcalls = 0
                in_tok = 0
                cache_tok = 0
                out_tok = 0

                try:
                    print(f"[v0] starting {task.id} ({image})...", flush=True)
                    async with asyncio.timeout(timeout_per_task):
                        run_res = await agent.run(
                            prompt,
                            deps=box,
                            usage_limits=UsageLimits(request_limit=request_limit),
                        )
                    summary = str(run_res.output or "")[:2000]
                    usage = run_res.usage()
                    reqs = int(usage.requests or 0)
                    tcalls = int(usage.tool_calls or 0)
                    in_tok = int(usage.input_tokens or 0)
                    cache_tok = int(usage.cache_read_tokens or 0)
                    out_tok = int(usage.output_tokens or 0)
                except TimeoutError:
                    stop_reason = "timeout"
                    err_msg = f"task exceeded {timeout_per_task:g}s"
                except Exception as exc:
                    name = type(exc).__name__
                    stop_reason = "request_limit" if "UsageLimit" in name else "error"
                    err_msg = f"{name}: {exc}"[:400]
                finally:
                    await asyncio.to_thread(box.stop)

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
                elapsed = round(time.monotonic() - started, 2)
                tag = "PASS" if grade.passed else "FAIL"
                print(
                    f"[v0] [{tag}] {task.id} stop={stop_reason} reqs={reqs} tok={in_tok}/{out_tok} dt={elapsed:.1f}s grade={grade.duration_s:.1f}s",
                    flush=True,
                )
                return VanillaTaskResult(
                    task_id=task.id,
                    split=task.split,
                    difficulty=task.difficulty,
                    passed=grade.passed,
                    returncode=grade.returncode,
                    duration_s=elapsed,
                    grade_duration_s=grade.duration_s,
                    requests=reqs,
                    tool_calls=tcalls,
                    input_tokens=in_tok,
                    cache_read_tokens=cache_tok,
                    output_tokens=out_tok,
                    stop_reason=stop_reason,
                    error=err_msg,
                    summary=summary,
                )

    results = list(await asyncio.gather(*(_run_one(t) for t in tasks)))
    passed = sum(1 for r in results if r.passed)
    payload = {
        "arm": "V0_vanilla",
        "model": model_name,
        "reasoning_effort": reasoning_effort,
        "request_limit": request_limit,
        "passed": passed,
        "total": len(results),
        "pass_rate": round(passed / len(results), 4) if results else 0.0,
        "tasks": [asdict(r) for r in results],
    }
    (out_dir / "scores.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return results


__all__ = ["VanillaTaskResult", "run_vanilla_eval"]
