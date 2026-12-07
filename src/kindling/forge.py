"""Forgejo integration for Kindling: project registration, idempotent open-issue
intake into the knowledge base + ``Triage``, and grant-checked branch push +
pull-request/comment publishing.

    - id: forge
      name: kindling.forge:ForgeSync
      config:
        url: https://git.example.org
        token_env: KINDLING_FORGE_TOKEN
        projects:
          demo:
            name: Demo
            repo: owner/demo
            branch: main
            grants: [labels, comment, push, pr]
            auto_triage: true
            pr_on: merged

All Forgejo credentials, network calls, and ``git push`` operations remain on
the host inside this trusted plugin—worker containers stay ``--network none``
and reviewer MCP tools stay strictly read-only.
"""

# No ``from __future__ import annotations``: FastAPI reads route annotations at runtime.

import asyncio
import logging
import os
import re
import subprocess
from pathlib import Path
from typing import Annotated, Any, Literal

import httpx
from fastapi import APIRouter, Depends, Query
from firebox import BadEntry, Context, Plugin, PluginConfig
from charter.engine import Engine
from pydantic import BaseModel, ConfigDict, Field, field_validator

from tinderbox.gate import Gate
from tinderbox.knowledge import Join, NotFoundError, Put, Ref
from tinderbox.rest import RestApp
from tinderbox.rest.deps import Caller
from tinderbox.runtime import DispatchFinished, Runtime
from tinderbox.service import KnowledgeService

from kindling.workshop import WorkshopInfo

log = logging.getLogger(__name__)

OWNER = "forge"
NOUN = f"{OWNER}.sync"
"""Gate scope noun guarding Forgejo HTTP routes: ``forge.sync:read`` / ``forge.sync:write``."""

VALID_GRANTS = frozenset({"labels", "comment", "push", "pr"})
_REPO_RE = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")
_EXTERNAL_REF_RE = re.compile(r"^([A-Za-z0-9._-]+/[A-Za-z0-9._-]+)#([0-9]+)$")


class ForgeError(RuntimeError):
    """Sanitized Forgejo HTTP or git-push failure (never contains credentials)."""


class ForgeGrantError(PermissionError):
    """Raised when a Forgejo action is not granted on the target project (HTTP 403)."""


# -- Configuration models --------------------------------------------------------------


