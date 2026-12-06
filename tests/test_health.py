"""Iteration 13: Inference endpoint health probes (``kindling.health:InferenceHealth``),
wrapped-200 error classification, and live ``DispatchFinished`` degradation that
a tiny probe passing never clears."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

from conftest import APP, deployed, until
from kindling.health import classify_response
from people import Json, signed_in


def test_health_classification_covers_http_and_wrapped_200_errors() -> None:
    assert classify_response(200, '{"choices": []}') == ("ok", None)
    assert classify_response(401, '{"error": "bad key"}')[0] == "auth"
    assert classify_response(404, '{"error": "model not found"}')[0] == "not_found"
    assert classify_response(413, "payload too large")[0] == "too_large"
    assert classify_response(429, "rate limit exceeded")[0] == "rate_limit"
    assert classify_response(400, '{"error": {"message": "input (2050 tokens) is too large"}}')[0] == "too_large"
    # HTTP 200 wrapping an error body is still classified from its error message.
    pclass, detail = classify_response(200, '{"error": {"message": "model foo not found"}}')
    assert pclass == "not_found" and detail is not None and "not found" in detail
    assert classify_response(200, "not json")[0] == "error"


class FakeInference:
    """Local stub serving both ``/v1/chat/completions`` and ``/v1/systemone``."""

    def __init__(self) -> None:
        self.chat_wrapped_error: str | None = None
        self.decision_fail_non_probe: str | None = None
        self.chat_requests: list[dict[str, Any]] = []
        self.decision_requests: list[dict[str, Any]] = []

    @contextmanager
    def serve(self) -> Iterator[str]:
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def _send(self, status: int, payload: Any) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self) -> None:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
                if self.path == "/v1/chat/completions":
                    stub.chat_requests.append(body)
                    if stub.chat_wrapped_error is not None:
                        self._send(200, {"error": {"message": stub.chat_wrapped_error}})
                        return
                    self._send(200, {"id": "cmpl-1", "choices": [{"message": {"role": "assistant", "content": "pong"}}]})
                    return
                if self.path == "/v1/systemone":
                    stub.decision_requests.append(body)
                    is_probe = body.get("state") == "Health check."
                    if not is_probe and stub.decision_fail_non_probe is not None:
                        self._send(400, {"error": {"message": stub.decision_fail_non_probe}})
                        return
                    answers: dict[str, Any] = {}
                    for qname, q in body["questions"].items():
                        if q["type"] == "noul":
                            answers[qname] = {"type": "noul", "noul": 0.95}
                        else:
                            opts = list(q["criteria"])
                            pick = opts[0]
                            share = 0.05 / max(1, len(opts) - 1)
                            answers[qname] = {
                                "type": "choice",
                                "choice": pick,
                                "confidence": 0.95,
                                "probabilities": {o: (0.95 if o == pick else share) for o in opts},
                            }
                    self._send(200, {"model": body["model"], "answers": answers, "usage": {"input_tokens": 16}})
                    return
                self._send(404, {"error": {"message": "not found"}})

            def log_message(self, format: str, *args: Any) -> None:
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_address[1]}/v1"
        finally:
            server.shutdown()
            thread.join(10.0)
            server.server_close()


async def test_health_probes_and_actor_degradation_lifecycle(tmp_path: Path) -> None:
    """``GET /health/models`` never probes; ``POST /health/models/probe`` runs
    lightweight real chat + decision requests; a real actor refusal marks the
    endpoint ``degraded`` and a passing tiny probe does NOT clear it until a
    subsequent real actor dispatch succeeds; wrapped-200 errors mark ``down``."""
    stub = FakeInference()
    with stub.serve() as base_url:
        patch = tmp_path / "health-test.yml"
        patch.write_text(
            "- id: classifier-decision\n"
            "  config:\n"
            "    model:\n"
            f"      url: {base_url}\n"
            "      name: stub-decision\n"
            "- id: health\n"
            "  config:\n"
            "    endpoints:\n"
            "      - name: stub-chat\n"
            "        kind: chat\n"
            f"        url: {base_url}\n"
            "        model: stub-chat-model\n",
            encoding="utf-8",
        )
        async with deployed(tmp_path / "data", APP / "triage-decision.yml", patch) as deployment:
            async with signed_in(deployment, "olga", "Work/lead") as olga, signed_in(deployment, "oscar") as oscar, signed_in(deployment, "rita") as rita:
                # Scope check: reviewer can read health, cannot trigger probes.
                initial = await rita.client.get("/health/models")
                assert initial.status_code == 200, initial.text
                assert (await rita.client.post("/health/models/probe")).status_code == 403

                # GET never triggers probes: both endpoints start "unknown".
                rows = {r["kind"]: r for r in initial.json()}
                assert set(rows) == {"chat", "decision"}
                assert rows["chat"]["status"] == "unknown" and rows["decision"]["status"] == "unknown"
                assert stub.chat_requests == [] and stub.decision_requests == []

                # POST /health/models/probe runs real lightweight requests -> both healthy.
                probed = await oscar.client.post("/health/models/probe")
                assert probed.status_code == 200, probed.text
                rows = {r["kind"]: r for r in probed.json()}
                assert rows["chat"]["status"] == "healthy" and rows["chat"]["probe_class"] == "ok"
                assert rows["decision"]["status"] == "healthy" and rows["decision"]["probe_class"] == "ok"
                assert rows["decision"]["roles"] == ["Triage/classifier"]
                assert stub.chat_requests[0]["max_tokens"] == 4

                # Simulate real actor refusal ("too large") while tiny probe still returns 200!
                stub.decision_fail_non_probe = "input (2050 tokens) is too large"
                await olga.client.put("/entities/Project/P-1", json={"project_id": "P-1", "name": "Demo"})
                await olga.plan("P-1", "T-big", "Big task", "A task that triggers context length refusal.")
                await olga.plan("P-1", "T-ok", "Small task", "Fix a typo in the README file.")
                assert (await olga.client.patch("/session", json={"role": "Triage/lead"})).status_code == 200
                [submit_tpl] = (await olga.client.get("/opening")).json()["templates"]
                assert (
                    await olga.send(
                        submit_tpl,
                        {"taskId": "T-big", "projectId": "P-1", "title": "Big task", "brief": "Too large prompt.", "submittedBy": "olga"},
                    )
                ).status_code == 201

                async def degraded() -> Json | None:
                    r = await oscar.client.get("/health/models")
                    dec = next(x for x in r.json() if x["kind"] == "decision")
                    return dec if dec["status"] == "degraded" else None

                dec_deg = await until(degraded, "decision endpoint to become degraded after actor refusal")
                assert dec_deg["actor_class"] == "too_large"
                assert "2050 tokens" in (dec_deg["actor_error"] or "")

                # Running a tiny probe still passes, yet NEVER clears the real actor failure!
                reprobed = {r["kind"]: r for r in (await oscar.client.post("/health/models/probe")).json()}
                assert reprobed["decision"]["probe_class"] == "ok"
                assert reprobed["decision"]["status"] == "degraded"
                assert reprobed["decision"]["actor_class"] == "too_large"

                # Once a real actor dispatch succeeds, actor_error clears -> healthy again!
                stub.decision_fail_non_probe = None
                assert (
                    await olga.send(
                        submit_tpl,
                        {"taskId": "T-ok", "projectId": "P-1", "title": "Small task", "brief": "Fix a typo in the README file.", "submittedBy": "olga"},
                    )
                ).status_code == 201

                async def recovered() -> Json | None:
                    r = await oscar.client.get("/health/models")
                    dec = next(x for x in r.json() if x["kind"] == "decision")
                    return dec if dec["status"] == "healthy" else None

                dec_ok = await until(recovered, "decision endpoint to recover after real actor success")
                assert dec_ok["actor_error"] is None

                # Wrapped-200 error on chat marks chat endpoint "down" with probe_class "not_found".
                stub.chat_wrapped_error = "model 'stub-chat-model' not found"
                down = {r["kind"]: r for r in (await oscar.client.post("/health/models/probe")).json()}
                assert down["chat"]["status"] == "down" and down["chat"]["probe_class"] == "not_found"
