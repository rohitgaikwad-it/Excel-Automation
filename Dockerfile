FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    HOST=0.0.0.0 \
    PORT=8000 \
    WEBSITE_DIR="/app/web Page"

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
        curl \
        ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY business_matrix_automation/requirements.txt /app/business_matrix_automation/requirements.txt
RUN python -m pip install --upgrade pip \
    && pip install -r /app/business_matrix_automation/requirements.txt

COPY business_matrix_automation /app/business_matrix_automation
COPY ["web Page", "/app/web Page"]

WORKDIR /app/business_matrix_automation

RUN groupadd --system --gid 10001 appuser \
    && useradd --system --uid 10001 --gid appuser --home-dir /app --shell /sbin/nologin appuser \
    && sed -i 's/\r$//' /app/business_matrix_automation/docker-entrypoint.sh \
    && chmod +x /app/business_matrix_automation/docker-entrypoint.sh \
    && mkdir -p /app/business_matrix_automation/logs \
                /app/business_matrix_automation/backup \
                /app/business_matrix_automation/output \
                /app/business_matrix_automation/input \
    && chown -R appuser:appuser /app

USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD curl -fsS "http://127.0.0.1:${PORT:-8000}/api/health" || exit 1

ENTRYPOINT ["/app/business_matrix_automation/docker-entrypoint.sh"]
CMD ["python", "app.py", "--api", "--host", "0.0.0.0", "--port", "8000"]
