"""Iteration 12: Forgejo integration (project registration, idempotent open-issue
intake into KB + ``Triage``, grant-checked branch push, pull-request creation,
issue comments, and label sync)."""

from __future__ import annotations

import json
import subprocess
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pytest
from firebox import BadEntry
from pydantic import ValidationError

from conftest import Deployment, deployed, port_free, PORT, until
from kindling.forge import (
    GITHUB_API_URL,
    GITHUB_API_VERSION,
    ForgeConfig,
    ForgeProjectConfig,
    GitHubClient,
    parse_external_ref,
)
from people import Json, signed_in


class FakeForgejo:
    """In-memory Forgejo ``/api/v1`` server for offline tests."""

    def __init__(self, expected_token: str) -> None:
        self.expected_token = expected_token
        self.issues: dict[str, list[dict[str, Any]]] = {}
        self.pulls: dict[str, list[dict[str, Any]]] = {}
        self.comments: dict[tuple[str, int], list[str]] = {}
        self.repo_labels: dict[str, list[dict[str, Any]]] = {}
        self.applied_labels: dict[tuple[str, int], list[int]] = {}
        self.requests: list[dict[str, Any]] = []
        self._next_pr = 1

    def add_issue(self, repo: str, number: int, title: str, body: str = "", *, is_pr: bool = False) -> None:
        item: dict[str, Any] = {
            "number": number,
            "title": title,
            "body": body,
            "state": "open",
            "html_url": f"https://forge.test/{repo}/issues/{number}",
            "labels": [],
        }
        if is_pr:
            item["pull_request"] = {"merged": False}
        self.issues.setdefault(repo, []).append(item)

    def close_issue(self, repo: str, number: int) -> None:
        for item in self.issues.get(repo, []):
            if item["number"] == number:
                item["state"] = "closed"

    def set_labels(self, repo: str, labels: dict[str, int]) -> None:
        self.repo_labels[repo] = [{"id": lid, "name": name} for name, lid in labels.items()]

    @contextmanager
    def serve(self) -> Iterator[str]:
        forge = self

        class Handler(BaseHTTPRequestHandler):
            def _send(self, status: int, payload: Any) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _auth_ok(self) -> bool:
                return self.headers.get("Authorization") == f"token {forge.expected_token}"

            def do_GET(self) -> None:
                parsed = urlparse(self.path)
                forge.requests.append({"method": "GET", "path": parsed.path, "query": parsed.query})
                if not self._auth_ok():
                    self._send(401, {"message": "unauthorized"})
                    return
                parts = [p for p in parsed.path.split("/") if p]
                # /api/v1/repos/{owner}/{name}/{resource}
                if len(parts) == 6 and parts[:3] == ["api", "v1", "repos"]:
                    repo = f"{parts[3]}/{parts[4]}"
                    resource = parts[5]
                    if resource == "issues":
                        open_only = [i for i in forge.issues.get(repo, []) if i["state"] == "open"]
                        self._send(200, open_only)
                        return
                    if resource == "pulls":
                        open_prs = [p for p in forge.pulls.get(repo, []) if p["state"] == "open"]
                        self._send(200, open_prs)
                        return
                    if resource == "labels":
                        self._send(200, forge.repo_labels.get(repo, []))
                        return
                self._send(404, {"message": "not found"})

            def do_POST(self) -> None:
                parsed = urlparse(self.path)
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length)) if length else {}
                forge.requests.append({"method": "POST", "path": parsed.path, "body": body})
                if not self._auth_ok():
                    self._send(401, {"message": "unauthorized"})
                    return
                parts = [p for p in parsed.path.split("/") if p]
                # POST /api/v1/repos/{owner}/{name}/pulls
                if len(parts) == 6 and parts[:3] == ["api", "v1", "repos"] and parts[5] == "pulls":
                    repo = f"{parts[3]}/{parts[4]}"
                    num = forge._next_pr
                    forge._next_pr += 1
                    pr = {
                        "number": num,
                        "title": body["title"],
                        "body": body.get("body", ""),
                        "state": "open",
                        "html_url": f"https://forge.test/{repo}/pulls/{num}",
                        "head": {"ref": body["head"]},
                        "base": {"ref": body["base"]},
                    }
                    forge.pulls.setdefault(repo, []).append(pr)
                    self._send(201, pr)
                    return
                # POST /api/v1/repos/{owner}/{name}/issues/{num}/comments
                if len(parts) == 8 and parts[:3] == ["api", "v1", "repos"] and parts[5] == "issues" and parts[7] == "comments":
                    repo = f"{parts[3]}/{parts[4]}"
                    num = int(parts[6])
                    forge.comments.setdefault((repo, num), []).append(body["body"])
                    self._send(201, {"id": 1, "body": body["body"]})
                    return
                # POST /api/v1/repos/{owner}/{name}/issues/{num}/labels
                if len(parts) == 8 and parts[:3] == ["api", "v1", "repos"] and parts[5] == "issues" and parts[7] == "labels":
                    repo = f"{parts[3]}/{parts[4]}"
                    num = int(parts[6])
                    forge.applied_labels.setdefault((repo, num), []).extend(body.get("labels", []))
                    self._send(200, [])
                    return
                self._send(404, {"message": "not found"})

            def log_message(self, format: str, *args: Any) -> None:
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_address[1]}"
        finally:
            server.shutdown()
            thread.join(10.0)
            server.server_close()


