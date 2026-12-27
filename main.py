"""Interactive command-line runner for the Expense Policy Concierge.

Uses a persistent ``DatabaseSessionService`` (SQLite locally, Cloud SQL /
PostgreSQL in production via ``SESSION_DB_URL``) so conversations survive
restarts, and implements the human-in-the-loop approval flow: when a tool
requests confirmation, the run pauses and a human approver must answer.

Usage:
    python main.py --user alice --session demo-1
"""

from __future__ import annotations

import argparse
import asyncio
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

from google.adk.memory import InMemoryMemoryService  # noqa: E402
from google.adk.runners import Runner  # noqa: E402
from google.adk.sessions import DatabaseSessionService  # noqa: E402
from google.genai import types  # noqa: E402

from expense_concierge.agent import app  # noqa: E402
from expense_concierge.config import settings  # noqa: E402
from expense_concierge.memory import AsyncMemoryPlugin  # noqa: E402
from expense_concierge.observability import get_logger  # noqa: E402

CONFIRMATION_CALL = "adk_request_confirmation"
log = get_logger("cli")


def build_memory_service():
    """Returns Vertex AI Memory Bank in the cloud, otherwise an in-process store."""
    if settings.use_vertex_memory_bank and settings.gcp_project and settings.agent_engine_id:
        from google.adk.memory import VertexAiMemoryBankService

        return VertexAiMemoryBankService(
            project=settings.gcp_project,
            location=settings.gcp_location,
            agent_engine_id=settings.agent_engine_id,
        )
    return InMemoryMemoryService()


def _ask_human_approver(hint: str) -> bool:
    print(f"\n[HUMAN APPROVAL REQUIRED] {hint}")
    return input("Approve this payment? (yes/no): ").strip().lower() in {"y", "yes"}


async def _run_turn(runner: Runner, user_id: str, session_id: str, message: types.Content) -> None:
    pending: list[types.Part] = []
    async for event in runner.run_async(user_id=user_id, session_id=session_id, new_message=message):
        for call in event.get_function_calls() or []:
            if call.name == CONFIRMATION_CALL:
                hint = (call.args or {}).get("toolConfirmation", {}).get("hint") or "Confirm payment"
                approved = _ask_human_approver(hint)
                log.info("hitl.decision", call_id=call.id, approved=approved)
                pending.append(
                    types.Part(
                        function_response=types.FunctionResponse(
                            id=call.id, name=CONFIRMATION_CALL, response={"confirmed": approved}
                        )
                    )
                )
        if event.is_final_response() and event.content and event.content.parts:
            text = "".join(p.text or "" for p in event.content.parts if getattr(p, "text", None))
            if text.strip():
                print(f"\nconcierge> {text.strip()}\n")
    if pending:
        await _run_turn(runner, user_id, session_id, types.Content(role="user", parts=pending))


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--user", default="demo-user")
    parser.add_argument("--session", default="demo-session")
    args = parser.parse_args()

    if settings.session_db_url.startswith("sqlite"):
        Path(".data").mkdir(exist_ok=True)
    session_service = DatabaseSessionService(db_url=settings.session_db_url)
    runner = Runner(app=app, session_service=session_service, memory_service=build_memory_service())

    session = await session_service.get_session(
        app_name=app.name, user_id=args.user, session_id=args.session
    ) or await session_service.create_session(app_name=app.name, user_id=args.user, session_id=args.session)
    print("Expense Policy Concierge (fictional demo). Type 'quit' to exit.\n")
    try:
        while True:
            text = await asyncio.to_thread(input, "you> ")
            if text.strip().lower() in {"quit", "exit"}:
                break
            if text.strip():
                await _run_turn(
                    runner, args.user, session.id, types.Content(role="user", parts=[types.Part(text=text)])
                )
    finally:
        for plugin in app.plugins:
            if isinstance(plugin, AsyncMemoryPlugin):
                await plugin.drain()
        await runner.close()


if __name__ == "__main__":
    asyncio.run(main())
