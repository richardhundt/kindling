"""Kindling's deployment, made by its setup step and run by the kernel's
command, in a directory of the test's own, on the API's port, 8765.  One
test runs at a time, and none while another deployment holds the port."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest
from kindling.sandbox import Containers, deployment_of
from kindling.workspace import Git

HERE = Path(__file__).parent
APP = HERE.parent
ROOT = APP.parent.parent
PYTHON = Path(sys.executable)
START = 20.0
"""Seconds that the deployment has to answer, at most."""
STOP = 15.0
"""Seconds that the deployment has to end when it is asked to, at most."""
WAIT = 10.0
"""Seconds that a test waits for something to come about, at most."""


class NotStarted(RuntimeError):
    """The deployment did not answer within ``START`` seconds."""


class NotCameAbout(AssertionError):
    """What a test waited for did not come about within ``WAIT`` seconds."""


PORT = 8765
"""The API's port, the one that Kindling may use."""


class PortTaken(RuntimeError):
    """Something else answers on the API's port."""


def port_free(port: int) -> int:
    with socket.socket() as probe:
        if probe.connect_ex(("127.0.0.1", port)) == 0:
            raise PortTaken(f"something answers on {port}: stop it before the tests")
    return port


PROJECTS = ("small", "P-1", "p")
"""The projects of the tests that have a repository: each the one
repository of the deployment.  Another project has none."""
RUN_LIMIT = 2.0
"""Seconds that a command of the worker's may take in the tests."""
CHECK_LIMIT = 3.0
"""Seconds that a project's check may take in the tests."""
DOCKER = shutil.which("docker") or str(Path.home() / ".docker" / "bin" / "docker")
"""The ``docker`` program: on ``PATH``, or where Docker Desktop puts it."""
IMAGE = "python:3.13-slim"
"""The image of the tests' containers, one of the two that the tests may use.  It is never pulled."""


