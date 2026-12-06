"""Iteration 11: Task triage & policy banding (``Triage`` protocol,
``kindling.triage:Policy``, and stock Tinderbox ``decision`` plugin via
``triage-decision.yml``)."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest

from conftest import APP, Deployment, deployed, until
from people import Json, Person, signed_in


async def submit_triage(person: Person, task: str, project: str) -> None:
    """Submit *task* to ``Triage`` as ``Triage/lead``."""
    opening = await person.client.get("/opening")
    assert opening.status_code == 200, opening.text
    [template] = opening.json()["templates"]
    props = await person.task(task)
    answer = await person.send(
        template,
        {
            "taskId": task,
            "projectId": project,
            "title": props["title"],
            "brief": props.get("brief", ""),
            "submittedBy": person.name,
        },
    )
    assert answer.status_code == 201, answer.text


async def wait_triage_field(person: Person, task: str, field: str, expected: Any) -> Json:
    async def look() -> Json | None:
        props = await person.task(task)
        return props if props.get(field) == expected else None

    return await until(look, f"Task {task} {field} == {expected!r}")


async def triage_turn(person: Person, task: str) -> Json:
    async def look() -> Json | None:
        answer = await person.client.get("/turns")
        assert answer.status_code == 200, answer.text
        return next((turn for turn in answer.json() if turn["keys"] == {"taskId": task}), None)

    return await until(look, f"Triage/lead turn for {task}")


@contextmanager
def fake_systemone(responder: Callable[[dict[str, Any]], dict[str, Any]]) -> Iterator[tuple[str, list[dict[str, Any]]]]:
    """Local HTTP stub speaking ``POST /v1/systemone``."""
    recorded: list[dict[str, Any]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
            recorded.append({"path": self.path, "body": body})
            payload = {"model": body["model"], "answers": responder(body), "usage": {"input_tokens": 64}}
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, format: str, *args: Any) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/v1", recorded
    finally:
        server.shutdown()
        thread.join(10.0)
        server.server_close()


def _choice(options: list[str], pick: str, prob: float) -> dict[str, Any]:
    rest = [opt for opt in options if opt != pick]
    share = (1.0 - prob) / len(rest)
    return {
        "type": "choice",
        "choice": pick,
        "confidence": prob,
        "probabilities": {opt: (prob if opt == pick else share) for opt in options},
    }


async def test_triage_auto_band_and_escalated_lead_decisions(deployment: Deployment) -> None:
    """Offline deployment: auto-eligible tasks finish ``Proceed``, while vague,
    high-risk, and P0 tasks ``Escalate`` to ``Triage/lead`` who closes them
    with ``Decide`` after switching roles via ``PATCH /session``."""
    async with signed_in(deployment, "olga", "Work/lead") as olga:
        await olga.client.put("/entities/Project/P-1", json={"project_id": "P-1", "name": "Demo"})
        await olga.plan("P-1", "T-bug", "Fix empty input crash in parser", "Return [] when parse() receives an empty string and add a unit test.")
        await olga.plan("P-1", "T-vague", "Consider the matter at hand", "Maybe think about stuff later.")
        await olga.plan("P-1", "T-risk", "Rotate auth signing secret", "Migrate production authentication secrets to rotating keys across services.")
        await olga.plan("P-1", "T-p0", "P0 outage in checkout", "Production outage: checkout throws 500 on every request since release 4.2.")

        # Switch session role to Triage/lead without re-entering Olga's key (016).
        switched = await olga.client.patch("/session", json={"role": "Triage/lead"})
        assert switched.status_code == 200, switched.text
        me = switched.json()
        assert me["role"] == "Triage/lead" and {"Work/lead", "Plan/lead", "Triage/lead"} <= set(me["roles"])

        for task_id in ("T-bug", "T-vague", "T-risk", "T-p0"):
            await submit_triage(olga, task_id, "P-1")

        # 1. T-bug: actionable low-risk P1 bug -> auto Proceed.
        bug = await wait_triage_field(olga, "T-bug", "triage_decision", "proceed")
        assert bug["kind"] == "bug"
        assert bug["priority"] == "P1"
        assert bug["risk"] == "low"
        assert bug["actionable"] is True
        assert bug["confidence"] == pytest.approx(0.95)
        assert bug["triage_band"] == "auto"
        assert "auto-eligible" in bug["triage_reason"]

        # 2. T-vague: actionable=False -> Escalate -> Olga drops it.
        vague = await wait_triage_field(olga, "T-vague", "triage_band", "escalated")
        assert vague["actionable"] is False
        assert "not actionable" in vague["triage_reason"]
        assert "triage_decision" not in vague
        turn = await triage_turn(olga, "T-vague")
        [decide] = [t for t in turn["templates"] if t["message"] == "Decide"]
        sent = await olga.send(decide, {"overrideBy": "olga", "overrideNote": "needs concrete spec", "decision": "dropped"})
        assert sent.status_code == 201, sent.text
        vague_done = await wait_triage_field(olga, "T-vague", "triage_decision", "dropped")
        assert vague_done["triage_reason"] == "needs concrete spec"

        # 3. T-risk: risk=high -> Escalate -> Olga approves it.
        risk = await wait_triage_field(olga, "T-risk", "triage_band", "escalated")
        assert risk["risk"] == "high"
        turn = await triage_turn(olga, "T-risk")
        [decide] = [t for t in turn["templates"] if t["message"] == "Decide"]
        sent = await olga.send(decide, {"overrideBy": "olga", "overrideNote": "security reviewed", "decision": "proceed"})
        assert sent.status_code == 201, sent.text
        risk_done = await wait_triage_field(olga, "T-risk", "triage_decision", "proceed")
        assert risk_done["triage_reason"] == "security reviewed"

        # 4. T-p0: priority=P0 -> Escalate -> Olga defers it.
        p0 = await wait_triage_field(olga, "T-p0", "triage_band", "escalated")
        assert p0["priority"] == "P0"
        assert "priority 'P0'" in p0["triage_reason"]
        turn = await triage_turn(olga, "T-p0")
        [decide] = [t for t in turn["templates"] if t["message"] == "Decide"]
        sent = await olga.send(decide, {"overrideBy": "olga", "overrideNote": "handled in incident channel", "decision": "deferred"})
        assert sent.status_code == 201, sent.text
        await wait_triage_field(olga, "T-p0", "triage_decision", "deferred")


async def test_triage_policy_yaml_patch_and_auto_assign(tmp_path: Path) -> None:
    """Policy rules live in YAML: widening ``auto_risks`` to include ``medium``
    and enabling ``auto_assign: true`` automatically hands auto-banded tasks off
    to ``Work`` pass 1 while escalated tasks stay gated on the lead."""
    policy_patch = tmp_path / "policy.yml"
    policy_patch.write_text(
        "- id: policy\n"
        "  config:\n"
        "    auto_risks: [low, medium]\n"
        "    auto_assign: true\n",
        encoding="utf-8",
    )
    async with deployed(tmp_path / "data", policy_patch) as deployment:
        async with signed_in(deployment, "olga", "Work/lead") as olga, signed_in(deployment, "rita") as rita:
            await olga.client.put("/entities/Project/P-1", json={"project_id": "P-1", "name": "Demo"})
            await olga.plan("P-1", "T-med", "Add API endpoint for health", "Expose a read-only JSON endpoint returning component health status.")
            await olga.plan("P-1", "T-high", "Migrate database secrets", "Move all production credentials into a new encrypted vault store.")

            assert (await olga.client.patch("/session", json={"role": "Triage/lead"})).status_code == 200
            await submit_triage(olga, "T-med", "P-1")
            await submit_triage(olga, "T-high", "P-1")

            # T-med (risk=medium) is auto-banded under the widened policy and auto-assigned to Work pass 1.
            med = await wait_triage_field(olga, "T-med", "triage_band", "auto")
            assert med["risk"] == "medium" and med["triage_decision"] == "proceed"

            # Wait for auto-assigned Work pass 1 to reach Sealed in review!
            async def sealed() -> Json | None:
                props = await olga.task("T-med")
                return props if props.get("commit") else None

            worked = await until(sealed, "auto-assigned T-med to reach Sealed")
            assert worked["assigned_by"] == "Triage/policy"
            assert worked["pass_id"] == "T-med.p1"
            assert worked["attempt"] == 1
            # Reviewer can take and merge it to done.
            assert (await rita.take("T-med", attempt=1)).status_code == 201
            done = await wait_triage_field(olga, "T-med", "outcome", "done")
            assert done["outcome"] == "done"

            # T-high (risk=high) was escalated and NOT auto-assigned.
            high = await wait_triage_field(olga, "T-high", "triage_band", "escalated")
            assert "pass_id" not in high and "assigned_by" not in high


async def test_triage_decision_model_over_http_and_in_band_confidence_banding(tmp_path: Path) -> None:
    """Stock Tinderbox ``decision`` plugin (``triage-decision.yml`` with
    ``confidence: confidence``) talks to a ``/v1/systemone`` endpoint with
    ``ontology.json`` option descriptions, populates ``Classify.confidence``
    from ``min(probs)`` without asking a question for it, and lets
    ``Triage/policy`` band low confidence IN-BAND (escalating to ``Triage/lead``
    with zero parked turns)."""
    scenarios: dict[str, tuple[str, str, str, float, float]] = {
        "T-auto": ("bug", "P1", "low", 0.96, 0.95),
        "T-esc": ("refactor", "P1", "high", 0.94, 0.12),
        "T-low": ("feature", "P2", "low", 0.42, 0.85),
    }

    def respond(body: dict[str, Any]) -> dict[str, Any]:
        state = body["state"]
        chosen_key = next(key for key in scenarios if key in state)
        kind, priority, risk, prob, actionable = scenarios[chosen_key]
        questions = body["questions"]
        return {
            "Classify.kind": _choice(list(questions["Classify.kind"]["criteria"]), kind, prob),
            "Classify.priority": _choice(list(questions["Classify.priority"]["criteria"]), priority, prob),
            "Classify.risk": _choice(list(questions["Classify.risk"]["criteria"]), risk, prob),
            "Classify.actionable": {"type": "noul", "noul": actionable},
        }

    with fake_systemone(respond) as (base_url, recorded):
        model_patch = tmp_path / "decision-model.yml"
        model_patch.write_text(
            "- id: classifier-decision\n"
            "  config:\n"
            "    model:\n"
            f"      url: {base_url}\n"
            "      name: stub-decision-model\n",
            encoding="utf-8",
        )
        async with deployed(tmp_path / "data", APP / "triage-decision.yml", model_patch) as deployment:
            async with signed_in(deployment, "olga", "Work/lead") as olga, signed_in(deployment, "oscar") as oscar:
                await olga.client.put("/entities/Project/P-1", json={"project_id": "P-1", "name": "Demo"})
                await olga.plan("P-1", "T-auto", "Fix parser crash", "Return empty list when input is empty.")
                await olga.plan("P-1", "T-esc", "Rewrite auth layer", "Replace signing scheme across tenants.")
                await olga.plan("P-1", "T-low", "Ambiguous request", "Maybe improve throughput somewhere.")

                assert (await olga.client.patch("/session", json={"role": "Triage/lead"})).status_code == 200
                for task_id in ("T-auto", "T-esc", "T-low"):
                    await submit_triage(olga, task_id, "P-1")

                auto = await wait_triage_field(olga, "T-auto", "triage_decision", "proceed")
                assert auto["triage_band"] == "auto" and auto["kind"] == "bug"
                assert auto["confidence"] == pytest.approx(0.95)

                esc = await wait_triage_field(olga, "T-esc", "triage_band", "escalated")
                assert esc["risk"] == "high" and esc["actionable"] is False
                assert esc["confidence"] == pytest.approx(0.88)

                # T-low has min probability 0.42 < policy min_confidence 0.80 -> escalated IN-BAND, zero parked turns!
                low = await wait_triage_field(olga, "T-low", "triage_band", "escalated")
                assert low["confidence"] == pytest.approx(0.42)
                assert "confidence 0.420 below min_confidence 0.800" in low["triage_reason"]
                assert (await oscar.client.get("/parked")).json() == []

                # Olga decides the low-confidence escalated task in-band.
                turn = await triage_turn(olga, "T-low")
                [decide] = [t for t in turn["templates"] if t["message"] == "Decide"]
                sent = await olga.send(decide, {"overrideBy": "olga", "overrideNote": "clarified with requester", "decision": "proceed"})
                assert sent.status_code == 201, sent.text
                await wait_triage_field(olga, "T-low", "triage_decision", "proceed")

                # Verify ontology descriptions, custom prompts, and NO confidence question on the wire.
                assert len(recorded) == 3
                sample = recorded[0]["body"]
                assert "Task: T-" in sample["state"]
                assert "Classify.confidence" not in sample["questions"]
                assert sample["questions"]["Classify.kind"]["criteria"]["bug"].startswith("Fixes broken")
                assert sample["questions"]["Classify.risk"]["criteria"]["high"].startswith("Security")
                assert sample["questions"]["Classify.actionable"]["type"] == "noul"
