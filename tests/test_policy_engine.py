"""Regression suite: the policy engine against a golden dataset.

These tests are deterministic and run in CI on every push, so any change to
policy logic that alters a decision is caught before deployment.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from expense_concierge.tools import (
    approve_reimbursement_for_reviewed_claim,
    check_claim_against_policy,
    search_expense_policy,
)

from .conftest import FakeConfirmation, FakeToolContext

GOLDEN = json.loads((Path(__file__).parents[1] / "eval" / "golden_claims.json").read_text())


@pytest.mark.parametrize("case", GOLDEN, ids=[c["name"] for c in GOLDEN])
def test_policy_engine_matches_golden_dataset(case: dict) -> None:
    ctx = FakeToolContext()
    result = check_claim_against_policy(**case["claim"], tool_context=ctx)
    expected = case["expected"]
    assert result["status"] == "success"
    assert result["compliant"] is expected["compliant"]
    assert result["recommended_decision"] == expected["recommended_decision"]
    assert result["reimbursable_amount_gbp"] == pytest.approx(expected["reimbursable_amount_gbp"])
    assert result["requires_human_approval"] is expected["requires_human_approval"]
    assert [v["rule_id"] for v in result["violations"]] == expected["violated_rules"]
    assert case["claim"]["claim_id"] in ctx.state["reviewed_claims"]


def test_invalid_claim_returns_recovery_hint() -> None:
    result = check_claim_against_policy(
        claim_id="12",
        employee_name="Sam",
        category="spaceship",
        amount_gbp=-5,
        expense_date="yesterday",
        description="x",
        has_receipt=True,
        tool_context=FakeToolContext(),
    )
    assert result["status"] == "error"
    assert result["error_type"] == "InvalidClaim"
    assert "recovery_hint" in result and result["recovery_hint"]


def test_search_policy_grounds_answers() -> None:
    result = search_expense_policy("receipt required")
    assert result["status"] == "success"
    assert result["hits"][0]["section_id"] == "POL-2"


def test_search_policy_rejects_empty_query() -> None:
    result = search_expense_policy("  ")
    assert result["status"] == "error" and result["recovery_hint"]


def test_cannot_pay_unreviewed_claim(tool_context) -> None:
    result = approve_reimbursement_for_reviewed_claim("CLM-9999", 10.0, tool_context)
    assert result["error_type"] == "ClaimNotReviewed"


def test_cannot_overpay_and_cannot_pay_twice() -> None:
    ctx = FakeToolContext()
    check_claim_against_policy(**GOLDEN[1]["claim"], tool_context=ctx)  # reimbursable 50
    over = approve_reimbursement_for_reviewed_claim("CLM-0102", 72.0, ctx)
    assert over["error_type"] == "AmountExceedsReimbursable"
    ok = approve_reimbursement_for_reviewed_claim("CLM-0102", 50.0, ctx)
    assert ok["status"] == "success" and ok["approved_by"] == "auto_policy"
    again = approve_reimbursement_for_reviewed_claim("CLM-0102", 50.0, ctx)
    assert again["error_type"] == "AlreadyPaid"


def test_human_confirmation_recorded() -> None:
    ctx = FakeToolContext()
    check_claim_against_policy(**GOLDEN[5]["claim"], tool_context=ctx)  # 1,200 training
    ctx.tool_confirmation = FakeConfirmation(confirmed=True)
    result = approve_reimbursement_for_reviewed_claim("CLM-0106", 1200.0, ctx)
    assert result["approved_by"] == "human_reviewer"
