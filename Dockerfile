FROM python:3.11-slim

WORKDIR /app
COPY pyproject.toml README.md ./
COPY sql ./sql
COPY src ./src

RUN pip install --no-cache-dir . && useradd --create-home appuser && mkdir -p /data && chown -R appuser:appuser /data
USER appuser

ENV ASSETLEDGER_DB=/data/assetledger.db
EXPOSE 8000

CMD ["sh", "-c", "assetledger init && assetledger serve --host 0.0.0.0 --port 8000"]