def test_forge_config_validation_and_token_resolution(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="owner/name"):
        ForgeProjectConfig(name="Bad", repo="not-a-slug")
    with pytest.raises(ValidationError, match="unknown forge grants"):
        ForgeProjectConfig(name="Bad", repo="owner/repo", grants=("push", "admin"))

    token_file = tmp_path / "forge.token"
    token_file.write_text("  secret-token-value \n", encoding="utf-8")
    cfg = ForgeConfig(url="https://git.example.org", token_file=token_file)
    assert cfg.resolve_token(tmp_path) == "secret-token-value"

    with pytest.raises(BadEntry, match="not both"):
        ForgeConfig(url="https://git.example.org", token_env="X", token_file=token_file).resolve_token(tmp_path)
    with pytest.raises(BadEntry, match="does not exist"):
        ForgeConfig(url="https://git.example.org", token_file=tmp_path / "missing").resolve_token(tmp_path)

    assert parse_external_ref("owner/demo#42") == ("owner/demo", 42)
    assert parse_external_ref("invalid") is None
    assert parse_external_ref(None) is None


async def test_forge_issue_intake_idempotency_drift_and_auto_triage(tmp_path: Path) -> None:
    """``POST /forge/sync`` reconciles open issues into KB tasks + ``Triage``
    idempotently, ignores PRs, reports drift when an issue closes on Forgejo,
    and enforces ``forge.sync:read`` / ``forge.sync:write`` scopes."""
    token_file = tmp_path / "forge.token"
    token_file.write_text("test-forge-token\n", encoding="utf-8")
    token_file.chmod(0o600)

    forge = FakeForgejo("test-forge-token")
    forge.add_issue("owner/demo", 10, "Fix empty input crash in parser", "Return [] when parse() receives an empty string and add a unit test.")
    forge.add_issue("owner/demo", 11, "Consider the matter at hand", "Maybe think about stuff later.")
    forge.add_issue("owner/demo", 12, "Existing PR should be ignored", "PR body", is_pr=True)

    with forge.serve() as forge_url:
        forge_patch = tmp_path / "forge.yml"
        forge_patch.write_text(
            "- id: forge\n"
            "  name: kindling.forge:ForgeSync\n"
            "  config:\n"
            f"    url: {forge_url}\n"
            f"    token_file: {token_file}\n"
            f"    projects_file: {tmp_path / 'data' / 'projects.json'}\n"
            "    projects:\n"
            "      P-1:\n"
            "        name: Demo\n"
            "        repo: owner/demo\n"
            "        branch: main\n"
            "        grants: [labels, comment, push, pr]\n"
            "        auto_triage: true\n"
            "        pr_on: manual\n",
            encoding="utf-8",
        )
        async with deployed(tmp_path / "data", forge_patch) as deployment:
            async with signed_in(deployment, "oscar") as oscar, signed_in(deployment, "olga", "Work/lead") as olga, signed_in(deployment, "rita") as rita:
                # Reviewer lacks forge.sync scopes -> 403.
                assert (await rita.client.get("/forge/projects")).status_code == 403
                assert (await rita.client.post("/forge/sync")).status_code == 403

                # Operator sees configured project and KB Project entity has forge metadata.
                listed = await oscar.client.get("/forge/projects")
                assert listed.status_code == 200, listed.text
                [proj] = listed.json()
                assert proj["project"] == "P-1" and proj["repo"] == "owner/demo" and proj["grants"] == ["labels", "comment", "push", "pr"]

                # First sync creates tasks P-1-10 and P-1-11 (ignoring PR #12) and submits both to Triage.
                synced = await olga.client.post("/forge/sync")
                assert synced.status_code == 200, synced.text
                [report] = synced.json()["projects"]
                assert report["open_issues"] == 2
                assert report["created"] == ["P-1-10", "P-1-11"]
                assert report["skipped"] == []
                assert report["drifted"] == []
                assert report["triaged"] == ["P-1-10", "P-1-11"]

                # Wait for Triage to classify & band both imported tasks.
                async def both_triaged() -> tuple[Json, Json] | None:
                    t10, t11 = await olga.task("P-1-10"), await olga.task("P-1-11")
                    if t10.get("triage_band") and t11.get("triage_band"):
                        return t10, t11
                    return None

                t10, t11 = await until(both_triaged, "imported issues to finish Triage")
                assert t10["external_ref"] == "owner/demo#10" and t10["triage_band"] == "auto" and t10["triage_decision"] == "proceed"
                assert t11["external_ref"] == "owner/demo#11" and t11["triage_band"] == "escalated"

                # Second sync is completely idempotent.
                again = await oscar.client.post("/forge/sync")
                assert again.status_code == 200
                [report2] = again.json()["projects"]
                assert report2["created"] == [] and report2["skipped"] == ["P-1-10", "P-1-11"] and report2["drifted"] == []

                # Close issue #11 on Forgejo -> third sync reports drift without closing the Task.
                forge.close_issue("owner/demo", 11)
                drifted = await oscar.client.post("/forge/sync")
                assert drifted.status_code == 200
                [report3] = drifted.json()["projects"]
                assert report3["drifted"] == ["P-1-11"]
                still_open = await olga.task("P-1-11")
                assert "outcome" not in still_open


