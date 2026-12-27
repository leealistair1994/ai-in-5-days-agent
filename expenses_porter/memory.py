"""Asynchronous long-term memory.

Memory generation (summarising and consolidating what happened in a session)
is comparatively expensive, so it runs as a fire-and-forget background task
after each run. The user gets their answer immediately; memory is written a
moment later. All memory text is PII-redacted before storage.

Locally, memories go to the SQLite knowledge store. On Google Cloud, if a
Vertex AI Memory Bank is configured, the session is also sent to it
(``add_session_to_memory``), which performs managed extraction and
consolidation.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from google.adk.plugins.base_plugin import BasePlugin

from .knowledge_store import get_store
from .observability import get_logger
from .pii import redact_text


def summarise_reviewed_claims(state: dict[str, Any]) -> str | None:
    """Builds a compact, redacted memory summary from session state."""
    reviewed = state.get("reviewed_claims") or {}
    if not reviewed:
        return None
    lines = []
    for claim_id, info in reviewed.items():
        lines.append(
            f"{claim_id}: category={info.get('category')} amount_gbp={info.get('amount_gbp')} "
            f"decision={info.get('recommended_decision')} "
            f"violations={','.join(info.get('violated_rules', [])) or 'none'}"
        )
    return redact_text("Past expense claims: " + "; ".join(lines))


class AsyncMemoryPlugin(BasePlugin):
    """Writes long-term memory in the background after every run."""

    def __init__(self) -> None:
        super().__init__(name="async_memory")
        self._log = get_logger("memory")
        self._tasks: set[asyncio.Task[None]] = set()

    async def after_run_callback(self, *, invocation_context: Any) -> None:
        session = invocation_context.session
        task = asyncio.create_task(
            self._consolidate(
                user_id=invocation_context.user_id,
                state=dict(session.state),
                session=session,
                memory_service=invocation_context.memory_service,
            )
        )
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _consolidate(
        self, *, user_id: str, state: dict[str, Any], session: Any, memory_service: Any
    ) -> None:
        try:
            summary = summarise_reviewed_claims(state)
            if summary:
                await get_store().add_memory(user_id, summary)
                self._log.info("memory.saved", user_id=user_id, chars=len(summary))
            if memory_service is not None and type(memory_service).__name__ == "VertexAiMemoryBankService":
                await memory_service.add_session_to_memory(session)
                self._log.info("memory.vertex_bank_updated", session_id=session.id)
        except Exception as exc:  # noqa: BLE001 - memory must never break the run.
            self._log.error("memory.failed", error_type=type(exc).__name__, error=str(exc))

    async def drain(self) -> None:
        """Waits for pending memory tasks (used on shutdown and in tests)."""
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)

    async def close(self) -> None:
        await self.drain()


def dump_state_for_debug(state: dict[str, Any]) -> str:
    """Returns redacted JSON of session state for debugging."""
    return redact_text(json.dumps(state, default=str))
