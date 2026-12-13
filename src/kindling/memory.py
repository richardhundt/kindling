"""Enactment-scoped agent memory persistence for protocol-native request/reply turns.

Supports explicit per-role memory policy configured in deployment YAML:

- ``goldfish`` (default): stateless fresh context on every protocol turn, built
  solely from ``turn["record"]``.
- ``enactment``: persists the actor's Pydantic AI ``message_history`` keyed by
  ``(protocol_hash, role, enactment_keys)`` whenever the actor emits a message
  that expects a protocol reply (e.g. ``worker -> explorer.Explore``), restores
  that history when the reply (``Explored``) arrives, and prunes it once the
  role reaches a terminal message for the enactment (``Patch``, ``Checkpoint``,
  ``PatchAfterExplore``, ``CheckpointAfterExplore``).
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

from charter.model.protocol import Adornment, Protocol
from firebox import Context, Plugin, PluginConfig
from pydantic_ai.messages import ModelMessage, ModelMessagesTypeAdapter

log = logging.getLogger(__name__)

MemoryMode = Literal["goldfish", "enactment"]


def _short_role(role: str) -> str:
    return role.rsplit("/", 1)[-1] if "/" in role else role


def expects_reply(protocol: Protocol, role: str, sent_message: str) -> bool:
    """Return whether *role* may receive a protocol reply causally dependent on *sent_message*.

    Checks purely from *protocol*'s message signatures whether any message
    addressed to *role* reads (``in``) at least one parameter produced (``out``)
    by *sent_message*.
    """
    short = _short_role(role)
    sent_def = next((m for m in protocol.messages if m.name == sent_message and m.sender == short), None)
    if sent_def is None:
        return False
    produced = {p.name for p in sent_def.parameters if p.adornment == Adornment.OUT}
    if not produced:
        return False
    for msg in protocol.messages:
        if msg.receiver != short:
            continue
        read_params = {p.name for p in msg.parameters if p.adornment == Adornment.IN}
        if produced & read_params:
            return True
    return False


class EnactmentMemoryStore:
    """Persistence backend for enactment-scoped Pydantic AI ``message_history``.

    When *directory* is provided, histories are stored atomically as JSON files
    so resumable actors survive process restarts; when ``None``, histories are
    kept in memory (convenient for isolated tests).
    """

    def __init__(self, directory: Path | None = None) -> None:
        self._directory = directory
        self._mem: dict[str, bytes] = {}
        if self._directory is not None:
            self._directory.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def key(protocol_hash: str, role: str, keys: Mapping[str, Any]) -> str:
        """Return a stable filename-safe digest identifying one actor's enactment session."""
        payload = json.dumps(
            {"protocol": protocol_hash, "role": role, "keys": dict(keys)},
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()

    def _path(self, session_key: str) -> Path:
        assert self._directory is not None
        return self._directory / f"{session_key}.json"

    def load(self, session_key: str) -> list[ModelMessage]:
        """Load saved ``message_history`` for *session_key*, or ``[]`` if none exists."""
        raw: bytes | None
        if self._directory is not None:
            path = self._path(session_key)
            if not path.is_file():
                return []
            try:
                raw = path.read_bytes()
            except OSError as exc:
                log.warning("failed reading enactment memory %s: %s", path, exc)
                return []
        else:
            raw = self._mem.get(session_key)
            if raw is None:
                return []
        try:
            return list(ModelMessagesTypeAdapter.validate_json(raw))
        except Exception as exc:
            log.warning("corrupt enactment memory for %s; starting fresh: %s", session_key[:12], exc)
            self.clear(session_key)
            return []

    def save(self, session_key: str, messages: Sequence[ModelMessage]) -> None:
        """Persist *messages* atomically under *session_key*."""
        if not messages:
            return
        raw = ModelMessagesTypeAdapter.dump_json(list(messages))
        if self._directory is not None:
            self._directory.mkdir(parents=True, exist_ok=True)
            path = self._path(session_key)
            tmp = path.with_suffix(".json.tmp")
            tmp.write_bytes(raw)
            tmp.replace(path)
        else:
            self._mem[session_key] = raw

    def clear(self, session_key: str) -> None:
        """Remove any saved ``message_history`` for *session_key*."""
        self._mem.pop(session_key, None)
        if self._directory is not None:
            path = self._path(session_key)
            try:
                path.unlink(missing_ok=True)
            except OSError as exc:
                log.warning("failed clearing enactment memory %s: %s", path, exc)


class EnactmentMemoryConfig(PluginConfig):
    """Configuration for ``EnactmentMemoryPlugin``."""

    directory: str | None = ".data/sessions"
    """Directory for JSON enactment histories (relative to deployment root), or ``null`` for in-memory only."""


class EnactmentMemoryPlugin(Plugin[EnactmentMemoryConfig]):
    """Firebox plugin providing the shared ``EnactmentMemoryStore`` service."""

    provides = (EnactmentMemoryStore,)

    async def mount(self, ctx: Context) -> None:
        directory = (ctx.root / self.config.directory) if self.config.directory else None
        ctx.provide(EnactmentMemoryStore, EnactmentMemoryStore(directory))
