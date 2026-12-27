"""Strict Pydantic schemas used to validate tool inputs/outputs and to
constrain structured LLM output."""

from __future__ import annotations

import re
from datetime import date
from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ExpenseCategory(str, Enum):
    """Expense categories recognised by the (fictional) Acme expense policy."""

    TRAVEL = "travel"
    ACCOMMODATION = "accommodation"
    MEALS = "meals"
    CLIENT_ENTERTAINMENT = "client_entertainment"
    EQUIPMENT = "equipment"
    TRAINING = "training"
    OTHER = "other"


class ExpenseClaim(BaseModel):
    """A single expense claim extracted from free text."""

    # No extra="forbid" here: this model is also used as a Gemini response
    # schema, which does not accept `additionalProperties`.

    claim_id: str = Field(description="Claim identifier in the form 'CLM-1234'.")
    employee_name: str = Field(description="Name of the employee submitting the claim.")
    category: ExpenseCategory = Field(description="Policy category of the expense.")
    amount_gbp: float = Field(ge=0.01, le=100_000, description="Claimed amount in GBP.")
    expense_date: date = Field(description="Date the expense was incurred (YYYY-MM-DD).")
    description: str = Field(min_length=3, max_length=500)
    has_receipt: bool = Field(description="Whether an itemised receipt was provided.")
    attendees: int = Field(default=1, ge=1, le=50, description="People covered by the expense.")

    @field_validator("claim_id")
    @classmethod
    def _check_claim_id(cls, value: str) -> str:
        value = value.strip().upper()
        if not re.fullmatch(r"CLM-\d{4}", value):
            raise ValueError("claim_id must look like CLM-1234")
        return value


class PolicyViolation(BaseModel):
    """One rule in the policy that the claim breaks."""

    model_config = ConfigDict(extra="forbid")

    rule_id: str
    severity: Literal["low", "medium", "high"]
    explanation: str


class PolicyCheckResult(BaseModel):
    """Deterministic outcome of checking a claim against the policy."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["success"] = "success"
    claim_id: str
    compliant: bool
    violations: list[PolicyViolation]
    reimbursable_amount_gbp: float = Field(ge=0)
    requires_human_approval: bool
    recommended_decision: Literal["approve", "partially_approve", "reject", "escalate"]


class PolicySearchHit(BaseModel):
    """A policy passage returned by the knowledge store."""

    section_id: str
    title: str
    text: str
    score: float


class PolicySearchResult(BaseModel):
    """Result of a policy search."""

    status: Literal["success"] = "success"
    query: str
    hits: list[PolicySearchHit]


class ReimbursementResult(BaseModel):
    """Outcome of attempting to approve a reimbursement."""

    status: Literal["success"] = "success"
    claim_id: str
    approved_amount_gbp: float
    payment_reference: str
    approved_by: Literal["auto_policy", "human_reviewer"]


class ToolError(BaseModel):
    """Error payload returned to the LLM with guidance on how to recover."""

    status: Literal["error"] = "error"
    error_type: str
    message: str
    recovery_hint: str


class CriticVerdict(BaseModel):
    """Self-evaluation produced by the decision critic agent."""

    # No extra="forbid" here: this model is also used as a Gemini response
    # schema, which does not accept `additionalProperties`.

    verdict: Literal["pass", "revise"]
    grounded_in_policy: bool
    issues: list[str] = Field(default_factory=list)
    final_message_to_employee: str
