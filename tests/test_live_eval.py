"""Live LLM evaluation against the golden evalset (ADK AgentEvaluator).

Skipped unless a real GOOGLE_API_KEY (or Vertex AI) is configured, so CI
runs it only when the secret is available.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

LIVE = os.getenv("RUN_LIVE_EVAL", "").lower() in {"1", "true"}


@pytest.mark.live
@pytest.mark.skipif(not LIVE, reason="set RUN_LIVE_EVAL=true and a real API key to run")
async def test_agent_against_golden_evalset() -> None:
    from google.adk.evaluation.agent_evaluator import AgentEvaluator

    await AgentEvaluator.evaluate(
        agent_module="expense_concierge",
        eval_dataset_file_path_or_dir=str(Path(__file__).parents[1] / "eval"),
        num_runs=1,
    )
