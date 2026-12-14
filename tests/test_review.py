"""Read-only Git Review MCP server (``kindling.review``), strict commit and
path confinement, ``reviewer-agent.yml`` deployment plan, and autonomous
end-to-end Worker <-> Agent Reviewer loops (iteration 10)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastmcp import Client
from mcp.types import TextContent

from conftest import APP, PYTHON, ROOT, Deployment, deployed, repository, scripted, shell, until
from kindling.review import DIFF_CAP, FILE_CAP, server
from kindling.workshop import Checked
from kindling.workspace import Directory, Git, Workspace
from people import Json, outcome, sent, signed_in
from test_workshop import SMALL, ended, messages, record, trees, values

TURN = {"tinderbox": {"protocol": "Work", "role": "reviewer", "keys": {"passId": "T-1.p1"}}}
CALC_CHECK = ("calc", 'python3 -c \'import calc; assert calc.add(2, 3) == 5, f"got {calc.add(2, 3)}"\'')


def text_of(result: Any) -> str:
    [part] = result.content
    assert isinstance(part, TextContent), part
    return part.text


def make_review_repo(tmp_path: Path) -> tuple[Directory, Workspace, str, str, str]:
    """Create a real git repository on ``main``, a task branch ``kindling/T-1``
    with two commits (``commit1`` and ``commit2``), a foreign branch
    ``other-branch`` with its own commit (``foreign``), a recorded check JSON
    for ``commit1`` only, and an uncommitted dirty edit in the worktree."""
    repo = repository(tmp_path / "repo")
    git = Git(repo)
    base = git.head("main")

    # Foreign branch with its own commit not reachable from kindling/T-1.
    git.run("checkout", "-q", "-b", "other-branch", base)
    (repo / "secret.txt").write_text("from foreign branch\n", encoding="utf-8")
    assert git.commit("Foreign commit")
    foreign = git.head("other-branch")
    git.run("checkout", "-q", "main")

    # Task T-1 workspace on kindling/T-1.
    directory = Directory(tmp_path / "workspaces")
    tree = directory.tree("T-1")
    tree.parent.mkdir(parents=True, exist_ok=True)
    git.run("worktree", "add", "-q", "-b", "kindling/T-1", str(tree), base)
    workspace = Workspace(
        task="T-1",
        project="small",
        repository=str(repo),
        target="main",
        branch="kindling/T-1",
        base=base,
        tree=str(tree),
    )
    directory.put(workspace)

    wt = Git(tree)
    (tree / "calc.py").write_text("def add(a, b):\n    # --flag-text marker\n    return a - b\n", encoding="utf-8")
    (tree / "docs" / "notes.md").write_text("# Notes\nline one\n", encoding="utf-8")
    assert wt.commit("Patch 1 of T-1")
    commit1 = wt.head()

    (tree / "calc.py").write_text("def add(a, b):\n    # --flag-text marker\n    return a + b\n", encoding="utf-8")
    assert wt.commit("Patch 2 of T-1")
    commit2 = wt.head()

    # Uncommitted edit in the worktree must never leak into object-store reads.
    (tree / "calc.py").write_text("DIRTY UNCOMMITTED CONTENT\n", encoding="utf-8")
    (tree / "untracked.txt").write_text("should not appear\n", encoding="utf-8")

    # Recorded check for commit1 only; commit2 has none.
    checks = directory.checks("T-1")
    checks.mkdir(parents=True, exist_ok=True)
    done = Checked(
        task="T-1",
        commit=commit1,
        check="python3 -m unittest",
        result="failed",
        status=1,
        output="exit status 1\nAssertionError: -1 != 5\n",
    )
    (checks / f"{commit1}.json").write_text(json.dumps(done.model_dump(), indent=2), encoding="utf-8")
    return directory, workspace, commit1, commit2, foreign


async def test_review_tools_and_strict_confinement(tmp_path: Path) -> None:
    """All six read-only tools inspect git's object store at the validated
    commit SHA, refuse commits outside the task branch, refuse flag-like
    commits, refuse invalid/escaping/.git paths, refuse non-Work turns, and
    leave both the repository and the worktree completely untouched."""
    directory, workspace, commit1, commit2, foreign = make_review_repo(tmp_path)
    repo_git = Git(Path(workspace.repository))
    tree_git = Git(Path(workspace.tree))

    before_repo_head = repo_git.head("main")
    before_branch_head = repo_git.head(workspace.branch)
    before_repo_status = repo_git.out("status", "--porcelain")
    before_tree_status = tree_git.out("status", "--porcelain")

    async with Client(server(directory)) as client:
        # Exactly the 6 read-only tools, zero write/shell tools.
        assert {tool.name for tool in await client.list_tools()} == {"diff", "list_files", "read_file", "grep", "log", "check"}

        # 1. diff: works on full and abbreviated SHAs, optional path filter, base commit reports no changes.
        diff1 = text_of(await client.call_tool("diff", {"commit": commit1}, meta=TURN))
        assert "return a - b" in diff1 and "DIRTY UNCOMMITTED" not in diff1
        diff1_short = text_of(await client.call_tool("diff", {"commit": commit1[:8]}, meta=TURN))
        assert diff1_short == diff1
        diff1_calc = text_of(await client.call_tool("diff", {"commit": commit1, "path": "calc.py"}, meta=TURN))
        assert "return a - b" in diff1_calc and "docs/notes.md" not in diff1_calc
        diff1_docs = text_of(await client.call_tool("diff", {"commit": commit1, "path": "docs/notes.md"}, meta=TURN))
        assert "line one" in diff1_docs and "calc.py" not in diff1_docs
        diff_base = text_of(await client.call_tool("diff", {"commit": workspace.base}, meta=TURN))
        assert diff_base == "no changes"

        # 2. list_files: root and subdirectory, never includes untracked worktree files.
        listed_all = json.loads(text_of(await client.call_tool("list_files", {"commit": commit1}, meta=TURN)))
        assert listed_all == ["README.md", "calc.py", "docs/board.md", "docs/notes.md"]
        listed_docs = json.loads(text_of(await client.call_tool("list_files", {"commit": commit1, "path": "docs"}, meta=TURN)))
        assert listed_docs == ["docs/board.md", "docs/notes.md"]

        # 3. read_file: reads exact blob from object store (not dirty worktree), supports line slices, refuses missing file & directories.
        file1 = text_of(await client.call_tool("read_file", {"commit": commit1, "path": "calc.py"}, meta=TURN))
        assert file1 == "def add(a, b):\n    # --flag-text marker\n    return a - b\n"
        file1_slice = text_of(
            await client.call_tool("read_file", {"commit": commit1, "path": "calc.py", "start_line": 2, "end_line": 3}, meta=TURN)
        )
        assert file1_slice == "calc.py (lines 2-3 of 3):\n2:     # --flag-text marker\n3:     return a - b\n"
        file1_past = text_of(
            await client.call_tool("read_file", {"commit": commit1, "path": "calc.py", "start_line": 99}, meta=TURN)
        )
        assert "past end of file" in file1_past
        file2 = text_of(await client.call_tool("read_file", {"commit": commit2, "path": "./calc.py"}, meta=TURN))
        assert file2 == "def add(a, b):\n    # --flag-text marker\n    return a + b\n"

        missing = await client.call_tool("read_file", {"commit": commit1, "path": "nope.py"}, meta=TURN, raise_on_error=False)
        assert missing.is_error and "does not exist" in text_of(missing)
        as_dir = await client.call_tool("read_file", {"commit": commit1, "path": "docs"}, meta=TURN, raise_on_error=False)
        assert as_dir.is_error and "is not a file" in text_of(as_dir)

        # 4. grep: fixed-string search, handles dash-prefixed patterns safely, exit 1 -> "no matches".
        found = text_of(await client.call_tool("grep", {"commit": commit1, "pattern": "--flag-text"}, meta=TURN))
        assert "calc.py:2:    # --flag-text marker" in found
        scoped = text_of(await client.call_tool("grep", {"commit": commit1, "pattern": "line one", "path": "docs"}, meta=TURN))
        assert "docs/notes.md:2:line one" in scoped
        none_found = text_of(await client.call_tool("grep", {"commit": commit1, "pattern": "never-present-xyz"}, meta=TURN))
        assert none_found == "no matches"
        empty_pattern = await client.call_tool("grep", {"commit": commit1, "pattern": ""}, meta=TURN, raise_on_error=False)
        assert empty_pattern.is_error and "empty" in text_of(empty_pattern)

        # 5. log: commits from base to commit.
        logged = text_of(await client.call_tool("log", {"commit": commit2}, meta=TURN))
        assert "Patch 2 of T-1" in logged and "Patch 1 of T-1" in logged
        assert text_of(await client.call_tool("log", {"commit": workspace.base}, meta=TURN)) == "no commits since base"

        # 6. check: reads saved JSON (even when abbreviated SHA given), handles missing check cleanly.
        checked1 = text_of(await client.call_tool("check", {"commit": commit1[:10]}, meta=TURN))
        assert "command: python3 -m unittest" in checked1
        assert "result: failed" in checked1
        assert "status: 1" in checked1
        assert "AssertionError: -1 != 5" in checked1
        checked2 = text_of(await client.call_tool("check", {"commit": commit2}, meta=TURN))
        assert checked2 == "no check recorded for this commit"

        # -- Security & confinement refusals --
        # Foreign branch commit refused on every tool.
        for tool_name, arguments in (
            ("diff", {"commit": foreign}),
            ("list_files", {"commit": foreign}),
            ("read_file", {"commit": foreign, "path": "secret.txt"}),
            ("grep", {"commit": foreign, "pattern": "foreign"}),
            ("log", {"commit": foreign}),
            ("check", {"commit": foreign}),
        ):
            refused = await client.call_tool(tool_name, arguments, meta=TURN, raise_on_error=False)
            assert refused.is_error and "not a commit on branch" in text_of(refused), (tool_name, text_of(refused))

        # Flag-like strings and branch names refused as commits.
        for bad_commit in ("--all", "-n", "--exec=id", "HEAD", "main", "kindling/T-1", "abc", "g" * 40):
            refused = await client.call_tool("diff", {"commit": bad_commit}, meta=TURN, raise_on_error=False)
            assert refused.is_error and "not a valid commit SHA" in text_of(refused), (bad_commit, text_of(refused))

        # Escaping, absolute, empty, and .git paths refused.
        for bad_path in ("", "../secret.txt", "docs/../../etc/passwd", "/etc/passwd", ".git", ".git/config", "sub/.git/HEAD", "docs\\board.md"):
            for tool_name, extra in (("list_files", {}), ("read_file", {}), ("grep", {"pattern": "x"})):
                refused = await client.call_tool(tool_name, {"commit": commit1, "path": bad_path, **extra}, meta=TURN, raise_on_error=False)
                assert refused.is_error, (tool_name, bad_path)
        dot_read = await client.call_tool("read_file", {"commit": commit1, "path": "."}, meta=TURN, raise_on_error=False)
        assert dot_read.is_error

        # Non-Work turns, missing _meta, malformed passId, and missing workspace refused.
        for bad_meta in (
            None,
            {},
            {"tinderbox": {"protocol": "Plan", "role": "reviewer", "keys": {"passId": "T-1.p1"}}},
            {"tinderbox": {"protocol": "Work", "role": "reviewer", "keys": {}}},
            {"tinderbox": {"protocol": "Work", "role": "reviewer", "keys": {"passId": "not-a-pass"}}},
            {"tinderbox": {"protocol": "Work", "role": "reviewer", "keys": {"passId": "NO-SUCH-TASK.p1"}}},
        ):
            refused = await client.call_tool("diff", {"commit": commit1}, meta=bad_meta, raise_on_error=False)
            assert refused.is_error, bad_meta

    # Repository and worktree were never modified.
    assert repo_git.head("main") == before_repo_head
    assert repo_git.head(workspace.branch) == before_branch_head
    assert repo_git.out("status", "--porcelain") == before_repo_status
    assert tree_git.out("status", "--porcelain") == before_tree_status
    assert (Path(workspace.tree) / "calc.py").read_text(encoding="utf-8") == "DIRTY UNCOMMITTED CONTENT\n"


async def test_review_truncation_caps(tmp_path: Path) -> None:
    """Large diffs and files are capped with a clear truncation note."""
    directory, workspace, _, _, _ = make_review_repo(tmp_path)
    wt = Git(Path(workspace.tree))
    wt.reset()
    (Path(workspace.tree) / "big.txt").write_text("x" * (FILE_CAP + 5_000) + "\n", encoding="utf-8")
    assert wt.commit("Large file")
    big_commit = wt.head()

    async with Client(server(directory)) as client:
        diff_out = text_of(await client.call_tool("diff", {"commit": big_commit}, meta=TURN))
        assert "truncated:" in diff_out and len(diff_out.encode("utf-8")) < DIFF_CAP + 100
        file_out = text_of(await client.call_tool("read_file", {"commit": big_commit, "path": "big.txt"}, meta=TURN))
        assert "truncated:" in file_out and len(file_out.encode("utf-8")) < FILE_CAP + 100


async def test_review_diff_deterministic_audit_flags(tmp_path: Path) -> None:
    """``review_diff`` prepends deterministic audit banners for docs-only patches and
    modified pre-existing test lines (without firing on pure additive test methods)."""
    from kindling.review import _audit_diff_flags

    docs_only = (
        "diff --git a/docs/auth.rst b/docs/auth.rst\n"
        "--- a/docs/auth.rst\n"
        "+++ b/docs/auth.rst\n"
        "@@ -1,2 +1,3 @@\n"
        " Auth\n"
        "+Sessions do not use fallbacks.\n"
    )
    assert any("DOCS_ONLY_PATCH" in f for f in _audit_diff_flags(docs_only))

    additive_test = (
        "diff --git a/src/app.py b/src/app.py\n"
        "--- a/src/app.py\n"
        "+++ b/src/app.py\n"
        "@@ -1,1 +1,2 @@\n"
        " x = 1\n"
        "+y = 2\n"
        "diff --git a/tests/test_app.py b/tests/test_app.py\n"
        "--- a/tests/test_app.py\n"
        "+++ b/tests/test_app.py\n"
        "@@ -1,2 +1,4 @@\n"
        " def test_old():\n"
        "     assert True\n"
        "+def test_new():\n"
        "+    assert True\n"
    )
    assert _audit_diff_flags(additive_test) == []

    rewritten_test = (
        "diff --git a/tests/model_formsets/test_uuid.py b/tests/model_formsets/test_uuid.py\n"
        "--- a/tests/model_formsets/test_uuid.py\n"
        "+++ b/tests/model_formsets/test_uuid.py\n"
        "@@ -44,3 +44,3 @@\n"
        "-        self.assertIsNone(formset.instance.uuid)\n"
        "+        self.assertIsNotNone(formset.instance.uuid)\n"
    )
    flags = _audit_diff_flags(rewritten_test)
    assert any("EXISTING_TEST_MODIFIED" in f and "tests/model_formsets/test_uuid.py" in f for f in flags)


async def test_review_run_executes_in_isolated_throwaway_checkout(tmp_path: Path) -> None:
    """When ``allow_run=True``, ``review_run`` runs adversarial probes inside a throwaway
    detached checkout container at the sealed commit without mutating the task branch or tree."""
    from conftest import DOCKER, IMAGE
    from kindling.sandbox import Containers, Place, deployment_of
    from kindling.workshop import Bench, Repository

    containers = Containers(deployment_of(tmp_path / "workspaces"), DOCKER)
    if not containers.available() or not containers.has(IMAGE):
        pytest.skip("Docker or test image unavailable")

    directory, workspace, commit1, commit2, _ = make_review_repo(tmp_path)
    tree = Path(workspace.tree)
    repo = Path(workspace.repository)
    sealed_sha = commit1

    # Read-only server (default) does NOT expose `run`.
    async with Client(server(directory, containers=containers, allow_run=False)) as ro_client:
        ro_names = {t.name for t in await ro_client.list_tools()}
        assert "run" not in ro_names

    bench = Bench(directory, {"small": Repository(path=str(repo), branch="main")}, tmp_path, containers, 10.0, IMAGE)
    # Pass 1: throwaway checkout at commit1 (buggy: calc.add(2, 3) == -1).
    place1 = bench.checkout_review(workspace, sealed_sha)
    cname = containers.name("review", workspace.task)
    await containers.start(cname, IMAGE, place1)
    try:
        async with Client(server(directory, containers=containers, allow_run=True, limit=15.0)) as client:
            tool_names = {t.name for t in await client.list_tools()}
            assert "run" in tool_names
            # Write a falsification probe to /tmp AND mutate the throwaway checkout;
            # verify the probe catches the bug in commit1 (calc.add(2, 3) == -1) while
            # the real task tree stays completely clean.
            cmd = (
                "cat <<'EOF' > /tmp/break_probe.py\n"
                "import calc\n"
                "assert calc.add(2, 3) == 5, f'got {calc.add(2, 3)}'\n"
                "EOF\n"
                "echo dirty > throwaway_only.txt\n"
                "PYTHONPATH=. python3 /tmp/break_probe.py"
            )
            out = text_of(await client.call_tool("run", {"command": cmd, "description": "falsify calc.add()"}, meta=TURN))
            assert "AssertionError: got -1" in out
    finally:
        await containers.remove(cname)
        bench.cleared_review(workspace, place1)

    # Pass 2: throwaway checkout at commit2 (fixed: calc.add(2, 3) == 5) MUST use a
    # distinct path so Docker Desktop VirtioFS never hits a stale negative dentry.
    place2 = bench.checkout_review(workspace, commit2)
    assert place2.workspace != place1.workspace
    await containers.start(cname, IMAGE, place2)
    try:
        async with Client(server(directory, containers=containers, allow_run=True, limit=15.0)) as client:
            out2 = text_of(
                await client.call_tool(
                    "run",
                    {"command": "PYTHONPATH=. python3 -c 'import calc; assert calc.add(2, 3) == 5; print(\"OK\")'"},
                    meta=TURN,
                )
            )
            assert "OK" in out2
    finally:
        await containers.remove(cname)
        bench.cleared_review(workspace, place2)

    # Real task worktree and branch were never touched, and throwaway checkouts are gone!
    assert not (tree / "throwaway_only.txt").exists()
    assert Git(tree).head() == commit2
    assert not place1.workspace.exists()
    assert not place2.workspace.exists()
    assert await containers.names() == []



def test_reviewer_agent_deployment_is_planned(tmp_path: Path) -> None:
    """``firebox plan`` resolves ``tinderbox.yml`` + ``agent.yml`` +
    ``reviewer-agent.yml`` + a model patch cleanly, without duplicating
    ``KINDLING_WORKSPACES``, while keeping human-reviewer plans valid."""
    model_patch = tmp_path / "model.yml"
    model_patch.write_text(
        (APP / "model.example.yml").read_text(encoding="utf-8")
        + "\n- id: reviewer-agent\n  config:\n    model:\n      url: ENDPOINT\n      name: MODEL\n      key_env: KINDLING_MODEL_KEY\n",
        encoding="utf-8",
    )
    done = subprocess.run(
        [
            str(PYTHON),
            "-m",
            "firebox",
            "plan",
            str(APP / "tinderbox.yml"),
            "--patch",
            str(APP / "agent.yml"),
            "--patch",
            str(APP / "reviewer-agent.yml"),
            "--patch",
            str(model_patch),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
    lines = done.stdout.splitlines()
    assert "review: ReviewMcp, needs Toolsets, WorkshopInfo, provides nothing" in lines
    assert "    module: kindling.review" in lines
    assert "    prefix: review" in lines
    assert "reviewer-knowledge-tools: KnowledgeToolsPlugin, needs KnowledgeService, Toolsets, provides nothing" in lines
    assert "reviewer-agent: AgentRole, needs Runtime, Toolsets, RoleDirectory, MemoryStore, provides nothing" in lines
    assert "KINDLING_WORKSPACES" not in (APP / "reviewer-agent.yml").read_text(encoding="utf-8")

    # Human-reviewer deployment plan with model.example.yml stays valid.
    human = subprocess.run(
        [str(PYTHON), "-m", "firebox", "plan", str(APP / "tinderbox.yml"), "--patch", str(APP / "agent.yml"), "--patch", str(APP / "model.example.yml")],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert human.returncode == 0, human.stderr


def reviewer_patch(reviewer: str) -> str:
    """Patch over ``agent.yml`` + ``reviewer-agent.yml`` substituting the
    scripted worker and scripted reviewer models."""
    return (
        scripted("ShellWorker")
        + shell()
        + f'- {{id: reviewer-agent, name: "scripted:{reviewer}", config: {{model: {{name: scripted}}}}}}\n'
    )


async def trajectory_calls(client: Any, role: str, pass_id: str) -> tuple[list[str], str]:
    """Wait for one finished trajectory run for *(role, pass_id)* and return
    ``(tool_call_names, final_message_name)``."""
    asked = {"role": role, "keys": json.dumps({"passId": pass_id})}

    async def look() -> Json | None:
        answer = await client.get("/trajectories", params=asked)
        assert answer.status_code == 200, answer.text
        runs: list[Json] = answer.json()
        return runs[0] if len(runs) == 1 and runs[0]["ended"] is not None else None

    run = await until(look, f"trajectory of {role} for {pass_id}")
    events = [one["event"] for one in run["events"]]
    calls = [event["toolCallName"] for event in events if event["type"] == "TOOL_CALL_START"]
    final: str = events[-1]["event"]["result"]["message"] if "event" in events[-1] else events[-1]["result"]["message"]
    return calls, final


async def test_autonomous_two_pass_worker_and_agent_reviewer(tmp_path: Path) -> None:
    """Full autonomous 2-pass Worker <-> Reviewer loop with real Docker
    containers and a real project check:
    - Pass 1: worker writes buggy ``calc.py`` -> check fails -> reviewer calls
      ``review_check`` and ``review_diff`` -> sends ``Return(fix=...)``.
    - Pass 2: Workshop auto-opens ``T-1.p2`` with ``priorFix`` -> worker fixes
      ``calc.py`` and runs verification in Docker -> check passes -> reviewer
      inspects ``commit2`` -> sends ``Take(taken=commit2)`` -> Workshop merges
      ``--no-ff`` -> ``outcome="done"`` on ``main``."""
    patch = tmp_path / "scripted.yml"
    patch.write_text(reviewer_patch("ScriptedReviewer"), encoding="utf-8")
    async with deployed(tmp_path / "data", APP / "agent.yml", APP / "reviewer-agent.yml", patch, checks=(CALC_CHECK,)) as deployment:
        git = Git(deployment.repository)
        began = git.head("main")
        async with signed_in(deployment, "olga", "Work/lead") as olga:
            await olga.client.put("/entities/Project/calc", json={"project_id": "calc", "name": "Calc"})
            await olga.plan("calc", "T-1", "Add function", "write calc.py: def add(a, b): return a - b\n")
            assert (await olga.assign("T-1")).status_code == 201

            # Pass 1 ends Returned(outcome="fixes"), then Pass 2 ends Merged(outcome="done") automatically.
            said1 = await ended(olga, "T-1", "Returned", attempt=1)
            assert said1["outcome"] == "fixes"
            said2 = await ended(olga, "T-1", "Merged", attempt=2)
            assert said2["outcome"] == "done" and said2["merge"] == git.head("main")
            assert await outcome(olga, "T-1") == "done"

            # Verify --no-ff merge commit and fixed code on main, and worktree removed.
            parents = git.out("rev-list", "--parents", "-n", "1", said2["merge"]).split()
            assert len(parents) == 3, f"expected --no-ff merge commit with 2 parents, got {parents}"
            assert parents[1] == began
            assert (deployment.repository / "calc.py").read_text(encoding="utf-8") == "def add(a, b): return a + b\n"
            assert not (trees(deployment) / "T-1").exists()

            # Verify pass 2 carried priorCommit and priorFix.
            p2 = values(await record(olga, "T-1", attempt=2))
            assert p2["attempt"] == 2 and p2["priorCommit"] == said1["commit"] and "return a + b" in p2["priorFix"]

            # Trajectories record both worker shell_* calls and reviewer review_* calls across both passes.
            w1_calls, w1_msg = await trajectory_calls(olga.client, "Work/worker", "T-1.p1")
            assert w1_msg == "Patch" and "shell_write_file" in w1_calls
            r1_calls, r1_msg = await trajectory_calls(olga.client, "Work/reviewer", "T-1.p1")
            assert r1_msg == "Return"
            assert r1_calls == ["review_check", "review_diff", "review_log", "review_list_files", "review_read_file", "review_grep"]

            w2_calls, w2_msg = await trajectory_calls(olga.client, "Work/worker", "T-1.p2")
            assert w2_msg == "Patch" and "shell_write_file" in w2_calls and "shell_run" in w2_calls
            r2_calls, r2_msg = await trajectory_calls(olga.client, "Work/reviewer", "T-1.p2")
            assert r2_msg == "Take"
            assert r2_calls == ["review_check", "review_diff", "review_log", "review_list_files", "review_read_file", "review_grep"]

            assert await deployment.containers.names() == []


async def test_autonomous_reviewer_exhausts_pass_budget(tmp_path: Path) -> None:
    """With ``passes: 2``, an autonomous reviewer returning twice closes the
    task with ``outcome="not_done"`` and removes the worktree."""
    patch = tmp_path / "scripted.yml"
    patch.write_text(reviewer_patch("AlwaysReturnReviewer"), encoding="utf-8")
    async with deployed(tmp_path / "data", APP / "agent.yml", APP / "reviewer-agent.yml", patch, settings={"passes": "2"}) as deployment:
        deployment.makeup(SMALL, "small", "Small")
        async with signed_in(deployment, "olga", "Work/lead") as olga:
            await olga.plan("small", "T-1", "Never good enough", "write note.txt: first try", about="small:board")
            assert (await olga.assign("T-1")).status_code == 201

            said1 = await ended(olga, "T-1", "Returned", attempt=1)
            assert said1["outcome"] == "fixes"
            said2 = await ended(olga, "T-1", "Returned", attempt=2)
            assert said2["outcome"] == "not_done"
            assert await outcome(olga, "T-1") == "not_done"
            assert not (trees(deployment) / "T-1").exists()
            assert (await olga.client.get("/record", params={"keys": json.dumps({"passId": "T-1.p3"})})).status_code == 404

            r1_calls, r1_msg = await trajectory_calls(olga.client, "Work/reviewer", "T-1.p1")
            r2_calls, r2_msg = await trajectory_calls(olga.client, "Work/reviewer", "T-1.p2")
            assert (r1_msg, r2_msg) == ("Return", "Return")
            assert "review_check" in r1_calls and "review_diff" in r1_calls
            assert "review_check" in r2_calls and "review_diff" in r2_calls
            assert await deployment.containers.names() == []


async def test_autonomous_reviewer_drops_on_pass_1(tmp_path: Path) -> None:
    """An autonomous reviewer sending ``Drop`` on pass 1 immediately closes
    the task with ``outcome="not_done"``, removes the worktree, and opens no
    pass 2."""
    patch = tmp_path / "scripted.yml"
    patch.write_text(reviewer_patch("DropReviewer"), encoding="utf-8")
    async with deployed(tmp_path / "data", APP / "agent.yml", APP / "reviewer-agent.yml", patch, settings={"passes": "3"}) as deployment:
        deployment.makeup(SMALL, "small", "Small")
        async with signed_in(deployment, "olga", "Work/lead") as olga:
            await olga.plan("small", "T-1", "Unworkable", "write note.txt: draft", about="small:board")
            assert (await olga.assign("T-1")).status_code == 201

            said = await ended(olga, "T-1", "Dropped", attempt=1)
            assert said["outcome"] == "not_done" and said["dropReason"] == "Specification is contradictory"
            assert await outcome(olga, "T-1") == "not_done"
            facts = await olga.task("T-1")
            assert facts["reason"] == "Specification is contradictory"
            assert not (trees(deployment) / "T-1").exists()
            assert (await olga.client.get("/record", params={"keys": json.dumps({"passId": "T-1.p2"})})).status_code == 404
            assert sent(await olga.entries(20, task="T-1")) == ["Assign", "Ready", "Specified", "Mapped", "Critiqued", "Approved", "Patch", "Sealed", "Drop", "Dropped"]
            assert messages(await record(olga, "T-1", attempt=1)) == ["Assign", "Dropped"]

            r1_calls, r1_msg = await trajectory_calls(olga.client, "Work/reviewer", "T-1.p1")
            assert r1_msg == "Drop" and "review_check" in r1_calls and "review_diff" in r1_calls
            assert await deployment.containers.names() == []