async def test_forge_auto_publish_pr_push_comment_labels_and_grants(tmp_path: Path) -> None:
    """Full autonomous pipeline from Forgejo issue -> ``POST /forge/sync`` ->
    ``Triage`` (auto) -> ``Policy`` (``auto_assign: true``) -> ``Work`` ->
    ``Take`` -> ``Merged`` -> ``ForgeSync`` automatically pushes
    ``kindling/<task>`` to a real git bare remote, opens Forgejo PR #1 with
    ``Closes #7``, comments on issue #7, attaches matching labels, and updates
    the KB task; second ``POST /forge/pr/{task}`` is idempotent; projects
    without ``push`` grant fail with HTTP 403 ``ForgeGrantError``."""
    token_file = tmp_path / "forge.token"
    token_file.write_text("publish-token\n", encoding="utf-8")
    token_file.chmod(0o600)

    forge = FakeForgejo("publish-token")
    forge.add_issue("owner/demo", 7, "Fix parser crash on empty input", "Return [] when parse() receives an empty string and add a unit test.")
    forge.set_labels("owner/demo", {"bug": 101, "P1": 102, "feature": 103})

    bare_remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare_remote)], check=True)

    with forge.serve() as forge_url:
        policy_patch = tmp_path / "policy.yml"
        policy_patch.write_text("- id: policy\n  config:\n    auto_assign: true\n", encoding="utf-8")
        forge_patch = tmp_path / "forge.yml"
        forge_patch.write_text(
            "- id: forge\n"
            "  name: kindling.forge:ForgeSync\n"
            "  config:\n"
            f"    url: {forge_url}\n"
            f"    token_file: {token_file}\n"
            f"    projects_file: {tmp_path / 'data' / 'projects.json'}\n"
            "    projects:\n"
            "      P-1:\n"
            "        name: Demo\n"
            "        repo: owner/demo\n"
            "        branch: main\n"
            "        remote: origin\n"
            "        grants: [labels, comment, push, pr]\n"
            "        auto_triage: true\n"
            "        pr_on: merged\n"
            "      small:\n"
            "        name: ReadOnly\n"
            "        repo: owner/readonly\n"
            "        branch: main\n"
            "        grants: [comment]\n"
            "        auto_triage: false\n"
            "        pr_on: manual\n",
            encoding="utf-8",
        )

        # Create deployment so its local repository exists, then wire bare_remote as `origin` before starting.
        deployment = Deployment(tmp_path / "data", port_free(PORT), patches=(policy_patch, forge_patch))
        deployment.setup()
        subprocess.run(["git", "-C", str(deployment.repository), "remote", "add", "origin", str(bare_remote)], check=True)
        subprocess.run(["git", "-C", str(deployment.repository), "push", "-q", "origin", "main"], check=True)

        await deployment.start()
        try:
            async with signed_in(deployment, "olga", "Work/lead") as olga, signed_in(deployment, "rita") as rita:
                # 1. Sync issue #7 -> Triage(auto) -> auto_assign Work pass 1 -> Sealed!
                sync_resp = await olga.client.post("/forge/sync", params={"project": "P-1"})
                assert sync_resp.status_code == 200, sync_resp.text
                assert sync_resp.json()["projects"][0]["created"] == ["P-1-7"]

                async def sealed() -> Json | None:
                    props = await olga.task("P-1-7")
                    return props if props.get("commit") else None

                await until(sealed, "P-1-7 auto-assigned and sealed")

                # 2. Rita takes -> Workshop merges -> ForgeSync auto-pushes branch and opens PR #1!
                assert (await rita.take("P-1-7", attempt=1)).status_code == 201

                async def published() -> Json | None:
                    props = await olga.task("P-1-7")
                    return props if props.get("pr_number") else None

                done = await until(published, "ForgeSync to auto-publish PR for P-1-7")
                assert done["outcome"] == "done"
                assert done["pr_number"] == 1
                assert done["pr_url"] == "https://forge.test/owner/demo/pulls/1"

                # Verify branch was actually pushed to the bare git remote!
                refs = subprocess.run(["git", "-C", str(bare_remote), "branch", "--list", "kindling/P-1-7"], capture_output=True, text=True, check=True)
                assert "kindling/P-1-7" in refs.stdout

                # Verify PR body links `Closes #7`, comment posted, and labels attached.
                [pr] = forge.pulls["owner/demo"]
                assert pr["head"]["ref"] == "kindling/P-1-7" and pr["base"]["ref"] == "main"
                assert "Closes #7" in pr["body"]
                assert forge.comments[("owner/demo", 7)] == ["Kindling opened pull request #1: https://forge.test/owner/demo/pulls/1"]
                assert sorted(forge.applied_labels[("owner/demo", 7)]) == [101, 102]

                # 3. Calling POST /forge/pr/P-1-7 again is idempotent (reuses PR #1, no duplicate comment).
                repeat = await olga.client.post("/forge/pr/P-1-7")
                assert repeat.status_code == 200, repeat.text
                body = repeat.json()
                assert body["pr_number"] == 1 and body["created"] is False and body["commented"] is False
                assert len(forge.pulls["owner/demo"]) == 1
                assert len(forge.comments[("owner/demo", 7)]) == 1

                # 4. Project without `push` grant refuses manual PR publish with 403 ForgeGrantError.
                await olga.plan("small", "RO-1", "Blocked publish", "Task on project without push grant.")
                denied = await olga.client.post("/forge/pr/RO-1")
                assert denied.status_code == 403
                assert denied.json()["error"] == "ForgeGrantError"
        finally:
            deployment.stop()


