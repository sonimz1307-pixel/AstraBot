FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app

WORKDIR /app

COPY analytics/requirements.txt /tmp/analytics-requirements.txt
RUN pip install --no-cache-dir -r /tmp/analytics-requirements.txt \
    && useradd --system --uid 10001 --home-dir /app --no-create-home nabex-mcp

COPY analytics /app/analytics

USER 10001:10001
EXPOSE 8000

CMD ["sh", "-c", "python -c 'from analytics.remote_mcp import _mcp_database_connection, MCP_BUDGET_DSN_ENV; _mcp_database_connection().close(); _mcp_database_connection(MCP_BUDGET_DSN_ENV).close()' && exec python -m analytics.remote_mcp"]
