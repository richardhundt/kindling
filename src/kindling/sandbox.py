"""Docker container sandbox for worker, check, and conflict-resolution dispatches.

``Workshop`` creates one isolated container per dispatch (in its ``Dispatching``
middleware), runs commands inside it via ``docker exec``, and removes it when
the dispatch ends.

Each container mounts only its ``Place``:
- the task workspace read-write at its exact host path (required by git worktrees);
- the workspace ``.git`` pointer file read-only over it;
- the base project repository read-only at its host path.

Each confinement rule lives in its own method on ``Containers`` so subclasses
can override individual rules:

    limits        memory cap (with no swap), PID limit, CPU limit
    network       disabled (--network none)
    filesystem    read-only root image plus a size-capped tmpfs at /tmp (also HOME)
    mounts        workspace (rw), workspace/.git (ro), base repository (ro)
    privileges    all Linux capabilities dropped, no-new-privileges, host UID:GID
    environment   HOME=/tmp, TMPDIR=/tmp, C.UTF-8 locale

PID 1 inside the container idles, reaps zombies, and handles ``SIGUSR1`` by
sending ``SIGKILL`` to every other process via the shell builtin ``kill``
(which works even when the container hits its PID limit). Background processes
survive across commands within the same dispatch and die when the container is
removed.

Containers are labeled ``kindling.deployment=<id>`` (hashed from the workspace
root) and named ``kindling-<id>-<kind>-<task>``. Only containers matching that
label are listed or removed, and images are never pulled. Fails closed when
Docker is unavailable.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import shutil
import tomllib
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from tinderbox.host import TransientError

DOCKER = "docker"
"""Default Docker CLI binary name (resolved on ``PATH`` unless overridden)."""
LABEL = "kindling.deployment"
"""Docker label identifying containers owned by a Kindling deployment."""
TOOLS_LABEL = "kindling.tools"
"""Optional Docker image label listing preinstalled toolchain commands (space- or comma-separated)."""
SHELL = "/bin/sh"
LOCALE = "C.UTF-8"
SCRATCH = "128m"
"""Size cap for the in-memory ``/tmp`` mount (counted against the memory limit)."""
CAP = 16_000
"""Maximum output bytes retained inline per command."""
HEAD_CAP = 6_000
"""Default leading bytes retained when head+tail truncation is enabled."""
LOG_CAP = 4_000_000
"""Maximum bytes persisted to a container ``/tmp/kindling-run-*.log`` file."""
DRAIN = 5.0
"""Grace seconds to drain command stdout/stderr after timeout termination."""
CALL = 60.0
"""Timeout in seconds for non-exec Docker CLI calls (start, inspect, rm)."""
END = "USR1"
"""Signal sent to container PID 1 to kill all other processes in the container."""
FIRST = 'trap "kill -KILL -1" USR1; while :; do sleep 2147483647 & wait; done'
"""Container PID 1 command; ``kill -KILL -1`` kills all processes except PID 1."""
STARTED = "kindling-started"
WRAPPER = f'echo {STARTED} >&2; exec /bin/sh -c "$1" 2>&1'
"""Command wrapper passed to ``docker exec``.

Writes ``STARTED`` to stderr to confirm the container had a free PID slot, then
``exec``s the target command with stderr redirected to stdout so the command
cannot spoof ``STARTED`` or alter the exit code reported by ``docker exec``.
"""
ASYNC_WRAPPER = (
    f'echo {STARTED} >&2; '
    'log="$2"; rc="$2.exit"; wait_ms="$3"; '
    'rm -f "$log" "$rc"; '
    '( /bin/sh -c "$1"; echo $? > "$rc" ) >"$log" 2>&1 </dev/null & '
    'pid=$!; echo "PID=$pid"; '
    'elapsed=0; '
    'while [ "$elapsed" -lt "$wait_ms" ]; do '
    '  if [ -f "$rc" ] || ! kill -0 "$pid" 2>/dev/null; then break; fi; '
    '  sleep 0.1 2>/dev/null || sleep 1; '
    '  elapsed=$((elapsed + 100)); '
    'done; '
    'if [ -f "$rc" ]; then '
    '  read -r code < "$rc" || code=1; echo "DONE=$code"; '
    'elif ! kill -0 "$pid" 2>/dev/null; then '
    '  echo "DONE=137"; '
    'else '
    '  echo "RUNNING"; '
    'fi'
)
"""POSIX ``/bin/sh`` wrapper for detachable commands (``async_after_ms``).