class FakeGitHub:
    """In-memory GitHub REST API server (``/repos/...``, Bearer auth, string label names)."""

    def __init__(self, expected_token: str) -> None:
        self.expected_token = expected_token
        self.issues: dict[str, list[dict[str, Any]]] = {}
        self.pulls: dict[str, list[dict[str, Any]]] = {}
        self.comments: dict[tuple[str, int], list[str]] = {}
        self.repo_labels: dict[str, list[dict[str, Any]]] = {}
        self.applied_labels: dict[tuple[str, int], list[str]] = {}
        self.requests: list[dict[str, Any]] = []
        self._next_pr = 100

    def add_issue(self, repo: str, number: int, title: str, body: str = "", *, is_pr: bool = False) -> None:
        item: dict[str, Any] = {
            "number": number,
            "title": title,
            "body": body,
            "state": "open",
            "html_url": f"https://github.com/{repo}/issues/{number}",
            "labels": [],
        }
        if is_pr:
            item["pull_request"] = {"url": f"https://api.github.com/repos/{repo}/pulls/{number}"}
        self.issues.setdefault(repo, []).append(item)

    def set_labels(self, repo: str, names: list[str]) -> None:
        self.repo_labels[repo] = [{"name": name} for name in names]

    @contextmanager
    def serve(self) -> Iterator[str]:
        gh = self

        class Handler(BaseHTTPRequestHandler):
            def _send(self, status: int, payload: Any) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _headers_ok(self) -> bool:
                return (
                    self.headers.get("Authorization") == f"Bearer {gh.expected_token}"
                    and self.headers.get("Accept") == "application/vnd.github+json"
                    and self.headers.get("X-GitHub-Api-Version") == GITHUB_API_VERSION
                )

            def do_GET(self) -> None:
                parsed = urlparse(self.path)
                gh.requests.append({"method": "GET", "path": parsed.path, "query": parsed.query})
                if not self._headers_ok():
                    self._send(401, {"message": "Bad credentials or headers"})
                    return
                parts = [p for p in parsed.path.split("/") if p]
                # /repos/{owner}/{name}/{resource}
                if len(parts) == 4 and parts[0] == "repos":
                    repo = f"{parts[1]}/{parts[2]}"
                    resource = parts[3]
                    if resource == "issues":
                        self._send(200, [i for i in gh.issues.get(repo, []) if i["state"] == "open"])
                        return
                    if resource == "pulls":
                        self._send(200, [p for p in gh.pulls.get(repo, []) if p["state"] == "open"])
                        return
                    if resource == "labels":
                        self._send(200, gh.repo_labels.get(repo, []))
                        return
                self._send(404, {"message": "Not Found"})

            def do_POST(self) -> None:
                parsed = urlparse(self.path)
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length)) if length else {}
                gh.requests.append({"method": "POST", "path": parsed.path, "body": body})
                if not self._headers_ok():
                    self._send(401, {"message": "Bad credentials or headers"})
                    return
                parts = [p for p in parsed.path.split("/") if p]
                if len(parts) == 4 and parts[0] == "repos" and parts[3] == "pulls":
                    repo = f"{parts[1]}/{parts[2]}"
                    num = gh._next_pr
                    gh._next_pr += 1
                    pr = {
                        "number": num,
                        "title": body["title"],
                        "body": body.get("body", ""),
                        "state": "open",
                        "html_url": f"https://github.com/{repo}/pull/{num}",
                        "head": {"ref": body["head"]},
                        "base": {"ref": body["base"]},
                    }
                    gh.pulls.setdefault(repo, []).append(pr)
                    self._send(201, pr)
                    return
                if len(parts) == 6 and parts[0] == "repos" and parts[3] == "issues" and parts[5] == "comments":
                    repo = f"{parts[1]}/{parts[2]}"
                    num = int(parts[4])
                    gh.comments.setdefault((repo, num), []).append(body["body"])
                    self._send(201, {"id": 1, "body": body["body"]})
                    return
                if len(parts) == 6 and parts[0] == "repos" and parts[3] == "issues" and parts[5] == "labels":
                    repo = f"{parts[1]}/{parts[2]}"
                    num = int(parts[4])
                    gh.applied_labels.setdefault((repo, num), []).extend(body.get("labels", []))
                    self._send(200, [{"name": name} for name in body.get("labels", [])])
                    return
                self._send(404, {"message": "Not Found"})

            def log_message(self, format: str, *args: Any) -> None:
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_address[1]}"
        finally:
            server.shutdown()
            thread.join(10.0)
            server.server_close()


