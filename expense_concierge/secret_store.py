"""Secure secret loading.

Secrets are never hard-coded. Resolution order:

1. Google Cloud Secret Manager, when ``USE_SECRET_MANAGER=true`` and a project
   is configured (production path; the runtime service account is granted
   ``roles/secretmanager.secretAccessor`` by Terraform).
2. Environment variables, which locally are loaded from a git-ignored ``.env``.
"""

from __future__ import annotations

import logging
import os
from functools import lru_cache

from .config import settings

_log = logging.getLogger(__name__)


@lru_cache(maxsize=16)
def _from_secret_manager(secret_id: str, project: str) -> str | None:
    try:
        from google.cloud import secretmanager  # Optional dependency.

        client = secretmanager.SecretManagerServiceClient()
        name = f"projects/{project}/secrets/{secret_id}/versions/latest"
        payload = client.access_secret_version(request={"name": name}).payload.data
        return payload.decode("utf-8")
    except Exception as exc:  # noqa: BLE001
        _log.warning("Secret Manager lookup failed for %s: %s", secret_id, type(exc).__name__)
        return None


def get_secret(secret_id: str, env_var: str | None = None) -> str | None:
    """Returns a secret value without ever logging it.

    Args:
        secret_id: Secret Manager secret ID, e.g. ``gemini-api-key``.
        env_var: Environment variable to fall back to, e.g. ``GOOGLE_API_KEY``.
    """
    if settings.use_secret_manager and settings.gcp_project:
        value = _from_secret_manager(secret_id, settings.gcp_project)
        if value:
            return value
    return os.getenv(env_var) if env_var else None


def bootstrap_model_credentials() -> None:
    """Makes the Gemini API key available to the google-genai client.

    On Vertex AI (``GOOGLE_GENAI_USE_VERTEXAI=true``) Application Default
    Credentials are used and no key is needed.
    """
    if os.getenv("GOOGLE_GENAI_USE_VERTEXAI", "").lower() in {"1", "true"}:
        return
    if not os.getenv("GOOGLE_API_KEY"):
        key = get_secret("gemini-api-key")
        if key:
            os.environ["GOOGLE_API_KEY"] = key
