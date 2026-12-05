"""A command, confined: macOS's ``sandbox-exec`` around ``/bin/sh -c``.

A command runs in one *place*: the workspace that it works in, a scratch
directory of its own (its home and its temporary directory are in it), and
the repository that the workspace is a worktree of.  The profile allows by
default and then denies; a rule that comes later wins over an earlier one:

    writes      denied everywhere; allowed in the workspace and the scratch directory;
                denied again in the workspace's own ``.git``, which is git's
    network     denied
    signals     denied to every process outside the command's own sandbox, so a command
                cannot end another program of the user's; its own children it can signal
    reads       allowed by default, as a toolchain needs; denied in the user's home
                and in each directory that the deployment keeps (its data, every
                workspace); allowed again in the workspace, the scratch directory,
                the repository (which no rule lets it write), and each path that
                the deployment names

The command gets ``PATH``, ``HOME`` and ``TMPDIR`` of its own, and the
locale, and nothing else of the caller's environment.  It reads nothing:
its input is ``/dev/null``.  At its time limit its whole process group is
ended; when it ends by itself, whatever it left running in its group is
ended too.  What it printed goes back with a cap, the end of it kept.

It fails closed: ``available`` says whether the mechanism is there, and
``run`` refuses with ``NoSandbox`` when it is not.  There is no way to run
a command without the profile.

This is a guard against accidents and the obvious reads and writes, not a
boundary that holds against a determined program: see the README, "What
the sandbox does not stop".
"""

from __future__ import annotations

import asyncio
import os
import pwd
import signal
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

PROGRAM = Path("/usr/bin/sandbox-exec")
SHELL = "/bin/sh"
PATH = "/usr/bin:/bin:/usr/sbin:/sbin"
"""The programs that a command finds by name, unless the deployment names others."""
LOCALE = "en_US.UTF-8"
CAP = 16_000
"""The most bytes of output that go back; the end of the output is kept."""
DRAIN = 5.0
"""Seconds that the output is read for after the command's group was ended."""
DEVICES = ("/dev/null", "/dev/zero", "/dev/stdout", "/dev/stderr")
"""What every command may open to write: the usual devices."""


class SandboxError(Exception):
    """Something about confining a command that is not as it must be."""


class NoSandbox(SandboxError):
    """This machine has no ``sandbox-exec``: no command is run."""


def user_home() -> Path:
    """The home directory of the user that runs this process, from the
    password database and not from ``HOME``, which a caller can change."""
    return Path(pwd.getpwuid(os.getuid()).pw_dir).resolve()


@dataclass(frozen=True)
class Place:
    """Where one command runs: what it may write, and the repository that it may read."""

    workspace: Path
    """The directory that the command runs in, and may read and write."""
    scratch: Path
    """A directory of the command's own, to read and write: its home and its temporary directory are in it."""
    repository: Path
    """The repository that the workspace is a worktree of: read, never written."""

    def resolved(self) -> Place:
        return Place(self.workspace.resolve(), self.scratch.resolve(), self.repository.resolve())

    @property
    def home(self) -> Path:
        return self.scratch / "home"

    @property
    def tmp(self) -> Path:
        return self.scratch / "tmp"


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

    @property
    def ended(self) -> bool:
        """Whether the command was ended at its time limit."""
        return self.status is None

    def said(self) -> str:
        """What the model, or the reviewer, reads of it."""
        if self.ended:
            head = f"ended: the command did not finish within {self.limit:g} seconds, and it was ended with every process that it started"
        else:
            head = f"exit status {self.status}"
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