Launches the command redirected to ``$log`` (and exit code written to
``$log.exit``), waits up to ``$wait_ms`` milliseconds in 100 ms steps, and
reports ``PID=<pid>`` plus either ``DONE=<code>`` or ``RUNNING`` without
killing still-running background work.
"""
KILLED = 'while read -r key value; do if [ "$key" = oom_kill ]; then echo "$value"; fi; done < /sys/fs/cgroup/memory.events'
"""Shell-builtin snippet that reads the container's cgroup ``oom_kill`` counter."""
MEMORY = re.compile(r"[1-9][0-9]*[bkmg]?")
"""Docker memory limit pattern (for example ``1g`` or ``512m``)."""


class SandboxError(Exception):
    """Base exception for container sandbox errors."""


class NoSandbox(SandboxError):
    """Raised when the Docker CLI is missing or the Docker daemon is unreachable."""


class NoImage(SandboxError):
    """Raised when a configured Docker image is not present locally (images are never pulled)."""


class BadLimit(SandboxError):
    """Raised when a configured container resource limit is invalid for Docker."""


class ContainerNotStarted(SandboxError, TransientError):
    """Raised when ``docker run`` fails to start a dispatch container.

    Subclasses ``TransientError`` so Tinderbox's ``RetryPolicy`` retries the
    turn and parks it automatically without needing a custom runtime plugin.
    """


class NotStarted(SandboxError):
    """Raised when ``docker exec`` cannot launch a command (missing container or exhausted PIDs)."""


class DockerFailed(SandboxError):
    """Raised when a Docker CLI invocation fails or times out."""


def deployment_of(workspaces: Path) -> str:
    """Return a 12-character hex deployment ID hashed from the resolved workspace root."""
    return hashlib.sha256(str(workspaces.resolve()).encode("utf-8")).hexdigest()[:12]


_PY_META_DIR = "/tmp/.kindling-pymeta"
_PY_ENTRY_POINTS_SNIPPET = (
    "import importlib.metadata as m, pathlib, re, tomllib; "
    "p = pathlib.Path('pyproject.toml'); "
    "data = tomllib.loads(p.read_text('utf-8')); "
    "proj = data.get('project') or {}; "
    "eps = proj.get('entry-points') or {}; "
    "raw = str(proj.get('name') or ''); "
    "already = False; "
    "exec('try:\\n m.distribution(raw)\\n already = True\\nexcept Exception:\\n pass') if raw else None; "
    "norm = re.sub(r'[-_. ]+', '_', raw) if raw else ''; "
    "ver = str(proj.get('version') or '0.0.0'); "
    "d = pathlib.Path('/tmp/.kindling-pymeta') / f'{norm}-{ver}.dist-info'; "
    "((d.mkdir(parents=True, exist_ok=True), "
    "(d / 'METADATA').write_text(f'Metadata-Version: 2.1\\nName: {raw}\\nVersion: {ver}\\n', 'utf-8'), "
    "(d / 'entry_points.txt').write_text('\\n'.join(f'[{g}]\\n' + '\\n'.join(f'{k} = {v}' for k, v in mp.items()) for g, mp in eps.items()) + '\\n', 'utf-8')) "
    "if (eps and norm and not already) else None)"
)
_PY_ENTRY_POINTS_SETUP_CMD = (
    f'if [ -f pyproject.toml ] && command -v python3 >/dev/null 2>&1; then python3 -c "{_PY_ENTRY_POINTS_SNIPPET}"; fi'
)


