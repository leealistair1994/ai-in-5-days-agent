"""Observability: structured JSON logging, OpenTelemetry tracing and an ADK
plugin that records each tool call's *intent* (before) and *outcome* (after).

ADK emits OpenTelemetry spans for agent runs, LLM calls and tool calls once a
global ``TracerProvider`` is configured, so a single trace links the user's
query through every sub-agent and tool to the final answer. Logs carry the
active ``trace_id``/``span_id`` so they can be correlated with traces in
Cloud Logging / Cloud Trace.
"""

from __future__ import annotations

import logging
import sys
import time
import uuid
from typing import Any

import structlog
from google.adk.plugins.base_plugin import BasePlugin
from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter

from .config import settings
from .pii import redact_value

_configured = False


def _add_trace_context(_: Any, __: str, event_dict: dict[str, Any]) -> dict[str, Any]:
    """structlog processor: attaches the current OpenTelemetry trace/span IDs."""
    ctx = trace.get_current_span().get_span_context()
    if ctx.is_valid:
        event_dict["trace_id"] = format(ctx.trace_id, "032x")
        event_dict["span_id"] = format(ctx.span_id, "016x")
        if settings.gcp_project:
            event_dict["logging.googleapis.com/trace"] = (
                f"projects/{settings.gcp_project}/traces/{event_dict['trace_id']}"
            )
    return event_dict


def _redact_pii(_: Any, __: str, event_dict: dict[str, Any]) -> dict[str, Any]:
    """structlog processor: scrubs PII from every field before it is emitted."""
    return redact_value(event_dict)


def configure_logging() -> None:
    """Configures structlog to emit one JSON object per line on stdout."""
    logging.basicConfig(format="%(message)s", stream=sys.stdout, level=settings.log_level)
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            _add_trace_context,
            _redact_pii,
            structlog.processors.dict_tracebacks,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(logging.getLevelName(settings.log_level)),
        cache_logger_on_first_use=True,
    )


def configure_tracing() -> None:
    """Installs a global OpenTelemetry TracerProvider.

    Exports to Cloud Trace when ``USE_CLOUD_TRACE=true``; otherwise optionally
    prints spans to the console (``CONSOLE_TRACES=true``) for local debugging.
    """
    provider = TracerProvider(resource=Resource.create({"service.name": settings.app_name}))
    if settings.use_cloud_trace and settings.gcp_project:
        from opentelemetry.exporter.cloud_trace import CloudTraceSpanExporter

        provider.add_span_processor(
            BatchSpanProcessor(CloudTraceSpanExporter(project_id=settings.gcp_project))
        )
    elif settings.console_traces:
        provider.add_span_processor(BatchSpanProcessor(ConsoleSpanExporter()))
    trace.set_tracer_provider(provider)


def setup_observability() -> None:
    """Idempotently configures logging and tracing."""
    global _configured
    if _configured:
        return
    configure_logging()
    configure_tracing()
    _configured = True


def get_logger(name: str = "expense_concierge") -> structlog.stdlib.BoundLogger:
    """Returns a structured logger."""
    return structlog.get_logger(name)


tracer = trace.get_tracer("expense_concierge")


class AgentOpsObservabilityPlugin(BasePlugin):
    """Logs intent vs. outcome for every tool call and model call.

    * ``tool.intent`` is logged *before* execution with the arguments the
      model chose (redacted) and a correlation ID.
    * ``tool.outcome`` is logged *after* execution with status, latency and a
      result summary, using the same correlation ID.
    * ``tool.error`` captures exceptions so failures are never silent.
    """

    def __init__(self) -> None:
        super().__init__(name="agentops_observability")
        self._log = get_logger("agentops")
        self._started: dict[str, float] = {}

    @staticmethod
    def _call_id(tool_context: Any) -> str:
        return getattr(tool_context, "function_call_id", None) or uuid.uuid4().hex

    async def before_run_callback(self, *, invocation_context: Any) -> None:
        self._log.info(
            "run.start",
            invocation_id=invocation_context.invocation_id,
            session_id=invocation_context.session.id,
            user_id=invocation_context.user_id,
        )
        return None

    async def after_run_callback(self, *, invocation_context: Any) -> None:
        self._log.info("run.end", invocation_id=invocation_context.invocation_id)

    async def before_model_callback(self, *, callback_context: Any, llm_request: Any) -> None:
        self._log.info(
            "model.request",
            agent=callback_context.agent_name,
            model=getattr(llm_request, "model", None),
        )
        return None

    async def before_tool_callback(self, *, tool: Any, tool_args: dict[str, Any], tool_context: Any) -> None:
        call_id = self._call_id(tool_context)
        self._started[call_id] = time.perf_counter()
        span = trace.get_current_span()
        span.set_attribute("agentops.intent.tool", tool.name)
        self._log.info(
            "tool.intent",
            call_id=call_id,
            agent=tool_context.agent_name,
            tool=tool.name,
            intended_args=tool_args,
        )
        return None

    async def after_tool_callback(
        self, *, tool: Any, tool_args: dict[str, Any], tool_context: Any, result: dict[str, Any]
    ) -> None:
        call_id = self._call_id(tool_context)
        latency_ms = round((time.perf_counter() - self._started.pop(call_id, time.perf_counter())) * 1000, 1)
        status = result.get("status", "unknown") if isinstance(result, dict) else "unknown"
        trace.get_current_span().set_attribute("agentops.outcome.status", status)
        self._log.info(
            "tool.outcome",
            call_id=call_id,
            agent=tool_context.agent_name,
            tool=tool.name,
            status=status,
            latency_ms=latency_ms,
            outcome=result,
        )
        return None

    async def on_tool_error_callback(
        self, *, tool: Any, tool_args: dict[str, Any], tool_context: Any, error: Exception
    ) -> None:
        self._log.error(
            "tool.error",
            call_id=self._call_id(tool_context),
            tool=tool.name,
            error_type=type(error).__name__,
            error=str(error),
        )
        return None