class Sandbox:
    """Turns a command into a confined one, and runs it.  One step for each
    rule of the profile and for each other limit, so that a subclass changes
    one of them: ``writes``, ``network``, ``signals``, ``reads``, ``environment``, the
    end of the process group; and ``available``, whether the mechanism is
    there."""

    program = PROGRAM

    def __init__(self, home: Path, denied: Sequence[Path], readable: Sequence[Path] = (), path: str = PATH, locale: str = LOCALE, cap: int = CAP) -> None:
        self.home = home.resolve()
        """The user's home: denied to read, as a whole."""
        self.denied = tuple(one.resolve() for one in denied)
        """The directories that the deployment keeps: denied to read, as a whole."""
        self.readable = tuple(one.resolve() for one in readable)
        """The paths that the deployment names back to read, a toolchain under the home, say."""
        self.path = path
        self.locale = locale
        self.cap = cap

    def available(self) -> bool:
        """Whether this machine has the mechanism."""
        return self.program.is_file() and os.access(self.program, os.X_OK)

    def required(self) -> None:
        if not self.available():
            raise NoSandbox(f"{self.program} is not on this machine: no command is run")

    # -- the profile ------------------------------------------------------------------

    def profile(self, place: Place) -> str:
        place = place.resolved()
        return "\n".join(["(version 1)", "(allow default)", *self.writes(place), *self.network(), *self.signals(), *self.reads(place)]) + "\n"

    def writes(self, place: Place) -> list[str]:
        """Denied everywhere; allowed in the workspace and the scratch
        directory; denied again in the workspace's ``.git``; the usual
        devices."""
        return [
            "(deny file-write*)",
            f"(allow file-write* {subpaths(place.workspace, place.scratch)})",
            f"(deny file-write* {subpaths(place.workspace / '.git')})",
            f"(allow file-write-data {' '.join(f'(literal {quoted(device)})' for device in DEVICES)})",
        ]

    def network(self) -> list[str]:
        """Denied, both ways."""
        return ["(deny network*)"]

    def signals(self) -> list[str]:
        """Denied to every process that is not in this sandbox.  Without
        this rule a command can end any process of the user's, the
        deployment among them (found by Claude's review of iteration 7:
        a confined ``kill`` ended a process outside)."""
        return ["(deny signal (target others))"]

    def reads(self, place: Place) -> list[str]:
        """Allowed by default; denied in the home and in what the
        deployment keeps; allowed again in the place and in the paths that
        the deployment names."""
        allowed = (place.workspace, place.scratch, place.repository, *self.readable)
        return [
            f"(deny file-read* {subpaths(self.home, *self.denied)})",
            f"(allow file-read* {subpaths(*allowed)})",
            *self.above(allowed),
        ]

    def above(self, allowed: Sequence[Path]) -> list[str]:
        """The metadata of each denied directory that is above a path that
        is allowed again, and of each directory between them, and nothing
        else of them: git looks at each directory on the way up to a
        repository, and stops when it may not."""
        # friction 032
        directories = sorted({parent for path in allowed for denied in (self.home, *self.denied) if path.is_relative_to(denied) and path != denied for parent in path.parents if parent.is_relative_to(denied)})
        if not directories:
            return []
        return [f"(allow file-read-metadata {' '.join(f'(literal {quoted(directory)})' for directory in directories)})"]

    # -- the other limits -------------------------------------------------------------

    def environment(self, place: Place) -> dict[str, str]:
        """A path, a home and a temporary directory of the command's own, and the locale."""
        return {"PATH": self.path, "HOME": str(place.home), "TMPDIR": str(place.tmp), "LANG": self.locale, "LC_ALL": self.locale}

    def argv(self, command: str, place: Place) -> list[str]:
        return [str(self.program), "-p", self.profile(place), SHELL, "-c", command]

    async def run(self, command: str, place: Place, limit: float) -> Ran:
        """Run *command* in *place* for at most *limit* seconds.  When this
        returns, every process of the command's group has been ended."""
        self.required()
        place = place.resolved()
        place.home.mkdir(parents=True, exist_ok=True)
        place.tmp.mkdir(parents=True, exist_ok=True)
        process = await asyncio.create_subprocess_exec(
            *self.argv(command, place),
            cwd=place.workspace,
            env=self.environment(place),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            start_new_session=True,
        )
        assert process.stdout is not None
        tail = Tail(self.cap)
        reading = asyncio.create_task(tail.read(process.stdout))
        status: int | None = None
        try:
            async with asyncio.timeout(limit):
                status = await process.wait()
        except TimeoutError:
            status = None
        finally:
            self.end(process.pid)
            await process.wait()
            # Every process of the group is gone, so the pipe closes; one that left the group may hold it.
            done, _ = await asyncio.wait({reading}, timeout=DRAIN)
            if not done:
                reading.cancel()
        output = bytes(tail.kept).decode("utf-8", errors="replace")
        return Ran(command=command, status=status, output=output, cut=tail.total - len(tail.kept), limit=limit)

    def end(self, group: int) -> None:
        """End every process of the command's group.  A group whose
        processes have all ended is not there to be ended."""
        try:
            os.killpg(group, signal.SIGKILL)
        except ProcessLookupError:
            pass


def quoted(path: Path | str) -> str:
    """A path as a string of the profile's language."""
    return '"' + str(path).replace("\\", "\\\\").replace('"', '\\"') + '"'


def subpaths(*paths: Path) -> str:
    return " ".join(f"(subpath {quoted(path)})" for path in paths)