async def test_github_client_and_provider_endpoint_resolution(tmp_path: Path) -> None:
    """``GitHubClient`` speaks GitHub REST headers/paths/string labels, and
    ``ForgeConfig.resolve_project_endpoint`` normalizes GitHub URLs and never
    leaks tokens across providers or hosts."""
    gh = FakeGitHub("ghp-secret")
    gh.add_issue("octo/app", 5, "Support CSV export", "Add deterministic CSV export.")
    gh.add_issue("octo/app", 6, "Ignore PR in /issues", "PR body", is_pr=True)
    gh.set_labels("octo/app", ["bug", "P1", "feature"])

    with gh.serve() as gh_url:
        client = GitHubClient(gh_url, "ghp-secret")
        issues = await client.list_open_issues("octo/app")
        assert [i.number for i in issues] == [5]
        assert issues[0].html_url == "https://github.com/octo/app/issues/5"

        pr = await client.create_pull("octo/app", title="Export CSV", body="Closes #5", head="kindling/APP-5", base="main")
        assert pr.number == 100
        assert pr.html_url == "https://github.com/octo/app/pull/100"

        pulls = await client.list_open_pulls("octo/app")
        assert [(p.number, p.head, p.base) for p in pulls] == [(100, "kindling/APP-5", "main")]

        await client.create_comment("octo/app", 5, "Opened PR #100")
        assert gh.comments[("octo/app", 5)] == ["Opened PR #100"]

        attached = await client.add_labels("octo/app", 5, ["feature", "P1", "nonexistent"])
        assert attached == ["feature", "P1"]
        assert gh.applied_labels[("octo/app", 5)] == ["feature", "P1"]

    # Endpoint & token isolation checks.
    forgejo_tok = tmp_path / "forgejo.tok"
    forgejo_tok.write_text("fj-secret\n", encoding="utf-8")
    github_tok = tmp_path / "github.tok"
    github_tok.write_text("gh-secret\n", encoding="utf-8")

    gh_default = ForgeConfig(provider="github", token_file=github_tok)
    assert gh_default.resolve_default_url() == GITHUB_API_URL
    assert ForgeConfig(provider="github", url="https://github.com").resolve_default_url() == GITHUB_API_URL

    mixed = ForgeConfig(
        provider="forgejo",
        url="https://git.example.org",
        token_file=forgejo_tok,
        projects={
            "fj": ForgeProjectConfig(name="FJ", repo="owner/fj"),
            "gh_no_tok": ForgeProjectConfig(name="GH Public", provider="github", repo="owner/public"),
            "gh_with_tok": ForgeProjectConfig(name="GH Private", provider="github", token_file=github_tok, repo="owner/private"),
        },
    )
    default_tok = mixed.resolve_token(tmp_path)
    assert mixed.resolve_project_endpoint("fj", mixed.projects["fj"], tmp_path, default_tok) == ("forgejo", "https://git.example.org", "fj-secret")
    # Switching provider does NOT leak the Forgejo token to GitHub.
    assert mixed.resolve_project_endpoint("gh_no_tok", mixed.projects["gh_no_tok"], tmp_path, default_tok) == ("github", GITHUB_API_URL, None)
    assert mixed.resolve_project_endpoint("gh_with_tok", mixed.projects["gh_with_tok"], tmp_path, default_tok) == ("github", GITHUB_API_URL, "gh-secret")

    with pytest.raises(BadEntry, match="requires a url"):
        no_url = ForgeConfig(provider="forgejo", projects={"fj": ForgeProjectConfig(name="FJ", repo="owner/fj")})
        no_url.resolve_project_endpoint("fj", no_url.projects["fj"], tmp_path, None)