def python_entry_points_setup(
    repo_path: str | Path | None,
    *,
    existing_env: Mapping[str, str] | None = None,
    existing_setup: Sequence[str] = (),
) -> tuple[dict[str, str], tuple[str, ...]]:
    """Augment container ``(env, setup)`` so Python repos declaring ``[project.entry-points]``
    expose their entry points offline via ``/tmp/.kindling-pymeta`` when not preinstalled."""
    env = dict(existing_env or {})
    setup = list(existing_setup)
    if repo_path is None:
        return env, tuple(setup)
    repo_dir = Path(repo_path)
    pyproject = repo_dir / "pyproject.toml"
    if not pyproject.is_file():
        return env, tuple(setup)
    try:
        parsed = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    except Exception:
        return env, tuple(setup)
    entry_points = (parsed.get("project") or {}).get("entry-points")
    if not isinstance(entry_points, dict) or not entry_points:
        return env, tuple(setup)

    src_part = "src" if (repo_dir / "src").is_dir() else "."
    parts = [p for p in env.get("PYTHONPATH", "").split(":") if p]
    if src_part not in parts:
        parts.insert(0, src_part)
    if _PY_META_DIR not in parts:
        parts.append(_PY_META_DIR)
    env["PYTHONPATH"] = ":".join(parts)
    if _PY_ENTRY_POINTS_SETUP_CMD not in setup:
        setup.insert(0, _PY_ENTRY_POINTS_SETUP_CMD)
    return env, tuple(setup)


@dataclass(frozen=True)
class Rules:
    """Resource limits applied to every sandbox container."""

    memory: str = "1g"
    """Memory limit in Docker syntax (swap is capped equal to memory)."""
    processes: int = 256
    processors: float = 2.0
    scratch: str = SCRATCH

    def checked(self) -> Rules:
        """Validate resource limits and return ``self``, or raise ``BadLimit``."""
        if MEMORY.fullmatch(self.memory) is None or MEMORY.fullmatch(self.scratch) is None:
            raise BadLimit(f"a memory limit is a number with b, k, m or g after it: {self.memory!r}, {self.scratch!r}")
        if self.processes < 1 or self.processors <= 0:
            raise BadLimit(f"processes is 1 or more and processors more than 0: {self.processes}, {self.processors}")
        return self


@dataclass(frozen=True)
class Place:
    """Host paths bind-mounted into a sandbox container."""

    workspace: Path
    """Task worktree directory, mounted read-write."""
    repository: Path
    """Base git repository directory, mounted read-only."""

    def resolved(self) -> Place:
        return Place(self.workspace.resolve(), self.repository.resolve())


@dataclass(frozen=True)
class Ran:
    """Result of executing one shell command inside a container."""

    command: str
    status: int | None
    """Process exit code, or ``None`` if killed at the time limit or detached."""
    output: str
    """Combined stdout and stderr (inline slice, capped to ``CAP`` bytes)."""
    cut: int
    """Number of output bytes omitted from the inline slice."""
    limit: float
    memory: bool = False
    """True if cgroup ``oom_kill`` increased while the command ran."""
    again: bool = False
    """True if the container was cleared of background processes and the command retried."""
    log_path: str | None = None
    """In-container ``/tmp/...`` path where full output was persisted (if saved)."""
    pid: int | None = None
    """In-container PID when the command detached to background."""
    detached: bool = False
    """True when the command is still running in the background after ``async_after_ms``."""
    head_tail: bool = False
    """True when ``output`` retains both head and tail slices around omitted middle bytes."""

    @property
    def ended(self) -> bool:
        """Return whether the command was terminated at its time limit."""
        return self.status is None and not self.detached

    def said(self) -> str:
        """Format the command result for LLM tools and check-result views."""
        if self.detached:
            head = (
                f"backgrounded: command is still running after {self.limit:g}s and moved to background\n"
                f"pid: {self.pid}\n"
                f"log: {self.log_path}\n"
                f"(inspect with `tail -n 100 {self.log_path}`, check completion via `cat {self.log_path}.exit 2>/dev/null`, or stop with `kill {self.pid}`)"
            )
        elif self.ended:
            head = f"ended: the command did not finish within {self.limit:g} seconds, and it was ended with every process in its container"
        else:
            head = f"exit status {self.status}"
        if self.memory:
            head += "\nkilled: a process went over the container's memory limit, and the system killed it"
        if self.again:
            head = "the command could not start, because the container had no process left: every process that earlier commands left running was ended first\n" + head
        if self.cut:
            if self.head_tail:
                loc = f"; full output saved to {self.log_path}" if self.log_path else ""
                head += f"\n({self.cut} middle bytes of output are omitted{loc})"
            else:
                head += f"\n(the first {self.cut} bytes of the output are not shown)"
        return f"{head}\n{self.output}"


