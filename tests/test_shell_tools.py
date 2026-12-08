"""Unit tests for Ring 1 workspace file tools in ``kindling.shell``."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastmcp import Client

from kindling.sandbox import Containers, HeadTail
from kindling.shell import GREP_MATCHES, READ_CHARS, READ_LINES, server
from kindling.workspace import Directory, Git, Workspace

TURN: dict[str, Any] = {
    "tinderbox": {
        "protocol": "Work",
        "keys": {"passId": "T-1.p1"},
    }
}


def _text(result: Any) -> str:
    return "".join(getattr(block, "text", "") for block in result.content)


def _setup_workspace(tmp_path: Path) -> tuple[Directory, Path]:
    repo = tmp_path / "repo"
    repo.mkdir()
    git = Git(repo)
    git.run("init", "-b", "main")
    git.run("config", "user.email", "test@example.com")
    git.run("config", "user.name", "Test")
    (repo / "alpha.py").write_text(
        "def greet(name: str) -> str:\n"
        "    return f'hello {name}'\n"
        "\n"
        "def farewell(name: str) -> str:\n"
        "    return f'bye {name}'\n",
        encoding="utf-8",
    )
    (repo / "big.txt").write_text(
        "\n".join(f"line-{i:04d} payload" for i in range(1, READ_LINES + 80)) + "\n",
        encoding="utf-8",
    )
    (repo / "wide.txt").write_text(
        "\n".join(f"row-{i:03d}: " + ("x" * 2000) for i in range(1, 30)) + "\n",
        encoding="utf-8",
    )
    (repo / "empty.txt").write_text("", encoding="utf-8")
    (repo / "binary.bin").write_bytes(b"\x00\x01\x02greet\x00\xff")
    (repo / "many.txt").write_text(
        "\n".join(f"needle match number {i}" for i in range(1, GREP_MATCHES + 25)) + "\n",
        encoding="utf-8",
    )
    git.run("add", "-A")
    git.run("commit", "-m", "initial")
    base = git.head()
    # Create a real git worktree so `.git` at the workspace root is a file (not a directory).
    tree = tmp_path / "workspaces" / "trees" / "T-1"
    tree.parent.mkdir(parents=True, exist_ok=True)
    git.run("worktree", "add", "-b", "kindling/T-1", str(tree), base)

    workspaces = Directory(tmp_path / "workspaces")
    ws = Workspace(
        task="T-1",
        project="demo",
        repository=str(repo),
        target="main",
        branch="kindling/T-1",
        base=base,
        tree=str(tree),
    )
    workspaces.put(ws)
    return workspaces, tree


@pytest.mark.asyncio
async def test_read_file_bounded_line_numbered_and_paginated(tmp_path: Path) -> None:
    workspaces, _ = _setup_workspace(tmp_path)
    mcp = server(workspaces, Containers("test", "/nonexistent/docker"))

    async with Client(mcp) as client:
        small = _text(await client.call_tool("read_file", {"path": "alpha.py"}, meta=TURN))
        assert "# alpha.py: lines 1-5 of 5" in small
        assert "1: def greet(name: str) -> str:" in small
        assert "5:     return f'bye {name}'" in small
        assert "more lines" not in small

        # Line cap pagination on >READ_LINES file.
        page1 = _text(await client.call_tool("read_file", {"path": "big.txt"}, meta=TURN))
        assert f"# big.txt: lines 1-{READ_LINES} of {READ_LINES + 79}" in page1
        assert f"start_line={READ_LINES + 1}" in page1

        page2 = _text(
            await client.call_tool(
                "read_file",
                {"path": "big.txt", "start_line": READ_LINES + 1, "end_line": READ_LINES + 5},
                meta=TURN,
            )
        )
        assert f"# big.txt: lines {READ_LINES + 1}-{READ_LINES + 5} of {READ_LINES + 79}" in page2
        assert f"{READ_LINES + 1}: line-{READ_LINES + 1:04d} payload" in page2

        # Character cap triggers before READ_LINES on wide lines.
        wide = _text(await client.call_tool("read_file", {"path": "wide.txt"}, meta=TURN))
        assert len(wide) < READ_CHARS + 500
        assert "more lines" in wide

        # Empty file, past-EOF, and inverted range edge cases.
        assert "empty file" in _text(await client.call_tool("read_file", {"path": "empty.txt"}, meta=TURN))
        assert "past end of file" in _text(await client.call_tool("read_file", {"path": "alpha.py", "start_line": 99}, meta=TURN))
        assert "error: end_line" in _text(await client.call_tool("read_file", {"path": "alpha.py", "start_line": 4, "end_line": 2}, meta=TURN))


@pytest.mark.asyncio
async def test_grep_files_regex_literal_fallback_and_caps(tmp_path: Path) -> None:
    workspaces, _ = _setup_workspace(tmp_path)
    mcp = server(workspaces, Containers("test", "/nonexistent/docker"))

    async with Client(mcp) as client:
        # Regex match skips binary files and worktree .git file.
        found = _text(await client.call_tool("grep_files", {"pattern": r"def (greet|farewell)"}, meta=TURN))
        assert "2 match(es)" in found
        assert "alpha.py:1:" in found
        assert "alpha.py:4:" in found
        assert "binary.bin" not in found
        gitdir = _text(await client.call_tool("grep_files", {"pattern": "gitdir"}, meta=TURN))
        assert "no matches" in gitdir

        # Invalid regex falls back to literal match without raising.
        literal = _text(await client.call_tool("grep_files", {"pattern": "greet(name:"}, meta=TURN))
        assert "alpha.py:1:" in literal

        # Match cap enforced cleanly.
        capped = _text(await client.call_tool("grep_files", {"pattern": "needle", "path": "many.txt"}, meta=TURN))
        assert f"showing first {GREP_MATCHES}" in capped
        assert capped.count("many.txt:") == GREP_MATCHES

        # Path escape is still refused.
        escaped = await client.call_tool("grep_files", {"pattern": "x", "path": "../workspaces"}, meta=TURN, raise_on_error=False)
        assert escaped.is_error


@pytest.mark.asyncio
async def test_edit_file_surgical_replace_and_recoverable_errors(tmp_path: Path) -> None:
    workspaces, tree = _setup_workspace(tmp_path)
    mcp = server(workspaces, Containers("test", "/nonexistent/docker"))

    async with Client(mcp) as client:
        # Unique edit succeeds and mutates disk cleanly.
        ok = await client.call_tool(
            "edit_file",
            {
                "path": "alpha.py",
                "target": "    return f'hello {name}'",
                "replacement": "    return f'hi {name}!'",
            },
            meta=TURN,
        )
        assert not ok.is_error
        assert "edited alpha.py" in _text(ok)
        assert "return f'hi {name}!'" in (tree / "alpha.py").read_text(encoding="utf-8")

        # Missing target returns recoverable error string (is_error=False, never trips tool retry abort).
        missing = await client.call_tool(
            "edit_file",
            {"path": "alpha.py", "target": "not in this file", "replacement": "x"},
            meta=TURN,
        )
        assert not missing.is_error
        assert "error: target snippet not found" in _text(missing)

        # Duplicate target returns recoverable error string naming match count.
        dup = await client.call_tool(
            "edit_file",
            {"path": "alpha.py", "target": "name: str", "replacement": "who: str"},
            meta=TURN,
        )
        assert not dup.is_error
        assert "matched 2 times" in _text(dup)

        # Nonexistent file returns recoverable error string.
        nofile = await client.call_tool(
            "edit_file",
            {"path": "missing.py", "target": "a", "replacement": "b"},
            meta=TURN,
        )
        assert not nofile.is_error
        assert "does not exist" in _text(nofile)

        # Workspace escape still raises Refused (is_error=True).
        escaped = await client.call_tool(
            "edit_file",
            {"path": "../escape.py", "target": "a", "replacement": "b"},
            meta=TURN,
            raise_on_error=False,
        )
        assert escaped.is_error


@pytest.mark.asyncio
async def test_read_only_server_exposes_only_read_tools(tmp_path: Path) -> None:
    workspaces, _ = _setup_workspace(tmp_path)
    mcp = server(workspaces, Containers("test", "docker"), read_only=True)
    async with Client(mcp) as client:
        assert {tool.name for tool in await client.list_tools()} == {"list_files", "grep_files", "read_file"}


def test_head_tail_buffer_preserves_short_and_splits_long_output() -> None:
    short = HeadTail(head_cap=10, tail_cap=10, full_cap=100)
    short.feed(b"hello world")
    assert short.cut == 0
    assert short.render("/tmp/run-1.log") == "hello world"

    long_buf = HeadTail(head_cap=12, tail_cap=12, full_cap=1000)
    payload = b"HEAD_START__" + (b"x" * 100) + b"__TAIL_END!!"
    long_buf.feed(payload)
    assert long_buf.cut == 100
    assert bytes(long_buf.full) == payload
    rendered = long_buf.render("/tmp/kindling-run-1.log")
    assert rendered.startswith("HEAD_START__")
    assert rendered.endswith("__TAIL_END!!")
    assert "100 bytes omitted; full output saved to /tmp/kindling-run-1.log" in rendered
