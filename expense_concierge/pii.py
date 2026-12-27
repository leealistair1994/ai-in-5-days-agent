"""PII redaction applied to logs and to anything written to long-term memory.

Local mode uses deterministic regular expressions. When ``USE_CLOUD_DLP`` is
enabled, the Google Cloud Sensitive Data Protection (DLP) API is used instead,
with the regex scrubber as a fallback if the API is unavailable.
"""

from __future__ import annotations

import logging
import re
from functools import lru_cache
from typing import Any

from .config import settings

_log = logging.getLogger(__name__)

# Order matters: more specific patterns first.
_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("EMAIL", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("IBAN", re.compile(r"\bGB\d{2}[A-Z]{4}\d{14}\b")),
    ("CARD_NUMBER", re.compile(r"\b(?:\d[ -]?){13,19}\b")),
    ("UK_NI_NUMBER", re.compile(r"\b[A-CEGHJ-PR-TW-Z]{2}\s?\d{2}\s?\d{2}\s?\d{2}\s?[A-D]\b", re.I)),
    ("SORT_CODE", re.compile(r"\b\d{2}-\d{2}-\d{2}\b")),
    ("PHONE", re.compile(r"(?:\+44\s?7\d{3}|\b07\d{3})\s?\d{3}\s?\d{3}\b")),
]

_DLP_INFO_TYPES = [
    "EMAIL_ADDRESS",
    "CREDIT_CARD_NUMBER",
    "IBAN_CODE",
    "PHONE_NUMBER",
    "UK_NATIONAL_INSURANCE_NUMBER",
]


def redact_text_regex(text: str) -> str:
    """Replaces PII in ``text`` with ``[REDACTED_<TYPE>]`` tokens using regexes."""
    for label, pattern in _PATTERNS:
        text = pattern.sub(f"[REDACTED_{label}]", text)
    return text


@lru_cache(maxsize=1)
def _dlp_client() -> Any:
    from google.cloud import dlp_v2  # Imported lazily: optional dependency.

    return dlp_v2.DlpServiceClient()


def redact_text_dlp(text: str) -> str:
    """Redacts ``text`` with Cloud DLP ``deidentify_content``."""
    client = _dlp_client()
    response = client.deidentify_content(
        request={
            "parent": f"projects/{settings.gcp_project}/locations/global",
            "inspect_config": {"info_types": [{"name": n} for n in _DLP_INFO_TYPES]},
            "deidentify_config": {
                "info_type_transformations": {
                    "transformations": [{"primitive_transformation": {"replace_with_info_type_config": {}}}]
                }
            },
            "item": {"value": text},
        }
    )
    return response.item.value


def redact_text(text: str) -> str:
    """Redacts PII from ``text`` using Cloud DLP when enabled, else regexes."""
    if not text:
        return text
    if settings.use_cloud_dlp and settings.gcp_project:
        try:
            return redact_text_dlp(text)
        except Exception as exc:  # noqa: BLE001 - fall back rather than leak PII.
            _log.warning("Cloud DLP unavailable, falling back to regex: %s", exc)
    return redact_text_regex(text)


def redact_value(value: Any) -> Any:
    """Recursively redacts strings inside dicts/lists/tuples."""
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        return {k: redact_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value)(redact_value(v) for v in value)
    return value