class ForgeProjectConfig(BaseModel):
    """One Forgejo repository linked to a Kindling project."""

    model_config = ConfigDict(extra="forbid")

    name: str
    """Human-readable display name of the Project entity."""
    repo: str
    """Forgejo repository slug in ``owner/name`` form."""
    branch: str = "main"
    """Target base branch for pull requests."""
    remote: str = "origin"
    """Git remote name in the project's local checkout used for ``git push``."""
    checkout: Path | None = None
    """Optional explicit local repository checkout; falls back to ``WorkshopInfo``."""
    grants: tuple[str, ...] = ("comment", "push", "pr")
    """Permitted Forgejo mutations: subset of ``labels``, ``comment``, ``push``, ``pr``."""
    auto_triage: bool = True
    """Submit newly imported issues to ``Triage`` automatically."""
    pr_on: Literal["merged", "sealed", "manual"] = "merged"
    """When to automatically push the task branch and open a Forgejo PR."""

    @field_validator("repo")
    @classmethod
    def check_repo(cls, value: str) -> str:
        if not _REPO_RE.match(value):
            raise ValueError(f"repo '{value}' must be in 'owner/name' form")
        return value

    @field_validator("grants")
    @classmethod
    def check_grants(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        unknown = sorted(set(values) - VALID_GRANTS)
        if unknown:
            raise ValueError(f"unknown forge grants {unknown}; allowed: {sorted(VALID_GRANTS)}")
        return values


class ForgeConfig(PluginConfig):
    """Configuration for the ``ForgeSync`` plugin."""

    url: str
    """Forgejo base URL (for example, ``https://git.example.org``)."""
    token_env: str | None = None
    """Environment variable holding the Forgejo API token (never stored in YAML)."""
    token_file: Path | None = None
    """Path to a file containing the Forgejo API token (resolved relative to deployment root)."""
    as_role: str = Field(default="forge", alias="as")
    """Knowledge-base role used for project and task updates."""
    poll_interval: float = Field(default=0.0, ge=0.0)
    """Optional background sync interval in seconds (``0`` disables polling)."""
    timeout: float = Field(default=15.0, gt=0.0)
    """HTTP timeout in seconds for Forgejo API calls."""
    projects: dict[str, ForgeProjectConfig] = {}
    """Configured Forgejo projects keyed by Kindling ``project_id``."""

    def resolve_token(self, root: Path) -> str | None:
        """Read the API token from ``token_env`` or ``token_file``, raising ``BadEntry`` if configured but absent."""
        if self.token_env is not None and self.token_file is not None:
            raise BadEntry("set either token_env or token_file on forge, not both")
        if self.token_env is not None:
            token = os.environ.get(self.token_env)
            if not token:
                raise BadEntry(f"environment variable {self.token_env} for forge token is not set")
            return token.strip()
        if self.token_file is not None:
            path = self.token_file if self.token_file.is_absolute() else root / self.token_file
            if not path.is_file():
                raise BadEntry(f"forge token file does not exist: {path}")
            token = path.read_text(encoding="utf-8").strip()
            if not token:
                raise BadEntry(f"forge token file is empty: {path}")
            return token
        return None


# -- Wire / API response models --------------------------------------------------------


class ForgeIssue(BaseModel):
    """An open issue fetched from Forgejo."""

    number: int
    title: str
    body: str = ""
    html_url: str = ""
    state: str = "open"
    labels: list[str] = []


class ForgePull(BaseModel):
    """A Forgejo pull request."""

    number: int
    title: str
    html_url: str = ""
    head: str = ""
    base: str = ""
    state: str = "open"


class ProjectSyncResult(BaseModel):
    """Outcome of reconciling one Forgejo project's open issues."""

    project: str
    repo: str
    open_issues: int
    created: list[str]
    skipped: list[str]
    drifted: list[str]
    triaged: list[str]


class SyncReport(BaseModel):
    """Result of ``POST /forge/sync``."""

    projects: list[ProjectSyncResult]


class PullRequestResult(BaseModel):
    """Result of pushing a task branch and opening or reusing a Forgejo PR."""

    task_id: str
    project: str
    repo: str
    branch: str
    base: str
    pushed: bool
    pr_number: int | None
    pr_url: str | None
    created: bool
    commented: bool


class ForgeProjectStatus(BaseModel):
    """Configured Forgejo project summary returned by ``GET /forge/projects``."""

    project: str
    name: str
    repo: str
    branch: str
    remote: str
    grants: list[str]
    auto_triage: bool
    pr_on: str
    checkout: str | None
    last_sync: ProjectSyncResult | None


# -- Forgejo REST client ---------------------------------------------------------------


class ForgeClient:
    """Thin async HTTP client for Forgejo's ``/api/v1`` REST surface."""

    def __init__(self, base_url: str, token: str | None, *, timeout: float = 15.0) -> None:
        self.base_url = base_url.rstrip("/")
        self._token = token
        self._timeout = timeout

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        if self._token:
            headers["Authorization"] = f"token {self._token}"
        return headers

    async def _request(self, method: str, path: str, *, params: dict[str, Any] | None = None, json_body: Any = None) -> Any:
        url = f"{self.base_url}/api/v1{path}"
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                response = await client.request(method, url, headers=self._headers(), params=params, json=json_body)
        except httpx.HTTPError as error:
            raise ForgeError(f"forge request {method} {path} failed: {type(error).__name__}: {error}") from None
        if response.status_code >= 400:
            snippet = response.text[:300].strip()
            raise ForgeError(f"forge {method} {path} returned HTTP {response.status_code}: {snippet}")
        if response.status_code == 204 or not response.content:
            return None
        return response.json()

    async def list_open_issues(self, repo: str) -> list[ForgeIssue]:
        """Return all open issues (excluding pull requests) for ``owner/name``."""
        found: list[ForgeIssue] = []
        page = 1
        while True:
            items = await self._request("GET", f"/repos/{repo}/issues", params={"state": "open", "type": "issues", "limit": 50, "page": page})
            if not isinstance(items, list) or not items:
                break
            for item in items:
                if item.get("pull_request"):
                    continue
                labels = [str(lb.get("name")) for lb in item.get("labels", []) if isinstance(lb, dict) and lb.get("name")]
                found.append(
                    ForgeIssue(
                        number=int(item["number"]),
                        title=str(item.get("title", "")),
                        body=str(item.get("body") or ""),
                        html_url=str(item.get("html_url") or ""),
                        state=str(item.get("state") or "open"),
                        labels=labels,
                    )
                )
            if len(items) < 50:
                break
            page += 1
        return found

    async def list_open_pulls(self, repo: str) -> list[ForgePull]:
        """Return open pull requests for ``owner/name``."""
        items = await self._request("GET", f"/repos/{repo}/pulls", params={"state": "open", "limit": 50})
        if not isinstance(items, list):
            return []
        pulls: list[ForgePull] = []
        for item in items:
            head_obj = item.get("head") if isinstance(item.get("head"), dict) else {}
            base_obj = item.get("base") if isinstance(item.get("base"), dict) else {}
            pulls.append(
                ForgePull(
                    number=int(item["number"]),
                    title=str(item.get("title", "")),
                    html_url=str(item.get("html_url") or ""),
                    head=str(head_obj.get("ref") or ""),
                    base=str(base_obj.get("ref") or ""),
                    state=str(item.get("state") or "open"),
                )
            )
        return pulls

    async def create_pull(self, repo: str, *, title: str, body: str, head: str, base: str) -> ForgePull:
        """Open a pull request from ``head`` into ``base``."""
        item = await self._request("POST", f"/repos/{repo}/pulls", json_body={"title": title, "body": body, "head": head, "base": base})
        return ForgePull(
            number=int(item["number"]),
            title=str(item.get("title", title)),
            html_url=str(item.get("html_url") or ""),
            head=head,
            base=base,
            state=str(item.get("state") or "open"),
        )

    async def create_comment(self, repo: str, number: int, body: str) -> None:
        """Post a comment on issue or pull request ``#number``."""
        await self._request("POST", f"/repos/{repo}/issues/{number}/comments", json_body={"body": body})

    async def add_labels(self, repo: str, number: int, names: list[str]) -> list[str]:
        """Attach any labels in ``names`` that exist on ``repo`` to issue ``#number``."""
        if not names:
            return []
        existing = await self._request("GET", f"/repos/{repo}/labels", params={"limit": 100})
        if not isinstance(existing, list):
            return []
        by_name = {str(item["name"]): int(item["id"]) for item in existing if isinstance(item, dict) and "name" in item and "id" in item}
        matched_ids = [by_name[name] for name in names if name in by_name]
        matched_names = [name for name in names if name in by_name]
        if not matched_ids:
            return []
        await self._request("POST", f"/repos/{repo}/issues/{number}/labels", json_body={"labels": matched_ids})
        return matched_names


# -- Helpers ---------------------------------------------------------------------------


def parse_external_ref(ref: str | None) -> tuple[str, int] | None:
    """Parse ``owner/name#42`` into ``("owner/name", 42)`` or ``None``."""
    if not ref:
        return None
    matched = _EXTERNAL_REF_RE.match(ref)
    if not matched:
        return None
    return matched.group(1), int(matched.group(2))


def _git_push(checkout: Path, remote: str, branch: str) -> None:
    """Push ``branch`` to ``remote`` from ``checkout`` without interactive prompts."""
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    ran = subprocess.run(
        ["git", "-C", str(checkout), "push", remote, f"refs/heads/{branch}:refs/heads/{branch}"],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )
    if ran.returncode != 0:
        detail = (ran.stderr or ran.stdout).strip()[:300]
        raise ForgeError(f"git push {remote} {branch} failed (exit {ran.returncode}): {detail}")


# -- Firebox plugin --------------------------------------------------------------------


class ForgeSync(Plugin[ForgeConfig]):
    """Host-side Forgejo reconciler, PR publisher, and HTTP surface."""

    needs = (KnowledgeService, Runtime, RestApp, Gate, WorkshopInfo)

    async def mount(self, ctx: Context) -> None:
        token = self.config.resolve_token(ctx.root)
        client = ForgeClient(self.config.url, token, timeout=self.config.timeout)
        service = ctx.get(KnowledgeService)
        runtime = ctx.get(Runtime)
        gate = ctx.get(Gate)
        workshop_info = ctx.get(WorkshopInfo)
        last_sync: dict[str, ProjectSyncResult] = {}

        await ctx.enter(gate.own(OWNER, ["sync"]))

        def checkout_of(project_id: str) -> Path | None:
            cfg = self.config.projects[project_id]
            if cfg.checkout is not None:
                return cfg.checkout if cfg.checkout.is_absolute() else ctx.root / cfg.checkout
            repo_cfg = workshop_info.repositories.get(project_id)
            if repo_cfg is not None:
                path = Path(repo_cfg.path)
                return path if path.is_absolute() else ctx.root / path
            return None

        async def ensure_projects() -> None:
            view = await service.for_role(self.config.as_role)
            for project_id, cfg in self.config.projects.items():
                checkout = checkout_of(project_id)
                props: dict[str, Any] = {
                    "project_id": project_id,
                    "name": cfg.name,
                    "forge_url": self.config.url.rstrip("/"),
                    "forge_repo": cfg.repo,
                    "branch": cfg.branch,
                    "grants": list(cfg.grants),
                }
                if checkout is not None:
                    props["checkout"] = str(checkout)
                await view.put("Project", props)

        async def sync_project(project_id: str) -> ProjectSyncResult:
            if project_id not in self.config.projects:
                raise NotFoundError(f"no forge project '{project_id}'")
            cfg = self.config.projects[project_id]
            await ensure_projects()
            issues = await client.list_open_issues(cfg.repo)
            view = await service.for_role(self.config.as_role)
            project_links = await view.links(type="of_project", target=Ref(type="Project", id=project_id))
            existing_tasks: dict[str, dict[str, Any]] = {}
            by_ref: dict[str, str] = {}
            for link in project_links:
                if link.source.type != "Task":
                    continue
                task_id = link.source.id
                entity = await view.get("Task", task_id)
                if entity is None:
                    continue
                existing_tasks[task_id] = dict(entity.properties)
                ref = entity.properties.get("external_ref")
                if isinstance(ref, str):
                    by_ref[ref] = task_id

            created: list[str] = []
            skipped: list[str] = []
            triaged: list[str] = []
            open_refs: set[str] = set()

            for issue in issues:
                ref = f"{cfg.repo}#{issue.number}"
                open_refs.add(ref)
                if ref in by_ref:
                    skipped.append(by_ref[ref])
                    continue
                task_id = f"{project_id}-{issue.number}"
                if task_id in existing_tasks:
                    task_id = f"{project_id}-issue-{issue.number}"
                brief = issue.body.strip() or issue.title
                props: dict[str, Any] = {
                    "task_id": task_id,
                    "title": issue.title,
                    "brief": brief,
                    "external_ref": ref,
                }
                if issue.html_url:
                    props["issue_url"] = issue.html_url
                await view.apply([
                    Put(type="Task", properties=props),
                    Join(type="of_project", source=Ref(type="Task", id=task_id), target=Ref(type="Project", id=project_id)),
                ])
                created.append(task_id)
                if cfg.auto_triage and _submit_triage(runtime, task_id, project_id, issue.title, brief):
                    triaged.append(task_id)

            drifted: list[str] = []
            prefix = f"{cfg.repo}#"
            for task_id, props in existing_tasks.items():
                ref = props.get("external_ref")
                outcome = props.get("outcome")
                if isinstance(ref, str) and ref.startswith(prefix) and ref not in open_refs and outcome not in ("done", "not_done"):
                    drifted.append(task_id)

            result = ProjectSyncResult(
                project=project_id,
                repo=cfg.repo,
                open_issues=len(issues),
                created=created,
                skipped=skipped,
                drifted=drifted,
                triaged=triaged,
            )
            last_sync[project_id] = result
            return result

        async def publish_task(task_id: str, *, require_grants: bool = True, work_vals: dict[str, Any] | None = None) -> PullRequestResult | None:
            view = await service.for_role(self.config.as_role)
            entity = await view.get("Task", task_id)
            if entity is None:
                raise NotFoundError(f"no Task '{task_id}'")
            props: dict[str, Any] = dict(entity.properties)
            if work_vals:
                for key in ("patch", "commit", "check", "merge"):
                    if key in work_vals and work_vals[key] is not None and not props.get(key):
                        props[key] = work_vals[key]
            links = await view.links(type="of_project", source=Ref(type="Task", id=task_id))
            project_ids = [link.target.id for link in links if link.target.type == "Project"]
            if not project_ids or project_ids[0] not in self.config.projects:
                if require_grants:
                    raise NotFoundError(f"Task '{task_id}' does not belong to a configured forge project")
                return None
            project_id = project_ids[0]
            cfg = self.config.projects[project_id]
            checkout = checkout_of(project_id)
            if checkout is None:
                if require_grants:
                    raise ValueError(f"forge project '{project_id}' has no local checkout configured")
                return None
            branch = f"kindling/{task_id}"

            if "push" not in cfg.grants:
                if require_grants:
                    raise ForgeGrantError(f"forge project '{project_id}' lacks 'push' grant")
                log.info("forge: skipping auto-publish for %s (project %s lacks 'push' grant)", task_id, project_id)
                return None

            await asyncio.to_thread(_git_push, checkout, cfg.remote, branch)

            pr_number: int | None = None
            pr_url: str | None = None
            pr_created = False
            commented = False
            raw_ref = props.get("external_ref")
            parsed_ref = parse_external_ref(raw_ref if isinstance(raw_ref, str) else None)

            if "pr" in cfg.grants:
                existing_pulls = await client.list_open_pulls(cfg.repo)
                found = next((p for p in existing_pulls if p.head == branch and p.base == cfg.branch), None)
                if found is not None:
                    pr_number, pr_url = found.number, found.html_url
                else:
                    body_lines = [str(props.get("brief") or "")]
                    if props.get("patch"):
                        body_lines.append(f"\n### Patch summary\n{props['patch']}")
                    if props.get("commit"):
                        body_lines.append(f"\n- Commit: `{props['commit']}`")
                    if props.get("check"):
                        body_lines.append(f"- Check: `{props['check']}`")
                    if parsed_ref is not None and parsed_ref[0] == cfg.repo:
                        body_lines.append(f"\nCloses #{parsed_ref[1]}")
                    pr = await client.create_pull(
                        cfg.repo,
                        title=f"{props.get('title', task_id)} ({task_id})",
                        body="\n".join(body_lines).strip(),
                        head=branch,
                        base=cfg.branch,
                    )
                    pr_number, pr_url, pr_created = pr.number, pr.html_url, True

                patch_fields: dict[str, Any] = {"pr_number": pr_number}
                if pr_url:
                    patch_fields["pr_url"] = pr_url
                await view.patch("Task", task_id, patch_fields)

                if parsed_ref is not None and parsed_ref[0] == cfg.repo:
                    issue_num = parsed_ref[1]
                    if "comment" in cfg.grants and pr_created:
                        await client.create_comment(cfg.repo, issue_num, f"Kindling opened pull request #{pr_number}: {pr_url}")
                        commented = True
                    if "labels" in cfg.grants:
                        wanted_labels = [str(props[k]) for k in ("kind", "priority") if props.get(k)]
                        if wanted_labels:
                            await client.add_labels(cfg.repo, issue_num, wanted_labels)
            elif require_grants:
                raise ForgeGrantError(f"forge project '{project_id}' lacks 'pr' grant")

            return PullRequestResult(
                task_id=task_id,
                project=project_id,
                repo=cfg.repo,
                branch=branch,
                base=cfg.branch,
                pushed=True,
                pr_number=pr_number,
                pr_url=pr_url,
                created=pr_created,
                commented=commented,
            )

        # Register projects cleanly once all plugins are ready.
        ctx.ready(lambda: ctx.spawn(ensure_projects))

        # Optional background issue polling loop.
        if self.config.poll_interval > 0:
            interval = self.config.poll_interval

            async def poller() -> None:
                while True:
                    await asyncio.sleep(interval)
                    for project_id in self.config.projects:
                        try:
                            await sync_project(project_id)
                        except Exception:
                            log.exception("forge background sync failed for %s", project_id)

            ctx.ready(lambda: ctx.spawn(poller))

        # Automatic PR publishing on Workshop DispatchFinished (`Merged` or `Sealed`).
        if "Work" in runtime.protocols:
            work_hash = runtime.protocols["Work"].content_hash

            async def on_dispatch_finished(event: DispatchFinished) -> None:
                result = event.result
                if result["protocol"] != work_hash:
                    return
                if runtime.name(result["protocol"], result["role"]) != "Work/workshop":
                    return
                submitted = result["submitted"]
                if submitted is None or submitted["outcome"]["outcome"] != "accepted":
                    return
                message_name = submitted["outcome"].get("message")
                if message_name not in ("Merged", "Sealed"):
                    return
                record = runtime.acting("Work/workshop").record(dict(result["keys"]))
                if record is None:
                    return
                vals: dict[str, Any] = {name: value for cell in record["cells"] for name, value in cell["values"].items()}
                task_id = vals.get("taskId")
                project_id = vals.get("projectId")
                if not isinstance(task_id, str) or not isinstance(project_id, str):
                    return
                cfg = self.config.projects.get(project_id)
                if cfg is None:
                    return
                if message_name == "Merged" and cfg.pr_on != "merged":
                    return
                if message_name == "Sealed" and (cfg.pr_on != "sealed" or vals.get("check") == "failed"):
                    return
                try:
                    await publish_task(task_id, require_grants=False, work_vals=vals)
                except Exception:
                    log.exception("forge auto-publish failed for %s", task_id)

            ctx.on(DispatchFinished, on_dispatch_finished)

        # Mount HTTP routes guarded by `forge.sync:read` / `forge.sync:write`.
        router = APIRouter(tags=["forge"])

        async def can_read(caller: Caller) -> None:
            (await gate.effective_scopes_for(caller.roles)).require("read", NOUN)

        async def can_write(caller: Caller) -> None:
            (await gate.effective_scopes_for(caller.roles)).require("write", NOUN)

        @router.get("/forge/projects", dependencies=[Depends(can_read)])
        async def list_projects() -> list[ForgeProjectStatus]:
            """List configured Forgejo projects, their grants, and last sync summary."""
            return [
                ForgeProjectStatus(
                    project=pid,
                    name=cfg.name,
                    repo=cfg.repo,
                    branch=cfg.branch,
                    remote=cfg.remote,
                    grants=list(cfg.grants),
                    auto_triage=cfg.auto_triage,
                    pr_on=cfg.pr_on,
                    checkout=str(checkout_of(pid)) if checkout_of(pid) is not None else None,
                    last_sync=last_sync.get(pid),
                )
                for pid, cfg in self.config.projects.items()
            ]

        @router.post("/forge/sync", dependencies=[Depends(can_write)])
        async def trigger_sync(project: Annotated[str | None, Query(description="Optional single project ID to reconcile.")] = None) -> SyncReport:
            """Reconcile open Forgejo issues into Kindling tasks (idempotent)."""
            targets = [project] if project is not None else list(self.config.projects)
            results = [await sync_project(pid) for pid in targets]
            return SyncReport(projects=results)

        @router.post("/forge/pr/{task_id}", dependencies=[Depends(can_write)])
        async def trigger_pr(task_id: str) -> PullRequestResult:
            """Push ``kindling/<task_id>`` and open (or return existing) Forgejo pull request."""
            result = await publish_task(task_id, require_grants=True)
            assert result is not None
            return result

        await ctx.enter(ctx.get(RestApp).include(router))


def _submit_triage(runtime: Runtime, task_id: str, project_id: str, title: str, brief: str) -> bool:
    """Submit *task_id* to ``Triage`` if ``Triage`` is loaded and no enactment exists yet."""
    if "Triage" not in runtime.protocols:
        return False
    lead = runtime.acting("Triage/lead")
    if lead.record({"taskId": task_id}) is not None:
        return False
    opening = lead.opening()
    if opening is None:
        return False
    [template] = [t for t in opening["templates"] if t["message"] == "Submit"]
    tx = Engine.fill(
        template,
        {
            "taskId": task_id,
            "projectId": project_id,
            "title": title,
            "brief": brief,
            "submittedBy": "forge",
        },
    )
    submitted = lead.submit(tx, by="forge")
    return submitted["outcome"]["outcome"] == "accepted"
