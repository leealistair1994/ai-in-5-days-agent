"""Agent graph for the Expense Policy Concierge.

Architecture (Coordinator + Sequential pipeline):

    expense_coordinator (fast model)            <- root agent, routes requests
    |-- policy_qa_agent (fast model)            <- sub-agent (transfer)
    |-- claim_review_pipeline (AgentTool)       <- SequentialAgent
    |     |-- claim_extractor (fast, JSON schema output)
    |     |-- policy_checker (reasoning model, deterministic policy tool)
    |     `-- decision_critic (fast, self-evaluation JSON output)
    |-- approve_reimbursement_for_reviewed_claim  <- human-in-the-loop tool
    `-- recall_past_claims_for_employee           <- long-term memory tool

The ``App`` wires in context compaction, context filtering and plugins for
guardrails, observability, retries and asynchronous memory.
"""

from __future__ import annotations

from google.adk.agents import LlmAgent, SequentialAgent
from google.adk.agents.context_cache_config import ContextCacheConfig
from google.adk.apps import App
from google.adk.apps.app import EventsCompactionConfig
from google.adk.apps.llm_event_summarizer import LlmEventSummarizer
from google.adk.models import Gemini
from google.adk.plugins import ContextFilterPlugin, ReflectAndRetryToolPlugin
from google.adk.tools import AgentTool, FunctionTool
from google.genai import types

from . import prompts
from .config import TaskType, settings
from .guardrails import ExpenseGuardrailPlugin
from .memory import AsyncMemoryPlugin
from .observability import AgentOpsObservabilityPlugin, setup_observability
from .schemas import CriticVerdict, ExpenseClaim
from .secret_store import bootstrap_model_credentials
from .tools import (
    approve_reimbursement_tool,
    check_claim_against_policy,
    recall_past_claims_for_employee,
    search_expense_policy,
)

setup_observability()
bootstrap_model_credentials()

models = settings.models
_DETERMINISTIC = types.GenerateContentConfig(temperature=0.0)

# Transient model errors (429 / 5xx) are retried with exponential backoff.
_RETRY = types.HttpRetryOptions(
    attempts=5, initial_delay=2.0, max_delay=30.0, exp_base=2.0, http_status_codes=[429, 500, 503, 504]
)


def model_for(task: TaskType) -> Gemini:
    """Returns the routed model for ``task`` with retry/backoff configured."""
    return Gemini(model=models.for_task(task), retry_options=_RETRY)


# --- Claim review pipeline (Sequential pattern) -----------------------------

claim_extractor = LlmAgent(
    name="claim_extractor",
    model=model_for(TaskType.EXTRACTION),
    description="Extracts a structured expense claim from free text.",
    instruction=prompts.CLAIM_EXTRACTOR_INSTRUCTION,
    output_schema=ExpenseClaim,
    output_key="extracted_claim",
    generate_content_config=_DETERMINISTIC,
)

policy_checker = LlmAgent(
    name="policy_checker",
    model=model_for(TaskType.POLICY_REASONING),
    description="Audits the extracted claim against the expense policy.",
    instruction=prompts.POLICY_CHECKER_INSTRUCTION,
    tools=[check_claim_against_policy, search_expense_policy],
    output_key="policy_assessment",
    generate_content_config=_DETERMINISTIC,
)

decision_critic = LlmAgent(
    name="decision_critic",
    model=model_for(TaskType.CRITIQUE),
    description="Self-evaluates the audit for grounding, consistency and PII.",
    instruction=prompts.DECISION_CRITIC_INSTRUCTION,
    output_schema=CriticVerdict,
    output_key="critic_verdict",
    generate_content_config=_DETERMINISTIC,
)

claim_review_pipeline = SequentialAgent(
    name="claim_review_pipeline",
    description=(
        "Reviews one expense claim end to end: extracts the claim, checks it "
        "against policy, then self-evaluates the decision. Input: the "
        "employee's full claim text."
    ),
    sub_agents=[claim_extractor, policy_checker, decision_critic],
)

# --- Specialist and coordinator --------------------------------------------

policy_qa_agent = LlmAgent(
    name="policy_qa_agent",
    model=model_for(TaskType.ROUTING),
    description="Answers questions about the expense policy, citing sections.",
    instruction=prompts.POLICY_QA_INSTRUCTION,
    tools=[search_expense_policy],
)

root_agent = LlmAgent(
    name="expense_coordinator",
    model=model_for(TaskType.ROUTING),
    description="Front-door coordinator for expense questions, claims and payments.",
    instruction=prompts.COORDINATOR_INSTRUCTION,
    tools=[
        AgentTool(agent=claim_review_pipeline),
        approve_reimbursement_tool,
        FunctionTool(recall_past_claims_for_employee),
    ],
    sub_agents=[policy_qa_agent],
)

# --- App: context management + plugins -------------------------------------

app = App(
    name=settings.app_name,
    root_agent=root_agent,
    events_compaction_config=EventsCompactionConfig(
        compaction_interval=settings.compaction_interval,
        overlap_size=settings.compaction_overlap,
        summarizer=LlmEventSummarizer(
            llm=model_for(TaskType.SUMMARISATION),
            prompt_template=prompts.SUMMARISER_PROMPT,
        ),
    ),
    # Context caching: each agent's stable prefix (instructions + tools) is cached
    # so transfers between agents do not re-send the whole prompt uncached.
    context_cache_config=ContextCacheConfig(cache_intervals=10, ttl_seconds=1800, min_tokens=2048),
    plugins=[
        ExpenseGuardrailPlugin(),
        AgentOpsObservabilityPlugin(),
        ReflectAndRetryToolPlugin(max_retries=2, throw_exception_if_retry_exceeded=False),
        ContextFilterPlugin(num_invocations_to_keep=settings.invocations_to_keep),
        AsyncMemoryPlugin(),
    ],
)
