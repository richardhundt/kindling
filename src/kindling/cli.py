"""Operator and lead CLI for Kindling (``kindling`` / ``python -m kindling``).

Talks strictly to Kindling's HTTP API using bearer tokens minted from a
principal's key file (never taking plaintext keys as CLI arguments and never
printing credentials).
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Annotated, Any

import httpx
import typer

app = typer.Typer(name="kindling", help="Operate and inspect a Kindling software factory deployment.", no_args_is_help=True)
dep_app = typer.Typer(help="Manage task dependencies.")
eval_app = typer.Typer(help="Run Tier 0 trace diagnostics and Tier 1 offline harness evaluations.", no_args_is_help=True)
makeup_app = typer.Typer(help="Validate and import project architecture maps (primitives.yaml).", no_args_is_help=True)
kb_app = typer.Typer(help="Manage Knowledge Base medallion tiers (Bronze / Silver / Gold) and revocations.", no_args_is_help=True)
app.add_typer(dep_app, name="dep")
app.add_typer(eval_app, name="eval")
app.add_typer(makeup_app, name="makeup")
app.add_typer(kb_app, name="kb")

DEFAULT_API = "http://127.0.0.1:8765"
DEFAULT_KEYS_DIR = Path(__file__).resolve().parents[2] / ".data" / "keys"


def _resolve_key_file(principal: str, key: Path | None) -> Path:
    if key is not None:
        return key
    env = os.environ.get("KINDLING_KEY_FILE")
    if env:
        return Path(env)
    for candidate in (
        Path.cwd() / ".data" / "keys" / principal,
        Path.cwd() / "apps" / "kindling" / ".data" / "keys" / principal,
        DEFAULT_KEYS_DIR / principal,
    ):
        if candidate.is_file():
            return candidate
    return DEFAULT_KEYS_DIR / principal


class KindlingClient:
    """Thin authenticated HTTP client for the Kindling CLI."""

    def __init__(self, api: str, principal: str, role: str | None, key_file: Path | None) -> None:
        self.api = api.rstrip("/")
        path = _resolve_key_file(principal, key_file)
        if not path.is_file():
            typer.echo(f"error: key file not found for '{principal}': {path}", err=True)
            raise typer.Exit(code=1)
        secret = path.read_text(encoding="utf-8").strip()
        self.principal = principal
        self.client = httpx.Client(base_url=self.api, timeout=30.0)
        form: dict[str, str] = {"username": principal, "password": secret}
        if role:
            form["scope"] = role
        resp = self.client.post("/token", data=form)
        if resp.status_code != 200:
            self._fail(resp)
        token = resp.json()["access_token"]
        self.role: str = resp.json()["role"]
        self.client.headers["Authorization"] = f"Bearer {token}"

    def close(self) -> None:
        self.client.close()

    def __enter__(self) -> KindlingClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _fail(self, resp: httpx.Response) -> None:
        try:
            data = resp.json()
            msg = f"{data.get('error', resp.status_code)}: {data.get('why', resp.text)}"
        except Exception:
            msg = f"HTTP {resp.status_code}: {resp.text.strip()}"
        typer.echo(f"error: {msg}", err=True)
        raise typer.Exit(code=1)

    def get(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        allow_404: bool = False,
        allow_403: bool = False,
    ) -> Any:
        resp = self.client.get(path, params=params)
        if allow_404 and resp.status_code == 404:
            return None
        if allow_403 and resp.status_code == 403:
            return None
        if resp.status_code >= 400:
            self._fail(resp)
        return resp.json()

    def post(self, path: str, *, json_body: Any = None, params: dict[str, Any] | None = None) -> Any:
        resp = self.client.post(path, json=json_body, params=params)
        if resp.status_code >= 400:
            self._fail(resp)
        return None if resp.status_code == 204 or not resp.content else resp.json()

    def put(self, path: str, *, json_body: Any = None) -> Any:
        resp = self.client.put(path, json=json_body)
        if resp.status_code >= 400:
            self._fail(resp)
        return None if resp.status_code == 204 or not resp.content else resp.json()


def _connect(api: str, principal: str, role: str | None, key: Path | None) -> KindlingClient:
    try:
        return KindlingClient(api, principal, role, key)
    except httpx.HTTPError as error:
        typer.echo(f"error: cannot reach Kindling at {api}: {error}", err=True)
        raise typer.Exit(code=1) from None


ApiOpt = Annotated[str, typer.Option("--api", envvar="KINDLING_API", help="Kindling API base URL.")]
KeyOpt = Annotated[Path | None, typer.Option("--key", envvar="KINDLING_KEY_FILE", help="Path to principal key file.")]
JsonOpt = Annotated[bool, typer.Option("--json", help="Emit raw JSON output.")]


def _task_state(props: dict[str, Any], blocked_by: list[str]) -> str:
    outcome = props.get("outcome")
    if outcome == "done":
        return "done"
    if outcome == "not_done":
        return "not_done"
    if props.get("commit"):
        return f"in_review ({props.get('check', 'none')})"
    if props.get("pass_id"):
        return f"working ({props['pass_id']})"
    if props.get("triage_band") == "escalated" and not props.get("triage_decision"):
        return "escalated"
    if props.get("triage_decision") in ("deferred", "dropped"):
        return str(props["triage_decision"])
    if blocked_by:
        return f"blocked ({','.join(blocked_by)})"
    return "ready"


def _load_board(client: KindlingClient, project: str | None) -> tuple[list[dict[str, Any]], dict[str, str], dict[str, list[str]]]:
    tasks: list[dict[str, Any]] = []
    offset = 0
    while True:
        batch: list[dict[str, Any]] = client.get("/entities/Task", params={"limit": "100", "offset": str(offset)})
        tasks.extend(batch)
        if len(batch) < 100:
            break
        offset += 100
    of_project: list[dict[str, Any]] = client.get("/links", params={"type": "of_project"})
    deps: list[dict[str, Any]] = client.get("/links", params={"type": "depends_on"})
    proj_by_task = {link["source"]["id"]: link["target"]["id"] for link in of_project if link["source"]["type"] == "Task"}
    deps_by_task: dict[str, list[str]] = {}
    for link in deps:
        if link["source"]["type"] == "Task" and link["target"]["type"] == "Task":
            deps_by_task.setdefault(link["source"]["id"], []).append(link["target"]["id"])
    if project is not None:
        tasks = [t for t in tasks if proj_by_task.get(t["id"]) == project]
    return tasks, proj_by_task, deps_by_task


# -- Commands --------------------------------------------------------------------------


@app.command()
def status(
    api: ApiOpt = DEFAULT_API,
    principal: Annotated[str, typer.Option("--as", envvar="KINDLING_AS")] = "oscar",
    role: Annotated[str | None, typer.Option("--role")] = None,
    key: KeyOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Show deployment parts, parked turns, consumer lag, and model endpoint health."""
    with _connect(api, principal, role, key) as client:
        parts = client.get("/parts", allow_403=True)
        parked = client.get("/parked", allow_403=True)
        consumers = client.get("/consumers", allow_403=True)
        models = client.get("/health/models", allow_404=True, allow_403=True) or []
    parts_list = parts["parts"] if parts is not None else None
    snapshot = {"parts": parts_list, "parked": parked, "consumers": consumers, "models": models}
    if as_json:
        typer.echo(json.dumps(snapshot, indent=2))
        return
    if parts_list is None:
        typer.echo("Parts:     (requires operator role)")
    else:
        active = sum(1 for p in parts_list if p["state"] == "active")
        failed = [p for p in parts_list if p["state"] == "failed"]
        typer.echo(f"Parts:     {active}/{len(parts_list)} active" + (f" ({len(failed)} failed)" if failed else ""))
        for p in failed:
            err = p.get("error") or {}
            typer.echo(f"  ! {p['id']}: {err.get('error', 'failed')} - {err.get('why', '')}")
    if parked is None:
        typer.echo("Parked:    (requires runtime.parked:read)")
    else:
        typer.echo(f"Parked:    {len(parked)}")
        for turn in parked:
            typer.echo(f"  ! {turn['role']} {json.dumps(turn['keys'])}: {turn['error']} ({turn['reason']}, attempts={turn['attempts']})")
    if consumers is not None:
        for con in consumers:
            lag = con["end"] - con["offset"]
            sa = len(con["set_aside"])
            typer.echo(f"Consumer:  {con['name']} offset={con['offset']}/{con['end']} lag={lag} set_aside={sa}")
    if models:
        typer.echo("Models:")
        for m in models:
            lat = f"{m['latency_ms']}ms" if m["latency_ms"] is not None else "-"
            detail = f" [{m['actor_error'] or m['probe_detail']}]" if (m["actor_error"] or m["probe_detail"]) else ""
            typer.echo(f"  - {m['kind']:8s} {m['status']:8s} {m['model']} @ {m['url']} ({m['probe_class']}, {lat}){detail}")


