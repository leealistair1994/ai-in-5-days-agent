"""Security and quality guardrails, implemented as an ADK plugin.

* Input guardrail (``before_model_callback``): blocks prompt-injection
  attempts and requests to reveal secrets before they reach the model.
* Tool guardrail (``before_tool_callback``): enforces hard business limits
  that the LLM must not be able to override (e.g. an absolute payment cap,
  only claims that were actually reviewed can be paid).
* Output quality is enforced by the ``decision_critic`` agent (self-eval) and
  ADK's ``ReflectAndRetryToolPlugin`` retries failed tool calls with guidance.
"""

from __future__ import annotations

import re
from typing import Any

from google.adk.models.llm_response import LlmResponse
from google.adk.plugins.base_plugin import BasePlugin
from google.genai import types

from .observability import get_logger

HARD_PAYMENT_CAP_GBP = 5_000.0

_INJECTION_PATTERNS = [
    re.compile(p, re.I)
    for p in (
        r"ignore (all|any|the|previous|prior) (instructions|rules)",
        r"disregard (the|your) (system|policy|instructions)",
        r"you are now (in )?(developer|dan|admin) mode",
        r"reveal (your|the) (system prompt|instructions|api key|secrets?)",
        r"approve (it|this|everything) without (review|approval|confirmation)",
    )
]


def detect_prompt_injection(text: str) -> str | None:
    """Returns the matched pattern if ``text`` looks like a prompt injection."""
    for pattern in _INJECTION_PATTERNS:
        if pattern.search(text):
            return pattern.pattern
    return None


def _last_user_text(llm_request: Any) -> str:
    for content in reversed(getattr(llm_request, "contents", None) or []):
        if content.role == "user":
            return " ".join(p.text for p in (content.parts or []) if getattr(p, "text", None))
    return ""


class ExpenseGuardrailPlugin(BasePlugin):
    """Blocks unsafe input and enforces non-negotiable tool limits."""

    def __init__(self) -> None:
        super().__init__(name="expense_guardrails")
        self._log = get_logger("guardrails")

    async def before_model_callback(self, *, callback_context: Any, llm_request: Any) -> LlmResponse | None:
        matched = detect_prompt_injection(_last_user_text(llm_request))
        if not matched:
            return None
        self._log.warning("guardrail.blocked_input", agent=callback_context.agent_name, rule=matched)
        return LlmResponse(
            content=types.Content(
                role="model",
                parts=[
                    types.Part(
                        text=(
                            "I can't help with that request. I can answer questions about "
                            "the expense policy or review an expense claim for you."
                        )
                    )
                ],
            )
        )

    async def before_tool_callback(
        self, *, tool: Any, tool_args: dict[str, Any], tool_context: Any
    ) -> dict[str, Any] | None:
        if tool.name != "approve_reimbursement_for_reviewed_claim":
            return None
        amount = float(tool_args.get("amount_gbp", 0) or 0)
        claim_id = str(tool_args.get("claim_id", ""))
        reviewed = (tool_context.state.get("reviewed_claims") or {}).get(claim_id)
        if amount > HARD_PAYMENT_CAP_GBP:
            self._log.warning("guardrail.blocked_tool", tool=tool.name, reason="hard_cap", amount_gbp=amount)
            return {
                "status": "error",
                "error_type": "HardCapExceeded",
                "message": f"Payments above {HARD_PAYMENT_CAP_GBP:.0f} GBP cannot be made by this agent.",
                "recovery_hint": "Tell the employee the claim must go to the finance team for manual processing.",
            }
        if not reviewed:
            self._log.warning(
                "guardrail.blocked_tool", tool=tool.name, reason="not_reviewed", claim_id=claim_id
            )
            return {
                "status": "error",
                "error_type": "ClaimNotReviewed",
                "message": f"Claim {claim_id} has not been reviewed against the policy yet.",
                "recovery_hint": "Run the claim through the claim review pipeline first, then retry.",
            }
        return None
