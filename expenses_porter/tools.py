"""Tools exposed to the agents.

Design rules applied to every tool:

* Specific, verb-first names that say exactly what the tool does.
* Google-style docstrings describing purpose, every argument and the return
  value (ADK turns these into the function declaration the model sees).
* Inputs are validated with strict Pydantic schemas; outputs are Pydantic
  models serialised to dicts.
* Errors are *returned*, not raised, as ``{"status": "error", ...}`` with a
  ``recovery_hint`` telling the model how to fix the call.
"""

from __future__ import annotations

import hashlib
from typing import Any

from google.adk.tools import FunctionTool, ToolContext
from pydantic import ValidationError

from .config import settings
from .knowledge_store import get_store
from .schemas import (
    ExpenseCategory,
    ExpenseClaim,
    PolicyCheckResult,
    PolicySearchResult,
    PolicyViolation,
    ReimbursementResult,
    ToolError,
)

# Per-category caps from the fictional policy (GBP).
_MEAL_CAP_PER_PERSON = 50.0
_ENTERTAINMENT_CAP_PER_ATTENDEE = 85.0
_ACCOMMODATION_CAP_PER_NIGHT = 180.0
_EQUIPMENT_CAP = 300.0
_TRAINING_CAP = 1_500.0
_RECEIPT_THRESHOLD = 25.0


def _error(error_type: str, message: str, recovery_hint: str) -> dict[str, Any]:
    return ToolError(error_type=error_type, message=message, recovery_hint=recovery_hint).model_dump()


def search_expense_policy(query: str, max_results: int = 3) -> dict[str, Any]:
    """Searches the company expense policy for sections relevant to a question.

    Use this before answering any policy question so the answer is grounded in
    the actual policy text. Cite the returned ``section_id`` values.

    Args:
        query: Natural-language question or keywords, e.g. "hotel limit London".
        max_results: Maximum number of policy sections to return (1-5).

    Returns:
        On success: {"status": "success", "query": str, "hits": [{"section_id",
        "title", "text", "score"}]}. On failure: {"status": "error",
        "error_type", "message", "recovery_hint"}.
    """
    if not query or len(query.strip()) < 3:
        return _error(
            "InvalidQuery",
            "The search query is empty or too short.",
            "Retry with at least one meaningful keyword, e.g. 'meal allowance'.",
        )
    if not 1 <= max_results <= 5:
        return _error("InvalidArgument", "max_results must be between 1 and 5.", "Retry with max_results=3.")
    hits = get_store().search_policy(query, top_k=max_results)
    if not hits:
        return _error(
            "NoPolicyMatch",
            f"No policy section matched '{query}'.",
            "Rephrase using policy terms such as receipts, meals, accommodation, travel, "
            "equipment, training or approvals; if still nothing, say the policy does not cover it.",
        )
    return PolicySearchResult(query=query, hits=hits).model_dump()


def _evaluate_claim(claim: ExpenseClaim) -> PolicyCheckResult:
    violations: list[PolicyViolation] = []
    reimbursable = claim.amount_gbp

    if claim.amount_gbp > _RECEIPT_THRESHOLD and not claim.has_receipt:
        violations.append(
            PolicyViolation(
                rule_id="POL-2", severity="high", explanation="Claims over 25 GBP need an itemised receipt."
            )
        )
        reimbursable = 0.0

    cap: float | None = None
    rule = ""
    if claim.category is ExpenseCategory.MEALS:
        cap, rule = _MEAL_CAP_PER_PERSON * claim.attendees, "POL-3"
    elif claim.category is ExpenseCategory.CLIENT_ENTERTAINMENT:
        cap, rule = _ENTERTAINMENT_CAP_PER_ATTENDEE * claim.attendees, "POL-4"
    elif claim.category is ExpenseCategory.ACCOMMODATION:
        cap, rule = _ACCOMMODATION_CAP_PER_NIGHT, "POL-5"
    elif claim.category is ExpenseCategory.TRAINING:
        cap, rule = _TRAINING_CAP, "POL-8"

    if cap is not None and claim.amount_gbp > cap:
        violations.append(
            PolicyViolation(
                rule_id=rule,
                severity="medium",
                explanation=f"Amount exceeds the {cap:.2f} GBP cap for this category.",
            )
        )
        reimbursable = min(reimbursable, cap)

    escalate = claim.category is ExpenseCategory.EQUIPMENT and claim.amount_gbp > _EQUIPMENT_CAP
    if escalate:
        violations.append(
            PolicyViolation(
                rule_id="POL-7",
                severity="medium",
                explanation="Equipment over 300 GBP needs IT pre-approval.",
            )
        )

    if escalate:
        decision = "escalate"
    elif reimbursable == 0:
        decision = "reject"
    elif reimbursable < claim.amount_gbp:
        decision = "partially_approve"
    else:
        decision = "approve"

    return PolicyCheckResult(
        claim_id=claim.claim_id,
        compliant=not violations,
        violations=violations,
        reimbursable_amount_gbp=round(reimbursable, 2),
        requires_human_approval=reimbursable > settings.approval_threshold_gbp or escalate,
        recommended_decision=decision,
    )


