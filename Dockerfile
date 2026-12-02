FROM python:3.12-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN useradd --create-home --uid 10001 bot
WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN python -m pip install --no-cache-dir .
RUN mkdir -p /app/logs && chown bot:bot /app/logs
USER bot
ENV TOP_FUTURES_RUN_SERVICE=true
ENV OPERATIONAL_LOG_PATH=logs/service.log
VOLUME ["/app/logs"]
HEALTHCHECK --interval=30s --timeout=5s --retries=3 CMD ["sh", "-c", "TOP_FUTURES_RUN_SERVICE=false top-futures-notification-bot >/dev/null 2>&1"]
CMD ["top-futures-notification-bot"]

