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
import subprocess
from dataclasses import dataclass, replace
from pathlib import Path

from tinderbox.host import TransientError

DOCKER = "docker"
"""Default Docker CLI binary name (resolved on ``PATH`` unless overridden)."""
LABEL = "kindling.deployment"
"""Docker label identifying containers owned by a Kindling deployment."""
SHELL = "/bin/sh"
LOCALE = "C.UTF-8"
SCRATCH = "128m"
"""Size cap for the in-memory ``/tmp`` mount (counted against the memory limit)."""
CAP = 16_000
"""Maximum trailing output bytes retained per command."""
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
    """Process exit code, or ``None`` if killed at the time limit."""
    output: str
    """Combined stdout and stderr, truncated to the trailing ``CAP`` bytes."""
    cut: int
    """Number of leading output bytes dropped by truncation."""
    limit: float
    memory: bool = False
    """True if cgroup ``oom_kill`` increased while the command ran."""
    again: bool = False
    """True if the container was cleared of background processes and the command retried."""

    @property
    def ended(self) -> bool:
        """Return whether the command was terminated at its time limit."""
        return self.status is None

    def said(self) -> str:
        """Format the command result for LLM tools and check-result views."""
        if self.ended:
            head = f"ended: the command did not finish within {self.limit:g} seconds, and it was ended with every process in its container"
        else:
            head = f"exit status {self.status}"
        if self.memory:
            head += "\nkilled: a process went over the container's memory limit, and the system killed it"
        if self.again:
            head = "the command could not start, because the container had no process left: every process that earlier commands left running was ended first\n" + head
        if self.cut:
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

    # -- container naming -------------------------------------------------------------

    def name(self, kind: str, task: str) -> str:
        """Return the container name for *task* and dispatch *kind* (for example ``work`` or ``check``)."""
        return f"kindling-{self.deployment}-{kind}-{task}"

    def labels(self) -> list[str]:
        return ["--label", f"{LABEL}={self.deployment}"]

    # -- confinement flags ------------------------------------------------------------

    def limits(self) -> list[str]:
        """Return memory, swap, PID, and CPU limit flags."""
        rules = self.rules
        return ["--memory", rules.memory, "--memory-swap", rules.memory, "--pids-limit", str(rules.processes), "--cpus", f"{rules.processors:g}"]

    def network(self) -> list[str]:
        """Return flags disabling container networking."""
        return ["--network", "none"]

    def filesystem(self) -> list[str]:
        """Return flags for a read-only root filesystem and size-capped ``/tmp`` tmpfs."""
        return ["--read-only", "--tmpfs", f"/tmp:rw,nosuid,nodev,size={self.rules.scratch},mode=1777"]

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

    def environment(self) -> list[str]:
        """Return container environment flags for ``HOME``, ``TMPDIR``, and ``C.UTF-8`` locale."""
        given = {"HOME": "/tmp", "TMPDIR": "/tmp", "LANG": LOCALE, "LC_ALL": LOCALE}
        return [argument for name, value in given.items() for argument in ("--env", f"{name}={value}")]

    def argv(self, name: str, image: str, place: Place) -> list[str]:
        """Build the ``docker run`` argument vector for container *name*."""
        place = place.resolved()
        return [
            "run", "--detach", "--pull", "never", "--name", name, *self.labels(),
            *self.limits(), *self.network(), *self.filesystem(), *self.mounts(place), *self.privileges(), *self.environment(),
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

    async def start(self, name: str, image: str, place: Place) -> None:
        """Start container *name* from *image*, raising ``ContainerNotStarted`` on failure."""
        called = await self.call(*self.argv(name, image, place))
        if called.status != 0:
            raise ContainerNotStarted(f"docker did not start the container {name}: {called.err.strip() or called.out.strip()}")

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

    async def run(self, name: str, command: str, cwd: Path, limit: float) -> Ran:
        """Execute *command* via ``/bin/sh -c`` in container *name* under *cwd*
        with a *limit*-second timeout.

        On timeout, kills all non-PID-1 processes in the container. If the
        container is running but out of PIDs, kills lingering background
        processes and retries once (setting ``Ran.again = True``).
        """
        try:
            return await self.once(name, command, cwd, limit)
        except NotStarted:
            if not await self.running(name):
                raise
            await self.end(name)
            ran = await self.once(name, command, cwd, limit)
            return replace(ran, again=True)

    async def running(self, name: str) -> bool:
        called = await self.call("inspect", "--format", "{{.State.Running}}", name)
        return called.status == 0 and called.out.strip() == "true"

    async def once(self, name: str, command: str, cwd: Path, limit: float) -> Ran:
        program = self.found()
        if program is None:
            raise NoSandbox(f"the program {self.program!r} is not there")
        before = await self.killed(name)
        process = await asyncio.create_subprocess_exec(
            program, "exec", "--workdir", str(cwd), name, SHELL, "-c", WRAPPER, "kindling", command,
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )  # fmt: skip
        assert process.stdout is not None and process.stderr is not None
        tail, errors = Tail(self.cap), Tail(self.cap)
        reading = asyncio.gather(tail.read(process.stdout), errors.read(process.stderr))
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
        output = bytes(tail.kept).decode("utf-8", errors="replace")
        said = bytes(errors.kept).decode("utf-8", errors="replace")
        if ended:
            return Ran(command=command, status=None, output=output, cut=tail.total - len(tail.kept), limit=limit)
        if said.split("\n", 1)[0] != STARTED:
            # Wrapper failed to execute (container missing or PID limit reached); surface Docker's stderr.
            raise NotStarted(f"the command was not started in the container {name}: {(said + output).strip() or f'docker exec ended with {process.returncode}'}")
        assert process.returncode is not None
        after = await self.killed(name)
        memory = before is not None and after is not None and after > before
        return Ran(command=command, status=process.returncode, output=output, cut=tail.total - len(tail.kept), limit=limit, memory=memory)

    async def killed(self, name: str) -> int | None:
        """Read the cgroup ``oom_kill`` count for container *name*, or return ``None`` if unavailable."""
        called = await self.call("exec", name, SHELL, "-c", KILLED)
        count = called.out.strip()
        return int(count) if called.status == 0 and count.isdigit() else None
