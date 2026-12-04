"""Kindling's deployment, made by its setup step and run by the kernel's
command, in a directory of the test's own and on a port of its own."""

from __future__ import annotations

import asyncio
import os
import signal
import socket
import subprocess
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path

import httpx
import pytest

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


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
        return port


class Deployment:
    """``setup.sh``, then ``python -m tinderbox.kernel run tinderbox.yml``
    with a patch that moves what it keeps to *data* and its port to
    *port*."""

    def __init__(self, data: Path, port: int) -> None:
        self.data = data
        self.port = port
        self.url = f"http://127.0.0.1:{port}"
        self.process: subprocess.Popen[bytes] | None = None

    def setup(self) -> None:
        environment = {**os.environ, "KINDLING_DATA": str(self.data), "PYTHON": str(PYTHON)}
        subprocess.run([str(APP / "setup.sh")], env=environment, check=True, capture_output=True, timeout=120)

    def patch(self) -> Path:
        path = self.data / "test.yml"
        path.write_text(
            "\n".join(
                [
                    f"- {{id: log, config: {{file: {self.data / 'work.log'}}}}}",
                    f"- {{id: state, config: {{file: {self.data / 'work.state'}}}}}",
                    f"- {{id: knowledge, config: {{directory: {self.data / 'kb'}}}}}",
                    f"- {{id: webserver, config: {{port: {self.port}}}}}",
                    "",
                ]
            ),
            encoding="utf-8",
        )
        return path

    async def start(self) -> None:
        out = (self.data / "run.out").open("wb")
        self.process = subprocess.Popen(
            [str(PYTHON), "-m", "tinderbox.kernel", "run", str(APP / "tinderbox.yml"), "--patch", str(self.patch()), "--grace", "3"],
            cwd=ROOT,
            stdout=out,
            stderr=subprocess.STDOUT,
            env={**os.environ, "PYDANTIC_AI_NO_BANNER": "1"},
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

    def said(self) -> str:
        return (self.data / "run.out").read_text(encoding="utf-8", errors="replace")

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


@pytest.fixture
async def deployment(tmp_path: Path) -> AsyncIterator[Deployment]:
    made = Deployment(tmp_path / "data", free_port())
    made.setup()
    await made.start()
    try:
        yield made
    finally:
        made.stop()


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