class Deployment:
    """``setup.sh``, then ``python -m firebox run tinderbox.yml``
    with the *patches*, and last a patch that moves what it keeps to *data*
    and its port to *port*, and gives the projects of ``PROJECTS`` the
    repository ``repository`` beside *data*, which the test makes, and the
    projects of *checks* the same repository and their check, and the
    workshop the *settings* besides.  A plugin of the tests' own is found by
    its module in ``tests/``."""

    def __init__(self, data: Path, port: int, patches: tuple[Path, ...] = (), checks: tuple[tuple[str, str], ...] = (), settings: dict[str, str] | None = None) -> None:
        self.data = data
        self.port = port
        self.patches = patches
        self.checks = checks
        self.settings = settings or {}
        self.url = f"http://127.0.0.1:{port}"
        self.process: subprocess.Popen[bytes] | None = None

    @property
    def repository(self) -> Path:
        return self.data.parent / "repository"

    def setup(self) -> None:
        repository(self.repository)
        environment = {**os.environ, "KINDLING_DATA": str(self.data), "PYTHON": str(PYTHON)}
        subprocess.run([str(APP / "setup.sh")], env=environment, check=True, capture_output=True, timeout=120)

    def patch(self) -> Path:
        path = self.data / "test.yml"
        path.write_text(
            "\n".join(
                [
                    f"- {{id: log, config: {{file: {self.data / 'work.log'}}}}}",
                    f"- {{id: state, config: {{file: {self.data / 'work.state'}}}}}",
                    f"- {{id: trajectory, config: {{file: {self.data / 'work.trajectories'}}}}}",
                    f"- {{id: knowledge, config: {{directory: {self.data / 'kb'}}}}}",
                    f"- {{id: webserver, config: {{port: {self.port}}}}}",
                    workshop(self.data, {project: self.repository for project in PROJECTS}, dict(self.checks), self.settings),
                ]
            ),
            encoding="utf-8",
        )
        return path

    async def start(self) -> None:
        out = (self.data / "run.out").open("wb")
        self.process = subprocess.Popen(
            [str(PYTHON), "-m", "firebox", "run", str(APP / "tinderbox.yml"), *self.named(), "--grace", "3"],
            cwd=ROOT,
            stdout=out,
            stderr=subprocess.STDOUT,
            env={**os.environ, "PYDANTIC_AI_NO_BANNER": "1", "PYTHONPATH": str(HERE)},
        )
        async with httpx.AsyncClient(base_url=self.url, timeout=1.0) as client:
            async with asyncio.timeout(START):
                while True:
                    if self.process.poll() is not None:
                        raise NotStarted(f"the deployment ended with {self.process.returncode}: {self.said()}")
                    try:
                        await client.get("/openapi.json")
                        return
                    except httpx.TransportError:
                        await asyncio.sleep(0.2)

    def named(self) -> list[str]:
        return [argument for patch in (*self.patches, self.patch()) for argument in ("--patch", str(patch))]

    def said(self) -> str:
        return (self.data / "run.out").read_text(encoding="utf-8", errors="replace")

    @property
    def containers(self) -> Containers:
        """The containers of this deployment, by its directory of workspaces."""
        return Containers(deployment_of(self.data / "workspaces"), DOCKER)

    def kill(self) -> None:
        """End the process at once, as a crash would, by its id."""
        assert self.process is not None
        self.process.kill()
        self.process.wait(STOP)

    def stop(self) -> int:
        """End the process by its id, and its code."""
        assert self.process is not None
        if self.process.poll() is None:
            self.process.send_signal(signal.SIGINT)
            try:
                self.process.wait(STOP)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(STOP)
        return self.process.returncode

    def key(self, name: str) -> str:
        return (self.data / "keys" / name).read_text(encoding="utf-8").strip()

    def makeup(self, file: Path, project: str, name: str) -> str:
        """``python -m kindling.makeup`` against this deployment, as the
        operator; what it printed."""
        done = subprocess.run(
            [str(PYTHON), "-m", "kindling.makeup", str(file), "--project", project, "--name", name, "--root", str(file.parent), "--api", self.url, "--key", str(self.data / "keys" / "oscar")],
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert done.returncode == 0, done.stderr
        return done.stdout


@asynccontextmanager
async def deployed(data: Path, *patches: Path, checks: tuple[tuple[str, str], ...] = (), settings: dict[str, str] | None = None) -> AsyncIterator[Deployment]:
    made = Deployment(data, port_free(PORT), patches, checks, settings)
    made.setup()
    await made.start()
    try:
        yield made
    finally:
        made.stop()
        # A test leaves no container of its own behind, whatever it ended with.
        await made.containers.remove_left()


@pytest.fixture
async def deployment(tmp_path: Path) -> AsyncIterator[Deployment]:
    """The deployment of ``tinderbox.yml``: the function at the worker."""
    async with deployed(tmp_path / "data") as made:
        yield made


def scripted(worker: str = "ScriptedWorker") -> str:
    """The tests' patch over ``agent.yml``: the script's model in place of
    an endpoint, the worker's script *worker*, and a short retry."""
    return f"- {{id: worker-agent, name: \"scripted:{worker}\", config: {{model: {{name: scripted}}}}}}\n" + SCRIPTED


SCRIPTED = """\
- {id: planner-agent, name: "scripted:ScriptedPlanner", config: {model: {name: scripted}}}
- {id: runtime, config: {retry: {attempts: 2, delay: 0.1}}}
"""
"""What the tests' patch over ``agent.yml`` has besides the worker."""


def workshop(data: Path, repositories: dict[str, Path], checks: dict[str, str], settings: dict[str, str] | None = None) -> str:
    """The line of a patch that keeps the workspaces in *data*, names the
    ``docker`` program and the image, gives the projects of *repositories*
    their repository, on ``main``, the projects of *checks* the first
    repository and their check, and the workshop the *settings* besides."""
    [first, *_] = repositories.values()
    given = [f"{project}: {{path: {path}, branch: main}}" for project, path in repositories.items()]
    given += [f"{project}: {{path: {first}, branch: main, check: {json.dumps(check)}}}" for project, check in checks.items()]
    more = "".join(f", {name}: {value}" for name, value in (settings or {}).items())
    return f"- {{id: workshop, config: {{directory: {data / 'workspaces'}, docker: {DOCKER}, image: {IMAGE}, limit: {CHECK_LIMIT}{more}, repositories: {{{', '.join(given)}}}}}}}\n"


def shell(data: Path) -> str:
    """The line of a patch over ``agent.yml`` that tells the MCP server,
    which the plugin ``mcp`` starts and which inherits no variable of the
    deployment's (``docs/mcp.md``, MCP-7), where the workspaces are, which
    ``docker`` program runs a command, and the time limit of a command."""
    return f"- {{id: shell, config: {{env: {{KINDLING_WORKSPACES: {data / 'workspaces'}, KINDLING_DOCKER: {DOCKER}, KINDLING_RUN_LIMIT: '{RUN_LIMIT}'}}}}}}\n"


@pytest.fixture
async def with_agent(tmp_path: Path) -> AsyncIterator[Deployment]:
    """The deployment of ``agent.yml``, with the script's model."""
    patch = tmp_path / "scripted.yml"
    patch.write_text(scripted() + shell(tmp_path / "data"), encoding="utf-8")
    async with deployed(tmp_path / "data", APP / "agent.yml", patch) as made:
        yield made


def repository(path: Path) -> Path:
    """A git repository of the test's own at *path*, on ``main``, with
    two files in one commit.  git names it on each command, and reads no
    configuration of this machine's."""
    path.mkdir(parents=True)
    git = Git(path)
    git.run("init", "-q", "-b", "main")
    (path / "README.md").write_text("# Small\n", encoding="utf-8")
    (path / "docs").mkdir()
    (path / "docs" / "board.md").write_text("# The board\n", encoding="utf-8")
    assert git.commit("The small project")
    return path


@pytest.fixture
async def with_shell(tmp_path: Path) -> AsyncIterator[Deployment]:
    """The deployment of ``agent.yml`` with the shell's script at the
    worker."""
    patch = tmp_path / "scripted.yml"
    patch.write_text(scripted("ShellWorker") + shell(tmp_path / "data"), encoding="utf-8")
    async with deployed(tmp_path / "data", APP / "agent.yml", patch) as made:
        yield made


async def until[T](look: Callable[[], Awaitable[T | None]], what: str) -> T:
    """What *look* gives when it gives something, within ``WAIT``
    seconds."""
    try:
        async with asyncio.timeout(WAIT):
            while (found := await look()) is None:
                await asyncio.sleep(0.1)
            return found
    except TimeoutError:
        raise NotCameAbout(f"{what} did not come about within {WAIT} seconds") from None