async def test_forge_mixed_github_and_forgejo_sync_and_pr(tmp_path: Path) -> None:
    """A single ``ForgeSync`` plugin reconciles a GitHub project and a Forgejo
    project side by side, reporting each provider on ``GET /forge/projects`` and
    opening a GitHub PR with string labels on ``POST /forge/pr/{task}``."""
    gh_token = tmp_path / "github.token"
    gh_token.write_text("gh-test-token\n", encoding="utf-8")
    fj_token = tmp_path / "forgejo.token"
    fj_token.write_text("fj-test-token\n", encoding="utf-8")

    gh = FakeGitHub("gh-test-token")
    gh.add_issue("octo/demo", 3, "Fix empty input crash in parser", "Return [] when parse() receives an empty string.")
    gh.set_labels("octo/demo", ["bug", "P1"])

    fj = FakeForgejo("fj-test-token")
    fj.add_issue("internal/tool", 9, "Add CLI version flag", "Print package version when --version is passed.")

    bare_remote = tmp_path / "gh-remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare_remote)], check=True)

    with gh.serve() as gh_url, fj.serve() as fj_url:
        policy_patch = tmp_path / "policy.yml"
        policy_patch.write_text("- id: policy\n  config:\n    auto_assign: true\n", encoding="utf-8")
        forge_patch = tmp_path / "forge.yml"
        forge_patch.write_text(
            "- id: forge\n"
            "  name: kindling.forge:ForgeSync\n"
            "  config:\n"
            "    provider: github\n"
            f"    url: {gh_url}\n"
            f"    token_file: {gh_token}\n"
            f"    projects_file: {tmp_path / 'data' / 'projects.json'}\n"
            "    projects:\n"
            "      P-1:\n"
            "        name: Octo Demo\n"
            "        repo: octo/demo\n"
            "        branch: main\n"
            "        remote: origin\n"
            "        grants: [labels, comment, push, pr]\n"
            "        auto_triage: true\n"
            "        pr_on: merged\n"
            "      FJ-1:\n"
            "        name: Internal Tool\n"
            "        provider: forgejo\n"
            f"        url: {fj_url}\n"
            f"        token_file: {fj_token}\n"
            "        repo: internal/tool\n"
            "        branch: main\n"
            "        grants: [comment]\n"
            "        auto_triage: false\n"
            "        pr_on: manual\n",
            encoding="utf-8",
        )

        deployment = Deployment(tmp_path / "data", port_free(PORT), patches=(policy_patch, forge_patch))
        deployment.setup()
        subprocess.run(["git", "-C", str(deployment.repository), "remote", "add", "origin", str(bare_remote)], check=True)
        subprocess.run(["git", "-C", str(deployment.repository), "push", "-q", "origin", "main"], check=True)

        await deployment.start()
        try:
            async with signed_in(deployment, "olga", "Work/lead") as olga, signed_in(deployment, "rita") as rita:
                listed = await olga.client.get("/forge/projects")
                assert listed.status_code == 200, listed.text
                by_id = {p["project"]: p for p in listed.json()}
                assert by_id["P-1"]["provider"] == "github" and by_id["P-1"]["repo"] == "octo/demo"
                assert by_id["FJ-1"]["provider"] == "forgejo" and by_id["FJ-1"]["repo"] == "internal/tool"

                synced = await olga.client.post("/forge/sync")
                assert synced.status_code == 200, synced.text
                reports = {r["project"]: r for r in synced.json()["projects"]}
                assert reports["P-1"]["created"] == ["P-1-3"]
                assert reports["FJ-1"]["created"] == ["FJ-1-9"]

                async def sealed() -> Json | None:
                    props = await olga.task("P-1-3")
                    return props if props.get("commit") else None

                await until(sealed, "P-1-3 auto-assigned and sealed")
                assert (await rita.take("P-1-3", attempt=1)).status_code == 201

                async def published() -> Json | None:
                    props = await olga.task("P-1-3")
                    return props if props.get("pr_number") else None

                done = await until(published, "ForgeSync to auto-publish GitHub PR for P-1-3")
                assert done["pr_number"] == 100
                assert done["pr_url"] == "https://github.com/octo/demo/pull/100"
                assert gh.applied_labels[("octo/demo", 3)] == ["bug", "P1"]
                assert gh.comments[("octo/demo", 3)] == ["Kindling opened pull request #100: https://github.com/octo/demo/pull/100"]
        finally:
            deployment.stop()
