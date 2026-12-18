FROM python:3.12-alpine

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    LOCAL_DB_PATH=/data/prana_local.db \
    LOCAL_LOG_DIR=/data/logs \
    LOCAL_HTTP_HOST=0.0.0.0 \
    LOCAL_HTTP_PORT=8099

COPY src/ /app/

EXPOSE 8099

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python3 -c "import urllib.request; urllib.request.urlopen('[suspicious link removed]', timeout=3)" || exit 1

CMD ["python3", "-u", "/app/runner.py"]