class Tail:
    """Rolling buffer retaining the last *cap* bytes of a stream plus total byte count."""

    def __init__(self, cap: int) -> None:
        self.cap = cap
        self.kept = bytearray()
        self.total = 0

    async def read(self, stream: asyncio.StreamReader) -> None:
        while chunk := await stream.read(65536):
            self.total += len(chunk)
            self.kept += chunk
            if len(self.kept) > self.cap:
                del self.kept[: len(self.kept) - self.cap]


class HeadTail:
    """Stream buffer retaining both the leading *head_cap* and trailing *tail_cap* bytes,
    plus an optional capped full copy for saving to an in-container log file."""

    def __init__(self, head_cap: int, tail_cap: int, *, full_cap: int = 0) -> None:
        self.head_cap = max(0, head_cap)
        self.tail_cap = max(1, tail_cap)
        self.full_cap = max(0, full_cap)
        self.head = bytearray()
        self.tail = bytearray()
        self.full = bytearray()
        self.total = 0

    def feed(self, chunk: bytes) -> None:
        if not chunk:
            return
        self.total += len(chunk)
        if self.full_cap and len(self.full) < self.full_cap:
            take = self.full_cap - len(self.full)
            self.full += chunk[:take]
        if len(self.head) < self.head_cap:
            need = self.head_cap - len(self.head)
            self.head += chunk[:need]
            overflow = chunk[need:]
        else:
            overflow = chunk
        if overflow:
            self.tail += overflow
            if len(self.tail) > self.tail_cap:
                del self.tail[: len(self.tail) - self.tail_cap]

    async def read(self, stream: asyncio.StreamReader) -> None:
        while chunk := await stream.read(65536):
            self.feed(chunk)

    @property
    def cut(self) -> int:
        return max(0, self.total - len(self.head) - len(self.tail))

    def render(self, log_path: str | None = None) -> str:
        if self.cut == 0:
            return (bytes(self.head) + bytes(self.tail)).decode("utf-8", errors="replace")
        head_s = bytes(self.head).decode("utf-8", errors="replace")
        tail_s = bytes(self.tail).decode("utf-8", errors="replace")
        loc = f"; full output saved to {log_path}" if log_path else ""
        marker = f"\n... [{self.cut} bytes omitted{loc}] ...\n"
        return head_s + marker + tail_s


@dataclass(frozen=True)
class Called:
    status: int
    out: str
    err: str