@app.command()
def models(
    probe: Annotated[bool, typer.Option("--probe", help="Run live inference probes now.")] = False,
    api: ApiOpt = DEFAULT_API,
    principal: Annotated[str, typer.Option("--as", envvar="KINDLING_AS")] = "oscar",
    role: Annotated[str | None, typer.Option("--role")] = None,
    key: KeyOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """List inference endpoint health (cached, or live with --probe)."""
    with _connect(api, principal, role, key) as client:
        rows = client.post("/health/models/probe") if probe else client.get("/health/models")
    if as_json:
        typer.echo(json.dumps(rows, indent=2))
        return
    if not rows:
        typer.echo("No model endpoints configured.")
        return
    for m in rows:
        lat = f"{m['latency_ms']}ms" if m["latency_ms"] is not None else "-"
        roles_str = ",".join(m["roles"])
        typer.echo(f"{m['status']:8s} {m['kind']:8s} {m['model']}  ({m['probe_class']}, {lat})  roles=[{roles_str}]")
        if m["probe_detail"]:
            typer.echo(f"  probe: {m['probe_detail']}")
        if m["actor_error"]:
            typer.echo(f"  actor: {m['actor_error']}")


@app.command()
def projects(
    api: ApiOpt = DEFAULT_API,
    principal: Annotated[str, typer.Option("--as", envvar="KINDLING_AS")] = "olga",
    role: Annotated[str | None, typer.Option("--role")] = "Work/lead",
    key: KeyOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """List projects in the knowledge base."""
    with _connect(api, principal, role, key) as client:
        items = client.get("/entities/Project", params={"order": "name.asc", "limit": "100"})
    if as_json:
        typer.echo(json.dumps(items, indent=2))
        return
    if not items:
        typer.echo("No projects.")
        return
    for item in items:
        p = item["properties"]
        repo = p.get("forge_repo") or "-"
        branch = p.get("branch") or "-"
        grants = ",".join(p.get("grants") or [])
        typer.echo(f"{item['id']:16s} {p.get('name', ''):20s} repo={repo}@{branch}" + (f" grants=[{grants}]" if grants else ""))


@app.command()
def tasks(
    project: Annotated[str | None, typer.Option("--project", "-p", help="Filter to one project ID.")] = None,
    api: ApiOpt = DEFAULT_API,
    principal: Annotated[str, typer.Option("--as", envvar="KINDLING_AS")] = "olga",
    role: Annotated[str | None, typer.Option("--role")] = "Work/lead",
    key: KeyOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """List tasks with triage, state, and PR status."""
    with _connect(api, principal, role, key) as client:
        items, proj_by_task, deps_by_task = _load_board(client, project)
    done_ids = {t["id"] for t in items if t["properties"].get("outcome") == "done"}
    if as_json:
        typer.echo(json.dumps(items, indent=2))
        return
    if not items:
        typer.echo("No tasks.")
        return
    for item in items:
        tid = item["id"]
        p = item["properties"]
        blocked = [d for d in deps_by_task.get(tid, []) if d not in done_ids]
        state = _task_state(p, blocked)
        kind = p.get("kind") or "-"
        prio = p.get("priority") or "-"
        pr = f"PR#{p['pr_number']}" if p.get("pr_number") else ""
        typer.echo(f"{tid:16s} {proj_by_task.get(tid, '-'):12s} {prio:3s} {kind:8s} {state:22s} {p.get('title', '')} {pr}".rstrip())


@app.command()
def ready(
    project: Annotated[str | None, typer.Option("--project", "-p", help="Filter to one project ID.")] = None,
    api: ApiOpt = DEFAULT_API,
    principal: Annotated[str, typer.Option("--as", envvar="KINDLING_AS")] = "olga",
    role: Annotated[str | None, typer.Option("--role")] = "Work/lead",
    key: KeyOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """List open tasks whose dependencies are all done and that have not started work."""
    with _connect(api, principal, role, key) as client:
        all_tasks, proj_by_task, deps_by_task = _load_board(client, None)
    done_ids = {t["id"] for t in all_tasks if t["properties"].get("outcome") == "done"}
    found = []
    for item in all_tasks:
        tid = item["id"]
        if project is not None and proj_by_task.get(tid) != project:
            continue
        p = item["properties"]
        if p.get("pass_id") or p.get("outcome"):
            continue
        if p.get("triage_decision") in ("deferred", "dropped"):
            continue
        if p.get("triage_band") == "escalated" and not p.get("triage_decision"):
            continue
        if all(dep in done_ids for dep in deps_by_task.get(tid, [])):
            found.append(item)
    if as_json:
        typer.echo(json.dumps(found, indent=2))
        return
    if not found:
        typer.echo("No ready tasks.")
        return
    for item in found:
        p = item["properties"]
        typer.echo(f"{item['id']:16s} {proj_by_task.get(item['id'], '-'):12s} {p.get('priority') or '-':3s} {p.get('title', '')}")


@app.command()
def show(
    task_id: str,
    api: ApiOpt = DEFAULT_API,
    principal: Annotated[str, typer.Option("--as", envvar="KINDLING_AS")] = "olga",
    role: Annotated[str | None, typer.Option("--role")] = "Work/lead",
    key: KeyOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Show full details for one task."""
    with _connect(api, principal, role, key) as client:
        item = client.get(f"/entities/Task/{task_id}")
        deps = client.get("/links", params={"type": "depends_on", "source_type": "Task", "source_id": task_id})
    if as_json:
        typer.echo(json.dumps({"task": item, "depends_on": [d["target"]["id"] for d in deps]}, indent=2))
        return
    p = item["properties"]
    typer.echo(f"Task:       {task_id} — {p.get('title', '')}")
    if p.get("brief"):
        typer.echo(f"Brief:      {p['brief']}")
    if p.get("external_ref"):
        typer.echo(f"Forge:      {p['external_ref']} ({p.get('issue_url', '')})")
    if p.get("kind") or p.get("triage_band"):
        typer.echo(f"Triage:     kind={p.get('kind')} priority={p.get('priority')} risk={p.get('risk')} confidence={p.get('confidence')} band={p.get('triage_band')} decision={p.get('triage_decision')}")
    if p.get("triage_reason"):
        typer.echo(f"Reason:     {p['triage_reason']}")
    if p.get("pass_id"):
        typer.echo(f"Work:       pass={p['pass_id']} commit={p.get('commit')} check={p.get('check')} outcome={p.get('outcome')}")
    if p.get("pr_url"):
        typer.echo(f"PR:         #{p.get('pr_number')} {p['pr_url']}")
    if deps:
        typer.echo(f"Depends on: {', '.join(d['target']['id'] for d in deps)}")


@app.command()
def create(
    project: str,
    title: str,
    brief: Annotated[str, typer.Option("--brief", "-b", help="Task brief.")] = "",
    task_id: Annotated[str | None, typer.Option("--id", help="Explicit task ID.")] = None,
    run_triage: Annotated[bool, typer.Option("--triage", help="Immediately submit the task to Triage.")] = False,
    api: ApiOpt = DEFAULT_API,
    principal: Annotated[str, typer.Option("--as", envvar="KINDLING_AS")] = "olga",
    role: Annotated[str | None, typer.Option("--role")] = "Work/lead",
    key: KeyOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Create a task in a project (and optionally submit it to Triage)."""
    tid = task_id or f"{project}-{int(time.time())}"
    body_brief = brief or title
    with _connect(api, principal, role, key) as client:
        entity = client.put(f"/entities/Task/{tid}", json_body={"task_id": tid, "title": title, "brief": body_brief})
        client.put("/links", json_body={"type": "of_project", "source": {"type": "Task", "id": tid}, "target": {"type": "Project", "id": project}})
    triaged = False
    if run_triage:
        with _connect(api, principal, "Triage/lead", key) as tclient:
            opening = tclient.get("/opening")
            [tpl] = opening["templates"]
            tclient.post(
                "/messages",
                json_body={
                    "transaction": {
                        "protocol": tpl["protocol"],
                        "message": tpl["message"],
                        "keys": tpl["keys"],
                        "out": {"taskId": tid, "projectId": project, "title": title, "brief": body_brief, "submittedBy": principal},
                    }
                },
            )
            triaged = True
    if as_json:
        typer.echo(json.dumps({"task": entity, "triaged": triaged}, indent=2))
        return
    typer.echo(f"Created {tid} in {project}" + (" and submitted to Triage." if triaged else "."))


@dep_app.command("add")
def dep_add(
    task_id: str,
    depends_on: str,
    api: ApiOpt = DEFAULT_API,
    principal: Annotated[str, typer.Option("--as", envvar="KINDLING_AS")] = "olga",
    role: Annotated[str | None, typer.Option("--role")] = "Work/lead",
    key: KeyOpt = None,
) -> None:
    """Mark TASK_ID as depending on DEPENDS_ON."""
    with _connect(api, principal, role, key) as client:
        client.put("/links", json_body={"type": "depends_on", "source": {"type": "Task", "id": task_id}, "target": {"type": "Task", "id": depends_on}})
    typer.echo(f"{task_id} now depends on {depends_on}.")


@app.command()
def triage(
    task_id: str,
    api: ApiOpt = DEFAULT_API,
    principal: Annotated[str, typer.Option("--as", envvar="KINDLING_AS")] = "olga",
    role: Annotated[str | None, typer.Option("--role")] = "Triage/lead",
    key: KeyOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Submit an existing task to Triage."""
    with _connect(api, principal, role, key) as client:
        task = client.get(f"/entities/Task/{task_id}")["properties"]
        links = client.get("/links", params={"type": "of_project", "source_type": "Task", "source_id": task_id})
        if not links:
            typer.echo(f"error: task '{task_id}' has no of_project link", err=True)
            raise typer.Exit(code=1)
        project = links[0]["target"]["id"]
        [tpl] = client.get("/opening")["templates"]
        res = client.post(
            "/messages",
            json_body={
                "transaction": {
                    "protocol": tpl["protocol"],
                    "message": tpl["message"],
                    "keys": tpl["keys"],
                    "out": {"taskId": task_id, "projectId": project, "title": task["title"], "brief": task.get("brief", ""), "submittedBy": principal},
                }
            },
        )
    if as_json:
        typer.echo(json.dumps(res, indent=2))
        return
    typer.echo(f"Submitted {task_id} ({project}) to Triage.")


@app.command()
def assign(
    task_id: str,
    api: ApiOpt = DEFAULT_API,
    principal: Annotated[str, typer.Option("--as", envvar="KINDLING_AS")] = "olga",
    role: Annotated[str | None, typer.Option("--role")] = "Work/lead",
    key: KeyOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Assign pass 1 of an existing task to Work."""
    with _connect(api, principal, role, key) as client:
        task = client.get(f"/entities/Task/{task_id}")["properties"]
        links = client.get("/links", params={"type": "of_project", "source_type": "Task", "source_id": task_id})
        if not links:
            typer.echo(f"error: task '{task_id}' has no of_project link", err=True)
            raise typer.Exit(code=1)
        project = links[0]["target"]["id"]
        [tpl] = client.get("/opening")["templates"]
        res = client.post(
            "/messages",
            json_body={
                "transaction": {
                    "protocol": tpl["protocol"],
                    "message": tpl["message"],
                    "keys": tpl["keys"],
                    "out": {
                        "passId": f"{task_id}.p1",
                        "taskId": task_id,
                        "projectId": project,
                        "title": task["title"],
                        "brief": task.get("brief", ""),
                        "assignedBy": principal,
                        "attempt": 1,
                        "priorCommit": "",
                        "priorFix": "",
                    },
                }
            },
        )
    if as_json:
        typer.echo(json.dumps(res, indent=2))
        return
    typer.echo(f"Assigned {task_id}.p1 ({project}) to Work.")


@app.command()
def sync(
    project: Annotated[str | None, typer.Option("--project", "-p", help="Optional single project ID.")] = None,
    api: ApiOpt = DEFAULT_API,
    principal: Annotated[str, typer.Option("--as", envvar="KINDLING_AS")] = "olga",
    role: Annotated[str | None, typer.Option("--role")] = "Work/lead",
    key: KeyOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Reconcile open forge (GitHub or Forgejo) issues into Kindling tasks."""
    with _connect(api, principal, role, key) as client:
        params = {"project": project} if project else None
        report = client.post("/forge/sync", params=params)
    if as_json:
        typer.echo(json.dumps(report, indent=2))
        return
    for row in report["projects"]:
        typer.echo(f"{row['project']} ({row['repo']}): open={row['open_issues']} created={len(row['created'])} skipped={len(row['skipped'])} drifted={len(row['drifted'])} triaged={len(row['triaged'])}")


@app.command()
def pr(
    task_id: str,
    api: ApiOpt = DEFAULT_API,
    principal: Annotated[str, typer.Option("--as", envvar="KINDLING_AS")] = "olga",
    role: Annotated[str | None, typer.Option("--role")] = "Work/lead",
    key: KeyOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Push kindling/<task_id> and open or reuse its forge pull request."""
    with _connect(api, principal, role, key) as client:
        res = client.post(f"/forge/pr/{task_id}")
    if as_json:
        typer.echo(json.dumps(res, indent=2))
        return
    action = "Opened" if res["created"] else "Existing"
    typer.echo(f"{action} PR #{res['pr_number']}: {res['pr_url']}")


def _print_table(headers: list[str], rows: list[list[str]]) -> None:
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))
    typer.echo("  ".join(h.ljust(widths[i]) for i, h in enumerate(headers)))
    for row in rows:
        typer.echo("  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)))


@app.command("queue")
def queue_status(
    project: Annotated[str | None, typer.Option("--project", "-p", help="Filter merge queue by project id.")] = None,
    api: ApiOpt = DEFAULT_API,
    principal: Annotated[str, typer.Option("--as", envvar="KINDLING_AS")] = "olga",
    role: Annotated[str | None, typer.Option("--role")] = "Work/lead",
    key: KeyOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Show the batched merge train queue and integration batches."""
    params = {"project": project} if project else None
    with _connect(api, principal, role, key) as client:
        snap = client.get("/integrate/queue", params=params)
    if as_json:
        typer.echo(json.dumps(snap, indent=2))
        return
    items = [it for plist in snap.get("projects", {}).values() for it in plist]
    batches = snap.get("batches", [])
    if not items and not batches:
        typer.echo("Merge queue is empty.")
        return
    if items:
        typer.echo("Queued / tracked tasks:")
        _print_table(
            ["PROJECT", "TASK", "STATUS", "BATCH", "COMMIT", "MERGE", "FILES"],
            [
                [
                    it["project"],
                    it["task_id"],
                    it["status"],
                    it.get("batch_id") or "-",
                    (it.get("commit") or "")[:10],
                    (it.get("merge_sha") or "-")[:10],
                    ",".join(it.get("touched_files", [])[:3]) or "-",
                ]
                for it in items
            ],
        )
    if batches:
        if items:
            typer.echo("")
        typer.echo("Integration batches:")
        _print_table(
            ["BATCH", "PROJECT", "STATUS", "TASKS", "CHECK", "MERGE / DETAIL"],
            [
                [
                    b["batch_id"],
                    b["project"],
                    b["status"],
                    ",".join(b.get("task_ids", [])),
                    b.get("resolved_check") or b.get("check") or "-",
                    (b.get("merge_sha") or "")[:10]
                    or (f"conflict:{b['conflict_task']}" if b.get("conflict_task") else b.get("reason") or "-"),
                ]
                for b in batches
            ],
        )


@app.command("enqueue")
def queue_enqueue(
    project: Annotated[str, typer.Argument(help="Project id.")],
    task_id: Annotated[str, typer.Argument(help="Task id whose branch/commit to enqueue.")],
    commit: Annotated[str | None, typer.Option("--commit", "-c", help="Explicit commit SHA (defaults to branch HEAD).")] = None,
    no_flush: Annotated[bool, typer.Option("--no-flush", help="Queue without immediately starting a batch.")] = False,
    api: ApiOpt = DEFAULT_API,
    principal: Annotated[str, typer.Option("--as", envvar="KINDLING_AS")] = "olga",
    role: Annotated[str | None, typer.Option("--role")] = "Work/lead",
    key: KeyOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Add a task branch or commit to a project's merge train."""
    body: dict[str, Any] = {"project": project, "task_id": task_id, "flush": not no_flush}
    if commit is not None:
        body["commit"] = commit
    with _connect(api, principal, role, key) as client:
        res = client.post("/integrate/enqueue", json_body=body)
    if as_json:
        typer.echo(json.dumps(res, indent=2))
        return
    it = res["item"]
    batch = res.get("batch_id")
    typer.echo(f"Enqueued {it['task_id']} ({it['commit'][:10]}) on {it['project']}" + (f" -> started batch {batch}" if batch else ""))


@app.command("flush")
def queue_flush(
    project: Annotated[str | None, typer.Option("--project", "-p", help="Flush one project (defaults to all).")] = None,
    api: ApiOpt = DEFAULT_API,
    principal: Annotated[str, typer.Option("--as", envvar="KINDLING_AS")] = "olga",
    role: Annotated[str | None, typer.Option("--role")] = "Work/lead",
    key: KeyOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Start the next merge batch for queued tasks."""
    body = {"project": project} if project is not None else {}
    with _connect(api, principal, role, key) as client:
        res = client.post("/integrate/flush", json_body=body)
    if as_json:
        typer.echo(json.dumps(res, indent=2))
        return
    started = res.get("started", [])
    typer.echo(f"Started batches: {', '.join(started)}" if started else "No queued tasks to flush.")


@app.command("diagnostics")
def diagnostics_cmd(
    data: Annotated[Path, typer.Option("--data", "-d", help="Directory containing work.log and work.trajectories.")] = Path(".data"),
    export: Annotated[Path | None, typer.Option("--export", help="Optional directory to write an uncompressed Meta-Harness archive.")] = None,
    as_json: JsonOpt = False,
) -> None:
    """Analyze work.log and work.trajectories for rejected reviews, friction, and usage."""
    from tinderbox.log import SqliteLog
    from tinderbox.trajectory import SqliteTrajectories
    from kindling.eval import analyze_deployment, analyze_stores, export_archive, format_report

    log_path = data / "work.log"
    if not log_path.is_file():
        typer.echo(f"error: log file not found: {log_path}", err=True)
        raise typer.Exit(code=1)
    if export is not None:
        traj_path = data / "work.trajectories"
        with SqliteLog.open(log_path) as log_store:
            if traj_path.is_file():
                with SqliteTrajectories.open(traj_path) as traj_store:
                    report = analyze_stores(log_store, traj_store)
                    export_archive(export, log=log_store, trajectories=traj_store, report=report, manifest={"source": str(data.resolve())})
            else:
                report = analyze_stores(log_store, None)
                export_archive(export, log=log_store, trajectories=None, report=report, manifest={"source": str(data.resolve())})
    else:
        report = analyze_deployment(data)
    if as_json:
        typer.echo(json.dumps(report.to_dict(), indent=2))
        return
    typer.echo(format_report(report))
    if export is not None:
        typer.echo(f"Exported archive to {export}")


@eval_app.command("list")
def eval_list(
    corpus: Annotated[Path, typer.Option("--corpus", help="Path to corpus.yml.")] = Path("evals/corpus.yml"),
    split: Annotated[str, typer.Option("--split", help="Filter split: train, held_out, or all.")] = "all",
    as_json: JsonOpt = False,
) -> None:
    """List frozen benchmark tasks in the evaluation corpus."""
    from kindling.eval import load_corpus

    tasks_found = load_corpus(corpus, split=split)  # type: ignore[arg-type]
    if as_json:
        typer.echo(json.dumps([t.model_dump() for t in tasks_found], indent=2))
        return
    for t in tasks_found:
        typer.echo(f"{t.id:24s} {t.split:8s} {t.difficulty:6s} {t.repo:14s} {t.base_commit[:7]}..{t.fix_commit[:7]}  {t.title}")


@eval_app.command("verify")
def eval_verify(
    corpus: Annotated[Path, typer.Option("--corpus", help="Path to corpus.yml.")] = Path("evals/corpus.yml"),
    split: Annotated[str, typer.Option("--split", help="Filter split: train, held_out, or all.")] = "all",
    task: Annotated[list[str] | None, typer.Option("--task", "-t", help="Verify specific task id(s).")] = None,
    timeout: Annotated[float, typer.Option("--timeout", help="Per-command timeout in seconds.")] = 120.0,
) -> None:
    """Verify corpus tasks fail at base_commit and pass at fix_commit."""
    from kindling.eval import load_corpus, verify_task

    root = corpus.resolve().parent.parent
    selected = load_corpus(corpus, split=split, task_ids=task)  # type: ignore[arg-type]
    failures = 0
    for item in selected:
        res = verify_task(item, root, timeout=timeout)
        status = "OK" if res.valid else "BAD"
        if not res.valid:
            failures += 1
        typer.echo(
            f"[{status:3s}] {item.id:24s} base_fail={res.base_failed} ({res.base_grade.duration_s:.1f}s) "
            f"fix_pass={res.fix_passed} ({res.fix_grade.duration_s:.1f}s)"
        )
    if failures:
        raise typer.Exit(code=1)


def _load_eval_entries(
    deployment: Path,
    patch: Path | None,
    *,
    with_reviewer: bool = False,
) -> tuple[Any, Any | None, Any | None, Any | None, list[Any], dict[str, Any]]:
    from firebox.config import load as load_firebox_config

    deploy_root = deployment.resolve().parent
    patch_files = [patch] if patch is not None else []
    entries = load_firebox_config(deployment, *patch_files)
    by_id = {entry.id: entry for entry in entries}
    if "worker-agent" not in by_id:
        typer.echo(f"error: no 'worker-agent' entry in {deployment}", err=True)
        raise typer.Exit(code=1)

    def _absolutize(entry: Any, key: str) -> Any:
        cfg = dict(entry.config)
        val = cfg.get(key)
        if isinstance(val, str) and not Path(val).is_absolute():
            cfg[key] = str((deploy_root / val).resolve())
        return entry.model_copy(update={"config": cfg})

    specifier_entry = _absolutize(by_id["specifier-agent"], "prompts") if "specifier-agent" in by_id else None

    def _optional_agent(entry_id: str) -> Any:
        raw = by_id.get(entry_id)
        return _absolutize(raw, "prompts") if (raw is not None and raw.config.get("model")) else None

    explorer_entry = _optional_agent("explorer-agent")
    challenger_entry = _optional_agent("challenger-agent")
    readiness_entry = _optional_agent("readiness-agent")
    worker_entry = _absolutize(by_id["worker-agent"], "prompts")
    reviewer_entry = _absolutize(by_id["reviewer-agent"], "prompts") if (with_reviewer and "reviewer-agent" in by_id) else None
    proposer_entry = by_id.get("proposer-agent") or worker_entry
    extra: list[Any] = []
    if "skills" in by_id:
        skills_entry = _absolutize(by_id["skills"], "directory")
        skills_cfg = dict(skills_entry.config)
        skills_cfg["roles"] = [r for r in skills_cfg.get("roles", []) if str(r).startswith("Work/")]
        if skills_cfg["roles"]:
            extra.append(skills_entry.model_copy(update={"config": skills_cfg}))

    workshop_overrides: dict[str, Any] = {}
    if "workshop" in by_id:
        wcfg = by_id["workshop"].config
        for key in ("docker", "image", "memory", "processes", "processors", "limit", "max_delegation_depth", "max_delegation_rounds", "max_delegation_children"):
            if key in wcfg and wcfg[key] is not None:
                workshop_overrides[key] = wcfg[key]
    return (
        worker_entry,
        specifier_entry,
        explorer_entry,
        challenger_entry,
        readiness_entry,
        reviewer_entry,
        proposer_entry,
        extra,
        workshop_overrides,
    )


@eval_app.command("run")
def eval_run(
    corpus: Annotated[Path, typer.Option("--corpus", help="Path to corpus.yml.")] = Path("evals/corpus.yml"),
    split: Annotated[str, typer.Option("--split", help="Split to run: train, held_out, or all.")] = "train",
    task: Annotated[list[str] | None, typer.Option("--task", "-t", help="Run specific task id(s).")] = None,
    deployment: Annotated[Path, typer.Option("--deployment", help="Deployment YAML providing worker-agent config.")] = Path("kindling.yml"),
    patch: Annotated[Path | None, typer.Option("--patch", help="Optional harness patch overlay YAML.")] = None,
    with_reviewer: Annotated[bool, typer.Option("--with-reviewer", help="Run the frozen reviewer-agent alongside worker-agent.")] = False,
    passes: Annotated[int, typer.Option("--passes", help="Max passes per task.")] = 1,
    slice_depth: Annotated[int | None, typer.Option("--slice-depth", help="Run via recursive Slice protocol with this max_depth (0=leaf, 1=DAG, 2+=recursive).")] = None,
    force_root_decompose: Annotated[bool, typer.Option("--force-root-decompose", help="When using --slice-depth >= 1, require root (depth 0) to decompose into a DAG.")] = False,
    no_specify: Annotated[bool, typer.Option("--no-specify", help="Skip the root read-only Slice/specifier stage when using --slice-depth.")] = False,
    max_children: Annotated[int, typer.Option("--max-children", help="Max children per Decompose fan-out when using --slice-depth.")] = 5,
    max_slices: Annotated[int, typer.Option("--max-slices", help="Task-wide safety circuit breaker for total slices when using --slice-depth.")] = 20,
    max_repairs: Annotated[int, typer.Option("--max-repairs", help="Max repair rounds per slice node when using --slice-depth.")] = 2,
    max_parallel_slices: Annotated[int, typer.Option("--max-parallel-slices", min=0, help="Cap simultaneously dispatched child slices per DAG (0 = unlimited).")] = 0,
    seed_kb: Annotated[bool, typer.Option("--seed-kb/--no-seed-kb", help="Seed ephemeral eval KB with each repo's primitives.yaml makeup when available.")] = True,
    no_thinking: Annotated[bool, typer.Option("--no-thinking", help="Disable reasoning/thinking tokens via chat_template_kwargs.enable_thinking=false.")] = False,
    request_limit: Annotated[int | None, typer.Option("--request-limit", help="Override worker / slice-worker request_limit for quick experiments.")] = None,
    jobs: Annotated[int, typer.Option("--jobs", "-j", min=1, help="Number of benchmark tasks to execute concurrently.")] = 1,
    timeout: Annotated[float, typer.Option("--timeout", help="Stall watchdog timeout in seconds (resets on every agent event or log entry).")] = 600.0,
    stream: Annotated[bool, typer.Option("--stream", help="Stream live AG-UI step and tool events to stdout.")] = False,
    out: Annotated[Path | None, typer.Option("--out", help="Output archive directory (defaults to next evals/iter-NNN).")] = None,
) -> None:
    """Run Tier 1 isolated offline evaluation and export a Meta-Harness archive."""
    import asyncio
    from firebox.config import load as load_firebox_config
    from kindling.eval import format_eval_result, load_corpus, next_iteration_dir, run_eval_with_actor, run_eval_with_slice

    def _apply_overrides(entry: Any | None, *, override_limit: bool = False) -> Any | None:
        if entry is None:
            return None
        cfg = dict(entry.config)
        if no_thinking:
            settings = dict(cfg.get("settings") or {})
            extra_body = dict(settings.get("extra_body") or {})
            ctk = dict(extra_body.get("chat_template_kwargs") or {})
            ctk["enable_thinking"] = False
            extra_body["chat_template_kwargs"] = ctk
            settings["extra_body"] = extra_body
            cfg["settings"] = settings
        if override_limit and request_limit is not None:
            limits = dict(cfg.get("limits") or {})
            limits["request_limit"] = request_limit
            cfg["limits"] = limits
        return entry.model_copy(update={"config": cfg})

    root = deployment.resolve().parent
    selected = load_corpus(corpus, split=split, task_ids=task)  # type: ignore[arg-type]
    out_dir = out or next_iteration_dir(corpus.resolve().parent)
    patch_text = patch.read_text(encoding="utf-8") if patch is not None and patch.is_file() else None

    if slice_depth is not None:
        deploy_root = deployment.resolve().parent
        patch_files = [patch] if patch is not None else []
        entries = load_firebox_config(deployment, *patch_files)
        by_id = {entry.id: entry for entry in entries}
        for req_id in ("slice-worker-agent", "slice-reducer-agent"):
            if req_id not in by_id:
                typer.echo(f"error: no '{req_id}' entry in {deployment}", err=True)
                raise typer.Exit(code=1)

        def _abs(entry: Any, key: str) -> Any:
            cfg = dict(entry.config)
            val = cfg.get(key)
            if isinstance(val, str) and not Path(val).is_absolute():
                cfg[key] = str((deploy_root / val).resolve())
            return entry.model_copy(update={"config": cfg})

        ss = _apply_overrides(_abs(by_id["slice-specifier-agent"], "prompts"), override_limit=False) if "slice-specifier-agent" in by_id else None
        sw = _apply_overrides(_abs(by_id["slice-worker-agent"], "prompts"), override_limit=True)
        sr = _apply_overrides(_abs(by_id["slice-reducer-agent"], "prompts"), override_limit=False)
        extra_slice: list[Any] = []
        if "skills" in by_id:
            se = _abs(by_id["skills"], "directory")
            scfg = dict(se.config)
            scfg["roles"] = [r for r in scfg.get("roles", []) if str(r).startswith("Slice/")]
            if scfg["roles"]:
                extra_slice.append(se.model_copy(update={"config": scfg}))
        workshop_overrides: dict[str, Any] = {}
        if "workshop" in by_id:
            wcfg = by_id["workshop"].config
            for key in ("docker", "image", "memory", "processes", "processors", "limit"):
                if key in wcfg and wcfg[key] is not None:
                    workshop_overrides[key] = wcfg[key]
        result = asyncio.run(
            run_eval_with_slice(
                selected,
                root=root,
                out_dir=out_dir,
                split=split,
                slice_specifier_entry=ss,
                slice_worker_entry=sw,
                slice_reducer_entry=sr,
                extra_entries=extra_slice,
                workshop_overrides=workshop_overrides,
                max_depth=slice_depth,
                max_children=max_children,
                max_slices=max_slices,
                max_repairs=max_repairs,
                max_parallel_slices=max_parallel_slices,
                force_root_decompose=force_root_decompose,
                specify_root=not no_specify,
                seed_kb=seed_kb,
                jobs=jobs,
                timeout_per_slice=timeout,
                stream=stream,
                harness_patch_text=patch_text,
                manifest_extra={
                    "deployment": str(deployment),
                    "patch": str(patch) if patch else None,
                    "no_thinking": no_thinking,
                    "request_limit": request_limit,
                    "max_parallel_slices": max_parallel_slices,
                    "seed_kb": seed_kb,
                },
            )
        )
        typer.echo(format_eval_result(result))
        return

    (
        worker_entry,
        specifier_entry,
        explorer_entry,
        challenger_entry,
        readiness_entry,
        reviewer_entry,
        _,
        extra,
        workshop_overrides,
    ) = _load_eval_entries(deployment, patch, with_reviewer=with_reviewer)
    worker_entry = _apply_overrides(worker_entry, override_limit=True)
    specifier_entry = _apply_overrides(specifier_entry, override_limit=False)
    explorer_entry = _apply_overrides(explorer_entry, override_limit=False)
    challenger_entry = _apply_overrides(challenger_entry, override_limit=False)
    readiness_entry = _apply_overrides(readiness_entry, override_limit=False)
    reviewer_entry = _apply_overrides(reviewer_entry, override_limit=False)

    result = asyncio.run(
        run_eval_with_actor(
            selected,
            root=root,
            out_dir=out_dir,
            split=split,
            worker_entry=worker_entry,
            specifier_entry=specifier_entry,
            explorer_entry=explorer_entry,
            challenger_entry=challenger_entry,
            readiness_entry=readiness_entry,
            reviewer_entry=reviewer_entry,
            extra_entries=extra,
            workshop_overrides=workshop_overrides,
            passes=passes,
            jobs=jobs,
            seed_kb=seed_kb,
            timeout_per_task=timeout,
            stream=stream,
            harness_patch_text=patch_text,
            manifest_extra={
                "deployment": str(deployment),
                "patch": str(patch) if patch else None,
                "with_reviewer": with_reviewer,
                "no_thinking": no_thinking,
                "request_limit": request_limit,
                "seed_kb": seed_kb,
            },
        )
    )
    typer.echo(format_eval_result(result))


@eval_app.command("stream")
def eval_stream(
    corpus: Annotated[Path, typer.Option("--corpus", help="Path to corpus.yml.")] = Path("evals/corpus.yml"),
    split: Annotated[str, typer.Option("--split", help="Split to run: train, held_out, or all.")] = "train",
    task: Annotated[list[str] | None, typer.Option("--task", "-t", help="Optional subset of task id(s).")] = None,
    deployment: Annotated[Path, typer.Option("--deployment", help="Deployment YAML providing worker/reviewer config.")] = Path("kindling.yml"),
    patch: Annotated[Path | None, typer.Option("--patch", help="Optional harness patch overlay YAML.")] = None,
    arm: Annotated[str, typer.Option("--arm", help="Longitudinal memory arm: stateless, ungated, or medallion.")] = "medallion",
    wave_size: Annotated[int, typer.Option("--wave-size", min=1, help="Number of chronological tasks per wave.")] = 4,
    reflector_model: Annotated[str, typer.Option("--reflector-model", help="Model identifier for post-wave Reflector / Foreman.")] = "qwen/qwen4-35b-a3b",
    reflector_url: Annotated[str, typer.Option("--reflector-url", help="OpenAI-compatible base URL for post-wave Reflector.")] = "https://openrouter.ai/api/v1",
    reflector_key_env: Annotated[str, typer.Option("--reflector-key-env", help="Environment variable holding the Reflector API key.")] = "OPENROUTER_API_KEY",
    reflector_temp: Annotated[float, typer.Option("--reflector-temp", help="Sampling temperature for post-wave Reflector.")] = 1.0,
    reflector_top_p: Annotated[float | None, typer.Option("--reflector-top-p", help="Optional top_p for post-wave Reflector.")] = None,
    reflector_effort: Annotated[str | None, typer.Option("--reflector-effort", help="Optional reasoning effort (e.g. low) for post-wave Reflector.")] = "low",
    with_reviewer: Annotated[bool, typer.Option("--with-reviewer", help="Run frozen reviewer-agent alongside worker-agent.")] = True,
    passes: Annotated[int, typer.Option("--passes", help="Max passes per task.")] = 3,
    seed_kb: Annotated[bool, typer.Option("--seed-kb/--no-seed-kb", help="Seed ephemeral eval KB with repo primitives.yaml when available.")] = False,
    jobs: Annotated[int, typer.Option("--jobs", "-j", min=1, help="Concurrent tasks inside each wave.")] = 4,
    timeout: Annotated[float, typer.Option("--timeout", help="Stall watchdog timeout in seconds.")] = 600.0,
    stream: Annotated[bool, typer.Option("--stream", help="Stream live AG-UI step and tool events to stdout.")] = False,
    out: Annotated[Path | None, typer.Option("--out", help="Output archive directory (defaults to next evals/iter-NNN).")] = None,
) -> None:
    """Run wave-based chronological longitudinal evaluation (stateless / ungated / medallion)."""
    import asyncio
    from kindling.eval import (
        ReflectorModelConfig,
        format_eval_result,
        format_longitudinal_result,
        load_corpus,
        next_iteration_dir,
        run_longitudinal_eval,
    )

    if arm not in ("stateless", "ungated", "medallion"):
        typer.echo(f"error: unknown arm {arm!r} (expected stateless, ungated, or medallion)", err=True)
        raise typer.Exit(code=1)

    root = deployment.resolve().parent
    selected = load_corpus(corpus, split=split, task_ids=task)  # type: ignore[arg-type]
    out_dir = out or next_iteration_dir(corpus.resolve().parent)
    patch_text = patch.read_text(encoding="utf-8") if patch is not None and patch.is_file() else None

    (
        worker_entry,
        _specifier_entry,
        _explorer_entry,
        _challenger_entry,
        _readiness_entry,
        reviewer_entry,
        _,
        extra,
        workshop_overrides,
    ) = _load_eval_entries(deployment, patch, with_reviewer=with_reviewer)

    ref_cfg = ReflectorModelConfig(
        name=reflector_model,
        url=reflector_url,
        key_env=reflector_key_env,
        temperature=reflector_temp,
        top_p=reflector_top_p,
        reasoning_effort=reflector_effort or None,
    )
    result = asyncio.run(
        run_longitudinal_eval(
            selected,
            root=root,
            out_dir=out_dir,
            split=split,
            arm=arm,  # type: ignore[arg-type]
            worker_entry=worker_entry,
            reviewer_entry=reviewer_entry,
            extra_entries=extra,
            workshop_overrides=workshop_overrides,
            wave_size=wave_size,
            passes=passes,
            jobs=jobs,
            seed_kb=seed_kb,
            timeout_per_task=timeout,
            stream=stream,
            reflector_config=ref_cfg,
            harness_patch_text=patch_text,
            manifest_extra={
                "deployment": str(deployment),
                "patch": str(patch) if patch else None,
                "with_reviewer": with_reviewer,
                "seed_kb": seed_kb,
            },
        )
    )
    typer.echo(format_longitudinal_result(result))
    typer.echo("")
    typer.echo(format_eval_result(result.eval_result))


@eval_app.command("check-rings")
def eval_check_rings(
    base: Annotated[str, typer.Option("--base", help="Git ref to diff against.")] = "HEAD",
    repo: Annotated[Path, typer.Option("--repo", help="Path to the Kindling git worktree.")] = Path("."),
) -> None:
    """Verify that working-tree changes only touch mutable Ring 1-2 harness paths."""
    from kindling.eval import check_ring_boundary, git_changed_files

    changed = git_changed_files(repo.resolve(), base_ref=base)
    violations = check_ring_boundary(changed)
    if violations:
        typer.echo(f"RING 0 VIOLATION: disallowed paths modified: {', '.join(violations)}", err=True)
        raise typer.Exit(code=1)
    typer.echo(f"OK: {len(changed)} changed file(s), all within Ring 1-2.")


@eval_app.command("evolve")
def eval_evolve(
    corpus: Annotated[Path, typer.Option("--corpus", help="Path to corpus.yml.")] = Path("evals/corpus.yml"),
    task: Annotated[list[str] | None, typer.Option("--task", "-t", help="Optional subset of train task id(s).")] = None,
    deployment: Annotated[Path, typer.Option("--deployment", help="Deployment YAML providing agent configs.")] = Path("kindling.yml"),
    patch: Annotated[Path | None, typer.Option("--patch", help="Optional patch overlay YAML.")] = None,
    proposer_url: Annotated[str | None, typer.Option("--proposer-url", help="Override OpenAI-compatible base URL for the proposer model.")] = None,
    proposer_model: Annotated[str | None, typer.Option("--proposer-model", help="Override model identifier for the proposer.")] = None,
    with_reviewer: Annotated[bool, typer.Option("--with-reviewer", help="Include frozen reviewer-agent during Tier 1 eval.")] = False,
    passes: Annotated[int, typer.Option("--passes", help="Max passes per task.")] = 1,
    timeout: Annotated[float, typer.Option("--timeout", help="Stall watchdog timeout in seconds (resets on every agent event or log entry).")] = 600.0,
    stream: Annotated[bool, typer.Option("--stream", help="Stream live AG-UI step and tool events during evaluation.")] = False,
    live_data: Annotated[Path | None, typer.Option("--live-data", help="Optional live deployment .data dir for Tier 0 diagnostics.")] = Path(".data"),
) -> None:
    """Run one autonomous Meta-Harness propose -> validate -> Tier 1 train eval -> Pareto step."""
    import asyncio
    from kindling.eval import format_eval_result, load_corpus, run_evolve_iteration

    evals_dir = corpus.resolve().parent
    root = evals_dir.parent
    selected = load_corpus(corpus, split="train", task_ids=task)
    (
        worker_entry,
        specifier_entry,
        explorer_entry,
        challenger_entry,
        readiness_entry,
        reviewer_entry,
        proposer_entry,
        extra,
        workshop_overrides,
    ) = _load_eval_entries(deployment, patch, with_reviewer=with_reviewer)
    if proposer_url or proposer_model:
        pcfg = dict(proposer_entry.config)
        mcfg = dict(pcfg.get("model") or {})
        if proposer_url:
            mcfg["url"] = proposer_url
        if proposer_model:
            mcfg["name"] = proposer_model
        pcfg["model"] = mcfg
        proposer_entry = proposer_entry.model_copy(update={"config": pcfg})
    outcome = asyncio.run(
        run_evolve_iteration(
            root=root,
            evals_dir=evals_dir,
            tasks=selected,
            proposer_entry=proposer_entry,
            worker_entry=worker_entry,
            specifier_entry=specifier_entry,
            explorer_entry=explorer_entry,
            challenger_entry=challenger_entry,
            readiness_entry=readiness_entry,
            reviewer_entry=reviewer_entry,
            extra_entries=extra,
            workshop_overrides=workshop_overrides,
            passes=passes,
            jobs=jobs,
            timeout_per_task=timeout,
            stream=stream,
            live_data_dir=live_data if live_data and live_data.is_dir() else None,
        )
    )
    verdict = "CANDIDATE (Pareto improvement)" if outcome.pareto_improved else "REJECTED"
    typer.echo(f"Evolution step -> {outcome.iteration_dir} [{verdict}]")
    typer.echo(f"Reason: {outcome.pareto_reason}")
    typer.echo(f"Changed: {', '.join(outcome.changed_files) or 'none'}")
    typer.echo(f"Hypothesis: {outcome.hypothesis[:300]}")
    if outcome.eval_result is not None:
        typer.echo("")
        typer.echo(format_eval_result(outcome.eval_result))


@eval_app.command("promote")
def eval_promote(
    iteration: Annotated[Path, typer.Argument(help="Candidate archive directory (e.g. evals/iter-006).")],
    corpus: Annotated[Path, typer.Option("--corpus", help="Path to corpus.yml.")] = Path("evals/corpus.yml"),
    deployment: Annotated[Path, typer.Option("--deployment", help="Deployment YAML providing agent configs.")] = Path("kindling.yml"),
    patch: Annotated[Path | None, typer.Option("--patch", help="Optional patch overlay YAML.")] = None,
    with_reviewer: Annotated[bool, typer.Option("--with-reviewer", help="Include frozen reviewer-agent during Tier 2 held-out gate.")] = True,
    passes: Annotated[int, typer.Option("--passes", help="Max passes per task.")] = 2,
    timeout: Annotated[float, typer.Option("--timeout", help="Stall watchdog timeout in seconds (resets on every agent event or log entry).")] = 600.0,
) -> None:
    """Tier 2 promotion gate: replay a candidate harness.patch against the hidden held_out split."""
    import asyncio
    from kindling.eval import format_eval_result, load_corpus, promote_iteration

    root = deployment.resolve().parent
    held_out = load_corpus(corpus, split="held_out")
    (
        worker_entry,
        specifier_entry,
        explorer_entry,
        challenger_entry,
        readiness_entry,
        reviewer_entry,
        _,
        extra,
        workshop_overrides,
    ) = _load_eval_entries(deployment, patch, with_reviewer=with_reviewer)
    result = asyncio.run(
        promote_iteration(
            root=root,
            iteration_dir=iteration.resolve(),
            held_out_tasks=held_out,
            worker_entry=worker_entry,
            specifier_entry=specifier_entry,
            explorer_entry=explorer_entry,
            challenger_entry=challenger_entry,
            readiness_entry=readiness_entry,
            reviewer_entry=reviewer_entry,
            extra_entries=extra,
            workshop_overrides=workshop_overrides,
            passes=passes,
            jobs=jobs,
            timeout_per_task=timeout,
        )
    )
    typer.echo(format_eval_result(result))
    typer.echo(f"\nTo apply this candidate to your working copy:\n  git apply {iteration / 'harness.patch'}")


@eval_app.command("ledger")
def eval_ledger(
    evals_dir: Annotated[Path, typer.Option("--evals-dir", help="Directory containing iter-* archives.")] = Path("evals"),
    fmt: Annotated[str, typer.Option("--format", "-f", help="Output format: markdown, csv, or json.")] = "markdown",
    out: Annotated[Path | None, typer.Option("--out", "-o", help="Optional path to write the rendered ledger.")] = None,
) -> None:
    """Reconstruct a chronological experiment ledger correlating evals/iter-* with git commits."""
    from kindling.eval import (
        build_experiment_ledger,
        format_ledger_csv,
        format_ledger_markdown,
        ledger_as_json,
    )

    rows = build_experiment_ledger(evals_dir.resolve())
    if fmt == "csv":
        rendered = format_ledger_csv(rows)
    elif fmt == "json":
        rendered = ledger_as_json(rows)
    elif fmt == "markdown":
        rendered = format_ledger_markdown(rows)
    else:
        typer.echo(f"error: unknown format {fmt!r} (expected markdown, csv, or json)", err=True)
        raise typer.Exit(code=1)

    if out is not None:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(rendered, encoding="utf-8")
        typer.echo(f"Wrote {len(rows)} iteration(s) to {out}")
    else:
        typer.echo(rendered)


@makeup_app.command("check")
def makeup_check(
    file: Annotated[Path, typer.Argument(help="Path to primitives.yaml.")] = Path("primitives.yaml"),
    root: Annotated[Path, typer.Option("--root", help="Repository root for resolving code/docs/adrs paths.")] = Path("."),
) -> None:
    """Mechanically validate a primitives.yaml architecture map against the repository."""
    from kindling.makeup import check_makeup

    errors = check_makeup(file, root.resolve())
    if errors:
        for err in errors:
            typer.echo(f"error: {err}", err=True)
        raise typer.Exit(code=1)
    typer.echo(f"ok: {file} is valid against {root.resolve()}")


@makeup_app.command("import")
def makeup_import(
    file: Annotated[Path, typer.Argument(help="Path to primitives.yaml.")],
    project: Annotated[str, typer.Option("--project", "-p", help="Target project ID in the KB.")],
    name: Annotated[str, typer.Option("--name", "-n", help="Display name for the project.")],
    root: Annotated[Path, typer.Option("--root", help="Repository root for resolving docs/adrs paths.")] = Path("."),
    api: Annotated[str, typer.Option("--api", envvar="KINDLING_API", help="Kindling API base URL.")] = DEFAULT_API,
    principal: Annotated[str, typer.Option("--as", envvar="KINDLING_AS", help="Principal to authenticate as.")] = "oscar",
    key: Annotated[Path | None, typer.Option("--key", help="Path to principal key file.")] = None,
) -> None:
    """Import or update a project's primitives.yaml into the Knowledge Base."""
    from kindling.makeup import main as makeup_main

    resolved_key = _resolve_key_file(principal, key)
    if not resolved_key.is_file():
        typer.echo(f"error: key file not found for '{principal}': {resolved_key}", err=True)
        raise typer.Exit(code=1)
    code = makeup_main(
        [
            str(file),
            "--project",
            project,
            "--name",
            name,
            "--root",
            str(root.resolve()),
            "--api",
            api,
            "--as",
            principal,
            "--key",
            str(resolved_key),
        ]
    )
    if code != 0:
        raise typer.Exit(code=code)


@app.command("verify-skills")
def verify_skills_cmd(
    repo: Annotated[Path, typer.Option("--repo", help="Git repository or worktree to audit.")] = Path("."),
    skills_dir: Annotated[Path, typer.Option("--skills-dir", help="Directory containing <skill>/SKILL.md files.")] = Path("harness/skills"),
    role: Annotated[str | None, typer.Option("--role", help="Optional role filter (e.g. Work/worker).")] = None,
    base: Annotated[str, typer.Option("--base", help="Git ref to diff against.")] = "HEAD",
    brief: Annotated[str, typer.Option("--brief", help="Optional task brief for rubric verifiers.")] = "",
    judge_url: Annotated[str | None, typer.Option("--judge-url", help="Optional OpenAI-compatible judge endpoint for rubric verifiers.")] = None,
    judge_model: Annotated[str | None, typer.Option("--judge-model", help="Optional judge model name for rubric verifiers.")] = None,
) -> None:
    """Audit a repository or diff against verifiers attached to procedural skills."""
    import asyncio
    from pydantic_ai.models.openai import OpenAIChatModel
    from pydantic_ai.providers.openai import OpenAIProvider
    from kindling.skills import SkillCatalog
    from kindling.verifiers import format_verifier_results, verify_workspace

    catalog = SkillCatalog.load(skills_dir.resolve())
    skills = catalog.for_role(role) if role else list(catalog._by_name.values())
    judge: Any = None
    if judge_model:
        judge = OpenAIChatModel(judge_model, provider=OpenAIProvider(base_url=judge_url)) if judge_url else judge_model

    results = asyncio.run(
        verify_workspace(repo.resolve(), skills, base_ref=base, task_brief=brief, judge_model=judge)
    )
    typer.echo(format_verifier_results(results))
    if any(not r.passed for r in results):
        raise typer.Exit(code=1)


@kb_app.command("promote")
def kb_promote(
    entity_type: Annotated[str, typer.Argument(help="Entity type (Convention, PassNote, Component, Document, Section).")],
    entity_id: Annotated[str, typer.Argument(help="Entity ID to promote.")],
    tier: Annotated[str, typer.Option("--tier", help="Target authority tier (silver or gold).")] = "silver",
    grounding: Annotated[str | None, typer.Option("--grounding", help="Empirical grounding reference (required for silver).")] = None,
    ttl_days: Annotated[int | None, typer.Option("--ttl-days", help="Re-verification TTL in days for silver.")] = 30,
    principal: Annotated[str, typer.Option("--principal", help="Principal name.")] = "oscar",
    role: Annotated[str | None, typer.Option("--role", help="Optional role override.")] = None,
    api: ApiOpt = DEFAULT_API,
    key: KeyOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Promote a KB entity to Silver (requires grounding) or Gold (requires operator role)."""
    client = _connect(api, principal, role, key)
    body: dict[str, Any] = {"target_tier": tier, "ttl_days": ttl_days}
    if grounding:
        body["grounding"] = grounding
    updated = client.post(f"/medallion/{entity_type}/{entity_id}/promote", json_body=body)
    if as_json:
        typer.echo(json.dumps(updated, indent=2))
        return
    typer.echo(
        f"Promoted {entity_type}/{entity_id} (v{updated.get('version', '?')}) -> "
        f"tier={updated.get('tier')} status={updated.get('status')}"
    )


@kb_app.command("revoke")
def kb_revoke(
    entity_type: Annotated[str, typer.Argument(help="Entity type (Convention, PassNote, Component, Document, Section).")],
    entity_id: Annotated[str, typer.Argument(help="Entity ID to revoke or supersede.")],
    reason: Annotated[str | None, typer.Option("--reason", help="Optional retraction reason.")] = None,
    superseded_by: Annotated[str | None, typer.Option("--superseded-by", help="Replacement entity ID (creates supersedes edge).")] = None,
    principal: Annotated[str, typer.Option("--principal", help="Principal name.")] = "oscar",
    role: Annotated[str | None, typer.Option("--role", help="Optional role override.")] = None,
    api: ApiOpt = DEFAULT_API,
    key: KeyOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Immediately revoke or supersede a KB entity so it is excluded from agent hydration."""
    client = _connect(api, principal, role, key)
    body: dict[str, Any] = {}
    if reason:
        body["reason"] = reason
    if superseded_by:
        body["superseded_by"] = superseded_by
    updated = client.post(f"/medallion/{entity_type}/{entity_id}/revoke", json_body=body)
    if as_json:
        typer.echo(json.dumps(updated, indent=2))
        return
    typer.echo(
        f"Updated {entity_type}/{entity_id} (v{updated.get('version', '?')}) -> "
        f"status={updated.get('status')} valid_to={updated.get('valid_to')}"
    )


@kb_app.command("history")
def kb_history(
    entity_type: Annotated[str, typer.Argument(help="Entity type.")],
    entity_id: Annotated[str, typer.Argument(help="Entity ID.")],
    principal: Annotated[str, typer.Option("--principal", help="Principal name.")] = "oscar",
    role: Annotated[str | None, typer.Option("--role", help="Optional role override.")] = None,
    api: ApiOpt = DEFAULT_API,
    key: KeyOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Show the append-only bi-temporal version history of a KB entity."""
    client = _connect(api, principal, role, key)
    versions = client.get(f"/history/{entity_type}/{entity_id}")
    if as_json:
        typer.echo(json.dumps(versions, indent=2))
        return
    if not versions:
        typer.echo(f"No history recorded for {entity_type}/{entity_id}.")
        return
    for v in versions:
        typer.echo(
            f"v{v.get('version')} [{v.get('op')}] tier={v.get('tier')} status={v.get('status')} "
            f"recorded={v.get('recorded_at')} valid=[{v.get('valid_from')} .. {v.get('valid_to') or '∞'}] "
            f"by={v.get('authored_by') or '-'} grounding={v.get('grounding') or '-'}"
        )


@kb_app.command("at")
def kb_at(
    entity_type: Annotated[str, typer.Argument(help="Entity type.")],
    entity_id: Annotated[str, typer.Argument(help="Entity ID.")],
    valid_at: Annotated[str | None, typer.Option("--valid-at", help="Valid-time ISO-8601 UTC timestamp.")] = None,
    recorded_at: Annotated[str | None, typer.Option("--recorded-at", help="Transaction-time ISO-8601 UTC timestamp.")] = None,
    principal: Annotated[str, typer.Option("--principal", help="Principal name.")] = "oscar",
    role: Annotated[str | None, typer.Option("--role", help="Optional role override.")] = None,
    api: ApiOpt = DEFAULT_API,
    key: KeyOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Query the bi-temporal state of a KB entity at (valid_at, recorded_at)."""
    client = _connect(api, principal, role, key)
    params: dict[str, str] = {}
    if valid_at:
        params["valid_at"] = valid_at
    if recorded_at:
        params["recorded_at"] = recorded_at
    version = client.get(f"/at/{entity_type}/{entity_id}", params=params or None)
    if as_json:
        typer.echo(json.dumps(version, indent=2))
        return
    typer.echo(
        f"{entity_type}/{entity_id} v{version.get('version')} [{version.get('op')}] "
        f"tier={version.get('tier')} status={version.get('status')} "
        f"recorded={version.get('recorded_at')} valid=[{version.get('valid_from')} .. {version.get('valid_to') or '∞'}]"
    )


def main() -> None:
    app()


if __name__ == "__main__":
    main()
