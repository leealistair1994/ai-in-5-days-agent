"""Shared test fixtures."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any

import pytest

# Keep tests hermetic: local-only settings, no cloud calls, in-memory stores.
os.environ.setdefault("GOOGLE_API_KEY", "test-key-not-real")
os.environ["KNOWLEDGE_DB_PATH"] = ":memory:"
os.environ["USE_CLOUD_DLP"] = "false"
os.environ["USE_SECRET_MANAGER"] = "false"
os.environ["USE_CLOUD_TRACE"] = "false"


@dataclass
class FakeConfirmation:
    confirmed: bool


@dataclass
class FakeToolContext:
    """Minimal stand-in for ADK's ToolContext used by the tools."""

    state: dict[str, Any] = field(default_factory=dict)
    user_id: str = "test-user"
    agent_name: str = "test-agent"
    function_call_id: str = "call-1"
    tool_confirmation: FakeConfirmation | None = None


@pytest.fixture
def tool_context() -> FakeToolContext:
    return FakeToolContext()