class Containers:
    """Docker CLI wrapper managing lifecycle and command execution for one
    deployment's sandbox containers."""

    def __init__(self, deployment: str, program: str = DOCKER, rules: Rules = Rules(), cap: int = CAP) -> None:
        self.deployment = deployment
        self.program = os.path.expanduser(program)
        self.rules = rules.checked()
        self.cap = cap
        self._tools_cache: dict[str, list[str]] = {}

    # -- availability checks ----------------------------------------------------------

    def found(self) -> str | None:
        """Return the resolved path to the Docker CLI binary, or ``None``."""
        return shutil.which(self.program)

    def available(self) -> bool:
        """Return whether the Docker CLI exists and its daemon responds."""
        program = self.found()
        if program is None:
            return False
        done = subprocess.run([program, "version", "--format", "{{.Server.Version}}"], capture_output=True, text=True, timeout=CALL, stdin=subprocess.DEVNULL)
        return done.returncode == 0

    def required(self) -> None:
        if not self.available():
            raise NoSandbox(f"no command runs: the program {self.program!r} is not there, or its daemon does not answer")

    def has(self, image: str) -> bool:
        """Return whether *image* exists locally (never pulls from a registry)."""
        program = self.found()
        assert program is not None, "has is asked after available"
        return subprocess.run([program, "image", "inspect", "--format", "{{.Id}}", image], capture_output=True, timeout=CALL, stdin=subprocess.DEVNULL).returncode == 0

    def image_tools(self, image: str) -> list[str]:
        """Return preinstalled tool names declared via ``LABEL kindling.tools=...`` on *image* (cached)."""
        if image in self._tools_cache:
            return list(self._tools_cache[image])
        program = self.found()
        if program is None:
            return []
        fmt = f'{{{{index .Config.Labels "{TOOLS_LABEL}"}}}}'
        done = subprocess.run(
            [program, "image", "inspect", "--format", fmt, image],
            capture_output=True,
            text=True,
            timeout=CALL,
            stdin=subprocess.DEVNULL,
        )
        raw = done.stdout.strip() if done.returncode == 0 else ""
        if not raw or raw == "<no value>":
            tools: list[str] = []
        else:
            tools = [tok for tok in re.split(r"[\s,]+", raw) if tok]
        self._tools_cache[image] = tools
        return list(tools)

    # -- container naming -------------------------------------------------------------

    def name(self, kind: str, task: str) -> str:
        """Return the container name for *task* and dispatch *kind* (for example ``work`` or ``check``)."""
        return f"kindling-{self.deployment}-{kind}-{task}"

    def labels(self) -> list[str]:
        return ["--label", f"{LABEL}={self.deployment}"]

    # -- confinement flags ------------------------------------------------------------

    def limits(self, rules: Rules | None = None) -> list[str]:
        """Return memory, swap, PID, and CPU limit flags."""
        eff = (rules or self.rules).checked()
        return ["--memory", eff.memory, "--memory-swap", eff.memory, "--pids-limit", str(eff.processes), "--cpus", f"{eff.processors:g}"]

    def network(self) -> list[str]:
        """Return flags disabling container networking."""
        return ["--network", "none"]

    def filesystem(self, rules: Rules | None = None) -> list[str]:
        """Return flags for a read-only root filesystem and size-capped ``/tmp`` tmpfs."""
        eff = (rules or self.rules).checked()
        return ["--read-only", "--tmpfs", f"/tmp:rw,nosuid,nodev,size={eff.scratch},mode=1777"]

    def mounts(self, place: Place) -> list[str]:
        """Return bind-mount flags for the workspace (rw), ``.git`` pointer (ro), and base repo (ro)."""
        mounts = [f"type=bind,src={place.workspace},dst={place.workspace}"]
        git = place.workspace / ".git"
        if git.exists():
            mounts.append(f"type=bind,src={git},dst={git},readonly")
        mounts.append(f"type=bind,src={place.repository},dst={place.repository},readonly")
        return [argument for mount in mounts for argument in ("--mount", mount)]

    def privileges(self) -> list[str]:
        """Return flags dropping all capabilities, blocking privilege escalation, and running as host UID:GID."""
        return ["--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--user", f"{os.getuid()}:{os.getgid()}"]

    def environment(self, extra_env: Mapping[str, str] | None = None) -> list[str]:
        """Return container environment flags for ``HOME``, ``TMPDIR``, ``C.UTF-8`` locale, and per-repo overrides."""
        given: dict[str, str] = {"HOME": "/tmp", "TMPDIR": "/tmp", "LANG": LOCALE, "LC_ALL": LOCALE}
        if extra_env:
            given.update({str(k): str(v) for k, v in extra_env.items()})
        return [argument for name, value in given.items() for argument in ("--env", f"{name}={value}")]

    def argv(
        self,
        name: str,
        image: str,
        place: Place,
        *,
        rules: Rules | None = None,
        extra_env: Mapping[str, str] | None = None,
    ) -> list[str]:
        """Build the ``docker run`` argument vector for container *name*."""
        place = place.resolved()
        return [
            "run", "--detach", "--pull", "never", "--name", name, *self.labels(),
            *self.limits(rules), *self.network(), *self.filesystem(rules), *self.mounts(place), *self.privileges(), *self.environment(extra_env),
            "--workdir", str(place.workspace), image, SHELL, "-c", FIRST,
        ]  # fmt: skip

    # -- lifecycle and exec -----------------------------------------------------------

    async def call(self, *arguments: str, limit: float = CALL) -> Called:
        """Run one Docker CLI command. On cancellation, waits for completion so
        any container created by the call can be cleaned up reliably."""
        program = self.found()
        if program is None:
            raise NoSandbox(f"the program {self.program!r} is not there")
        process = await asyncio.create_subprocess_exec(program, *arguments, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        communicating = asyncio.ensure_future(process.communicate())
        try:
            async with asyncio.timeout(limit):
                out, err = await asyncio.shield(communicating)
        except TimeoutError:
            process.kill()
            await communicating
            raise DockerFailed(f"docker {arguments[0]} did not end within {limit:g} seconds") from None
        except asyncio.CancelledError:
            await asyncio.wait({communicating}, timeout=limit)
            raise
        assert process.returncode is not None
        return Called(process.returncode, out.decode("utf-8", errors="replace"), err.decode("utf-8", errors="replace"))

    async def start(
        self,
        name: str,
        image: str,
        place: Place,
        *,
        rules: Rules | None = None,
        extra_env: Mapping[str, str] | None = None,
        setup: Sequence[str] = (),
    ) -> None:
        """Start container *name* from *image*, run optional offline *setup* commands,
        and raise ``ContainerNotStarted`` on failure."""
        called = await self.call(*self.argv(name, image, place, rules=rules, extra_env=extra_env))
        if called.status != 0:
            raise ContainerNotStarted(f"docker did not start the container {name}: {called.err.strip() or called.out.strip()}")
        for step in setup:
            cmd = step.strip()
            if not cmd:
                continue
            ran = await self.run(name, cmd, place.resolved().workspace, CALL)
            if ran.status != 0:
                await self.remove(name)
                raise ContainerNotStarted(f"container setup step failed in {name} ({cmd!r}): {ran.said()}")

    async def remove(self, name: str) -> None:
        """Force-remove container *name* if it exists and carries this deployment's
        label; containers belonging to other deployments are never touched."""
        found = await self.call("ps", "--all", "--quiet", "--no-trunc", "--filter", f"name=^/{name}$", "--filter", f"label={LABEL}={self.deployment}")
        if found.status != 0:
            raise DockerFailed(f"docker did not list the container {name}: {found.err.strip()}")
        for id in found.out.split():
            called = await self.call("rm", "--force", id)
            if called.status != 0 and "No such container" not in called.err:
                raise DockerFailed(f"docker did not remove {name}: {called.err.strip()}")

    async def names(self) -> list[str]:
        """Return sorted names of all containers (running or stopped) labeled for this deployment."""
        called = await self.call("ps", "--all", "--filter", f"label={LABEL}={self.deployment}", "--format", "{{.Names}}")
        if called.status != 0:
            raise DockerFailed(f"docker did not list the containers: {called.err.strip()}")
        return sorted(called.out.split())

    async def remove_left(self) -> list[str]:
        """Remove all leftover containers for this deployment and return their names."""
        left = await self.names()
        for name in left:
            await self.remove(name)
        return left

    async def end(self, name: str) -> None:
        """Send ``SIGUSR1`` to container *name* to kill all processes except PID 1."""
        await self.call("kill", "--signal", END, name)

    async def run(
        self,
        name: str,
        command: str,
        cwd: Path,
        limit: float,
        *,
        head_bytes: int = 0,
        log_path: str | None = None,
    ) -> Ran:
        """Execute *command* via ``/bin/sh -c`` in container *name* under *cwd*
        with a *limit*-second timeout.

        On timeout, kills all non-PID-1 processes in the container. If the
        container is running but out of PIDs, kills lingering background
        processes and retries once (setting ``Ran.again = True``).

        When *head_bytes* > 0, retains both leading and trailing output slices;
        when *log_path* is also provided and output exceeds ``self.cap``, writes
        the full (capped to ``LOG_CAP``) output into *log_path* inside the
        container so follow-up commands can inspect the omitted middle.
        """
        try:
            return await self.once(name, command, cwd, limit, head_bytes=head_bytes, log_path=log_path)
        except NotStarted:
            if not await self.running(name):
                raise
            await self.end(name)
            ran = await self.once(name, command, cwd, limit, head_bytes=head_bytes, log_path=log_path)
            return replace(ran, again=True)

    async def run_async(
        self,
        name: str,
        command: str,
        cwd: Path,
        wait_seconds: float,
        log_path: str,
        *,
        head_bytes: int = HEAD_CAP,
    ) -> Ran:
        """Execute *command* inside container *name* and detach it to background
        if still running after *wait_seconds*.

        Output is always streamed directly to *log_path* inside the container
        (with exit code written to ``<log_path>.exit`` on completion). If the
        command finishes within *wait_seconds*, returns its exit status and
        inline head+tail output; otherwise returns ``Ran(detached=True, pid=...,
        log_path=...)`` with partial output collected so far while the process
        continues running in the container.
        """
        try:
            return await self._once_async(name, command, cwd, wait_seconds, log_path, head_bytes=head_bytes)
        except NotStarted:
            if not await self.running(name):
                raise
            await self.end(name)
            ran = await self._once_async(name, command, cwd, wait_seconds, log_path, head_bytes=head_bytes)
            return replace(ran, again=True)

    async def running(self, name: str) -> bool:
        called = await self.call("inspect", "--format", "{{.State.Running}}", name)
        return called.status == 0 and called.out.strip() == "true"

    async def _write_container_file(self, name: str, path: str, data: bytes) -> bool:
        """Best-effort write of *data* to *path* (under ``/tmp``) inside container *name*."""
        program = self.found()
        if program is None:
            return False
        process = await asyncio.create_subprocess_exec(
            program, "exec", "-i", name, SHELL, "-c", 'cat > "$1"', "kindling", path,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        )  # fmt: skip
        try:
            async with asyncio.timeout(DRAIN):
                await process.communicate(input=data)
            return process.returncode == 0
        except TimeoutError:
            process.kill()
            await process.wait()
            return False

    async def _read_container_log(self, name: str, log_path: str, head_bytes: int) -> tuple[str, int]:
        """Read head+tail slice of *log_path* inside container *name*, returning ``(rendered, cut_bytes)``."""
        tail_bytes = max(1, self.cap - head_bytes)
        size_call = await self.call("exec", name, SHELL, "-c", 'wc -c < "$1" 2>/dev/null || echo 0', "kindling", log_path, limit=DRAIN)
        try:
            total = int(size_call.out.strip())
        except ValueError:
            total = 0
        if total == 0:
            return "", 0
        if total <= self.cap:
            got = await self.call("exec", name, SHELL, "-c", 'cat "$1" 2>/dev/null', "kindling", log_path, limit=DRAIN)
            return got.out, 0
        head_call = await self.call("exec", name, SHELL, "-c", 'head -c "$2" "$1" 2>/dev/null', "kindling", log_path, str(head_bytes), limit=DRAIN)
        tail_call = await self.call("exec", name, SHELL, "-c", 'tail -c "$2" "$1" 2>/dev/null', "kindling", log_path, str(tail_bytes), limit=DRAIN)
        cut = max(0, total - head_bytes - tail_bytes)
        marker = f"\n... [{cut} bytes omitted; full output saved to {log_path}] ...\n"
        return head_call.out + marker + tail_call.out, cut

    async def _once_async(
        self,
        name: str,
        command: str,
        cwd: Path,
        wait_seconds: float,
        log_path: str,
        *,
        head_bytes: int = HEAD_CAP,
    ) -> Ran:
        program = self.found()
        if program is None:
            raise NoSandbox(f"the program {self.program!r} is not there")
        before = await self.killed(name)
        wait_ms = max(100, int(round(wait_seconds * 1000)))
        process = await asyncio.create_subprocess_exec(
            program, "exec", "--workdir", str(cwd), name, SHELL, "-c", ASYNC_WRAPPER, "kindling", command, log_path, str(wait_ms),
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )  # fmt: skip
        communicating = asyncio.ensure_future(process.communicate())
        try:
            async with asyncio.timeout(wait_seconds + DRAIN + 2.0):
                out_b, err_b = await asyncio.shield(communicating)
        except TimeoutError:
            process.kill()
            out_b, err_b = await communicating
        except asyncio.CancelledError:
            process.kill()
            await asyncio.wait({communicating}, timeout=DRAIN)
            raise
        out = out_b.decode("utf-8", errors="replace")
        err = err_b.decode("utf-8", errors="replace")
        if err.split("\n", 1)[0] != STARTED:
            raise NotStarted(f"the command was not started in the container {name}: {(err + out).strip() or f'docker exec ended with {process.returncode}'}")

        pid: int | None = None
        done_code: int | None = None
        detached = False
        for line in out.splitlines():
            if line.startswith("PID="):
                try:
                    pid = int(line.split("=", 1)[1].strip())
                except ValueError:
                    pass
            elif line.startswith("DONE="):
                try:
                    done_code = int(line.split("=", 1)[1].strip())
                except ValueError:
                    done_code = 1
            elif line.strip() == "RUNNING":
                detached = True

        output, cut = await self._read_container_log(name, log_path, head_bytes)
        after = await self.killed(name)
        memory = before is not None and after is not None and after > before
        if detached:
            return Ran(
                command=command,
                status=None,
                output=output,
                cut=cut,
                limit=wait_seconds,
                memory=memory,
                log_path=log_path,
                pid=pid,
                detached=True,
                head_tail=True,
            )
        return Ran(
            command=command,
            status=done_code if done_code is not None else 0,
            output=output,
            cut=cut,
            limit=wait_seconds,
            memory=memory,
            log_path=log_path if cut > 0 else None,
            pid=pid,
            detached=False,
            head_tail=True,
        )

    async def once(
        self,
        name: str,
        command: str,
        cwd: Path,
        limit: float,
        *,
        head_bytes: int = 0,
        log_path: str | None = None,
    ) -> Ran:
        program = self.found()
        if program is None:
            raise NoSandbox(f"the program {self.program!r} is not there")
        before = await self.killed(name)
        process = await asyncio.create_subprocess_exec(
            program, "exec", "--workdir", str(cwd), name, SHELL, "-c", WRAPPER, "kindling", command,
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )  # fmt: skip
        assert process.stdout is not None and process.stderr is not None
        use_head_tail = head_bytes > 0
        if use_head_tail:
            buf: Tail | HeadTail = HeadTail(
                min(head_bytes, self.cap - 1),
                max(1, self.cap - min(head_bytes, self.cap - 1)),
                full_cap=LOG_CAP if log_path else 0,
            )
        else:
            buf = Tail(self.cap)
        errors = Tail(self.cap)
        reading = asyncio.gather(buf.read(process.stdout), errors.read(process.stderr))
        ended = False
        try:
            async with asyncio.timeout(limit):
                await process.wait()
        except TimeoutError:
            ended = True
            await self.end(name)
        except asyncio.CancelledError:
            # Dispatch cancelled; the caller removes the container along with its processes.
            process.kill()
            reading.cancel()
            raise
        # Wait briefly for stdout/stderr EOF in case a background process inherited the pipe.
        done, _ = await asyncio.wait({asyncio.ensure_future(process.wait())}, timeout=DRAIN)
        if not done:
            process.kill()
            await process.wait()
        finished, _ = await asyncio.wait({reading}, timeout=DRAIN)
        if not finished:
            reading.cancel()
        said = bytes(errors.kept).decode("utf-8", errors="replace")
        saved_log: str | None = None
        if isinstance(buf, HeadTail):
            cut = buf.cut
            if cut > 0 and log_path and buf.full:
                if await self._write_container_file(name, log_path, bytes(buf.full)):
                    saved_log = log_path
            output = buf.render(saved_log)
        else:
            output = bytes(buf.kept).decode("utf-8", errors="replace")
            cut = buf.total - len(buf.kept)
        if ended:
            return Ran(command=command, status=None, output=output, cut=cut, limit=limit, log_path=saved_log, head_tail=use_head_tail)
        if said.split("\n", 1)[0] != STARTED:
            # Wrapper failed to execute (container missing or PID limit reached); surface Docker's stderr.
            raise NotStarted(f"the command was not started in the container {name}: {(said + output).strip() or f'docker exec ended with {process.returncode}'}")
        assert process.returncode is not None
        after = await self.killed(name)
        memory = before is not None and after is not None and after > before
        return Ran(command=command, status=process.returncode, output=output, cut=cut, limit=limit, memory=memory, log_path=saved_log, head_tail=use_head_tail)

    async def killed(self, name: str) -> int | None:
        """Read the cgroup ``oom_kill`` count for container *name*, or return ``None`` if unavailable."""
        called = await self.call("exec", name, SHELL, "-c", KILLED)
        count = called.out.strip()
        return int(count) if called.status == 0 and count.isdigit() else None
