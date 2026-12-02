FROM python:3.12.16-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN useradd --create-home --uid 10001 bot
WORKDIR /app
COPY pyproject.toml README.md LICENSE requirements-runtime.lock ./
COPY src ./src
RUN python -m pip install --no-cache-dir --require-hashes -r requirements-runtime.lock \
    && python -m pip install --no-cache-dir --no-deps .
RUN mkdir -p /app/logs && chown bot:bot /app/logs
USER bot
ENV TOP_FUTURES_RUN_SERVICE=true
ENV OPERATIONAL_LOG_PATH=logs/service.log
VOLUME ["/app/logs"]
HEALTHCHECK --interval=30s --timeout=5s --retries=3 CMD ["sh", "-c", "TOP_FUTURES_RUN_SERVICE=false top-futures-notification-bot >/dev/null 2>&1"]
CMD ["top-futures-notification-bot"]

