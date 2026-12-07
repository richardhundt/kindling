"""Task triage classifier (offline fallback) and configurable policy banding.

``classifier`` is the deterministic function actor mounted at ``Triage/classifier``
in ``tinderbox.yml`` so tests and offline runs work with no decision model.
Real deployments compose ``triage-decision.yml`` to replace it with Tinderbox's
stock ``decision`` plugin backed by a ``/v1/systemone`` decision model.

``Policy`` is Kindling's ``RoleActor`` plugin at ``Triage/policy``. It evaluates
the classifier's ``(kind, priority, risk, actionable)`` against YAML-configured
rules to send either ``Proceed`` (``band="auto"``, ``decision="proceed"``) or
``Escalate`` (``band="escalated"``, waiting on ``Triage/lead``'s ``Decide``).
When ``auto_assign: true``, ``Policy`` opens pass 1 of ``Work`` automatically
once ``Proceed`` is committed, with crash-safe recovery on startup.
"""

from __future__ import annotations

import logging
from typing import Any

from firebox import Context
from charter.engine import Engine
from charter.model.protocol import Protocol

from tinderbox.host import Actor, Turn
from tinderbox.runtime import DispatchFinished, RoleActor, RoleConfig, Runtime

from kindling.workshop import pass_id

log = logging.getLogger(__name__)

VALID_KINDS = frozenset({"bug", "feature", "refactor", "docs", "chore"})
VALID_PRIORITIES = frozenset({"P0", "P1", "P2", "P3"})
VALID_RISKS = frozenset({"low", "medium", "high"})

_VAGUE_MARKERS = ("consider", "tbd", "unclear", "maybe", "think about", "stuff")
_HIGH_RISK_MARKERS = ("auth", "security", "secret", "migration", "migrate", "production", "breaking", "credential", "delete all")
_MEDIUM_RISK_MARKERS = ("schema", "protocol", "api", "database", "refactor", "concurrency")
_P0_MARKERS = ("p0", "outage", "critical", "data loss", "security hole", "production down")
_P1_MARKERS = ("p1", "crash", "broken", "urgent", "regression", "panic", "indexerror")
_BUG_MARKERS = ("fix", "bug", "broken", "crash", "error", "regression", "panic", "wrong")
_DOCS_MARKERS = ("doc", "docs", "readme", "changelog", "guide", "comment")
_REFACTOR_MARKERS = ("refactor", "rename", "clean up", "cleanup", "extract", "simplify")
_CHORE_MARKERS = ("chore", "deps", "dependency", "ci", "lint", "bump", "upgrade")


def _has_any(text: str, markers: tuple[str, ...]) -> bool:
    return any(marker in text for marker in markers)


def classifier(turn: Turn) -> Any:
    """Deterministic fallback classifier for ``Triage/classifier``.

    Produces reproducible ``(kind, priority, risk, actionable)`` values from
    the task's title and brief so offline deployments and tests exercise every
    policy band without a live decision model.
    """
    [template] = [one for one in turn["templates"] if one["message"] == "Classify"]
    title = str(template["in"].get("title", "")).strip()
    brief = str(template["in"].get("brief", "")).strip()
    combined = f"{title} {brief}".lower()

    actionable = len(brief) >= 15 and not _has_any(combined, _VAGUE_MARKERS)

    if _has_any(combined, _BUG_MARKERS):
        kind = "bug"
    elif _has_any(combined, _DOCS_MARKERS):
        kind = "docs"
    elif _has_any(combined, _REFACTOR_MARKERS):
        kind = "refactor"
    elif _has_any(combined, _CHORE_MARKERS):
        kind = "chore"
    else:
        kind = "feature"

    if _has_any(combined, _HIGH_RISK_MARKERS):
        risk = "high"
    elif _has_any(combined, _MEDIUM_RISK_MARKERS):
        risk = "medium"
    else:
        risk = "low"

    if _has_any(combined, _P0_MARKERS):
        priority = "P0"
    elif _has_any(combined, _P1_MARKERS) or risk == "high":
        priority = "P1"
    elif kind in ("docs", "chore"):
        priority = "P3"
    else:
        priority = "P2"

    confidence = 0.95 if actionable else 0.45

    return Engine.fill(
        template,
        {
            "kind": kind,
            "priority": priority,
            "risk": risk,
            "actionable": actionable,
            "confidence": confidence,
        },
    )


class PolicyConfig(RoleConfig):
    """YAML-configurable banding rules for ``Triage/policy``."""

    min_confidence: float = 0.80
    """Minimum calibrated classifier confidence in ``[0, 1]`` for automatic work."""
    auto_risks: tuple[str, ...] = ("low",)
    """Risk levels eligible for automatic work without lead approval."""
    auto_priorities: tuple[str, ...] = ("P1", "P2", "P3")
    """Priority levels eligible for automatic work (``P0`` escalates by default)."""
    auto_kinds: tuple[str, ...] = ("bug", "feature", "refactor", "docs", "chore")
    """Task kinds eligible for automatic work."""
    require_actionable: bool = True
    """When true, tasks classified ``actionable=False`` always escalate."""
    auto_assign: bool = False
    """When true, ``Proceed`` automatically opens pass 1 of ``Work``."""
    work_lead: str = "Work/lead"
    """Protocol-qualified lead role used when ``auto_assign`` opens pass 1 of ``Work``."""


