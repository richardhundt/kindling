"""A command in a Docker container: one container for each ask that runs
commands, made and removed by the workshop's listener of ``Dispatching``, and a
command run in it with ``docker exec`` (iteration 8).

A container is given one *place*: the workspace that its commands work in,
mounted to read and write at the same path as on the host, because a git
worktree records its absolute path; the workspace's ``.git`` file, mounted
read-only over it; and the project's repository, mounted read-only at its
host path, so that git in the container can read.  Nothing else of the host
is mounted.  One step for each rule, so that a subclass changes one:

    limits        memory, with no swap beyond it; processes; processors
    network       none
    filesystem    the image's files read-only; a temporary directory in memory, with a size limit,
                  which is the command's home
    mounts        the place, as above
    privileges    every capability dropped, no new privileges, the deployment's own user and not root
    environment   a home, a temporary directory and the locale

The container's first process waits and does nothing else.  It reaps what
is left to it, and on ``SIGUSR1`` it ends every other process of the
container with the shell's own ``kill``, which needs no free process: that
is how a command is ended at its time limit, also when the container is at
its limit of processes.  A process that a command leaves running lives
until the ask ends, when the container is removed.

Every container carries the label ``kindling.deployment`` with the id of
its deployment, made from the deployment's directory of workspaces, and a
name made from that id and the task: ``kindling-<id>-work-<task>`` for the
worker's asks, ``kindling-<id>-check-<task>`` for a check.  Only containers
with that label are listed or removed.  The image is never pulled.

It fails closed: ``available`` says whether there is a ``docker`` program
whose daemon answers, and nothing runs a command outside a container.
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
"""The program, found on ``PATH`` unless the deployment names a path."""
LABEL = "kindling.deployment"
"""The label that every container of Kindling's carries, with the id of its deployment."""
SHELL = "/bin/sh"
LOCALE = "C.UTF-8"
SCRATCH = "128m"
"""The size of the temporary directory in memory, which counts toward the memory limit."""
CAP = 16_000
"""The most bytes of output that go back; the end of the output is kept."""
DRAIN = 5.0
"""Seconds that the output is read for after a command was ended at its limit."""
CALL = 60.0
"""Seconds that one call of the ``docker`` program may take, but for a command's run."""
END = "USR1"
"""The signal on which the container's first process ends every other process."""
FIRST = 'trap "kill -KILL -1" USR1; while :; do sleep 2147483647 & wait; done'
"""The container's first process.  ``kill -KILL -1`` from the first process
of a container ends every process of the container but itself."""
STARTED = "kindling-started"
WRAPPER = f'echo {STARTED} >&2; exec /bin/sh -c "$1" 2>&1'
"""What ``docker exec`` runs.  The shell first writes ``STARTED`` to the
standard error, which says that the container had a process for the
command.  It then replaces itself with the command's shell, whose errors
go to its standard output.  So the wrapper takes no process more than the
command's own, and from then on no process of the container holds the
standard error of the ``docker exec``: a command cannot write there.

The exit status is the ``docker exec``'s own, which Docker reports and the
command cannot write.  It was a line on the standard error before, and a
command could write that line itself through ``/proc`` (found by Claude's
review of iteration 8: a check that failed could come back as passed)."""
KILLED = 'while read -r key value; do if [ "$key" = oom_kill ]; then echo "$value"; fi; done < /sys/fs/cgroup/memory.events'
"""What reads the container's count of processes that were killed for
memory, with the shell's builtins alone, in a ``docker exec`` of its own."""
MEMORY = re.compile(r"[1-9][0-9]*[bkmg]?")
"""What a memory limit is, in Docker's words: ``1g``, ``512m``."""


class SandboxError(Exception):
    """Something about a container that is not as it must be."""


class NoSandbox(SandboxError):
    """This machine has no ``docker`` program, or its daemon does not answer: no command is run."""


class NoImage(SandboxError):
    """An image that the deployment names is not on this machine.  It is never pulled."""


class BadLimit(SandboxError):
    """A limit of the settings that Docker would not take."""


class ContainerNotStarted(SandboxError, TransientError):
    """Docker did not start an ask's container.  Subclasses Tinderbox's
    ``TransientError`` so every ``RetryPolicy`` asks the turn again and
    then parks it without a custom runtime plugin."""


class NotStarted(SandboxError):
    """A command that could not be started in its container: there is no
    container, or it has no process left."""


class DockerFailed(SandboxError):
    """A call of the ``docker`` program that ended with an error."""


