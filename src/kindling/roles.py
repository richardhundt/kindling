"""Peer role cards, protocol-scoped ``RoleDirectory``, and ``PeerDirectoryCapability``.

Gives every Charter role a peer-facing description (``role_card``) configured in
deployment YAML (analogous to MCP tool docstrings), while keeping the protocol
layer (``.charter``) purely about message structure and formal safety/liveness.

At runtime, ``PeerDirectoryCapability`` inspects the *currently enabled* outgoing
message templates on each turn, looks up only those recipient roles in
``RoleDirectory``, and injects a concise ``Peer Roles You Can Message`` section
into the turn's opening request.  Once a bounded escalation message (such as
``Explore``) is no longer enabled on a follow-up turn, its peer card disappears
automatically.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import replace
from typing import Any

from charter.engine.types import Template
from charter.model.protocol import Protocol
from firebox import Context, Plugin, PluginConfig
from pydantic import BaseModel, ConfigDict
from pydantic_ai import RunContext
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import ModelRequest, UserPromptPart
from pydantic_ai.models import ModelRequestContext


class RoleCard(BaseModel):
    """Peer-facing description of a protocol role, shown to roles that can message it."""

    model_config = ConfigDict(frozen=True)

    summary: str
    """What this peer role owns and what capabilities/tools it holds."""
    when_to_message: str = ""
    """Guidance on when a peer should message/escalate to this role vs. decide locally."""
    read_only: bool | None = None
    """Optional posture indicator (``True`` = read-only, ``False`` = mutating workspace)."""

    def canonical_dict(self) -> dict[str, Any]:
        return {
            "summary": self.summary,
            "when_to_message": self.when_to_message,
            "read_only": self.read_only,
        }


def coerce_role_card(raw: RoleCard | str | dict[str, Any] | None) -> RoleCard | None:
    """Normalize a YAML ``role_card`` value (string shorthand, mapping, or ``RoleCard``)."""
    if raw is None:
        return None
    if isinstance(raw, RoleCard):
        return raw
    if isinstance(raw, str):
        text = raw.strip()
        return RoleCard(summary=text) if text else None
    if isinstance(raw, dict):
        return RoleCard.model_validate(raw)
    raise TypeError(f"Unsupported role_card value: {type(raw).__name__}")


def _short_role(role: str) -> str:
    return role.rsplit("/", 1)[-1] if "/" in role else role


class RoleDirectory:
    """Shared Firebox service holding peer-facing ``RoleCard`` entries by qualified role."""

    def __init__(self, initial: dict[str, RoleCard] | None = None) -> None:
        self._cards: dict[str, RoleCard] = dict(initial) if initial else {}

    def register(self, role: str, card: RoleCard | str | dict[str, Any] | None) -> None:
        """Register or update *role*'s peer-facing ``RoleCard``."""
        normalized = coerce_role_card(card)
        if normalized is not None:
            self._cards[role] = normalized

    def get(self, role: str) -> RoleCard | None:
        """Return the ``RoleCard`` for protocol-qualified *role*, if registered."""
        return self._cards.get(role)

    def all_cards(self) -> dict[str, RoleCard]:
        """Return a snapshot of all registered role cards."""
        return dict(self._cards)

    def peer_cards_for(
        self,
        protocol: Protocol,
        role: str,
        templates: Sequence[Template] | None = None,
    ) -> list[tuple[str, tuple[str, ...], RoleCard]]:
        """Return ``(qualified_peer_role, message_names, card)`` reachable from *role*.

        When *templates* is provided, only peers reachable via currently enabled
        outgoing message templates on this turn are returned.  When *templates* is
        ``None``, all peers reachable via any outgoing message of *role* in
        *protocol* are returned (used for canonical ``harness_hash`` calculation).
        """
        short = _short_role(role)
        enabled_names: set[str] | None = (
            {str(t["message"]) for t in templates if isinstance(t, dict) and "message" in t}
            if templates is not None
            else None
        )
        by_peer: dict[str, list[str]] = {}
        for msg in protocol.messages:
            if msg.sender != short:
                continue
            if enabled_names is not None and msg.name not in enabled_names:
                continue
            if msg.receiver == short:
                continue
            qualified = f"{protocol.name}/{msg.receiver}"
            if qualified not in self._cards:
                continue
            by_peer.setdefault(qualified, []).append(msg.name)
        result: list[tuple[str, tuple[str, ...], RoleCard]] = []
        for qualified in sorted(by_peer):
            result.append((qualified, tuple(sorted(set(by_peer[qualified]))), self._cards[qualified]))
        return result

    def render_peers(
        self,
        protocol: Protocol,
        role: str,
        templates: Sequence[Template],
    ) -> str:
        """Render a concise prompt block describing peers reachable on the current turn."""
        peers = self.peer_cards_for(protocol, role, templates)
        if not peers:
            return ""
        lines = ["## Peer Roles You Can Message"]
        for qualified, messages, card in peers:
            via = ", ".join(f"`{m}`" for m in messages)
            posture = ""
            if card.read_only is True:
                posture = " [read-only]"
            elif card.read_only is False:
                posture = " [workspace-mutating]"
            lines.append(f"- **`{qualified}`**{posture} (via {via}): {card.summary}")
            if card.when_to_message:
                lines.append(f"  - *When to message:* {card.when_to_message}")
        return "\n".join(lines)

    def fingerprint_for(self, protocol: Protocol, role: str) -> str:
        """Return a stable SHA-256 digest of *role*'s own card and reachable peer cards."""
        own = self._cards.get(role)
        peers = self.peer_cards_for(protocol, role, templates=None)
        payload = {
            "own": own.canonical_dict() if own is not None else None,
            "peers": [
                {"role": q, "messages": list(msgs), "card": card.canonical_dict()}
                for q, msgs, card in peers
            ],
        }
        raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return f"roles:sha256:{hashlib.sha256(raw).hexdigest()}"