def evaluate(
    kind: str,
    priority: str,
    risk: str,
    actionable: bool,
    confidence: float,
    config: PolicyConfig,
) -> tuple[str, str]:
    """Band a classification as ``("auto", reason)`` or ``("escalated", reason)``."""
    reasons: list[str] = []
    if confidence < config.min_confidence:
        reasons.append(f"confidence {confidence:.3f} below min_confidence {config.min_confidence:.3f}")
    if config.require_actionable and not actionable:
        reasons.append("task is not actionable")
    if risk not in config.auto_risks:
        reasons.append(f"risk '{risk}' requires lead review")
    if priority not in config.auto_priorities:
        reasons.append(f"priority '{priority}' requires lead review")
    if kind not in config.auto_kinds:
        reasons.append(f"kind '{kind}' requires lead review")
    if reasons:
        return ("escalated", "; ".join(reasons))
    return ("auto", f"auto-eligible ({kind}, {priority}, risk={risk}, confidence={confidence:.2f})")


class Policy(RoleActor[PolicyConfig]):
    """Service actor plugin for ``Triage/policy`` with configurable YAML banding
    and optional automatic handoff to ``Work`` pass 1."""

    async def mount(self, ctx: Context) -> None:
        await super().mount(ctx)
        if not self.config.auto_assign:
            return
        runtime = ctx.get(Runtime)
        protocol, _ = runtime.role(self.config.role)

        async def after_dispatch(event: DispatchFinished) -> None:
            result = event.result
            if result["protocol"] != protocol.content_hash:
                return
            if runtime.name(result["protocol"], result["role"]) != self.config.role:
                return
            submitted = result["submitted"]
            if submitted is None or submitted["outcome"]["outcome"] != "accepted":
                return
            self.maybe_auto_assign(runtime, dict(result["keys"]))

        ctx.on(DispatchFinished, after_dispatch)

        def recover() -> None:
            self._recover_auto_assign(runtime, protocol)

        ctx.ready(recover)

    def actor(self, ctx: Context, protocol: Protocol, role: str) -> Actor:
        config = self.config

        async def decide(turn: Turn) -> Any:
            by = {template["message"]: template for template in turn["templates"]}
            proceed = by["Proceed"]
            escalate = by["Escalate"]
            vals = proceed["in"]
            band, reason = evaluate(
                str(vals["kind"]),
                str(vals["priority"]),
                str(vals["risk"]),
                bool(vals["actionable"]),
                float(vals["confidence"]),
                config,
            )
            if band == "auto":
                return Engine.fill(
                    proceed,
                    {
                        "band": "auto",
                        "policyReason": reason,
                        "decision": "proceed",
                    },
                )
            return Engine.fill(
                escalate,
                {
                    "band": "escalated",
                    "policyReason": reason,
                },
            )

        return decide

    def _recover_auto_assign(self, runtime: Runtime, protocol: Protocol) -> None:
        """Scan the log on startup for ``Triage/Proceed`` entries whose pass 1
        of ``Work`` has not been opened yet."""
        offset = 0
        while True:
            entries = runtime.log.read(offset, 200)
            if not entries:
                break
            for entry in entries:
                value = entry.value
                if not isinstance(value, dict) or value.get("kind") != "sent":
                    continue
                message = value.get("message")
                if not isinstance(message, dict):
                    continue
                if message.get("protocol") != protocol.content_hash or message.get("message") != "Proceed":
                    continue
                keys = message.get("keys")
                if isinstance(keys, dict):
                    self.maybe_auto_assign(runtime, keys)
            offset = entries[-1].offset + 1

    def maybe_auto_assign(self, runtime: Runtime, keys: dict[str, Any]) -> bool:
        """Open pass 1 of ``Work`` if *keys* holds an accepted ``Proceed`` and
        pass 1 does not already exist."""
        record = runtime.acting(self.config.role).record(keys)
        if record is None:
            return False
        sent = {message for cell in record["cells"] for message in cell["messages"]}
        if "Proceed" not in sent:
            return False
        vals: dict[str, Any] = {
            **record["entry"],
            **{name: value for cell in record["cells"] for name, value in cell["values"].items()},
        }
        if vals.get("decision") != "proceed":
            return False
        task = str(vals["taskId"])
        first_pass = pass_id(task, 1)
        lead = runtime.acting(self.config.work_lead)
        if lead.record({"passId": first_pass}) is not None:
            return False
        opening = lead.opening()
        if opening is None:
            return False
        [template] = [template for template in opening["templates"] if template["message"] == "Assign"]
        tx = Engine.fill(
            template,
            {
                "passId": first_pass,
                "taskId": task,
                "projectId": str(vals["projectId"]),
                "title": str(vals["title"]),
                "brief": str(vals["brief"]),
                "assignedBy": self.config.role,
                "attempt": 1,
                "priorCommit": "",
                "priorFix": "",
            },
        )
        submitted = lead.submit(tx, by="triage-policy")
        log.info("auto-assigned %s to Work pass %s: %s", task, first_pass, submitted["outcome"]["outcome"])
        return submitted["outcome"]["outcome"] == "accepted"