def deployment_of(workspaces: Path) -> str:
    """The id of a deployment, from its directory of workspaces: the start
    of a hash of the path, so that two deployments on one machine have
    containers of their own."""
    return hashlib.sha256(str(workspaces.resolve()).encode("utf-8")).hexdigest()[:12]


@dataclass(frozen=True)
class Rules:
    """The limits of a container, as the workshop's entry gives them."""

    memory: str = "1g"
    """Memory, in Docker's words, with no swap beyond it."""
    processes: int = 256
    processors: float = 2.0
    scratch: str = SCRATCH

    def checked(self) -> Rules:
        """The rules, or ``BadLimit`` for one that Docker would refuse."""
        if MEMORY.fullmatch(self.memory) is None or MEMORY.fullmatch(self.scratch) is None:
            raise BadLimit(f"a memory limit is a number with b, k, m or g after it: {self.memory!r}, {self.scratch!r}")
        if self.processes < 1 or self.processors <= 0:
            raise BadLimit(f"processes is 1 or more and processors more than 0: {self.processes}, {self.processors}")
        return self


@dataclass(frozen=True)
class Place:
    """What one container is given of the host."""

    workspace: Path
    """The directory that the commands run in, mounted to read and write."""
    repository: Path
    """The repository that the workspace is a worktree of: mounted read-only."""

    def resolved(self) -> Place:
        return Place(self.workspace.resolve(), self.repository.resolve())


