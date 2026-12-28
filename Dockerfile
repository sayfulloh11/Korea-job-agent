# Korea Job Agent — standalone container image
# Build:  docker build -t korea-job-agent .
# Dry run: docker run --rm -v "$(pwd)/data:/app/data" korea-job-agent \
#             python -m src.main --dry-run --provider rule --limit 5
# Cron:   docker run --rm --env-file .env -v "$(pwd)/data:/app/data" korea-job-agent
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY src ./src
COPY tests ./tests
COPY pytest.ini ./
COPY .env.example ./
RUN mkdir -p data

ENV DB_PATH=/app/data/jobs.db \
    SEEN_IDS_PATH=/app/data/seen_ids.json \
    DRY_RUN_DIR=/app/data/dry_run

VOLUME ["/app/data"]

CMD ["python", "-m", "src.main"]
