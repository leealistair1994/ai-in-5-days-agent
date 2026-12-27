FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PORT=8080
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    google-cloud-secret-manager google-cloud-dlp opentelemetry-exporter-gcp-trace asyncpg

COPY expense_concierge ./expense_concierge

RUN useradd --create-home appuser
USER appuser

# Serves the ADK API server; sessions persist in Cloud SQL via SESSION_DB_URL.
CMD ["sh", "-c", "adk api_server --host 0.0.0.0 --port ${PORT} --session_service_uri ${SESSION_DB_URL} ."]