@dataclass(frozen=True)
class Ran:
    """What came of one command."""

    command: str
    status: int | None
    """The exit status; ``None`` when the command was ended at its time limit."""
    output: str
    """What it printed, standard output and error together, at most ``CAP`` bytes: the end of it."""
    cut: int
    """How many bytes from the beginning of the output are not in ``output``."""
    limit: float
    memory: bool = False
    """Whether a process of the container was killed for memory while the command ran."""
    again: bool = False
    """Whether the command could not start at first, and every process that earlier commands left was ended so that it could."""

    @property
    def ended(self) -> bool:
        """Whether the command was ended at its time limit."""
        return self.status is None

    def said(self) -> str:
        """What the model, or the reviewer, reads of it."""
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
    """The end of a stream, at most *cap* bytes of it, and how much came."""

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
    """The containers of one deployment: the ``docker`` commands that make
    them, run a command in one, and remove them.  One step for each rule
    of a container, and for whether the mechanism is there."""

    def __init__(self, deployment: str, program: str = DOCKER, rules: Rules = Rules(), cap: int = CAP) -> None:
        self.deployment = deployment
        self.program = os.path.expanduser(program)
        self.rules = rules.checked()
        self.cap = cap

    # -- the mechanism ----------------------------------------------------------------

    def found(self) -> str | None:
        """The path of the program, or ``None``."""
        return shutil.which(self.program)

    def available(self) -> bool:
        """Whether this machine has the program and its daemon answers."""
        program = self.found()
        if program is None:
            return False
        done = subprocess.run([program, "version", "--format", "{{.Server.Version}}"], capture_output=True, text=True, timeout=CALL, stdin=subprocess.DEVNULL)
        return done.returncode == 0

    def required(self) -> None:
        if not self.available():
            raise NoSandbox(f"no command runs: the program {self.program!r} is not there, or its daemon does not answer")

    def has(self, image: str) -> bool:
        """Whether *image* is on this machine.  It is never pulled."""
        program = self.found()
        assert program is not None, "has is asked after available"
        return subprocess.run([program, "image", "inspect", "--format", "{{.Id}}", image], capture_output=True, timeout=CALL, stdin=subprocess.DEVNULL).returncode == 0

    # -- names ------------------------------------------------------------------------

    def name(self, kind: str, task: str) -> str:
        """The container of *task*'s asks of one *kind*, ``work`` or ``check``."""
        return f"kindling-{self.deployment}-{kind}-{task}"

    def labels(self) -> list[str]:
        return ["--label", f"{LABEL}={self.deployment}"]

    # -- the rules --------------------------------------------------------------------

    def limits(self) -> list[str]:
        """Memory, with no swap beyond it; processes; processors."""
        rules = self.rules
        return ["--memory", rules.memory, "--memory-swap", rules.memory, "--pids-limit", str(rules.processes), "--cpus", f"{rules.processors:g}"]

    def network(self) -> list[str]:
        """None."""
        return ["--network", "none"]

    def filesystem(self) -> list[str]:
        """The image's files read-only; a temporary directory in memory."""
        return ["--read-only", "--tmpfs", f"/tmp:rw,nosuid,nodev,size={self.rules.scratch},mode=1777"]

    def mounts(self, place: Place) -> list[str]:
        """The workspace to read and write, its ``.git`` file read-only, the
        repository read-only, each at its path on the host."""
        mounts = [f"type=bind,src={place.workspace},dst={place.workspace}"]
        git = place.workspace / ".git"
        if git.exists():
            mounts.append(f"type=bind,src={git},dst={git},readonly")
        mounts.append(f"type=bind,src={place.repository},dst={place.repository},readonly")
        return [argument for mount in mounts for argument in ("--mount", mount)]

    def privileges(self) -> list[str]:
        """Every capability dropped, no new privileges, the deployment's own user."""
        return ["--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--user", f"{os.getuid()}:{os.getgid()}"]

    def environment(self) -> list[str]:
        """A home and a temporary directory in memory, and the locale."""
        given = {"HOME": "/tmp", "TMPDIR": "/tmp", "LANG": LOCALE, "LC_ALL": LOCALE}
        return [argument for name, value in given.items() for argument in ("--env", f"{name}={value}")]

    def argv(self, name: str, image: str, place: Place) -> list[str]:
        """``docker run`` of the container *name*."""
        place = place.resolved()
        return [
            "run", "--detach", "--pull", "never", "--name", name, *self.labels(),
            *self.limits(), *self.network(), *self.filesystem(), *self.mounts(place), *self.privileges(), *self.environment(),
            "--workdir", str(place.workspace), image, SHELL, "-c", FIRST,
        ]  # fmt: skip

    # -- the containers ---------------------------------------------------------------

    async def call(self, *arguments: str, limit: float = CALL) -> Called:
        """One call of the program.  When it is cancelled, the call is let
        end first, so that what it did is known: a container that it made
        is then there to be removed."""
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
        """Start the container *name*.  ``ContainerNotStarted`` when Docker
        does not, with its words."""
        called = await self.call(*self.argv(name, image, place))
        if called.status != 0:
            raise ContainerNotStarted(f"docker did not start the container {name}: {called.err.strip() or called.out.strip()}")

    async def remove(self, name: str) -> None:
        """Remove the container *name* with every process in it, when it is
        there and carries this deployment's label.  A container of that name
        that is not this deployment's is never removed: a start that failed
        on a name in use leaves the other container alone."""
        found = await self.call("ps", "--all", "--quiet", "--no-trunc", "--filter", f"name=^/{name}$", "--filter", f"label={LABEL}={self.deployment}")
        if found.status != 0:
            raise DockerFailed(f"docker did not list the container {name}: {found.err.strip()}")
        for id in found.out.split():
            called = await self.call("rm", "--force", id)
            if called.status != 0 and "No such container" not in called.err:
                raise DockerFailed(f"docker did not remove {name}: {called.err.strip()}")

    async def names(self) -> list[str]:
        """The containers of this deployment, running or not."""
        called = await self.call("ps", "--all", "--filter", f"label={LABEL}={self.deployment}", "--format", "{{.Names}}")
        if called.status != 0:
            raise DockerFailed(f"docker did not list the containers: {called.err.strip()}")
        return sorted(called.out.split())

    async def remove_left(self) -> list[str]:
        """Remove each container of this deployment, and say which: what a
        deployment that was killed left behind."""
        left = await self.names()
        for name in left:
            await self.remove(name)
        return left

    async def end(self, name: str) -> None:
        """End every process of the container *name* but its first."""
        await self.call("kill", "--signal", END, name)

    async def run(self, name: str, command: str, cwd: Path, limit: float) -> Ran:
        """Run *command* with ``/bin/sh -c`` in the container *name*, in
        *cwd*, for at most *limit* seconds.  At the limit every process of
        the container but its first is ended.  A command that cannot start
        because the container has no process left: every process but the
        first is ended, and it is started once more."""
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
            # The ask is cancelled, and its container is removed with what runs in it.
            process.kill()
            reading.cancel()
            raise
        # The client ends when the command has; what the command left in the background may hold its output a little longer.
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
            # The wrapper did not run: there is no such container, or it has no process left.  Docker says which.
            raise NotStarted(f"the command was not started in the container {name}: {(said + output).strip() or f'docker exec ended with {process.returncode}'}")
        assert process.returncode is not None
        after = await self.killed(name)
        memory = before is not None and after is not None and after > before
        return Ran(command=command, status=process.returncode, output=output, cut=tail.total - len(tail.kept), limit=limit, memory=memory)

    async def killed(self, name: str) -> int | None:
        """How many processes of the container *name* the system has
        killed for memory, or ``None`` when that cannot be read: there is
        no such container, or it has no process left for the read."""
        called = await self.call("exec", name, SHELL, "-c", KILLED)
        count = called.out.strip()
        return int(count) if called.status == 0 and count.isdigit() else None