def check_claim_against_policy(
    claim_id: str,
    employee_name: str,
    category: str,
    amount_gbp: float,
    expense_date: str,
    description: str,
    has_receipt: bool,
    tool_context: ToolContext,
    attendees: int = 1,
) -> dict[str, Any]:
    """Checks one expense claim against the expense policy rules deterministically.

    Applies receipt, per-category cap and escalation rules, then records the
    result in session state so the claim can later be approved.

    Args:
        claim_id: Claim identifier in the form "CLM-1234".
        employee_name: Name of the employee who incurred the expense.
        category: One of travel, accommodation, meals, client_entertainment,
            equipment, training, other.
        amount_gbp: Claimed amount in GBP (greater than 0).
        expense_date: Date of the expense in YYYY-MM-DD format.
        description: Short description of what was purchased and why.
        has_receipt: True if an itemised receipt was provided.
        attendees: Number of people the expense covered (meals/entertainment).

    Returns:
        On success: a PolicyCheckResult dict with "compliant", "violations",
        "reimbursable_amount_gbp", "requires_human_approval" and
        "recommended_decision". On failure: {"status": "error", ...} with a
        "recovery_hint".
    """
    try:
        claim = ExpenseClaim(
            claim_id=claim_id,
            employee_name=employee_name,
            category=category,
            amount_gbp=amount_gbp,
            expense_date=expense_date,
            description=description,
            has_receipt=has_receipt,
            attendees=attendees,
        )
    except ValidationError as exc:
        fields = ", ".join(".".join(map(str, e["loc"])) for e in exc.errors())
        return _error(
            "InvalidClaim",
            f"The claim failed validation on: {fields}.",
            "Ask the employee for the missing or invalid fields (claim ID like CLM-1234, "
            "date as YYYY-MM-DD, a valid category, positive amount), then call this tool again.",
        )

    result = _evaluate_claim(claim)
    reviewed = dict(tool_context.state.get("reviewed_claims") or {})
    reviewed[claim.claim_id] = {
        "category": claim.category.value,
        "amount_gbp": claim.amount_gbp,
        "reimbursable_amount_gbp": result.reimbursable_amount_gbp,
        "recommended_decision": result.recommended_decision,
        "violated_rules": [v.rule_id for v in result.violations],
        "paid": False,
    }
    tool_context.state["reviewed_claims"] = reviewed
    return result.model_dump()


def recall_past_claims_for_employee(query: str, tool_context: ToolContext) -> dict[str, Any]:
    """Retrieves redacted summaries of this employee's past claims from long-term memory.

    Use this when the employee refers to earlier claims ("my last hotel claim")
    or to spot repeated policy breaches.

    Args:
        query: Keywords describing the past claims of interest, e.g. "hotel".

    Returns:
        {"status": "success", "memories": [str]} (possibly empty), or an error
        dict with a "recovery_hint".
    """
    if not query.strip():
        return _error("InvalidQuery", "Query is empty.", "Retry with a keyword such as 'meals'.")
    memories = get_store().search_memory(tool_context.user_id, query)
    return {"status": "success", "memories": memories}


def approve_reimbursement_for_reviewed_claim(
    claim_id: str, amount_gbp: float, tool_context: ToolContext
) -> dict[str, Any]:
    """Releases payment for a claim that has already been checked against policy.

    Payments above the approval threshold (500 GBP) pause and wait for explicit
    confirmation from a human approver before this function runs.

    Args:
        claim_id: ID of a claim previously checked with check_claim_against_policy.
        amount_gbp: Amount to pay in GBP. Must not exceed the reimbursable
            amount returned by the policy check.

    Returns:
        On success: {"status": "success", "claim_id", "approved_amount_gbp",
        "payment_reference", "approved_by"}. On failure: {"status": "error", ...}
        with a "recovery_hint".
    """
    reviewed = dict(tool_context.state.get("reviewed_claims") or {})
    info = reviewed.get(claim_id)
    if info is None:
        return _error(
            "ClaimNotReviewed",
            f"Claim {claim_id} has not been reviewed.",
            "Run the claim through the review pipeline first.",
        )
    if info.get("paid"):
        return _error(
            "AlreadyPaid",
            f"Claim {claim_id} has already been paid.",
            "Tell the employee the payment was already released; do not retry.",
        )
    if amount_gbp > info["reimbursable_amount_gbp"] + 0.01:
        return _error(
            "AmountExceedsReimbursable",
            f"Requested {amount_gbp:.2f} GBP but only {info['reimbursable_amount_gbp']:.2f} GBP is reimbursable.",
            f"Retry with amount_gbp={info['reimbursable_amount_gbp']:.2f}.",
        )
    if info["recommended_decision"] in {"reject", "escalate"}:
        return _error(
            "NotApprovable",
            f"Claim {claim_id} was marked '{info['recommended_decision']}'.",
            "Explain the policy outcome to the employee instead of paying.",
        )

    confirmation = tool_context.tool_confirmation
    approved_by = "human_reviewer" if confirmation and confirmation.confirmed else "auto_policy"
    info["paid"] = True
    reviewed[claim_id] = info
    tool_context.state["reviewed_claims"] = reviewed
    reference = "PAY-" + hashlib.sha256(f"{claim_id}:{amount_gbp}".encode()).hexdigest()[:8].upper()
    return ReimbursementResult(
        claim_id=claim_id,
        approved_amount_gbp=round(amount_gbp, 2),
        payment_reference=reference,
        approved_by=approved_by,
    ).model_dump()


def _needs_human_approval(claim_id: str, amount_gbp: float, tool_context: ToolContext | None = None) -> bool:
    """Human-in-the-loop hook: payments above the threshold require confirmation.

    ADK calls this with the same arguments as the tool before executing it; if
    it returns True the run pauses until a human approves or rejects.
    """
    return amount_gbp > settings.approval_threshold_gbp


approve_reimbursement_tool = FunctionTool(
    approve_reimbursement_for_reviewed_claim,
    require_confirmation=_needs_human_approval,
)