class PeerDirectoryCapability(AbstractCapability[Any]):
    """Injects protocol-reachable peer ``RoleCard`` descriptions on each turn's opening request."""

    def __init__(self, directory: RoleDirectory) -> None:
        self._directory = directory

    async def before_model_request(
        self,
        ctx: RunContext[Any],
        request_context: ModelRequestContext,
    ) -> ModelRequestContext:
        if request_context.model_request_parameters.output_object is not None:
            return request_context
        if ctx.usage.requests != 0 or not request_context.messages:
            return request_context
        deps = getattr(ctx, "deps", None)
        protocol = getattr(deps, "protocol", None)
        turn = getattr(deps, "turn", None)
        role = turn.get("role") if isinstance(turn, dict) else None
        if protocol is None or not isinstance(turn, dict) or not isinstance(role, str):
            return request_context
        templates = turn.get("templates") or ()
        block = self._directory.render_peers(protocol, role, templates)
        if not block:
            return request_context
        messages = list(request_context.messages)
        last = messages[-1]
        if isinstance(last, ModelRequest):
            messages[-1] = replace(last, parts=[*last.parts, UserPromptPart(content=block)])
        else:
            messages.append(ModelRequest(parts=[UserPromptPart(content=block)]))
        return replace(request_context, messages=messages)


class RoleDirectoryConfig(PluginConfig):
    """Configuration for ``RoleDirectoryPlugin``."""

    cards: dict[str, RoleCard | str] = {}
    """Optional pre-seeded peer role cards keyed by protocol-qualified role (e.g. ``Work/workshop``)."""


class RoleDirectoryPlugin(Plugin[RoleDirectoryConfig]):
    """Firebox plugin providing the shared ``RoleDirectory`` service."""

    provides = (RoleDirectory,)

    async def mount(self, ctx: Context) -> None:
        directory = RoleDirectory()
        for role, raw in self.config.cards.items():
            directory.register(role, raw)
        ctx.provide(RoleDirectory, directory)
